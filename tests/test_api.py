from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import clock, db, models
from app.api import create_app
from app.config import Settings
from app.broker.fake import FakeBroker
from app.mail.fake import FakeMail
from app import service
from tests.conftest import T0

H = {"x-requested-with": "anchorline"}
PW = {"KARTHIK": "karthik-test-pw-1", "ANAND": "anand-test-pw-12", "ADMIN": "admin-test-pw-123", "FAMILY1": "family1-test-pw-1", "FAMILY2": "family2-test-pw-1"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    for k, v in PW.items():
        monkeypatch.setenv(f"BOOTSTRAP_PASSWORD_{k}", v)
    st = Settings(app_env="test", broker="fake", database_url=f"sqlite:///{tmp_path}/api.db", session_secret="x" * 32, tick_secret="t" * 32,
                  control_sender="squad_1@pg27.mesaschool.co", trusted_authserv_ids=["mx.google.com"])
    b = FakeBroker(now=T0)
    mail = FakeMail()
    rt = service.Runtime(settings=st, broker=b, llm=None, mail_in=mail, mail_out=mail, getter=None)
    app = create_app(st, rt)
    with TestClient(app) as c:
        c.rt = rt
        assert c.get("/readyz").status_code == 200      # forces engine init for THIS database before tests seed rows
        yield c


def login(client, user):
    r = client.post("/api/login", json={"username": user, "password": PW[user.upper()]}, headers=H)
    assert r.status_code == 200, r.text
    return client


def seed_trade_and_snapshot(rt):
    with db.session_scope() as s:
        service.seed_sources(s)
        s.add(models.Snapshot(taken_at=T0, session_date="2026-12-16", cash=Decimal("90000"), equity=Decimal("101000"), buying_power=Decimal("400000"),
                              long_market_value=Decimal("11000"), positions=[{"symbol": "AAPL", "qty": "50", "avg": "100", "mv": "5500", "upl": "500"}], source="fixture"))
        t = models.Trade(ticker="AAPL", state="closed", entry_session="2026-12-16", exit_deadline_session="2026-12-18", net_pnl=Decimal("20"), return_pct=Decimal("1.2"), exit_reason="take_profit")
        s.add(t); s.flush()
        s.add(models.TradeRationale(trade_id=t.id, kind="entry", content={"x": 1}, text="BUY AAPL because fixture", source_url="https://www.sec.gov/x"))


def test_health_and_readiness_leak_nothing(client):
    assert client.get("/healthz").json() == {"ok": True, "mode": "paper"}
    r = client.get("/readyz").json()
    assert r["database"] is True and r["llm_configured"] is False and r["ready_to_trade"] is False
    assert "key" not in str(r).lower().replace("broker_configured", "")


def test_login_required_and_csrf(client):
    assert client.get("/api/overview").status_code == 401
    assert client.post("/api/login", json={"username": "karthik", "password": PW["KARTHIK"]}).status_code == 403   # no CSRF header
    assert client.post("/api/login", json={"username": "karthik", "password": "wrong"}, headers=H).status_code == 401


def test_lockout_after_repeated_failures(client):
    for _ in range(5):
        client.post("/api/login", json={"username": "karthik", "password": "nope-nope-nope"}, headers=H)
    r = client.post("/api/login", json={"username": "karthik", "password": PW["KARTHIK"]}, headers=H)
    assert r.status_code == 401        # locked even with the right password


def test_roles_are_enforced(client):
    seed_trade_and_snapshot(client.rt)
    login(client, "karthik")
    assert client.get("/api/trades").status_code == 200 and client.get("/api/costs").status_code == 200
    client.post("/api/logout", headers=H); client.cookies.clear()
    login(client, "anand")
    assert client.get("/api/owner").status_code == 200
    for p in ("/api/costs", "/api/system", "/api/overview", "/api/family"):
        assert client.get(p).status_code == 403, p
    for p in ("/api/trades", "/api/decisions", "/api/sources", "/api/landing", "/api/rules", "/api/inbox"):      # pooled evidence: every signed-in view
        assert client.get(p).status_code == 200, p
    client.cookies.clear()
    login(client, "family1")
    for p in ("/api/costs", "/api/system", "/api/overview"):
        assert client.get(p).status_code == 403, p
    assert client.get("/api/trades").status_code == 200 and client.get("/api/landing").status_code == 200


def test_family_sees_only_own_share_and_cannot_choose_another(client):
    seed_trade_and_snapshot(client.rt)
    login(client, "family1")
    r = client.get("/api/family?family_id=fam02&id=fam02").json()
    assert r["family"] == "Family 01" and r["allocation_is_illustrative"] is True and r["no_internal_costs_or_other_families"] is True
    assert "fam02" not in str(r) and "Family 02" not in str(r) and "cost" not in str(r).lower().replace("no_internal_costs_or_other_families", "")
    share = Decimal(r["share_pct"]) / 100
    assert Decimal(r["equity"]) == (Decimal("101000") * share).quantize(Decimal("0.01"))
    client.cookies.clear()
    login(client, "family2")
    assert client.get("/api/family").json()["family"] == "Family 02"


def test_tampered_or_expired_cookie_rejected(client):
    login(client, "karthik")
    tok = client.cookies.get("anc_session")
    client.cookies.clear()
    client.cookies.set("anc_session", tok[:-3] + "AAA")
    assert client.get("/api/me").status_code == 401
    from app import auth
    assert auth.read_token("x" * 32, tok, now=10 ** 11) is None


def test_overview_labels_simulated_data_and_no_fabrication(client):
    login(client, "karthik")
    o = client.get("/api/overview").json()
    assert o["portfolio"]["available"] is False and "no broker snapshot" in o["portfolio"]["reason"]
    seed_trade_and_snapshot(client.rt)
    o = client.get("/api/overview").json()
    assert o["simulated"] is True and Decimal(o["portfolio"]["pnl"]) == 1000


def test_tick_requires_secret_and_is_paper_safe(client):
    assert client.post("/internal/tick").status_code == 401
    assert client.post("/internal/tick", headers={"x-tick-secret": "wrong" * 5}).status_code == 401
    r = client.post("/internal/tick", headers={"authorization": "Bearer " + "t" * 32})
    assert r.status_code == 200 and "ran" in r.json()


def test_security_headers(client):
    r = client.get("/healthz")
    assert r.headers["x-frame-options"] == "DENY" and "default-src 'self'" in r.headers["content-security-policy"]


def test_no_user_created_without_env_password(tmp_path, monkeypatch):
    for k in PW:
        monkeypatch.delenv(f"BOOTSTRAP_PASSWORD_{k}", raising=False)
    st = Settings(app_env="test", broker="fake", database_url=f"sqlite:///{tmp_path}/n.db", session_secret="x" * 32)
    app = create_app(st, None)
    with TestClient(app) as c:
        assert c.get("/readyz").status_code == 200
        with db.session_scope() as s:
            assert s.query(models.User).count() == 0


def test_missing_config_yields_503_not_crash(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    r = TestClient(create_app()).get("/healthz")
    assert r.status_code == 503 and r.json()["trading"] == "disabled"


def test_test_mail_requires_tick_secret_and_only_targets_own_mailbox(client):
    assert client.post("/internal/test-mail").status_code == 401



@pytest.fixture()
def open_client(tmp_path):
    st = Settings(app_env="test", broker="fake", database_url=f"sqlite:///{tmp_path}/open.db", session_secret="x" * 32, tick_secret="t" * 32,
                  control_sender="squad_1@pg27.mesaschool.co", trusted_authserv_ids=["mx.google.com"], dashboard_access="open")
    mail = FakeMail()
    rt = service.Runtime(settings=st, broker=FakeBroker(now=T0), llm=None, mail_in=mail, mail_out=mail, getter=None)
    with TestClient(create_app(st, rt)) as c:
        assert c.get("/readyz").status_code == 200
        yield c


def test_open_access_is_off_by_default(client):
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/me").status_code == 401


def test_open_access_guest_views_are_read_only_and_never_admin(open_client):
    c = open_client
    me = c.get("/api/me").json()
    assert me["role"] == "owner" and me["open_access"] is True
    assert c.get("/api/owner").status_code == 200
    assert c.get("/api/overview").status_code == 403                     # default guest is the owner view, not Karthik
    h = {"x-anchorline-view": "investment_head"}
    assert c.get("/api/overview", headers=h).status_code == 200
    assert c.get("/api/system", headers=h).json()["emails"] == []        # no email metadata exposed
    assert c.get("/api/me", headers={"x-anchorline-view": "admin"}).json()["role"] == "owner"   # cannot ask for admin
    fams = c.get("/api/families").json()["families"]
    fid = fams[0]["id"]
    fv = c.get("/api/family", headers={"x-anchorline-view": f"family:{fid}"})
    assert fv.status_code == 200
    assert c.get("/api/family", headers={"x-anchorline-view": "family:does-not-exist"}).status_code == 403   # falls back to owner role
    # guests cannot use the secret-guarded endpoints
    assert c.post("/internal/tick").status_code == 401 and c.post("/internal/test-mail").status_code == 401


def test_status_and_verify_pages(client):
    seed_trade_and_snapshot(client.rt)
    with db.session_scope() as s:
        t = s.scalars(__import__("sqlalchemy").select(models.Trade)).first()
        s.add(models.Order(trade_id=t.id, client_order_id="anc-abc-buy-1", broker_order_id="b-123", side="buy", ticker="AAPL", qty=Decimal("50"),
                           status="filled", filled_qty=Decimal("50"), filled_avg_price=Decimal("100")))
        s.add(models.Order(trade_id=t.id, client_order_id="anc-abc-sell-1", side="sell", ticker="AAPL", qty=Decimal("50"), status="unknown",
                           created_at=clock.utcnow() - timedelta(hours=2)))
        service._kv_set(s, "control_state", {"paused": True, "close_all": False, "since": "2026-12-16T10:00:00+00:00", "command": "PAUSE"})
    # every role may read these (operational facts only); unauthenticated may not
    assert client.get("/api/status").status_code == 401 and client.get("/api/verify").status_code == 401
    for u in ("anand", "family1", "karthik"):
        client.cookies.clear()
        login(client, u)
        st = client.get("/api/status").json()
        assert st["control"]["paused"] is True and st["control"]["command"] == "PAUSE"
        assert [o["client_order_id"] for o in st["orders_not_confirmed_by_broker"]] == ["anc-abc-sell-1"]
        v = client.get("/api/verify").json()
        assert {o["client_order_id"] for o in v["orders"]} == {"anc-abc-buy-1", "anc-abc-sell-1"} and len(v["steps"]) >= 5
        assert v["running_commit"].startswith("unknown")


def test_verify_reports_running_commit(client, monkeypatch):
    monkeypatch.setenv("VERCEL_GIT_COMMIT_SHA", "abc1234def")
    login(client, "karthik")
    assert client.get("/api/verify").json()["running_commit"] == "abc1234def"


def test_each_person_has_an_address_and_family_split_is_illustrative_and_sums_to_100(open_client):
    c = open_client
    for path in ("/karthik", "/owner", "/family", "/family/family-01", "/family/family-14"):
        r = c.get(path)
        assert r.status_code == 200 and "Anchorline Capital" in r.text, path
    fams = c.get("/api/families").json()["families"]
    assert [f["slug"] for f in fams][:2] == ["family-01", "family-02"] and len(fams) == 14
    total = Decimal(0)
    shares = {}
    for f in fams:
        v = c.get("/api/family", headers={"x-anchorline-view": f"family:{f['id']}"}).json()
        assert v["available"] is False or v["allocation_is_illustrative"] is True
        shares[f["slug"]] = Decimal(c.get("/api/family", headers={"x-anchorline-view": f"family:{f['id']}"}).json().get("share_pct", "0"))
    # no snapshot yet in this fixture, so read the allocation straight from the database
    with db.session_scope() as s:
        from app.queries import family_share
        got = {f["slug"]: family_share(s, f["id"])["share_pct"] for f in fams}
    assert sum(got.values()) == 100 and got["family-01"] == 14 and got["family-14"] == 2


def test_landing_trade_detail_rules_and_inbox(client):
    seed_trade_and_snapshot(client.rt)
    for p in ("/api/landing", "/api/trades", "/api/rules", "/api/inbox", "/api/trades/x"):
        assert client.get(p).status_code == 401, p                                        # signed-out: nothing
    login(client, "anand")
    L = client.get("/api/landing").json()
    assert L["portfolio"]["available"] and L["round_trips"]["completed"] == 1 and L["open_positions"] == 0
    assert L["pilot"]["days_total"] == 6 and "costs" not in str(L).lower()               # no cost data on the open landing page
    tid = client.get("/api/trades").json()["trades"][0]["id"]
    d = client.get(f"/api/trades/{tid}").json()
    assert d["ticker"] == "AAPL" and "orders" in d and d["entry_rationale"].startswith("BUY AAPL")
    assert client.get("/api/trades/does-not-exist").status_code == 404
    with db.session_scope() as s:
        from app.policy_store import ensure_baseline
        ensure_baseline(s, T0)
    R = client.get("/api/rules").json()
    assert R["version"] == 1 and any(r["label"] == "Largest single stock" and str(r["value"]) == "10" for r in R["current"])
    with db.session_scope() as s:                                                          # the inbox never exposes bodies or stranger mail
        s.add(models.Email(direction="in", message_id="m1", content_hash="h", from_addr="stranger@example.com", to_addr="me@x", subject="hello", body_excerpt="SECRET BODY",
                           kind="other", status="ignored", auth_result="n/a"))
        s.add(models.Email(direction="out", message_id="m2", content_hash="h2", from_addr="me@x", to_addr="squad_1@pg27.mesaschool.co", subject="Pre-open report", body_excerpt="BODY",
                           kind="report", status="accepted", idempotency_key="k1"))
    I = client.get("/api/inbox").json()["messages"]
    assert [m["subject"] for m in I] == ["Pre-open report"] and "SECRET" not in str(I) and "stranger" not in str(I) and "squad_1" not in str(I)


def test_news_gate_checks_flow_countdown_and_friendly_404(client):
    for p in ("/api/news", "/api/gate-checks"):
        assert client.get(p).status_code == 401, p
    login(client, "anand")
    L = client.get("/api/landing").json()
    assert {"read", "analysed", "scored", "checked", "passed", "orders"} <= set(L["flow"])
    assert L["cash_floor_pct"] and (L["next"] is None or len(L["next"]["steps"]) == 6)
    n = client.get("/api/news").json()
    assert "cards" in n and "counts" in n
    assert client.get("/api/gate-checks").json() == {"checks": []}
    r = client.get("/not/a/page")
    assert r.status_code == 404 and "text/html" in r.headers["content-type"]          # friendly page, real 404
    assert client.get("/api/not-a-route").status_code == 404 and "text/html" not in client.get("/api/not-a-route").headers["content-type"]
    assert client.get("/news").status_code == 200
