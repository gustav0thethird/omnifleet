#!/bin/sh
# Omnigent is Apache-2.0: its LICENSE and NOTICE must ship unmodified with the kit, the version
# must be pinned (no latest) and consistent, and the images must carry the notices.
set -eu
cd "$(dirname "$0")/.."
fail() { echo "attribution check: $*" >&2; exit 1; }

( cd third_party/omnigent && sha256sum -c SHA256SUMS >/dev/null ) || fail "third_party/omnigent LICENSE/NOTICE differ from the recorded upstream copies"
grep -q "Apache License" third_party/omnigent/LICENSE || fail "Omnigent LICENSE is not Apache-2.0 text"
grep -q "Databricks" third_party/omnigent/NOTICE || fail "Omnigent NOTICE missing"

ver=$(sed -n 's/^appVersion: "\(.*\)"/\1/p' chart/omnifleet/Chart.yaml)
[ -n "$ver" ] || fail "Chart.yaml appVersion not set"
grep -q "omnigent-server-kubernetes:$ver\$" chart/omnifleet/values.yaml || fail "server image is not pinned to $ver"
grep -q "omnigent-host:$ver\$" chart/omnifleet/values.yaml || fail "runner image is not pinned to $ver"
grep -q "ARG OMNIGENT_VERSION=$ver\$" images/runner/Dockerfile || fail "runner Dockerfile is not pinned to $ver"
grep -rEn "omnigent[a-z-]*:latest" chart images >/dev/null && fail "an Omnigent image uses :latest"

for f in images/runner/Dockerfile images/board/Dockerfile; do
  grep -q "third_party/omnigent/ /licenses/omnigent/" "$f" || fail "$f does not copy the Omnigent LICENSE/NOTICE into the image"
done
grep -q "Omnigent" NOTICE || fail "kit NOTICE does not attribute Omnigent"
grep -q "Apache-2.0" NOTICE || fail "kit NOTICE does not state the Omnigent licence"
echo "attribution OK (Omnigent $ver, Apache-2.0, LICENSE/NOTICE intact)"
