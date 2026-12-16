#!/usr/bin/env bash
# 一条命令同时启动后端(FastAPI:8000)和前端(Vite:5173)，并自动打开浏览器。
# 用法： bash start.sh      停止： 在终端按 Ctrl+C（会同时关掉后端）
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

cd "$ROOT/backend" || exit 1
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &
BACK_PID=$!
trap 'kill "$BACK_PID" 2>/dev/null' EXIT INT TERM

cd "$ROOT/frontend" || exit 1
npm run dev -- --open
