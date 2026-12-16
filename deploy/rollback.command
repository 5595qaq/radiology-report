#!/bin/bash
# 雙擊退回上一版。
BASE="$(cd "$(dirname "$0")" && pwd)"
exec "$BASE/update.command" --rollback
