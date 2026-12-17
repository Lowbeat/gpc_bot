#!/bin/bash
set -euo pipefail

cd /root/gpc_bot

echo "=== Deploying gpc_bot ==="

git pull

docker compose up -d --build

# Show logs
docker compose logs -f
