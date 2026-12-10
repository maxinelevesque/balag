#!/bin/sh
# Debian toolchain; binary packages only, no sclang or GUI.
set -eu
available=$(awk '/MemAvailable:/ {print int($2 / 1024)}' /proc/meminfo)
if [ "$available" -lt 1500 ]; then
  echo "Only $available MiB RAM available; wait or install on a larger machine." >&2
  exit 1
fi
sudo apt-get update -qq
sudo env DEBIAN_FRONTEND=noninteractive nice -n 10 apt-get install -y --no-install-recommends supercollider-server ffmpeg
if ! command -v uv >/dev/null 2>&1; then
  installer=$(mktemp)
  trap 'rm -f "$installer"' EXIT
  curl -fsSL https://astral.sh/uv/install.sh -o "$installer"
  UV_NO_MODIFY_PATH=1 sh "$installer"
fi
UV_CONCURRENT_DOWNLOADS=1 UV_CONCURRENT_BUILDS=1 uv sync --locked
