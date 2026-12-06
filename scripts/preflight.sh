#!/usr/bin/env bash
# Check the host before `docker compose up`: catches the setup problems from the
# README's Troubleshooting table before they show up as a failed container.
#   bash scripts/preflight.sh
# Runs on the host (Linux, WSL2 or macOS). Exits 1 if something must be fixed;
# warnings are printed but don't fail the check.
set -u
cd "$(dirname "$0")/.."

fails=0
ok()   { printf '  [ok]   %s\n' "$*"; }
warn() { printf '  [warn] %s\n' "$*"; }
fail() { printf '  [FAIL] %s\n' "$*"; fails=$((fails + 1)); }

# Read KEY from .env without sourcing it (values may contain shell characters)
env_value() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2-; }

echo "Docker"
if ! command -v docker >/dev/null 2>&1; then
  fail "docker not found. Install Docker Desktop (on WSL2: enable WSL Integration for this distro)."
elif ! docker info >/dev/null 2>&1; then
  fail "docker is installed but the daemon is not reachable. Start Docker Desktop and retry."
else
  ok "docker $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
  if docker compose version >/dev/null 2>&1; then
    ok "$(docker compose version)"
  else
    fail "'docker compose' (Compose v2) not available. Update Docker Desktop / install the compose plugin."
  fi
fi

echo ".env"
months=1
if [ ! -f .env ]; then
  fail ".env missing. Run: cp .env.example .env  (then set SUPERSET_SECRET_KEY, see README step 1)"
else
  key="$(env_value SUPERSET_SECRET_KEY)"
  if [ -z "$key" ]; then
    fail "SUPERSET_SECRET_KEY is empty (superset-init will exit with an error)."
  elif [ "${key#CHANGE_ME}" != "$key" ]; then
    fail "SUPERSET_SECRET_KEY is still the placeholder. Generate one with: openssl rand -base64 42"
  else
    ok "SUPERSET_SECRET_KEY is set"
  fi
  months="$(env_value MONTHS)"
  ok "MONTHS=${months:-1}, START_MONTH=$(env_value START_MONTH)"
fi
# A MONTHS value on the command line overrides .env, as in docker compose
months="${MONTHS:-$months}"
case "$months" in ''|*[!0-9]*) months=1 ;; esac

echo "Resources"
if docker info >/dev/null 2>&1; then
  # rounded: an "8 GB" Docker Desktop VM reports slightly less (about 7.8 GiB)
  mem_gib=$(( ($(docker info --format '{{.MemTotal}}') / 1024 / 1024 + 512) / 1024 ))
  need=8; [ "$months" -gt 3 ] && need=16
  if [ "$mem_gib" -ge "$need" ]; then
    ok "Docker memory ${mem_gib} GiB"
  elif [ "$mem_gib" -ge 6 ] && [ "$months" -le 1 ]; then
    warn "Docker memory ${mem_gib} GiB (8 GiB recommended). 1 month usually fits; 12 months won't."
  else
    warn "Docker memory ${mem_gib} GiB, ${need} GiB recommended for MONTHS=$months. Raise it in Docker Desktop → Settings → Resources."
  fi
fi
need_gb=3; [ "$months" -gt 1 ] && need_gb=$(( 3 + months ))
free_gb=$(( $(df -Pk . | awk 'NR==2 {print $4}') / 1024 / 1024 ))
if [ "$free_gb" -ge "$need_gb" ]; then
  ok "free disk ${free_gb} GB (about ${need_gb} GB needed for MONTHS=$months)"
else
  warn "free disk ${free_gb} GB, about ${need_gb} GB needed for MONTHS=$months (images + downloads + both databases)"
fi

echo "Ports"
port="$(env_value SUPERSET_PORT)"; port="${port:-8088}"
running=""
docker info >/dev/null 2>&1 && running="$(docker compose ps -q superset 2>/dev/null)"
for p in "$port" 5433 8123; do
  in_use=0
  if command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1 && in_use=1
  elif command -v ss >/dev/null 2>&1; then
    ss -ltn "sport = :$p" 2>/dev/null | grep -q LISTEN && in_use=1
  fi
  if [ "$in_use" -eq 0 ]; then
    ok "port $p free"
  elif [ -n "$running" ]; then
    ok "port $p in use (this stack is already running)"
  elif [ "$p" = "$port" ]; then
    fail "port $p (Superset UI) already in use. Set SUPERSET_PORT=8089 in .env."
  else
    warn "port $p already in use. It's only for optional host access; change or delete that ports: line in docker-compose.yml."
  fi
done

echo
if [ "$fails" -gt 0 ]; then
  echo "$fails problem(s) to fix before 'docker compose up'."
  exit 1
fi
echo "All checks passed. Next: docker compose up -d --build --wait"
