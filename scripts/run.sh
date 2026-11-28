#!/usr/bin/env bash
# Build neuropil (once) and run the npchat backend.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NP="$HERE/vendor/neuropil"

if [[ ! -f "$NP/build/libneuropil.so" ]]; then
  "$HERE/scripts/build_neuropil.sh"
fi

export PYTHONPATH="$HERE:$NP/bindings/python_cffi${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="$NP/build${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

HOST="${HOST:-0.0.0.0}"
PORT="${PORT:-8000}"
exec python3 -m uvicorn npchat.main:app --host "$HOST" --port "$PORT" "$@"
