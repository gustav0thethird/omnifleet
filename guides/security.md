# Security notes

The factory runs code written by an AI agent, from prompts that include repository content, with credentials
that can push to your Git server. Treat every sandbox as hostile and keep each credential small, scoped and
short-lived. This page says what the kit does, what it leaves to you, and what it cannot do.

## Sandboxing

Every agent run is its own pod in a separate namespace (`runner.namespace`, default `factory-sandboxes`):

| control | how |
|---|---|
| one pod per run, deleted with its session | Omnigent managed sandbox (Kubernetes Job); the reaper CronJob deletes any Job nothing ended (`runner.reaper`) |
| Pod Security `restricted` | namespace labels `enforce`, `warn`, `audit`: non-root, no privilege escalation, capabilities dropped, seccomp `RuntimeDefault`, no host namespaces or paths |
| no Kubernetes API access | the runner ServiceAccount has `automountServiceAccountToken: false`; the server's Role is limited to Jobs, Pods, per-launch Secrets and events **in the sandbox namespace only** (no cluster-wide role anywhere in the chart) |
| bounded resources | pod `requests/limits`, `ephemeral-storage`, and a namespace `ResourceQuota` (`runner.quota`) |
| nothing can connect in | `NetworkPolicy` on the namespace denies all ingress |
| limited egress | DNS, the sandbox gateway, your private Git hosts (`egress.privateHosts`), and the internet **except** private and link-local ranges (`egress.exceptCidrs`: cloud metadata `169.254.0.0/16`, other pods and nodes) |
| runners cannot pose as users | they reach the server only through the gateway, which drops the identity header, and authenticate with a per-launch token delivered in a per-Job Secret |

`NetworkPolicy` is only enforced if your CNI enforces it. k3s (kube-router) and RKE2 (Canal) do; check yours
(`kubectl get pods -A | grep -E 'calico|canal|cilium|kube-router'`). Without enforcement the egress and ingress rules are decoration.

**What this does not stop:** an agent can read what it has cloned and send it anywhere the internet allows. If that matters,
set `egress.internet: false`, list your Git host, package mirrors and model endpoint in `egress.privateHosts`, and give agents
access only to repositories they need. Prompt injection (instructions hidden in an issue, README or dependency) is
possible; the controls above limit the damage, the review and CI catch some of it, a person merging catches the rest.
Do not give the agents' token access to repositories that hold secrets.

## Kyverno policies

Optional admission policies on top of Pod Security Admission (`policies.kyverno.enabled`):

| policy / rule | rejects |
|---|---|
| `factory-sandbox-hardening` / `no-privileged-or-host` | host network/PID/IPC, `hostPath` volumes, privileged containers (also init containers) |
| `run-as-non-root` | pods that are not non-root (pod-level or every container) |
| `no-escalation-drop-all` | containers that allow privilege escalation or do not drop `ALL` capabilities |
| `default-no-service-account-token` (mutate) | sets `automountServiceAccountToken: false` on sandbox pods that do not say |
| `no-service-account-token` | a pod with `automountServiceAccountToken` other than `false`, or a projected ServiceAccount token volume |
| `resource-limits` | containers without CPU and memory limits |
| `factory-pinned-images` | images (containers, init and ephemeral) without an explicit tag or digest on the last path segment (a registry port like `registry:5000/repo` is not a tag), or tagged `latest`, in the sandbox and kit namespaces |

```bash
helm repo add kyverno https://kyverno.github.io/kyverno && helm install kyverno kyverno/kyverno -n kyverno --create-namespace
helm upgrade omnifleet chart/omnifleet -n factory -f my-values.yaml --set policies.kyverno.enabled=true   # Audit by default
kubectl get policyreport -A        # read what would have been blocked; then:
helm upgrade ... --set policies.kyverno.validationFailureAction=Enforce
```

The policies are tested in CI with the Kyverno CLI against sample pods (`ci/policy-test.sh`). Run them in `Audit` against your
Omnigent version before `Enforce`: a rule your sandbox pods trip would stop sessions from starting.

## Tokens and credentials

Nothing in the kit is a credential of ours. You supply and own each one:

| credential | used by | recommendation |
|---|---|---|
| agents' Git token (`credentials.git.token`) | every sandbox | the least you can: GitLab group/project access token, **Developer** role (cannot push to protected branches), scopes `api` + `write_repository`, **an expiry of 30 days or less**; GitHub fine-grained token or a GitHub App installation token limited to the chosen repositories, `contents:write` + `pull_requests:write`. Never an admin or personal token |
| board's Git token (`board.git.token`) | the board only, never in a sandbox | can open/merge MRs and read pipelines, so keep it separate from the agents' token. Not needed to push |
| model key (`credentials.anthropic.apiKey` / `litellm`) | sandboxes (and the review, unless `board.review.apiKey` is set) | a key made for the factory, with a **spend limit** (Anthropic workspace limit; LiteLLM virtual key with `max_budget` and `duration`). Never an employee's subscription token; the kit does not use one |
| board root token | you / automation | seeded once by the board (`board.rootToken.mode: generate`) or ESO, or yours; never in values. Rotate by deleting the Secret and restarting the board |
| per-run agent token | one sandbox, one ticket | random, shown to the agent once in its prompt, stored hashed, valid only while the run is live, and it can only comment on, start, finish or block **its own** ticket |
| Omnigent API bearer (oidc mode) | the board | HS256, 5-minute lifetime, minted per call |

**Short-lived Git tokens.** Sandboxes read their credentials Secret when the pod starts (`envFrom`), so rotating the Secret
affects every *new* sandbox. For tokens that expire in an hour (GitHub App installation tokens), keep `credentials.existingSecret`
in the sandbox namespace and refresh it from a small CronJob or External Secrets; set `runner.reaper.maxAgeS` and `runner.keepWarmS`
below the token lifetime so no sandbox outlives its token. The kit does not ship a refresher because it depends on your identity provider.

**Secrets at rest.** The chart creates Kubernetes Secrets (or uses yours). Turn on etcd encryption
(k3s `--secrets-encryption`, RKE2 `secrets-encryption: true`) and keep your values file out of Git.

## Access to the board and Omnigent

- `header` mode trusts an identity header set by **your** proxy. The proxy must strip client-supplied copies. The NetworkPolicy
  only admits the gateway, the board, your ingress controller (if enabled) and `apiClients`; port-forward bypasses
  NetworkPolicy by design, which is fine for an operator with cluster access and wrong for anyone else.
- The board's API needs its admin token even behind your proxy. The one endpoint reachable from sandboxes (`/board` via the gateway)
  accepts only run tokens and a `POST` of at most 64 KiB.
- `oidc` mode makes Omnigent do the login (HTTPS required). Omnigent's built-in username/password mode is deliberately not offered: upstream documents it as incompatible with managed sandboxes.

## Human control

- A person merges by default. Auto-merge is opt-in, per installation, and then only merges the exact commit CI and the review saw,
  for repositories matching `board.repoAllow` and not `board.repoDeny`, one merge at a time per repository.
- A review that could not run is labelled `review-skipped` and never counts as an approval.
- After a bad merge nothing is reverted automatically: the ticket is reopened, blocked, with a proposal.
- Keep shared CI templates, infrastructure and secrets repositories on `board.repoDeny`.

## Reporting

Report vulnerabilities in Omnifleet privately through GitHub's "Report a vulnerability" button on the repository's Security tab, not in a public issue. Vulnerabilities in Omnigent
go to its maintainers: <https://github.com/omnigent-ai/omnigent/security>.
