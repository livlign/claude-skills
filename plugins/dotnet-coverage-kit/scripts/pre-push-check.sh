#!/usr/bin/env bash
# pre-push-check.sh: Claude Code PreToolUse hook. Builds the solution and runs every unit-test
# project BEFORE Claude runs `git push` or `gh pr create` in this repo, and blocks the call when
# the build or a test fails. Wired in the repo's committed .claude/settings.json:
#
#   { "hooks": { "PreToolUse": [ { "matcher": "Bash", "hooks": [ { "type": "command",
#       "command": "bash \"$CLAUDE_PROJECT_DIR/.claude/coverage/tools/pre-push-check.sh\" <solution.sln>",
#       "timeout": 1800, "statusMessage": "Pre-push: build + unit tests" } ] } ] } }
#
# Use "$CLAUDE_PROJECT_DIR" in the command, never a relative path: a relative path resolves against
# the shell's CURRENT directory, so a push from another repo would run that repo's copy with this
# repo's solution name and block it.
#
# Why a hook and not a rule in a doc: a rule is only as good as the reader. The hook runs for every
# developer whose Claude Code opens this repo, with nothing to fetch or remember, and it costs no CI
# minutes because it runs on the developer's machine.
#
# Contract (Claude Code hooks): the tool call arrives as JSON on stdin. Exit 0 lets the call run;
# exit 2 blocks it and the stderr text is handed to Claude as the reason, so Claude can fix the
# failure and push again.
#
# It deliberately does nothing (exit 0) when:
#   * the Bash command is not a `git push` / `gh pr create`, or it targets a different repo,
#   * the push only deletes a remote branch or pushes tags,
#   * no .NET-relevant file changed against origin/<production branch>,
#   * this exact commit + working tree already passed (push then PR create runs it once),
#   * SKIP_PREPUSH_CHECK=1 is set in the environment that launched Claude Code. That is a human
#     override: Claude cannot set it, because a `VAR=1 git push` prefix changes only the command's
#     environment, not this hook's.
set -uo pipefail

SOLUTION="${1:-}"
PRODUCTION_BRANCH="${PREPUSH_BASE_BRANCH:-master}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INPUT="$(cat)"

PY="$(command -v python || command -v python3 || true)"
if [[ -z "$PY" ]]; then
  echo "[pre-push-check] python not found; check skipped." >&2
  exit 0
fi

# Which directories does this command push from? Prints one directory per push/PR-create segment.
TARGETS="$(printf '%s' "$INPUT" | "$PY" -c '
import json, os, re, shlex, sys
try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)
if data.get("tool_name") not in (None, "Bash"):
    sys.exit(0)
cmd = (data.get("tool_input") or {}).get("command") or ""
cwd = data.get("cwd") or os.getcwd()

def native(path):
    # Git Bash on Windows writes drive paths as /d/projects/x. Windows Python reads that as
    # D:/d/projects/x, which does not exist, and the push would silently look like another repo.
    m = re.match(r"^/([A-Za-z])(/.*)?$", path)
    if os.name == "nt" and m:
        return m.group(1).upper() + ":" + (m.group(2) or "/")
    return os.path.expanduser(path)

for seg in re.split(r"&&|\|\||;|\||\n", cmd):
    seg = seg.strip()
    try:
        words = shlex.split(seg, posix=True)
    except ValueError:
        words = seg.split()
    while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):
        words = words[1:]
    if not words:
        continue
    if words[0] == "cd" and len(words) > 1:
        cwd = os.path.normpath(os.path.join(cwd, native(words[1])))
        continue
    if words[0] == "git":
        rest, where = words[1:], cwd
        while rest and rest[0].startswith("-"):
            if rest[0] == "-C" and len(rest) > 1:
                where = os.path.normpath(os.path.join(where, native(rest[1]))); rest = rest[2:]
            elif rest[0] in ("-c",) and len(rest) > 1:
                rest = rest[2:]
            else:
                rest = rest[1:]
        if not rest or rest[0] != "push":
            continue
        args = rest[1:]
        if any(a in ("--delete", "-d", "--tags") for a in args):
            continue
        if any(a.startswith(":") for a in args):
            continue
        print(where)
    elif words[0] == "gh" and words[1:3] == ["pr", "create"]:
        print(cwd)
