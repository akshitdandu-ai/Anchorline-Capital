"""FastAPI app: health, auth, role-scoped read APIs, guarded tick endpoint, static dashboard."""
from __future__ import annotations

import hmac
import logging
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select, text

import os

from . import auth, bootstrap, clock, db, models, queries, scheduler, service
from .config import ConfigError, Settings
from .mail.outbound import send_once
from .models import Snapshot, User

log = logging.getLogger("anchorline.api")
WEB = Path(__file__).resolve().parent.parent / "web"
HEAD, FAMILY, OWNER, ADMIN = "investment_head", "family_rep", "owner", "admin"


class LoginIn(BaseModel):
    username: str
    password: str


def create_app(settings: Settings | None = None, runtime=None) -> FastAPI:
    if settings is None:
        try:
            st = Settings.from_env()
        except ConfigError as ex:      # fail closed but stay observable: 503 with a secret-free reason, trading disabled
            bad = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
            msg = str(ex)

            @bad.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
            def misconfigured(path: str = ""):
                return JSONResponse({"ok": False, "error": "service is not configured", "detail": msg, "trading": "disabled"}, status_code=503)
            return bad
    else:
        st = settings
    app = FastAPI(title="Anchorline Capital pilot (PAPER TRADING)", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = st
    app.state.runtime = runtime
    app.state.ready = False

    def ensure_ready():
        if app.state.ready:
            return
        db.init_engine(st.database_url)
        models.Base.metadata.create_all(db.get_engine())
        db.install_pg_guards(db.get_engine())
        with db.session_scope() as s:
            bootstrap.seed_families(s)
            bootstrap.seed_users(s)
        app.state.ready = True

    def rt():
        if app.state.runtime is None:
            from .runtime import build_runtime
            app.state.runtime = build_runtime(st)
        return app.state.runtime

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path not in ("/healthz",):
            try:
                ensure_ready()
            except Exception as ex:
                log.error("startup failed: %s", type(ex).__name__)
                return JSONResponse({"error": "service starting or database unavailable"}, status_code=503)
        if request.method in ("POST", "PUT", "DELETE") and request.url.path.startswith("/api/") and request.headers.get("x-requested-with") != "anchorline":
            return JSONResponse({"error": "missing CSRF header"}, status_code=403)
        resp = await call_next(request)
        resp.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                             "Cache-Control": "no-store" if request.url.path.startswith(("/api", "/internal")) else resp.headers.get("Cache-Control", "no-cache"),
                             "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'"})
        return resp

    # ------------------------------------------------------------ health
    @app.get("/healthz")
    def healthz():
        return {"ok": True, "mode": "paper"}

    @app.get("/readyz")
    def readyz():
        out = {"database": False, "paper_only": True, "broker_configured": bool(st.alpaca_key_id and st.alpaca_secret_key) or st.broker == "fake",
               "llm_configured": bool(st.resolved_provider()), "llm_provider": st.resolved_provider() or None, "mail_out_configured": bool(st.smtp_host and st.smtp_user and st.smtp_password),
               "mail_in_configured": bool(st.imap_host and st.imap_user and st.imap_password), "auth_trust_configured": bool(st.trusted_authserv_ids),
               "sec_user_agent_configured": bool(st.sec_user_agent)}
        try:
            with db.session_scope() as s:
                s.execute(text("select 1"))
                out["database"] = True
                hb = s.get(models.Heartbeat, "cycle")
                out["last_cycle_age_seconds"] = int((clock.utcnow() - hb.at).total_seconds()) if hb else None
        except Exception:
            pass
        out["ready_to_trade"] = all(out[k] for k in ("database", "broker_configured", "llm_configured", "sec_user_agent_configured"))
        return JSONResponse(out, status_code=200 if out["database"] else 503)

    # ------------------------------------------------------------ auth
    @app.post("/api/login")
    def do_login(body: LoginIn, request: Request, response: Response):
        now = clock.utcnow()
        with db.session_scope() as s:
            u = auth.login(s, body.username, body.password, now)
            s.commit()
            if u is None:
                raise HTTPException(401, "invalid credentials, or account temporarily locked")
            tok = auth.make_token(st.session_secret, u)
            info = {"username": u.username, "display_name": u.display_name, "role": u.role}
        secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        response.set_cookie(auth.COOKIE, tok, httponly=True, secure=secure, samesite="lax", max_age=auth.SESSION_TTL_S, path="/")
        return info

    @app.post("/api/logout")
    def do_logout(response: Response):
        response.delete_cookie(auth.COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(u: User = Depends(auth.current_user)):
        return {"username": u.username, "display_name": u.display_name, "role": u.role, "family_id": u.family_id, "open_access": u.id == "guest"}

    @app.get("/api/families")
    def families(u: User = Depends(auth.current_user)):
        """Only for the open-access view picker. Real accounts never need it."""
        if u.id != "guest":
            raise HTTPException(403, "not available")
        with db.session_scope() as s:
            return {"families": [{"id": f.id, "name": f.name, "slug": bootstrap.family_slug(f.id)} for f in s.scalars(select(models.Family).order_by(models.Family.name))]}

    # ------------------------------------------------------------ pages every view may read (pooled, no per-family money, no costs)
    @app.get("/api/landing")
    def landing(u: User = Depends(auth.current_user)):
        from .policy_store import current_policy
        with db.session_scope() as s:
            pol = None
            try:
                pol, ver = current_policy(s)
                start, end = pol.pilot_start, pol.pilot_end
            except LookupError:
                ver, start, end = None, st.pilot_start, st.pilot_end
            return queries.landing(s, clock.utcnow(), start, end, ver, service.control_state(s), policy=pol)

    @app.get("/api/trades")
    def trades(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return {"trades": queries.trades(s, 300, full=True), "round_trips": queries.round_trips(s)}

    @app.get("/api/trades/{trade_id}")
    def trade_one(trade_id: str, u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            d = queries.trade_detail(s, trade_id)
            if d is None:
                raise HTTPException(404, "no such trade")
            return d

    @app.get("/api/decisions")
    def decisions(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return {"decisions": queries.decisions(s, 300), "rejected_news": queries.rejected_news_summary(s, datetime(2026, 1, 1, tzinfo=clock.UTC))}

    @app.get("/api/news")
    def news(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return queries.news_board(s, 120)

    @app.get("/api/gate-checks")
    def gate_checks_log(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return {"checks": queries.gate_log(s, 15)}

    @app.get("/api/sources")
    def sources(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return {"sources": queries.sources(s), "history": queries.learning_history(s, 100)}

    @app.get("/api/rules")
    def rules(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return queries.rules(s)

    @app.get("/api/inbox")
    def inbox(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return {"messages": queries.inbox_public(s)}

    # ------------------------------------------------------------ Investment Head (Karthik) + admin: full evidence
    def ro(fn):
        def inner(*a, **k):
            with db.session_scope() as s:
                return fn(s, clock.utcnow(), *a, **k)
        return inner

    full = Depends(auth.require(HEAD, ADMIN))

    @app.get("/api/overview")
    def overview(u: User = full):
        with db.session_scope() as s:
            now = clock.utcnow()
            p = queries.portfolio(s, now)
            p.pop("_first_today", None)
            return {"portfolio": p, "round_trips": queries.round_trips(s), "summary": queries.plain_summary(s, now), "health": queries.health(s, now),
                    "simulated": bool(p.get("available") and p["source"] == "fixture"), "pilot": {"start": str(st.pilot_start), "end": str(st.pilot_end),
                                                                                                "now": clock.fmt_both(now), "market_open": clock.market_is_open(now)}}

    @app.get("/api/series/equity")
    def equity_series(u: User = full):
        with db.session_scope() as s:
            rows = s.scalars(select(Snapshot).order_by(Snapshot.taken_at)).all()
            return {"points": [{"t": r.taken_at.isoformat(), "equity": str(r.equity), "cash": str(r.cash)} for r in rows[-1500:]],
                    "source": rows[-1].source if rows else None, "initial_capital": "100000"}

    @app.get("/api/costs")
    def costs(u: User = Depends(auth.require(HEAD, ADMIN))):
        with db.session_scope() as s:
            return queries.costs(s)

    @app.get("/api/system")
    def system(u: User = full):
        with db.session_scope() as s:
            now = clock.utcnow()
            return {"health": queries.health(s, now), "policy_history": queries.policy_history(s),
                    "emails": [] if u.id == "guest" else queries.emails(s, 60),      # open access: no email metadata/bodies exposed
                    "jobs": [{"name": j.name, "key": j.run_key, "status": j.status, "due": j.due_at.isoformat(), "attempts": j.attempts, "error": j.last_error}
                             for j in s.scalars(select(models.Job).where(models.Job.name.notin_(("cycle", "mail"))).order_by(models.Job.due_at))],
                    "config": {"trading_mode": st.trading_mode, "broker_host": "paper-api.alpaca.markets", "market_data_feed": st.market_data_feed,
                               "llm_model": st.resolved_model(), "control_sender": st.control_sender, "report_recipient": st.report_recipient}}

    # ------------------------------------------------------------ /status and /verify: operational facts, no per-family money, any signed-in view
    @app.get("/api/status")
    def status(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return queries.status_report(s, clock.utcnow(), service.control_state(s))

    @app.get("/api/verify")
    def verify(u: User = Depends(auth.current_user)):
        with db.session_scope() as s:
            return queries.verify_report(s, os.environ.get("VERCEL_GIT_COMMIT_SHA"))

    # ------------------------------------------------------------ Family representative: own share only
    @app.get("/api/family")
    def family(u: User = Depends(auth.require(FAMILY))):
        if not u.family_id:
            raise HTTPException(403, "no family linked to this account")
        with db.session_scope() as s:                          # family id comes from the SESSION, never from the request
            return queries.family_view(s, u.family_id, clock.utcnow())

    # ------------------------------------------------------------ Owner (Anand): plain language
    @app.get("/api/owner")
    def owner(u: User = Depends(auth.require(OWNER, HEAD, ADMIN))):
        with db.session_scope() as s:
            now = clock.utcnow()
            p = queries.portfolio(s, now)
            return {"summary": queries.plain_summary(s, now), "round_trips": queries.round_trips(s),
                    "equity": p.get("equity"), "pnl": p.get("pnl"), "pnl_pct": p.get("pnl_pct"), "as_of": p.get("as_of"),
                    "simulated": bool(p.get("available") and p["source"] == "fixture"), "open_incidents": len(queries.health(s, now)["open_incidents"])}

    # ------------------------------------------------------------ scheduler tick (external pinger / cron)
    def _tick_auth(request: Request):
        sec = st.tick_secret
        given = request.headers.get("x-tick-secret") or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not sec or len(sec) < 16 or not hmac.compare_digest(given.encode(), sec.encode()):
            raise HTTPException(401, "bad tick credentials")

    @app.api_route("/internal/tick", methods=["GET", "POST"])
    def tick(request: Request):
        _tick_auth(request)
        now = clock.utcnow()
        with db.session_scope() as s:
            out = scheduler.run_due(rt(), s, now, budget_s=float(st.tick_budget_seconds))
        return {"at": now.isoformat(), **out}

    @app.post("/internal/test-mail")
    def test_mail(request: Request):
        """Connectivity check: sends ONE clearly-labelled test message to the system mailbox's OWN address only (never to faculty)."""
        _tick_auth(request)
        r = rt()
        if r.mail_out is None or not st.mail_address:
            raise HTTPException(409, "mail not configured")
        now = clock.utcnow()
        with db.session_scope() as s:
            row = send_once(s, r.mail_out, to=st.mail_address, subject="[TEST] Anchorline mail connectivity check - not a trade report",
                            text="This is a connectivity test from the Anchorline Capital system. It contains no trading information.\n"
                                 f"Sent at {now.isoformat()} UTC. If you can read this, outbound SMTP works.",
                            html=None, idempotency_key=f"test-mail:{now.strftime('%Y%m%d%H%M')}", kind="test", now=now)
            return {"status": row.status, "attempts": row.attempts, "receipt": row.provider_receipt, "to": "own mailbox only"}

    if WEB.exists():
        app.mount("/static", StaticFiles(directory=WEB), name="static")

        @app.get("/")
        def index():
            return FileResponse(WEB / "index.html")

        # One address per person (open-access mode picks the matching view; with sign-in these just open the app and the account's own role decides).
        for _p in ("/karthik", "/owner", "/family", "/family/{slug}", "/trades", "/trades/{slug}", "/news", "/ideas", "/rules", "/inbox", "/sources",
                   "/status", "/verify", "/costs", "/system"):
            app.add_api_route(_p, lambda slug="": FileResponse(WEB / "index.html"), methods=["GET"], include_in_schema=False)

        # Anything else a person might type: show the friendly "not found" page (status 404). Registered last so no real route is shadowed.
        @app.get("/{path:path}", include_in_schema=False)
        def not_found_page(path: str):
            if path.split("/")[0] in ("api", "static", "internal", "readyz", "healthz", "docs", "openapi.json"):
                raise HTTPException(404, "not found")
            return FileResponse(WEB / "index.html", status_code=404)
    return app
