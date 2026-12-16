#!/usr/bin/env bash
# One-shot installer for the DSE Share Analysis Portal on an Oracle Cloud Always Free Ubuntu VM
# (Ampere A1 ARM64 recommended; VM.Standard.E2.1.Micro x86_64 also works). Safe to run again: it updates and restarts.
#
#   curl -fsSL https://raw.githubusercontent.com/ahmmadhossain/DSE-Share-Analysis-Portal/main/deploy/install-oracle.sh | bash
#
# What it does: installs Docker + git, opens port 8501 in the VM firewall, adds swap on small VMs, clones (or updates)
# the repo, moves ~/dse_data.zip into the data folder if you uploaded one, and starts the portal with
# docker-compose.oracle.yml (restart: unless-stopped, so it comes back after every reboot).
# Port 8501 must ALSO be opened in the VCN security list in the Oracle console (docs/ORACLE_DEPLOY.md, step 2).
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/ahmmadhossain/DSE-Share-Analysis-Portal.git}"
BRANCH="${BRANCH:-main}"
# If this script is run from inside a clone (bash deploy/install-oracle.sh), use that clone; otherwise ~/dse-share-analysis-portal.
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)
if [ -z "${APP_DIR:-}" ] && [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/../docker-compose.oracle.yml" ]; then
  APP_DIR=$(cd "$SCRIPT_DIR/.." && pwd)
fi
APP_DIR="${APP_DIR:-$HOME/dse-share-analysis-portal}"
PORT="${FRONTEND_PORT:-8501}"
COMPOSE_FILE=docker-compose.oracle.yml

say() { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }

say "1/7 System packages (git, curl, firewall persistence)"
sudo apt-get update -y
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y git curl ca-certificates unzip iptables-persistent

say "2/7 Docker"
# Docker's official apt repository, added by hand (works on Ubuntu 20.04/22.04/24.04, amd64 and arm64).
# Not get.docker.com: on Ubuntu 20.04 it asks for docker-model-plugin, which does not exist there, and stops.
if sudo docker compose version >/dev/null 2>&1; then
  echo "Docker and the compose plugin are already installed: $(sudo docker --version)"
else
  ARCH=$(dpkg --print-architecture)              # amd64 or arm64
  CODENAME=$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
  echo "Installing Docker for Ubuntu $CODENAME ($ARCH)"
  sudo install -m 0755 -d /etc/apt/keyrings
  sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  sudo chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$ARCH signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $CODENAME stable" \
    | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
  sudo apt-get update -y
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y \
    docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin
fi
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER" || true
DOCKER="sudo docker"   # the new docker group only applies after you log in again

say "3/7 VM firewall: allow TCP $PORT"
# Oracle's Ubuntu images end the INPUT chain with a REJECT rule, so insert an ACCEPT rule above it.
if ! sudo iptables -C INPUT -p tcp --dport "$PORT" -m conntrack --ctstate NEW -j ACCEPT 2>/dev/null; then
  sudo iptables -I INPUT 1 -p tcp --dport "$PORT" -m conntrack --ctstate NEW -j ACCEPT
fi
sudo netfilter-persistent save
if command -v ufw >/dev/null 2>&1 && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow "$PORT"/tcp
fi

say "4/7 Memory check"
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
echo "RAM: ${MEM_MB} MB"
if [ "$MEM_MB" -lt 2500 ] && ! swapon --show | grep -q /swapfile; then
  echo "Small VM: adding a 2 GB swap file"
  sudo fallocate -l 2G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=2048
  sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
if [ "$MEM_MB" -ge 4000 ]; then TRAIN_BARS=1500; else TRAIN_BARS=500; fi

say "5/7 Code: $APP_DIR"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch origin "$BRANCH"
  git -C "$APP_DIR" reset --hard "origin/$BRANCH"
else
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi
cd "$APP_DIR"
if [ ! -f .env ]; then
  printf 'FRONTEND_PORT=%s\nTRAIN_MAX_BARS=%s\nAUTO_UPDATE=true\nAUTO_UPDATE_TIME=15:30\n' "$PORT" "$TRAIN_BARS" > .env
fi

say "6/7 Data folder (SQLite database lives here: $APP_DIR/data)"
mkdir -p data
for f in "$HOME/dse_data.zip" "$HOME/dse_data.csv"; do
  if [ -f "$f" ] && [ ! -f "data/$(basename "$f")" ]; then
    echo "Moving $f into data/"
    mv "$f" data/
  fi
done
if [ -f data/dse_data.csv ] && [ ! -f data/dse_data.zip ] && ! grep -q '^DSE_SEED_FILE=' .env; then
  echo "DSE_SEED_FILE=dse_data.csv" >> .env
fi
[ -f data/dse_data.zip ] || [ -f data/dse_data.csv ] || \
  echo "No dse_data.zip found. The portal still starts and fetches recent days from dse.com.bd; you can upload the zip later on the Data page."
sudo chown -R 1000:1000 data      # the container runs as uid 1000

say "7/7 Build and start (first build takes ~5-10 minutes on ARM)"
$DOCKER compose -f "$COMPOSE_FILE" up -d --build
$DOCKER image prune -f >/dev/null || true

IP=$(curl -fsS --max-time 5 https://ifconfig.me 2>/dev/null || hostname -I | awk '{print $1}')
say "Done. Open: http://${IP}:${PORT}"
echo "First start imports the historical data (1-3 minutes). Logs:  sudo docker logs -f dse-portal"
echo "If the page does not open, check the VCN security list ingress rule for TCP $PORT (docs/ORACLE_DEPLOY.md, step 2)."
