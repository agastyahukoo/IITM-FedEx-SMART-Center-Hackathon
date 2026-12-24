#!/bin/bash
set -eu
model="${MODEL_NAME:-qwen3:8b-q4_K_M}"
ollama serve >/tmp/ollama.log 2>&1 &
server=$!
until ollama list >/dev/null 2>&1; do sleep 1; done
ollama pull "$model"
exec 3<>/dev/tcp/127.0.0.1/11434
printf 'GET /api/tags HTTP/1.0\r\nHost: localhost\r\n\r\n' >&3
tags=$(cat <&3)
digest=$(printf '%s' "$tags" | tr '{' '\n' | grep "\"name\":\"$model\"" | grep -o '"digest":"[0-9a-f]*"' | head -1 | cut -d'"' -f4)
if [ -z "$digest" ]; then
  echo "could not read the digest of $model" >&2
  kill "$server"
  exit 1
fi
touch /work/.env
grep -vE '^MODEL_(NAME|DIGEST)=' /work/.env > /work/.env.new || true
echo "MODEL_NAME=$model" >> /work/.env.new
echo "MODEL_DIGEST=sha256:$digest" >> /work/.env.new
mv /work/.env.new /work/.env
echo "model $model ready, digest sha256:$digest recorded in .env"
kill "$server"
