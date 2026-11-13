#!/bin/sh
# Renders the Kyverno policies and checks them with the Kyverno CLI: pods that look like a
# well-behaved sandbox must pass, and each kind of unsafe pod must be rejected.
set -eu
cd "$(dirname "$0")/.."
T=$(mktemp -d)
BASE="--set credentials.anthropic.apiKey=k --set credentials.git.token=t --set board.image=registry.example.com/b:1
 --set board.git.web=https://gitlab.example.com --set board.git.token=t --set board.actAs=a@example.com --set board.repoAllow=team/** --set board.review.model=m"
# shellcheck disable=SC2086
helm template omnifleet chart/omnifleet -n factory $BASE --set policies.kyverno.enabled=true --show-only templates/kyverno.yaml > "$T/policies.yaml"
for f in ci/policy-fixtures/good-*.yaml; do
  kyverno apply "$T/policies.yaml" --resource "$f" > "$T/out.txt" 2>&1 || { cat "$T/out.txt"; echo "should pass: $f" >&2; exit 1; }
  echo "pass ok: $f"
done
for f in ci/policy-fixtures/bad-*.yaml; do
  if kyverno apply "$T/policies.yaml" --resource "$f" > "$T/out.txt" 2>&1; then cat "$T/out.txt"; echo "should be rejected: $f" >&2; exit 1; fi
  echo "rejected ok: $f"
done
echo "kyverno policies OK"
