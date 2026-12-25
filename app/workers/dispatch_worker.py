import logging
import signal
import time

from app.db.session import SessionLocal, get_redis
from app.services.dispatch_service import dispatch_order_once, expire_and_requeue_stale_offers
from app.services.order_service import DISPATCH_QUEUE_KEY

logger = logging.getLogger("dispatch_worker")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

_running = True


def _handle_stop(signum, frame) -> None:
    global _running
    _running = False


def run_worker(poll_timeout_seconds: int = 10, expiry_interval_seconds: float = 10.0) -> None:
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    r = get_redis()
    last_expiry_check = 0.0
    consecutive_errors = 0

    logger.info("Dispatch worker started.")
    while _running:
        try:
            item = r.brpop(DISPATCH_QUEUE_KEY, timeout=poll_timeout_seconds)
            if item is not None:
                _, order_id = item
                with SessionLocal() as db:
                    dispatch_order_once(db, r, order_id)

            now = time.monotonic()
            if now - last_expiry_check >= expiry_interval_seconds:
                with SessionLocal() as db:
                    expire_and_requeue_stale_offers(db, r)
                last_expiry_check = now

            consecutive_errors = 0
        except Exception as exc:
            consecutive_errors += 1
            backoff = min(30.0, float(2 ** min(consecutive_errors, 5)))
            logger.exception("Worker loop error (backoff %.1fs): %s", backoff, exc)
            time.sleep(backoff)

    logger.info("Dispatch worker stopped.")


if __name__ == "__main__":
    run_worker()
