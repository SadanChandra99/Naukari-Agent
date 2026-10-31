#!/usr/bin/env bash
# Pull an Ollama model.  Usage: ./scripts/pull_model.sh [model]   (default llama3.1:8b)
# Works with the docker-compose `ollama` service if it is running, else a locally installed ollama.
set -euo pipefail
MODEL="${1:-${OLLAMA_MODEL:-llama3.1:8b}}"
cd "$(dirname "$0")/.."

if command -v docker >/dev/null 2>&1 && docker compose ps --services --status running 2>/dev/null | grep -qx ollama; then
  echo "Pulling $MODEL into the docker-compose ollama service..."
  docker compose exec ollama ollama pull "$MODEL"
elif command -v ollama >/dev/null 2>&1; then
  echo "Pulling $MODEL with local ollama..."
  ollama pull "$MODEL"
else
  echo "Neither a running compose 'ollama' service nor a local 'ollama' binary was found." >&2
  echo "Start the service:  docker compose --profile ollama up -d ollama" >&2
  echo "or install Ollama:  https://ollama.com/download" >&2
  exit 1
fi
echo "Done. Set llm.ollama.model: $MODEL in config.yaml (or NA_LLM__OLLAMA__MODEL=$MODEL)."
