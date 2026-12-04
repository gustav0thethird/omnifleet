#!/bin/sh
# Lint and render the chart with the option combinations that change what gets produced, and
# validate every render against the Kubernetes schemas. Also checks the chart refuses to render
# without your own keys.
set -eu
cd "$(dirname "$0")/.."
C=chart/omnifleet
BASE="--set credentials.anthropic.apiKey=k --set credentials.git.token=t --set board.image=registry.example.com/omnifleet-board:1
 --set board.git.web=https://gitlab.example.com --set board.git.token=t --set board.actAs=a@example.com --set board.repoAllow=team/**
 --set board.review.model=m"
render() { name=$1; shift; echo "== $name"; helm lint $C $BASE "$@" >/dev/null; helm template omnifleet $C -n factory $BASE "$@" > "rendered-$name.yaml"
  kubeconform -summary -strict -ignore-missing-schemas "rendered-$name.yaml"; }

render default
render github --set board.git.provider=github --set board.git.web=https://github.com
render litellm --set credentials.anthropic.apiKey= --set credentials.litellm.apiKey=k --set credentials.litellm.baseUrl=https://llm.example.com/v1 --set board.review.format=openai
render oidc --set omnigent.auth.mode=oidc --set omnigent.auth.oidc.issuer=https://idp.example.com --set omnigent.auth.oidc.clientId=a --set omnigent.auth.oidc.clientSecret=b --set omnigent.auth.oidc.redirectUri=https://x.example.com/auth/callback
render ingress --set ingress.enabled=true --set ingress.host=factory.example.com --set ingress.className=nginx --set ingress.tls.enabled=true
render policies --set policies.kyverno.enabled=true
render external-db --set postgres.external.enabled=true --set postgres.external.existingSecret=my-db
render deploy-checks --set 'board.deployChecks.readNamespaces={app}' --set board.deployChecks.argo.enabled=true --set board.automerge.enabled=true
render no-board --set board.enabled=false
render eso --set generatedSecrets=externalSecret --set board.rootToken.mode=externalSecret
render api-only --set board.ui.enabled=false --set apiIngress.enabled=true --set apiIngress.host=factory-api.example.com --set 'board.apiClients[0].namespace=ci' --set 'board.apiClients[0].podLabels.app=runner'
render root-existing --set board.rootToken.mode=existing --set board.rootToken.secretName=my-root
render egress-in-cluster --set-json 'egress.inCluster=[{"namespace":"llm","podLabels":{"app":"proxy"},"ports":[4000]}]'
render opencode-injected --set board.defaultHarness=opencode --set-json 'runner.opencode.config={"model":"router/big","provider":{"router":{"npm":"@ai-sdk/openai-compatible","options":{"baseURL":"https://router.example.com/v1","apiKey":"{env:ROUTER_KEY}"},"models":{"big":{"tool_call":true}}}}}'
render opencode --set credentials.litellm.apiKey=k --set credentials.litellm.baseUrl=https://llm.example.com/v1 --set credentials.litellm.model=m --set board.defaultHarness=opencode

echo "== refuses to render without the user's keys"
if helm template omnifleet $C -n factory >/dev/null 2>&1; then echo "chart rendered without credentials" >&2; exit 1; fi
if helm template omnifleet $C -n factory --set credentials.anthropic.apiKey=k --set credentials.git.token=t --set board.image=x >/dev/null 2>&1; then echo "chart rendered without board settings" >&2; exit 1; fi
# shellcheck disable=SC2086
if helm template omnifleet $C -n factory $BASE --set board.defaultHarness=opencode >/dev/null 2>&1; then echo "chart rendered opencode as default without a LiteLLM model" >&2; exit 1; fi
# shellcheck disable=SC2086
if helm template omnifleet $C -n factory $BASE --set board.rootToken.mode=bogus >/dev/null 2>&1; then echo "chart rendered an unknown rootToken.mode" >&2; exit 1; fi
echo "chart matrix OK"
