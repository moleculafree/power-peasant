#!/usr/bin/env bash
# Power Peasant — one-line installer for Linux and macOS.
#
#   curl -fsSL https://moleculafree.github.io/power-peasant/install.sh | bash
#
# Clones (or updates) the desktop project, creates a local virtual environment,
# installs the Python dependencies and starts the monitor in the foreground.
# Override defaults with PP_INSTALL_DIR, PP_REPO_URL, PP_BRANCH or PYTHON.
set -euo pipefail

REPO_URL="${PP_REPO_URL:-https://github.com/moleculafree/power-peasant.git}"
BRANCH="${PP_BRANCH:-main}"
INSTALL_DIR="${PP_INSTALL_DIR:-$HOME/.local/share/power-peasant}"
PYTHON_BIN="${PYTHON:-}"

say() {
  printf '  %s\n' "$*"
}

fail() {
  printf '\nPower Peasant installer: %s\n\n' "$*" >&2
  exit 1
}

command -v git >/dev/null 2>&1 || fail "git is required. Install git and run this command again."

if [ -z "$PYTHON_BIN" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 &&
      "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

if [ -z "$PYTHON_BIN" ]; then
  fail "Python 3.10 or newer is required (python3 was not found on PATH)."
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1 ||
  ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
  fail "PYTHON=$PYTHON_BIN is not a working Python 3.10+ interpreter."
fi

printf '\nPower Peasant installer\n\n'

if [ -d "$INSTALL_DIR/.git" ]; then
  say "Updating $INSTALL_DIR ..."
  git -C "$INSTALL_DIR" pull --ff-only
elif [ -e "$INSTALL_DIR" ] && [ -n "$(ls -A "$INSTALL_DIR" 2>/dev/null || true)" ]; then
  fail "$INSTALL_DIR already exists and is not a git checkout. Set PP_INSTALL_DIR to another folder."
else
  say "Cloning $REPO_URL into $INSTALL_DIR ..."
  mkdir -p "$(dirname "$INSTALL_DIR")"
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

if [ ! -x ".venv/bin/python" ]; then
  say "Creating virtual environment in .venv ..."
  "$PYTHON_BIN" -m venv .venv
fi

say "Installing Python dependencies ..."
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

printf '\n'
say "Starting Power Peasant. Dashboard: http://127.0.0.1:8791/"
say "Press Ctrl+C to stop. For background control use ./scripts/run.sh start"
printf '\n'

exec .venv/bin/python scripts/pp_monitor.py "$@"
