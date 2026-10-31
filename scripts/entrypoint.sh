#!/bin/sh
# Container entrypoint. Lets PaaS platforms without file mounts (Render, Railway, Fly, Cloud Run...) receive
# non-secret config files as base64 env vars:
#   CONFIG_YAML_B64            -> /app/config/config.yaml
#   PROFILE_DATA_B64_<NAME>    -> /app/config/profiles/<name>/profile_data.yaml   (name lower-cased)
#   RESUME_B64_<NAME>          -> /app/config/resumes/<name>.pdf
# Generate:  base64 -w0 config/config.yaml   (macOS: base64 -i config/config.yaml)
set -e

decode() { printf '%s' "$1" | base64 -d; }

if [ -n "${CONFIG_YAML_B64:-}" ]; then
  mkdir -p /app/config
  decode "$CONFIG_YAML_B64" > /app/config/config.yaml
fi

env | grep -o '^PROFILE_DATA_B64_[A-Za-z0-9_]*' | while read -r var; do
  name=$(printf '%s' "${var#PROFILE_DATA_B64_}" | tr 'A-Z' 'a-z')
  mkdir -p "/app/config/profiles/$name"
  eval "val=\${$var}"
  decode "$val" > "/app/config/profiles/$name/profile_data.yaml"
done

env | grep -o '^RESUME_B64_[A-Za-z0-9_]*' | while read -r var; do
  name=$(printf '%s' "${var#RESUME_B64_}" | tr 'A-Z' 'a-z')
  mkdir -p /app/config/resumes
  eval "val=\${$var}"
  decode "$val" > "/app/config/resumes/$name.pdf"
done

exec "$@"
