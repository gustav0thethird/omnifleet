#!/usr/bin/env bash
# Installs the kit on a fresh kind cluster with ONLY user-supplied keys (here: random
# throwaway values generated for this run) and checks that it comes up and behaves.
# Needs: docker, kind, kubectl, helm, curl, openssl. Used by the kind-install CI job; runs the
# same on a laptop:   ci/kind-install.sh
set -euo pipefail
cd "$(dirname "$0")/.."

CLUSTER=${KIND_CLUSTER:-omnifleet-ci}
NS=${KIT_NAMESPACE:-factory}
IMG=omnifleet-board:ci
INGRESS_NGINX=controller-v1.12.1
HOST=factory.example.com
KEEP=${KEEP_CLUSTER:-0}
ANTHROPIC_KEY="sk-ant-ci-$(openssl rand -hex 16)"
GIT_TOKEN="ci-$(openssl rand -hex 16)"
log() { printf '\n== %s\n' "$*"; }

cleanup() {
  rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "FAILED (exit $rc): cluster state follows" >&2
    kubectl get pods -A -o wide 2>&1 | tail -40 >&2 || true
    for d in omnigent omnigent-sandbox-gw factory-board; do
      kubectl -n "$NS" logs "deploy/$d" --tail=40 2>&1 | sed "s/^/[$d] /" >&2 || true
    done
    kubectl -n "$NS" get events --sort-by=.lastTimestamp 2>&1 | tail -25 >&2 || true
  fi
  [ -n "${PF_PID:-}" ] && kill "$PF_PID" 2>/dev/null || true
  [ "$KEEP" = 1 ] || kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
  exit "$rc"
}
trap cleanup EXIT

log "fresh kind cluster"
kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
kind create cluster --name "$CLUSTER" --config ci/kind-config.yaml --wait 120s

log "build the board image and load it into the cluster"
docker build -q -f images/board/Dockerfile -t "$IMG" .
kind load docker-image "$IMG" --name "$CLUSTER"

log "ingress-nginx (to prove the /factory path reaches the board through a real ingress)"
kubectl apply -f "https://raw.githubusercontent.com/kubernetes/ingress-nginx/$INGRESS_NGINX/deploy/static/provider/cloud/deploy.yaml" >/dev/null
kubectl -n ingress-nginx rollout status deploy/ingress-nginx-controller --timeout=240s
kubectl -n ingress-nginx wait --for=condition=complete job/ingress-nginx-admission-create --timeout=120s

values() {
  helm_args=(
    --namespace "$NS" --create-namespace
    --set "credentials.anthropic.apiKey=$ANTHROPIC_KEY"
    --set "credentials.git.token=$GIT_TOKEN"
    --set "board.image=$IMG"
    --set "board.git.web=https://gitlab.example.com"
    --set "board.git.token=$GIT_TOKEN"
    --set "board.actAs=ci@example.com"
    --set "board.repoAllow=team/**"
    --set "board.review.model=ci-model"
    --set "omnigent.users[0].email=ci@example.com"
    --set ingress.enabled=true
    --set "ingress.host=$HOST"
    --set ingress.className=nginx
  )
}
values

log "helm install (kit only, no other add-ons)"
helm install omnifleet chart/omnifleet "${helm_args[@]}" --wait --timeout 12m

log "everything is up"
for d in omnigent omnigent-sandbox-gw factory-board; do kubectl -n "$NS" rollout status "deploy/$d" --timeout=120s; done
kubectl -n "$NS" rollout status statefulset/omnigent-postgres --timeout=120s

log "the user's keys landed where they should, and nothing else was shipped"
got=$(kubectl -n factory-sandboxes get secret omnigent-creds -o jsonpath='{.data.ANTHROPIC_API_KEY}' | base64 -d)
[ "$got" = "$ANTHROPIC_KEY" ] || { echo "runner secret does not hold the supplied Anthropic key"; exit 1; }
got=$(kubectl -n factory-sandboxes get secret omnigent-creds -o jsonpath='{.data.GIT_TOKEN}' | base64 -d)
[ "$got" = "$GIT_TOKEN" ] || { echo "runner secret does not hold the supplied Git token"; exit 1; }
kubectl -n factory-sandboxes get ns factory-sandboxes -o jsonpath='{.metadata.labels.pod-security\.kubernetes\.io/enforce}' | grep -qx restricted
kubectl -n factory-sandboxes get resourcequota sandboxes >/dev/null
kubectl -n factory-sandboxes get serviceaccount omnigent-runner -o jsonpath='{.automountServiceAccountToken}' | grep -qx false

