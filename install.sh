#!/usr/bin/env bash
# youtube-download-skill installer: link the skill into agent skills directories.
#
# Layout created per machine:
#   <repo>/youtube-download  <-  ~/.claude/skills/youtube-download
#   <repo>/youtube-download  <-  ~/.codex/skills/youtube-download
#   <repo>/youtube-download  <-  $LOCALAPPDATA/hermes/skills/media/youtube-download
#
# Idempotent. Never overwrites a real (non-link) directory.
#
# Windows note: `ln -s` under Git Bash SILENTLY COPIES the directory unless
# Developer Mode is on or the shell is elevated — you get a stale duplicate
# instead of a link and repo updates never reach the agents. So on Windows we
# create a directory junction (mklink /J), which needs no privileges at all.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SKILL="youtube-download"
SRC="$REPO_DIR/$SKILL"

[ -f "$SRC/SKILL.md" ] || { echo "ERROR: $SRC/SKILL.md not found"; exit 1; }

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) IS_WINDOWS=1 ;;
  *)                    IS_WINDOWS=0 ;;
esac

AGENT_DIRS=(
  "${CLAUDE_SKILLS_DIR:-$HOME/.claude/skills}"
  "${CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
)

# Hermes groups skills one level deeper, by category.
if [ -n "${LOCALAPPDATA:-}" ]; then
  _la="$(cygpath -u "$LOCALAPPDATA" 2>/dev/null || echo "$LOCALAPPDATA")"
  [ -d "$_la/hermes/skills" ] && AGENT_DIRS+=("$_la/hermes/skills/media")
fi

# is_link <path> — true for POSIX symlinks and for Windows junctions.
is_link() {
  [ -L "$1" ] && return 0
  if [ "$IS_WINDOWS" = 1 ] && [ -d "$1" ]; then
    # `dir /AL` lists reparse points; a junction shows up, a plain dir does not.
    cmd //c "dir /AL \"$(cygpath -w "$1")\\.." 2>/dev/null \
      | grep -qi "JUNCTION.*$(basename "$1")" && return 0
  fi
  return 1
}

make_link() { # make_link <target> <linkpath>
  local target="$1" linkpath="$2"
  if [ "$IS_WINDOWS" = 1 ]; then
    cmd //c mklink //J "$(cygpath -w "$linkpath")" "$(cygpath -w "$target")" >/dev/null
  else
    ln -s "$target" "$linkpath"
  fi
}

for agent_dir in "${AGENT_DIRS[@]}"; do
  # Only install for agents that look present: their parent dir must exist.
  [ -d "$(dirname "$agent_dir")" ] || { echo "skip    $agent_dir (agent not installed)"; continue; }
  mkdir -p "$agent_dir"
  linkpath="$agent_dir/$SKILL"

  if is_link "$linkpath"; then
    rm -rf "$linkpath"          # removes the link, not the target
    make_link "$SRC" "$linkpath"
    echo "relink  $linkpath -> $SRC"
  elif [ -e "$linkpath" ]; then
    echo "SKIP    $linkpath exists and is not a link (not overwriting)"
    continue
  else
    make_link "$SRC" "$linkpath"
    echo "link    $linkpath -> $SRC"
  fi

  # Verify it really links rather than having silently become a copy.
  if [ ! -f "$linkpath/SKILL.md" ]; then
    echo "ERROR   $linkpath does not resolve to the skill"; exit 1
  fi
done

echo "Done."
