#!/bin/bash
# 雙擊更新：自動尋找「下載項目」、桌面、USB 隨身碟裡最新的更新包。
BASE="$(cd "$(dirname "$0")" && pwd)"
# 與 run.sh 共用本機設定（例如啟用 HTTPS 時的 RR_HEALTH_URL）
if [ -f "$BASE/env.sh" ]; then
  # shellcheck source=/dev/null
  source "$BASE/env.sh"
fi
VERSION="$(sed -n 's/.*"current": *"\([0-9.]*\)".*/\1/p' "$BASE/state.json")"
RR_BASE="$BASE" "$BASE/releases/$VERSION/.venv/bin/python" "$BASE/releases/$VERSION/deploy/update.py" "$@"
echo
read -r -n 1 -p "按任意鍵關閉視窗"
