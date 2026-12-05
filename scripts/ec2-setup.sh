#!/usr/bin/env bash
set -euo pipefail

# Setup script for running Echo on an AWS EC2 Free Tier instance (Ubuntu 22.04/24.04 or Amazon Linux 2023).
# Usage: bash scripts/ec2-setup.sh [--host <public-ip-or-domain>]

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

HOST_OVERRIDE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      HOST_OVERRIDE="${2:-}"
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      echo "Usage: bash scripts/ec2-setup.sh [--host <public-ip-or-domain>]" >&2
      exit 1
      ;;
  esac
done

echo "==> Checking memory and swap (EC2 Free Tier has 1 GB RAM)..."
if [[ -z "$(swapon --show --noheadings)" ]]; then
  if [[ ! -f /swapfile ]]; then
    echo "Creating 4G /swapfile to prevent OOM during Docker builds and FastEmbed..."
    sudo fallocate -l 4G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=4096 status=progress
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
  fi
  sudo swapon /swapfile
  if ! grep -q '^/swapfile ' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
  fi
  echo "Swap enabled: $(free -h | awk '/Swap:/ {print $2}')"
else
  echo "Swap already active."
fi

echo "==> Checking Docker and Docker Compose..."
if ! command -v docker >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -y
    sudo apt-get install -y ca-certificates curl git
    curl -fsSL https://get.docker.com | sudo sh
    sudo apt-get install -y docker-compose-plugin
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf update -y
    sudo dnf install -y docker git
    sudo systemctl enable --now docker
    DOCKER_CONFIG="${DOCKER_CONFIG:-/usr/local/lib/docker}"
    sudo mkdir -p "$DOCKER_CONFIG/cli-plugins"
    ARCH="$(uname -m)"
    sudo curl -fsSL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${ARCH}" \
      -o "$DOCKER_CONFIG/cli-plugins/docker-compose"
    sudo chmod +x "$DOCKER_CONFIG/cli-plugins/docker-compose"
  else
    echo "Unsupported OS package manager. Install Docker and Docker Compose v2 manually." >&2
    exit 1
  fi
fi

sudo systemctl enable --now docker
if ! groups "$USER" | grep -q '\bdocker\b'; then
  sudo usermod -aG docker "$USER" || true
  echo "Added $USER to docker group (you may need 'newgrp docker' or re-login to run docker without sudo)."
fi

detect_public_host() {
  if [[ -n "$HOST_OVERRIDE" ]]; then
    echo "$HOST_OVERRIDE"
    return
  fi
  local token ip
  token="$(curl -fsS -X PUT "http://169.254.169.254/latest/api/token" \
    -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)"
  if [[ -n "$token" ]]; then
    ip="$(curl -fsS -H "X-aws-ec2-metadata-token: $token" \
      "http://169.254.169.254/latest/meta-data/public-ipv4" 2>/dev/null || true)"
    if [[ -n "$ip" ]]; then
      echo "$ip"
      return
    fi
  fi
  echo "localhost"
}

PUBLIC_HOST="$(detect_public_host)"
echo "==> Configuring .env for host: $PUBLIC_HOST"

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

set_env() {
  local key="$1" val="$2"
  if grep -q "^${key}=" .env; then
    sed -i "s|^${key}=.*|${key}=${val}|" .env
  else
    printf '\n%s=%s\n' "$key" "$val" >> .env
  fi
}

set_env "PUBLIC_HOST" "$PUBLIC_HOST"
set_env "NEXT_PUBLIC_API_URL" "http://${PUBLIC_HOST}:8000"
set_env "ECHO_REVIEW_ORIGIN" "http://${PUBLIC_HOST}:3000"

echo
echo "Setup complete!"
echo "Next steps:"
echo "  1. Edit .env and set GROQ_API_KEY and ECHO_REVIEW_TOKENS:"
echo "     nano .env"
echo "  2. Build and start Echo:"
echo "     Full stack:      docker compose up --build -d"
echo "     Low-RAM core:    docker compose up --build -d postgres backend frontend"
echo "  3. Verify:"
echo "     curl http://localhost:8000/health"
echo "     Open http://${PUBLIC_HOST}:3000 in your browser"