')"
[[ -z "$TARGETS" ]] && exit 0

if [[ "${SKIP_PREPUSH_CHECK:-}" == "1" ]]; then
  echo "[pre-push-check] SKIP_PREPUSH_CHECK=1: build + unit tests NOT run before this push." >&2
  exit 0
fi

REPO="$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null)" || exit 0
same_repo=""
while IFS= read -r dir; do
  [[ -z "$dir" || ! -d "$dir" ]] && continue
  top="$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null)" || continue
  if [[ "$("$PY" -c 'import os,sys;print(os.path.normcase(os.path.realpath(sys.argv[1])))' "$top")" == \
        "$("$PY" -c 'import os,sys;print(os.path.normcase(os.path.realpath(sys.argv[1])))' "$REPO")" ]]; then
    same_repo=1
  fi
done <<< "$TARGETS"
[[ -z "$same_repo" ]] && exit 0

cd "$REPO" || exit 0

if [[ -z "$SOLUTION" ]]; then
  SOLUTION="$(find . -maxdepth 2 -name '*.sln' | head -n1)"
fi
if [[ -z "$SOLUTION" || ! -f "$SOLUTION" ]]; then
  echo "[pre-push-check] solution '$SOLUTION' not found; pass it as the first argument in .claude/settings.json." >&2
  exit 2
fi

BASE="$(git merge-base HEAD "origin/$PRODUCTION_BRANCH" 2>/dev/null || true)"
if [[ -n "$BASE" ]]; then
  CHANGED="$( { git diff --name-only "$BASE" HEAD; git diff --name-only HEAD; } 2>/dev/null | sort -u)"
  if ! printf '%s\n' "$CHANGED" | grep -qiE '\.(cs|csproj|sln|slnx|props|targets|cshtml|razor|json|config|runsettings)$'; then
    exit 0
  fi
fi

GIT_DIR="$(git rev-parse --absolute-git-dir)"
STAMP_FILE="$GIT_DIR/prepush-check.ok"
LOG="$GIT_DIR/prepush-check.log"
KEY="$(git rev-parse HEAD) $(git diff HEAD 2>/dev/null | git hash-object --stdin)"
if [[ -f "$STAMP_FILE" && "$(cat "$STAMP_FILE")" == "$KEY" ]]; then
  exit 0
fi

RUNSETTINGS=".claude/coverage/refs/coverage.runsettings"
if CHECK_ONLY=1 bash "$HERE/run-coverage.sh" "$SOLUTION" "./coverage/prepush" "$RUNSETTINGS" > "$LOG" 2>&1; then
  printf '%s' "$KEY" > "$STAMP_FILE"
  echo "[pre-push-check] build + unit tests passed."
  exit 0
fi

{
  echo "[pre-push-check] BLOCKED: the build or a unit test failed, so this push / PR was not run."
  echo "Fix the failures below, commit, and push again. Full log: $LOG"
  echo
  grep -E "error [A-Z]+[0-9]+:|^ERROR|Failed [A-Za-z_.]+|\[FAIL\]|Failed! |Assert\.|Expected|Actual" "$LOG" \
    | sed -E 's/\[[^]]*\.csproj\]$//' | awk '!seen[$0]++' | head -40
  echo
  echo "If every error points into a SIBLING repo checkout (a path outside this repo), that checkout is"
  echo "on the wrong branch: update it and retry. Only a human can bypass this check, by starting"
  echo "Claude Code with SKIP_PREPUSH_CHECK=1."
} >&2
exit 2
