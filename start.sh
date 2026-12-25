#!/usr/bin/env bash
set -euo pipefail

echo "Applying Alembic migrations..."
alembic upgrade head

echo "Starting async dispatch worker..."
python -m app.workers.dispatch_worker &
WORKER_PID=$!

cleanup() {
  echo "Shutting down API and dispatch worker..."
  kill -TERM "$WORKER_PID" 2>/dev/null || true
  wait "$WORKER_PID" 2>/dev/null || true
}
trap cleanup SIGTERM SIGINT

echo "Starting FastAPI server on 0.0.0.0:${PORT:-8000}..."
uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" &
API_PID=$!

wait -n "$WORKER_PID" "$API_PID"
EXIT_CODE=$?
cleanup
exit "$EXIT_CODE"
