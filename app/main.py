from fastapi import FastAPI
from sqlalchemy import text

from app.api.eval_routes import router as eval_router
from app.api.order_routes import router as order_router
from app.api.payment_routes import router as payment_router
from app.api.rider_routes import router as rider_router
from app.api.support_routes import router as support_router
from app.api.tracking_routes import router as tracking_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.db.session import SessionLocal, get_redis

app = FastAPI(title=settings.APP_NAME, debug=settings.DEBUG)
register_exception_handlers(app)
app.include_router(eval_router)
app.include_router(order_router)
app.include_router(payment_router)
app.include_router(rider_router)
app.include_router(tracking_router)
app.include_router(support_router)


@app.get("/health")
def health_check() -> dict:
    db_ok = False
    redis_ok = False

    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            db_ok = True
    except Exception:
        db_ok = False

    try:
        r = get_redis()
        redis_ok = bool(r.ping())
    except Exception:
        redis_ok = False

    status = "ok" if (db_ok and redis_ok) else "degraded"
    return {"status": status, "postgres": db_ok, "redis": redis_ok}
