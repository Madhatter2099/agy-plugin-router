#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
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
      echo "Usage: sh install.sh [--global | --project <dir>]"
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

rm -rf "$TARGET_DIR"
mkdir -p "$TARGET_DIR"

cp "$SCRIPT_DIR/plugin.json" "$TARGET_DIR/"
cp "$SCRIPT_DIR/hooks.json" "$TARGET_DIR/"
cp "$SCRIPT_DIR/mcp_config.json" "$TARGET_DIR/"
cp "$SCRIPT_DIR/README.md" "$TARGET_DIR/"
cp "$SCRIPT_DIR/LICENSE" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/assets" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/rules" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/skills" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/lib" "$TARGET_DIR/"
cp -R "$SCRIPT_DIR/scripts" "$TARGET_DIR/"
mkdir -p "$TARGET_DIR/ui/dist"
cp "$SCRIPT_DIR/ui/dist/dashboard.html" "$TARGET_DIR/ui/dist/dashboard.html"

find "$TARGET_DIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
chmod +x "$TARGET_DIR"/scripts/*.py

echo "Installed agy-plugin-router to: $TARGET_DIR"

if command -v agy >/dev/null 2>&1; then
  agy plugin validate --strict "$TARGET_DIR"
fi
