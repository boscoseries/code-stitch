#!/bin/sh
# LOCAL-DEV CONVENIENCE ONLY: CI builds don't need this (wheels/ stays empty there and the Dockerfile
# falls back to PyPI). The wheel is fetched from a fast mirror when PyPI is slow; the SHA-256 below
# is PyPI's published hash, so a mirror can't hand us a different file without it being caught.
# Resumable download of the big claude-agent-sdk wheel into wheels/, so Docker builds don't
# re-download ~165 MB from PyPI each time a build is interrupted. Safe to re-run: it resumes.
# Usage: scripts/fetch_wheels.sh   (run from anywhere)
set -eu
cd "$(dirname "$0")/../wheels"
FILE=claude_agent_sdk-0.2.186-py3-none-manylinux_2_17_aarch64.whl
PKG_PATH=packages/3a/53/5d7f6619453a06af77eab4f4ffa7c9d5de4ab77f3124186f6a35c94c8c63/$FILE
# Override with MIRROR=https://files.pythonhosted.org to use PyPI itself.
MIRROR=${MIRROR:-https://mirrors.aliyun.com/pypi}
URL=$MIRROR/$PKG_PATH
SHA256=2cffab71ff508634e2a6841edbcaf0d6ac3cd698e2378967ff4ffceba1d2f1bd

until curl -fL -C - --retry 5 --retry-delay 3 --connect-timeout 20 -o "$FILE" "$URL"; do
  echo "interrupted, resuming..."; sleep 3
done
echo "$SHA256  $FILE" | shasum -a 256 -c -
