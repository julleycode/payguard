#!/bin/bash
# PayGuard — Start both backend API and dashboard frontend
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

# The dashboard needs PAYGUARD_API_KEY and DASHBOARD_PASSWORD from here too
if [ -f .env ]; then
    set -a
    . ./.env
    set +a
fi

echo "╔═══════════════════════════════════════════════╗"
echo "║  PayGuard — AI Agent Payment Security         ║"
echo "╚═══════════════════════════════════════════════╝"

# Start backend
echo "[1/2] Starting PayGuard API server (port 8000)..."
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 &
BACKEND_PID=$!
sleep 2

# Start frontend
echo "[2/2] Starting Dashboard (port 3001)..."
cd dashboard && npm run dev -- -p 3001 &
FRONTEND_PID=$!
cd "$DIR"

echo ""
echo "  API Server:  http://127.0.0.1:8000"
echo "  Dashboard:   http://localhost:3001"
echo "  SSE Stream:  http://127.0.0.1:8000/dashboard/stream"
echo ""
echo "  Press Ctrl+C to stop both servers."
echo ""

cleanup() {
    echo "Shutting down..."
    kill $BACKEND_PID $FRONTEND_PID 2>/dev/null
    wait $BACKEND_PID $FRONTEND_PID 2>/dev/null
    echo "Done."
}
trap cleanup EXIT INT TERM

wait
