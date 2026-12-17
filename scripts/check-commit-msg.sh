#!/bin/sh
# Check that a commit message follows Conventional Commits (https://www.conventionalcommits.org).
# Usage: check-commit-msg.sh <file>   (as a commit-msg hook)
#        check-commit-msg.sh -m "<message>"
set -eu

TYPES="feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert"
MAX=72

if [ "${1:-}" = "-m" ]; then
  message=$2
else
  message=$(cat "$1")
fi

# First non-comment, non-empty line is the subject.
subject=$(printf '%s\n' "$message" | grep -v '^#' | sed '/^[[:space:]]*$/d' | head -n 1)

# Let git's own generated messages through.
case "$subject" in
  "Merge "* | "Revert \""* | "fixup! "* | "squash! "* | "amend! "*) exit 0 ;;
esac

fail() {
  cat >&2 <<MSG
✖ Commit message does not follow Conventional Commits: $1

  Got:      $subject
  Expected: <type>(<optional scope>)!: <description>

  Types:    ${TYPES}
  Examples: feat(instagram): download reels
            fix: ignore malformed URLs
            feat(config)!: rename ALLOWED_USER_IDS

  See CONTRIBUTING.md.
MSG
  exit 1
}

[ -n "$subject" ] || fail "empty message"

if ! printf '%s\n' "$subject" | grep -Eq "^(${TYPES})(\([a-z0-9][a-z0-9._/-]*\))?!?: [^[:space:]].*$"; then
  fail "bad format"
fi

length=$(printf '%s' "$subject" | wc -m | tr -d ' ')
[ "$length" -le "$MAX" ] || fail "subject is $length characters (max $MAX)"

case "$subject" in
  *.) fail "subject ends with a period" ;;
esac

# The body, if any, must be separated from the subject by a blank line.
second=$(printf '%s\n' "$message" | grep -v '^#' | sed '/[^[:space:]]/,$!d' | sed -n '2p')
[ -z "$(printf '%s' "$second" | tr -d '[:space:]')" ] || fail "missing blank line after the subject"
