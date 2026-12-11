#!/bin/sh
# gc doctor runs this from the pack directory, with GC_PACK_DIR and
# GC_CITY_PATH set. actual_doctor.py speaks gc doctor's protocol (exit 0 ok,
# 1 warning, 2 error, the first line as the summary), so its result passes
# straight through.
PACK_DIR="${GC_PACK_DIR:-$(cd "$(dirname "$0")/../.." && pwd)}"
if ! command -v python3 >/dev/null 2>&1; then
  echo "not ready: python3 isn't on PATH, and this check runs on it"
  exit 2
fi
exec python3 "$PACK_DIR/assets/scripts/actual_doctor.py" check
