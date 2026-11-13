#!/bin/sh
# Fails if any tracked file matches a site-specific pattern (internal hostnames, addresses, names).
# The patterns are deliberately not in the repository, since a list of what must not leak is itself a leak.
# They come from, in order: $SITE_PATTERNS (newline-separated, e.g. a CI secret), the file named by
# $SITE_PATTERNS_FILE, or .private/site-patterns.txt (gitignored). One extended regex per line;
# blank lines and lines starting with # are ignored. With no patterns at all the check is skipped.
# SITE_CONTENT_ALLOW is a regex of paths that may name the hosting site on purpose (default: the
# GitLab CI file, the Backstage catalog entry, and docs/, which that CI generates).
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
if [ -n "${SITE_PATTERNS:-}" ]; then
  printf '%s\n' "$SITE_PATTERNS" > "$tmp/raw"
elif [ -n "${SITE_PATTERNS_FILE:-}" ]; then
  cp "$SITE_PATTERNS_FILE" "$tmp/raw"
elif [ -f .private/site-patterns.txt ]; then
  cp .private/site-patterns.txt "$tmp/raw"
else
  echo "no site patterns configured (SITE_PATTERNS, SITE_PATTERNS_FILE or .private/site-patterns.txt): skipped"
  exit 0
fi
grep -Ev '^(#|$)' "$tmp/raw" > "$tmp/patterns" || true
[ -s "$tmp/patterns" ] || { echo "site pattern list is empty: skipped"; exit 0; }
# A pattern grep cannot parse would otherwise read as "no match" and pass everything.
probe=0
echo | grep -Ef "$tmp/patterns" >/dev/null 2>"$tmp/err" || probe=$?
[ "$probe" -le 1 ] || { echo "invalid pattern in the site pattern list (extended regex only):" >&2; cat "$tmp/err" >&2; exit 2; }
# Byte-code caches embed the checkout path and are not tracked anyway.
skip='(^|/)__pycache__/|\.pyc$|^\.private/'
allow=${SITE_CONTENT_ALLOW-'^(\.gitlab-ci\.yml|catalog-info\.yaml|docs/)'}
[ -z "$allow" ] || skip="$skip|$allow"
rc=0
files=$(if git rev-parse --git-dir >/dev/null 2>&1; then git ls-files --cached --others --exclude-standard; else find . -type f -not -path './.git/*' | sed 's#^\./##'; fi | grep -Ev "$skip" || true)
for f in $files; do
  [ -f "$f" ] || continue
  if grep -Iinf "$tmp/patterns" -E -- "$f" > "$tmp/hit" 2>/dev/null && [ -s "$tmp/hit" ]; then
    sed "s#^#$f:#" "$tmp/hit"
    rc=1
  fi
done
if [ "$rc" -ne 0 ]; then
  echo "site-specific content found above: make it configuration or remove it" >&2
  exit 1
fi
echo "no site-specific content in $(echo "$files" | wc -l | tr -d ' ') files"
