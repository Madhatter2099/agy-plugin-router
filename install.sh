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

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required to verify plugin manifests and run agy-plugin-router" >&2
  exit 1
fi

verify_target_identity() {
  target="$1"
  if [ -L "$target" ] || [ ! -d "$target" ]; then
    return 1
  fi
  if [ -e "$target/.git" ]; then
    echo "Error: refusing to overwrite a Git source checkout: $target" >&2
    return 2
  fi
  manifest="$target/plugin.json"
  if [ ! -f "$manifest" ]; then
    return 1
  fi
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); sys.exit(0 if isinstance(d, dict) and d.get("name") == "agy-plugin-router" else 1)' "$manifest" 2>/dev/null
}

TARGET_PARENT=$(dirname -- "$TARGET_DIR")
TARGET_BASE=$(basename -- "$TARGET_DIR")
mkdir -p "$TARGET_PARENT"
TARGET_PARENT_CANON=$(CDPATH= cd -- "$TARGET_PARENT" && pwd)
TARGET_CANON="$TARGET_PARENT_CANON/$TARGET_BASE"

if [ "$SCRIPT_DIR" = "$TARGET_CANON" ]; then
  echo "Error: refusing to install over the source repository itself ($SCRIPT_DIR)" >&2
  exit 1
fi

if [ -L "$TARGET_CANON" ]; then
  echo "Error: refusing to install over symlink target: $TARGET_CANON" >&2
  exit 1
fi

if [ -e "$TARGET_CANON" ]; then
  verify_rc=0
  verify_target_identity "$TARGET_CANON" || verify_rc=$?
  if [ "$verify_rc" -ne 0 ]; then
    if [ "$verify_rc" -eq 1 ]; then
      echo "Error: target exists and does not appear to be an agy-plugin-router installation: $TARGET_CANON" >&2
    fi
    exit 1
  fi
fi

WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/agy-plugin-router-install.XXXXXX")
STAGE_DIR="$WORK_DIR/stage"
BACKUP_DIR="$WORK_DIR/backup"
MOVED_OLD=0
INSTALLED_NEW=0

cleanup_work() {
  if [ "$MOVED_OLD" -eq 1 ] && [ "$INSTALLED_NEW" -eq 0 ] && [ -d "$BACKUP_DIR" ]; then
    if [ ! -e "$TARGET_CANON" ] && mv "$BACKUP_DIR" "$TARGET_CANON" 2>/dev/null; then
      :
    else
      echo "Error: rollback failed or target still occupied; previous version backup preserved at: $BACKUP_DIR" >&2
      return
    fi
  fi
  rm -rf "$WORK_DIR" 2>/dev/null || true
}
trap cleanup_work EXIT INT TERM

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
  MOVED_OLD=1
fi

if mv "$STAGE_DIR" "$TARGET_CANON"; then
  INSTALLED_NEW=1
  rm -rf "$BACKUP_DIR"
else
  exit 1
fi

echo "Installed agy-plugin-router to: $TARGET_CANON"
