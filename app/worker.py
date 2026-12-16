"""Always-on worker: `python -m app.worker`. Preferred host for the decision engine (no serverless time limits, 30s cadence).
Run alongside (or instead of) the web app; both use the same database and the same lease lock, so overlap is safe."""
from __future__ import annotations

import logging
import signal
import time

from . import clock, db, models
from .config import Settings
from .runtime import build_runtime
from .scheduler import run_due

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("anchorline.worker")
_stop = False


def _sig(*_):
    global _stop
    _stop = True


def main() -> None:
    st = Settings.from_env()
    db.init_engine(st.database_url)
    models.Base.metadata.create_all(db.get_engine())
    db.install_pg_guards(db.get_engine())
    rt = build_runtime(st)
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    log.info("worker started (paper mode, broker=%s)", st.broker)
    while not _stop:
        try:
            with db.session_scope() as s:
                out = run_due(rt, s, clock.utcnow(), budget_s=100)
            if out["ran"]:
                log.info("ran %s", [(j["job"], j["status"]) for j in out["ran"]])
        except Exception as ex:      # never die: the next loop retries; incidents are persisted by the jobs themselves
            log.error("tick failed: %s", type(ex).__name__)
        for _ in range(30):
            if _stop:
                break
            time.sleep(1)


if __name__ == "__main__":
    main()
