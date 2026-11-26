#!/usr/bin/env bash
# Deploys worker.js as the Cloudflare Worker "sft-data" (http://sft-data.sft-unlock.workers.dev/d/<file>).
# The API token is read from %USERPROFILE%\.cf_token (never printed). usage (Git Bash): bash deploy.sh
set -e
cd "$(dirname "$0")"
T=$(tr -d '\r\n ' < "$(cygpath "$USERPROFILE")/.cf_token")
A=d06900c6d099b77c12552f65b8f544bd
API=https://api.cloudflare.com/client/v4/accounts/$A
H=(-H "Authorization: Bearer $T")
META='{"main_module":"worker.js","compatibility_date":"2026-11-01"}'
curl -s "${H[@]}" -X PUT "$API/workers/scripts/sft-data" \
  -F "metadata=$META;type=application/json" \
  -F "worker.js=@worker.js;type=application/javascript+module" | grep -o '"success": *[a-z]*' | head -1
curl -s "${H[@]}" -H "Content-Type: application/json" -X POST "$API/workers/scripts/sft-data/subdomain" \
  -d '{"enabled":true,"previews_enabled":false}' | grep -o '"success": *[a-z]*' | head -1
echo "http://sft-data.sft-unlock.workers.dev/d/meta.json"
