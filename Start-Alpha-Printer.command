#!/bin/zsh
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if ! python3 -c 'import sys; assert sys.version_info >= (3,11); from zoneinfo import ZoneInfo; ZoneInfo("America/New_York")' 2>/dev/null; then
  echo "请先安装 Python 3.11 或以上版本，并确保可用纽约时区数据。"
  exit 1
fi
exec python3 server.py --open
