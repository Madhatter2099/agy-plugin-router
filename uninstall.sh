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

if [ -d "$TARGET_DIR" ]; then
  if [ ! -f "$TARGET_DIR/plugin.json" ] || ! grep -q '"agy-plugin-router"' "$TARGET_DIR/plugin.json"; then
    echo "Error: refusing to remove directory that is not agy-plugin-router: $TARGET_DIR" >&2
    exit 1
  fi
  rm -rf "$TARGET_DIR"
  echo "Removed agy-plugin-router from: $TARGET_DIR"
else
  echo "Not installed at: $TARGET_DIR"
fi