log "the board seeded its root token on first start"
ADMIN_TOKEN=$(kubectl -n "$NS" get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d)
[ "${#ADMIN_TOKEN}" -ge 40 ] || { echo "root token missing or short"; exit 1; }

log "the board answers, is guarded, and the factory sees Omnigent"
kubectl -n "$NS" port-forward svc/factory-board 18081:80 >/dev/null 2>&1 &
PF_PID=$!
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:18081/healthz >/dev/null 2>&1 && break; sleep 1; done
curl -fsS http://127.0.0.1:18081/healthz >/dev/null
[ "$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18081/api/issues)" = 401 ]
auth=(-H "Authorization: Bearer $ADMIN_TOKEN")
curl -fsS "${auth[@]}" -X POST http://127.0.0.1:18081/api/issues -d '{"title":"kind smoke","repo":"team/app"}' | grep -q '"key": "FAC-1"'
curl -fsS "${auth[@]}" http://127.0.0.1:18081/api/status | tee /dev/stderr | grep -q '"omnigent": true'
# API-only use: one call creates the ticket and queues its run.
curl -fsS "${auth[@]}" -X POST http://127.0.0.1:18081/api/tasks -d '{"title":"kind task","repo":"team/app"}' | grep -q '"key": "FAC-2"'
curl -fsS "${auth[@]}" http://127.0.0.1:18081/api/tasks/FAC-2 | grep -q '"runs"'
# An agent token cannot be forged and the admin token is not an agent token.
[ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $ADMIN_TOKEN" http://127.0.0.1:18081/api/agent -d '{"action":"start"}')" = 403 ]
kill "$PF_PID"; PF_PID=

log "through the ingress: /factory/... reaches the board, / reaches Omnigent"
kubectl -n ingress-nginx port-forward svc/ingress-nginx-controller 18080:80 >/dev/null 2>&1 &
PF_PID=$!
via=(-H "Host: $HOST")
for _ in $(seq 1 30); do curl -fsS "${via[@]}" http://127.0.0.1:18080/factory/healthz >/dev/null 2>&1 && break; sleep 2; done
curl -fsS "${via[@]}" http://127.0.0.1:18080/factory/healthz >/dev/null
curl -fsS "${via[@]}" http://127.0.0.1:18080/factory/ | grep -qi '<html'
[ "$(curl -s -o /dev/null -w '%{http_code}' "${via[@]}" http://127.0.0.1:18080/factory/api/issues)" = 401 ]
curl -fsS "${via[@]}" "${auth[@]}" http://127.0.0.1:18080/factory/api/issues | grep -q 'FAC-1'
curl -fsS "${via[@]}" "${auth[@]}" http://127.0.0.1:18080/factory/api/status | grep -q '"omnigent": true'
kill "$PF_PID"; PF_PID=

log "upgrade keeps generated secrets"
before=$(kubectl -n "$NS" get secret omnigent-db -o jsonpath='{.data.password}')
helm upgrade omnifleet chart/omnifleet "${helm_args[@]}" --wait --timeout 8m
after=$(kubectl -n "$NS" get secret omnigent-db -o jsonpath='{.data.password}')
[ "$before" = "$after" ] || { echo "database password changed on upgrade"; exit 1; }
kubectl -n "$NS" rollout status deploy/factory-board --timeout=120s
[ "$(kubectl -n "$NS" get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d)" = "$ADMIN_TOKEN" ] \
  || { echo "root token changed on upgrade"; exit 1; }

log "uninstall is clean"
helm uninstall omnifleet -n "$NS" --wait
echo "kind install OK"
