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

if [ ! -f "$SCRIPT_DIR/ui/dist/dashboard.html" ]; then
  echo "Error: missing prebuilt $SCRIPT_DIR/ui/dist/dashboard.html" >&2
  exit 1
fi

TARGET_PARENT=$(dirname -- "$TARGET_DIR")
TARGET_BASE=$(basename -- "$TARGET_DIR")
mkdir -p "$TARGET_PARENT"
TARGET_PARENT_CANON=$(CDPATH= cd -- "$TARGET_PARENT" && pwd)
TARGET_CANON="$TARGET_PARENT_CANON/$TARGET_BASE"

if [ "$SCRIPT_DIR" = "$TARGET_CANON" ]; then
  echo "Error: refusing to install over the source repository itself ($SCRIPT_DIR)" >&2
  exit 1
fi

if [ -e "$TARGET_CANON" ]; then
  if [ ! -d "$TARGET_CANON" ] || [ ! -f "$TARGET_CANON/plugin.json" ] || ! grep -q '"agy-plugin-router"' "$TARGET_CANON/plugin.json"; then
    echo "Error: target exists and does not appear to be an agy-plugin-router installation: $TARGET_CANON" >&2
    exit 1
  fi
fi

STAGE_DIR="$TARGET_PARENT_CANON/.agy-plugin-router.staging.$$"
BACKUP_DIR="$TARGET_PARENT_CANON/.agy-plugin-router.bak.$$"

cleanup_stage() {
  rm -rf "$STAGE_DIR" 2>/dev/null || true
}
trap cleanup_stage EXIT

rm -rf "$STAGE_DIR" "$BACKUP_DIR"
mkdir -p "$STAGE_DIR/ui/dist"

cp "$SCRIPT_DIR/plugin.json" "$STAGE_DIR/"
cp "$SCRIPT_DIR/hooks.json" "$STAGE_DIR/"
cp "$SCRIPT_DIR/mcp_config.json" "$STAGE_DIR/"
cp "$SCRIPT_DIR/README.md" "$STAGE_DIR/"
cp "$SCRIPT_DIR/LICENSE" "$STAGE_DIR/"
cp -R "$SCRIPT_DIR/assets" "$STAGE_DIR/"
cp -R "$SCRIPT_DIR/rules" "$STAGE_DIR/"
cp -R "$SCRIPT_DIR/skills" "$STAGE_DIR/"
cp -R "$SCRIPT_DIR/lib" "$STAGE_DIR/"
cp -R "$SCRIPT_DIR/scripts" "$STAGE_DIR/"
cp "$SCRIPT_DIR/ui/dist/dashboard.html" "$STAGE_DIR/ui/dist/dashboard.html"

find "$STAGE_DIR" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
chmod +x "$STAGE_DIR"/scripts/*.py

if command -v agy >/dev/null 2>&1; then
  agy plugin validate --strict "$STAGE_DIR"
fi

if [ -d "$TARGET_CANON" ]; then
  mv "$TARGET_CANON" "$BACKUP_DIR"
fi

if mv "$STAGE_DIR" "$TARGET_CANON"; then
  rm -rf "$BACKUP_DIR"
else
  if [ -d "$BACKUP_DIR" ] && [ ! -e "$TARGET_CANON" ]; then
    mv "$BACKUP_DIR" "$TARGET_CANON"
  fi
  exit 1
fi

echo "Installed agy-plugin-router to: $TARGET_CANON"
