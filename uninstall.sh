#!/bin/sh
set -eu

TARGET_DIR="${HOME}/.gemini/config/plugins/agy-plugin-router"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --global)
      TARGET_DIR="${HOME}/.gemini/config/plugins/agy-plugin-router"
      shift
      ;;
    --project)
      if [ "$#" -lt 2 ]; then
        echo "Error: --project requires a directory argument" >&2
        exit 1
      fi
      TARGET_DIR="${2%/}/.agents/plugins/agy-plugin-router"
      shift 2
      ;;
    -h|--help)
      echo "Usage: sh uninstall.sh [--global | --project <dir>]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

verify_target_identity() {
  manifest="$1/plugin.json"
  if [ ! -f "$manifest" ]; then
    return 1
  fi
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); sys.exit(0 if isinstance(d, dict) and d.get("name") == "agy-plugin-router" else 1)' "$manifest" 2>/dev/null
    return $?
  fi
  grep -q '"agy-plugin-router"' "$manifest"
}

if [ -d "$TARGET_DIR" ]; then
  if ! verify_target_identity "$TARGET_DIR"; then
    echo "Error: refusing to remove directory that is not agy-plugin-router: $TARGET_DIR" >&2
    exit 1
  fi
  rm -rf "$TARGET_DIR"
  echo "Removed agy-plugin-router from: $TARGET_DIR"
else
  echo "Not installed at: $TARGET_DIR"
fi
