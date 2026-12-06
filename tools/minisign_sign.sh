#!/bin/sh
# Sign release files with Spola's minisign key, and check every signature
# with the public key the installed app trusts (PUBLIC_KEY in
# src/spola/__init__.py) before anything is uploaded. The trusted comment
# names the file, so a file of another release is not taken for this one
# (updates.py reads it). The secret key comes in MINISIGN_SECRET_KEY, with
# or without its "untrusted comment" line, and lives only in a temporary
# file of this process. minisign is installed by an earlier step of the
# job, never by the step that holds the key.
#
#   MINISIGN_SECRET_KEY=... tools/minisign_sign.sh FILE...    writes FILE.minisig
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
public="$(sed -n 's/^PUBLIC_KEY = "\(RW[A-Za-z0-9+/]*=*\)"$/\1/p' "$root/src/spola/__init__.py")"
[ -n "$public" ] || { echo "no PUBLIC_KEY in src/spola/__init__.py" >&2; exit 1; }
[ "$#" -gt 0 ] || { echo "usage: $0 FILE..." >&2; exit 2; }
[ -n "${MINISIGN_SECRET_KEY:-}" ] || { echo "MINISIGN_SECRET_KEY is empty" >&2; exit 1; }
key="$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/minisign.XXXXXX")"
trap 'rm -f "$key"' EXIT
trap 'exit 1' INT TERM
case "$MINISIGN_SECRET_KEY" in
  "untrusted comment:"*) printf '%s\n' "$MINISIGN_SECRET_KEY" ;;
  *) printf 'untrusted comment: spola releases\n%s\n' "$MINISIGN_SECRET_KEY" ;;
esac > "$key"
for f in "$@"; do
  test -f "$f" || { echo "no file $f to sign" >&2; exit 1; }
  minisign -S -s "$key" -m "$f" -x "$f.minisig" \
    -t "timestamp:$(date +%s) file:$(basename "$f") hashed" </dev/null
  minisign -V -P "$public" -m "$f" -x "$f.minisig"
done
