# Configuration

All settings are Helm values; `chart/omnifleet/values.yaml` is the commented reference. The ones you
normally touch:

## Required

| value | meaning |
|---|---|
| `credentials.anthropic.apiKey` **or** `credentials.litellm.apiKey` + `credentials.litellm.baseUrl` | model access for the agents. `anthropic.baseUrl` points Claude Code at a gateway that speaks the Anthropic API (LiteLLM does). `litellm.*` is what opencode uses (OpenAI-compatible) |
| `credentials.git.token`, `credentials.git.username` | the agents' Git token (`oauth2` for GitLab, `x-access-token` for GitHub) |
| `board.image` | the board image you built and pushed |
| `board.actAs` | the email the board acts as in Omnigent (registered automatically) |
| `board.git.web`, `board.git.token`, `board.git.provider` | your Git server, the board's token, `gitlab` or `github` |
| `board.repoAllow` | comma-separated globs of repositories the factory may change (`group/**`). Empty allows nothing |
| `board.review.model` | model that reviews merge requests (when `board.review.enabled`) |

Or bring your own Secrets: `credentials.existingSecret` (runner namespace), `board.existingSecret`
(`BOARD_ADMIN_TOKEN`, `BOARD_GIT_TOKEN`, `BOARD_REVIEW_API_KEY`), `omnigent.auth.oidc.existingSecret`.

## Common options

| value | default | meaning |
|---|---|---|
| `omnigent.auth.mode` | `header` | `header` (your SSO proxy sets the identity header) or `oidc` (Omnigent logs users in) |
| `omnigent.users` | `[]` | extra identities registered in Omnigent (the board's `actAs` always is) |
| `board.repoDeny` | `""` | globs that are never changed; deny wins. Keep shared CI and secrets repositories here |
| `board.review.format` | `anthropic` | `openai` for LiteLLM / OpenAI-compatible endpoints; `baseUrl` and `apiKey` to point elsewhere |
| `board.automerge.enabled` | `false` | merge approved MRs whose CI is green on the exact head |
| `board.deployChecks.*` | off | targets, namespaces and Argo CD gate for post-merge verification |
| `board.limits.*` | 3 / 2 / 1 / 5 / 180 | attempts, parallel runs, runs per repo, cost per run (USD), run timeout (min) |
| `runner.image` | upstream host image | your built runner image |
| `runner.quota.*` | 3 pods, 6 CPU, 9 GiB | everything sandboxes may take in total |
| `egress.internet` / `egress.privateHosts` | `true` / `[]` | what sandboxes may reach besides DNS and the gateway |
| `ingress.*` | off | optional, see [install](install.md#expose-it) |
| `policies.kyverno.enabled` | `false` | admission policies for the sandbox namespace, see [security](security.md#kyverno-policies) |
| `postgres.external.*` | off | use your own Postgres (`DATABASE_URL` in a Secret) |

## Board options

| value | meaning |
|---|---|
| `board.git.reviewer` | user added as reviewer on approved merge requests |
| `board.review.rules` | extra rules for the AI reviewer, free text |
| `board.notify.webhook` | Slack/Teams-style incoming webhook; receives `{"text": "..."}` when a ticket needs a person (secret) |
| `board.postMergeIgnoreJobs` | default-branch jobs whose failure says nothing about the merged code (documentation, mirror jobs) |
| `board.branchPrefix` | prefix of the branches agents create (default `feature/`) |
| `board.extraEnv` | any other `BOARD_*` / `OMNIGENT_*` variable (see `services/board/omnifleet_board/config.py`) |

## API

All under `/api`, `Authorization: Bearer <BOARD_ADMIN_TOKEN>`:

```
GET  /api/status                       POST /api/issues        {title, repo, description, acceptance, type, priority, labels, project}
GET  /api/issues[?status=&project=]    GET  /api/issues/KEY    PATCH /api/issues/KEY {status, title, ...}
POST /api/issues/KEY/comments {body}   POST /api/issues/KEY/build {feedback?}
POST /api/agent                        (agents only, per-run token; exposed to sandboxes as /board)
```
