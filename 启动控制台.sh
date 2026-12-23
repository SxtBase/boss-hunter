#!/usr/bin/env bash
# 一键启动「投递监控控制台」（macOS / Linux / Git Bash）
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/scripts"

PY="${BOSS_PY:-}"
for c in "$HOME/.workbuddy-ai/binaries/python/envs/bossbot/bin/python3" \
         "$HOME/.workbuddy-ai/binaries/python/envs/bossbot/Scripts/python.exe" \
         "$HERE/.venv/bin/python3" "$HERE/.venv/Scripts/python.exe" \
         "python3" "python"; do
  [ -n "$PY" ] && break
  if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then PY="$c"; fi
done
[ -n "$PY" ] || { echo "找不到 Python，可 export BOSS_PY=/path/to/python"; exit 1; }

if ! "$PY" -c "import flask, playwright, websocket" >/dev/null 2>&1; then
  echo "安装依赖..."
  "$PY" -m pip install -r "$HERE/requirements.txt"
fi

echo "Boss Hunter 控制台 → http://127.0.0.1:8787（只监听本机，Ctrl+C 停止）"
exec "$PY" webui_api.py --port 8787
