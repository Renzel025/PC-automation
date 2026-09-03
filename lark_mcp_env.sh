#!/bin/bash
# Launches the official Lark MCP server (@larksuiteoapi/lark-mcp), reusing this
# repo's existing LARK_APP_ID/LARK_APP_SECRET (the same app lark_bot.py already
# uses) instead of duplicating credentials into an MCP config file.
set -euo pipefail
cd "$(dirname "$0")"

export APP_ID
export APP_SECRET
APP_ID=$(grep '^LARK_APP_ID=' .env | cut -d= -f2-)
APP_SECRET=$(grep '^LARK_APP_SECRET=' .env | cut -d= -f2-)

exec npx -y @larksuiteoapi/lark-mcp mcp --domain https://open.larksuite.com -t preset.doc.default --token-mode user_access_token
