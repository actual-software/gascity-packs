#!/bin/sh
# gc doctor --fix runs this when the check isn't ok. It runs with no terminal,
# and gc shows its output only when it fails, so actual_doctor.py also writes
# every install and config command it runs, with the output, to setup-fix.log in
# $GC_PACK_STATE_DIR (.gc/runtime/packs/actual in the city).
PACK_DIR="${GC_PACK_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 isn't on PATH, and the fix runs on it: help.md beside this script has each step"
  exit 1
fi
exec python3 "$PACK_DIR/assets/scripts/actual_doctor.py" fix
