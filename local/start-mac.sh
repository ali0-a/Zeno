#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import zeno, pyautogui, playwright, ApplicationServices' >/dev/null 2>&1; then
    .venv/bin/python -m pip install -e '.[browser,native]'
    .venv/bin/python -m playwright install chromium
fi
if [ ! -f .env.local ]; then
    umask 077
    cp .env.example .env.local
    echo 'Created .env.local. Set OPENROUTER_API_KEY locally, then run this script again.'
    exit 0
fi
exec .venv/bin/python -m zeno --backend browser --allow-native --env-file .env.local "$@"
