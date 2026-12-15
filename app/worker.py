"""Background worker: runs queued Strategy Lab backtests and refreshes the screener daily.

Run as its own process in production:   python -m app.worker
The database is the queue (no Redis). Several workers are safe: runs are claimed
with an atomic conditional UPDATE.
"""

import logging
import signal
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy import update

from .config import get_settings
from .db import SessionLocal
from .models import LabRun, utcnow
from .services.groww import IST
from .services.market import run_lab, screener_snapshot

log = logging.getLogger("finolo.worker")
STALE_AFTER = timedelta(minutes=30)


def _claim_next() -> str | None:
    with SessionLocal() as db:
        ids = [r for (r,) in db.query(LabRun.id).filter(LabRun.status == "pending").order_by(LabRun.created_at).limit(5)]
        for run_id in ids:
            res = db.execute(
                update(LabRun)
                .where(LabRun.id == run_id, LabRun.status == "pending")
                .values(status="running", started_at=utcnow())
            )
            db.commit()
            if res.rowcount == 1:
                return run_id
    return None


def process(run_id: str) -> None:
    with SessionLocal() as db:
        run = db.get(LabRun, run_id)
        if run is None:
            return
        try:
            run.result = run_lab(run.params)
            run.status = "done"
        except Exception as exc:
            log.exception("Lab run %s failed", run_id)
            db.rollback()
            run = db.get(LabRun, run_id)
            run.status = "failed"
            run.error = str(exc)[:500] if isinstance(exc, (ValueError, RuntimeError)) else "Lab run failed"
        run.finished_at = utcnow()
        db.commit()


def _fail_stale() -> None:
    with SessionLocal() as db:
        db.execute(
            update(LabRun)
            .where(LabRun.status == "running", LabRun.started_at < utcnow() - STALE_AFTER)
            .values(status="failed", error="Timed out", finished_at=utcnow())
        )
        db.commit()


class Worker:
    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self._last_refresh: str | None = None

    def _maybe_refresh_screener(self) -> None:
        s = get_settings()
        now = datetime.now(IST)
        today = now.date().isoformat()
        if self._last_refresh == today or (now.hour, now.minute) < (s.prewarm_hour_ist, s.prewarm_minute_ist):
            return
        self._last_refresh = today
        try:
            with SessionLocal() as db:
                screener_snapshot(db, s.default_lookback_days)
            log.info("Screener snapshot refreshed")
        except Exception:
            log.exception("Screener refresh failed")

    def run_forever(self) -> None:
        s = get_settings()
        log.info("Worker started")
        last_stale = 0.0
        while not self.stop_event.is_set():
            try:
                if time.monotonic() - last_stale > 60:
                    _fail_stale()
                    last_stale = time.monotonic()
                run_id = _claim_next()
                if run_id:
                    process(run_id)
                    continue
                self._maybe_refresh_screener()
            except Exception:
                log.exception("Worker loop error")
            self.stop_event.wait(s.worker_poll_seconds)
        log.info("Worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    get_settings().validate_for_production()
    worker = Worker()
    signal.signal(signal.SIGTERM, lambda *_: worker.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: worker.stop_event.set())
    worker.run_forever()


if __name__ == "__main__":
    main()
