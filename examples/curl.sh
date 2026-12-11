#!/usr/bin/env sh
# Usage: GATEWAY_API_KEY=gw-... ADMIN_TOKEN=gwadm-... ./examples/curl.sh
set -eu
GW=${GW:-http://localhost:8000}

echo "== non-streamed =="
curl -sS -i "$GW/v1/chat/completions" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hi!"}], "max_tokens": 30}'

echo "\n== streamed =="
curl -sS -N "$GW/v1/chat/completions" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "fast-chat", "stream": true, "stream_options": {"include_usage": true},
       "messages": [{"role": "user", "content": "Count to 3"}]}'

echo "\n== fallback: make the first smart-chat deployment fail with 503 =="
curl -sS -X PUT "$GW/admin/faults/claude-sonnet-5.5" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" -d '{"status": 503}'
curl -sS -o /dev/null -D - "$GW/v1/chat/completions" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 10}' \
  | grep -i x-gateway-deployment
curl -sS -X DELETE "$GW/admin/faults/claude-sonnet-5.5" -H "Authorization: Bearer $ADMIN_TOKEN"

echo "\n== usage, last 7 days, by model =="
curl -sS "$GW/admin/usage?group_by=model&start=$(date -u -d '6 days ago' +%F 2>/dev/null || date -u -v-6d +%F)" \
  -H "Authorization: Bearer $ADMIN_TOKEN"
