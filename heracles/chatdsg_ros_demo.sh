#!/usr/bin/env bash
set -e

export HERACLES_GEMINI_API_KEY="${HERACLES_GEMINI_API_KEY}"
docker compose -f docker/docker-compose.yaml up -d hydra_visualization
docker compose -f docker/docker-compose.yaml run --rm chatdsg # Blocks until terminal exits
docker compose -f docker/docker-compose.yaml down hydra_visualization
