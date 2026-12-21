#!/bin/bash
# launchd 執行這支腳本：讀 state.json 的 current，啟動該版本。
# 由 update.py 複製到 ~/radiology-report/，不要直接改那份（下次更新會被覆蓋）；要改設定請改 env.sh。
set -euo pipefail
BASE="$(cd "$(dirname "$0")" && pwd)"

# 本機設定（OLLAMA_URL、PORT、HTTPS 憑證路徑等），不放進 git
if [ -f "$BASE/env.sh" ]; then
  # shellcheck source=/dev/null
  source "$BASE/env.sh"
fi

# 程式的 log（只記運作狀況）寫到 logs/app.log，每天輪替、保留 30 天
export LOG_DIR="${LOG_DIR:-$BASE/logs}"

VERSION="$(sed -n 's/.*"current": *"\([0-9.]*\)".*/\1/p' "$BASE/state.json")"
cd "$BASE/releases/$VERSION"

ARGS=(--host "${HOST:-0.0.0.0}" --port "${PORT:-8000}" --workers 1 --no-access-log)
if [ -n "${SSL_CERTFILE:-}" ]; then
  ARGS+=(--ssl-certfile "$SSL_CERTFILE" --ssl-keyfile "${SSL_KEYFILE:?env.sh 設定了 SSL_CERTFILE 就必須設定 SSL_KEYFILE}")
fi
exec .venv/bin/python -m uvicorn app.main:app "${ARGS[@]}"
