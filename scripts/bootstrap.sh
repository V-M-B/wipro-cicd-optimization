#!/usr/bin/env bash
# Verify the local toolchain and install the three Python tools in editable mode.
# It does not install system tools: it reports what is missing and where to get it (see ADR-0003).
# Usage: bash scripts/bootstrap.sh [--no-install]
set -u
cd "$(dirname "$0")/.."

missing=0
check() { # name, command, purpose
  if command -v "${2%% *}" >/dev/null 2>&1; then
    printf '  ok       %-10s %s\n' "$1" "$(bash -c "$2" 2>&1 | head -n 1)"
  else
    printf '  MISSING  %-10s needed for: %s\n' "$1" "$3"
    missing=$((missing + 1))
  fi
}

echo "Required to reproduce the published numbers (README, steps 1-3 and 5):"
check git    "git --version"     "cloning and replay"
check python "python --version"  "cipro, shardkit, tia (3.12 or newer)"

echo "Required to collect new data or run the local studies:"
check gh     "gh --version"      "cipro fetch, scripts/replay.py (run 'gh auth login' yourself)"
check java   "java -version"     "orders-api, fault study (Temurin 21)"
check node   "node --version"    "web app, fault study (Node 20 or newer)"
check docker "docker --version"  "Testcontainers, image builds"

echo "Required only for Phase 5 (ephemeral runners):"
check k3d     "k3d version"                 "local Kubernetes cluster"
check kubectl "kubectl version --client"    "cluster access"
check helm    "helm version --short"        "Actions Runner Controller install"

if [ "${1:-}" != "--no-install" ]; then
  echo "Installing cipro, shardkit and tia (editable):"
  python -m pip install -q -e tools/cipro -e tools/shardkit -e tools/tia && echo "  ok"
fi

echo "$missing tool(s) missing."
exit 0
