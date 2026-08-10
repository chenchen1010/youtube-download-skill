#!/usr/bin/env bash
# youtube-download-skill installer: link the skill into agent skills directories.
#
# Layout created per machine:
#   <repo>/youtube-download  <-  ~/.claude/skills/youtube-download
#   <repo>/youtube-download  <-  ~/.codex/skills/youtube-download
#   <repo>/youtube-download  <-  $LOCALAPPDATA/hermes/skills/media/youtube-download
#
# Idempotent. Never overwrites a real (non-symlink) directory.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SKILL="youtube-download"
SRC="$REPO_DIR/$SKILL"

[ -f "$SRC/SKILL.md" ] || { echo "ERROR: $SRC/SKILL.md not found"; exit 1; }

# Agent skills dirs. A dir is used only if its parent already exists,
# i.e. only for agents actually installed on this machine.
AGENT_DIRS=(
  "${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"
  "${CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
)

# Hermes keeps skills one level deeper, grouped by category.
# LOCALAPPDATA is set on Windows (Git Bash / MSYS); ignore elsewhere.
if [ -n "${LOCALAPPDATA:-}" ]; then
  HERMES_SKILLS="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null || echo "$LOCALAPPDATA")/hermes/skills"
  [ -d "$HERMES_SKILLS" ] && AGENT_DIRS+=("$HERMES_SKILLS/media")
fi

link() { # link <target> <linkpath>
  local target="$1" linkpath="$2"
  if [ -L "$linkpath" ]; then
    ln -sfn "$target" "$linkpath"
    echo "relink  $linkpath -> $target"
  elif [ -e "$linkpath" ]; then
    echo "SKIP    $linkpath already exists and is not a symlink (not overwriting)"
  else
    ln -s "$target" "$linkpath"
    echo "link    $linkpath -> $target"
  fi
}

for agent_dir in "${AGENT_DIRS[@]}"; do
  # Only install for agents that look present: their parent dir must exist.
  [ -d "$(dirname "$agent_dir")" ] || { echo "skip    $agent_dir (agent not installed)"; continue; }
  mkdir -p "$agent_dir"
  link "$SRC" "$agent_dir/$SKILL"
done

echo "Done."
