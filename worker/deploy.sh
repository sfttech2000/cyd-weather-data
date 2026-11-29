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
# the timer: GitHub's collector every 30 minutes (worker.js scheduled())
curl -s "${H[@]}" -H "Content-Type: application/json" -X PUT "$API/workers/scripts/sft-data/schedules"   -d '[{"cron":"12,42 * * * *"}]' | grep -o '"success": *[a-z]*' | head -1
# the GitHub token for it (once): %USERPROFILE%\.gh_cron_token, put as the secret GH_TOKEN (never printed)
G="$(cygpath "$USERPROFILE")/.gh_cron_token"
if [ -f "$G" ]; then
  GT=$(tr -d '\r\n ' < "$G")
  printf '{"name":"GH_TOKEN","text":"%s","type":"secret_text"}' "$GT" |
    curl -s "${H[@]}" -H "Content-Type: application/json" -X PUT "$API/workers/scripts/sft-data/secrets" -d @- |
    grep -o '"success": *[a-z]*' | head -1
  echo "GH_TOKEN set"
fi
echo "http://sft-data.sft-unlock.workers.dev/d/meta.json"
