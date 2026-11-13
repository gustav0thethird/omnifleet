# Architecture

```
                         namespace factory                                   namespace factory-sandboxes
 you ─▶ [ingress+SSO] ─▶ ┌──────────────┐  API (identity header / signed bearer)   ┌────────────────────────┐
                         │ factory-board│ ───────────────────────────────────────▶ │  runner pod (per run)  │
 port-forward ─────────▶ │  SQLite      │                                          │  Claude Code/opencode  │
                         └──────┬───────┘                                          │  PSS restricted        │
                                │ Git API (your token)                             │  no k8s API token      │
                                ▼                                                  └──────────┬─────────────┘
                          GitLab / GitHub ◀─── git push, merge request ───────────────────────┤
                                ▲                                                             │ dial back
                         ┌──────┴────────┐        ┌──────────┐      ┌───────────────┐        ▼
                         │ Omnigent      │◀───────│ gateway  │◀─────│ NetworkPolicy │   (only the gateway is reachable;
                         │ server+Postgres│ strips │ (nginx)  │      └───────────────┘    it drops identity headers and
                         └───────────────┘ headers └──────────┘                           exposes one path, /board)
```

## Components

| component | what it does | notes |
|---|---|---|
| **Omnigent server** | runs agent sessions; creates one Kubernetes Job (one pod) per managed-sandbox session | upstream, unmodified, pinned (`Chart.yaml` `appVersion`) |
| **Postgres** | Omnigent's database | bundled StatefulSet, or your own (`postgres.external`) |
| **Sandbox gateway** | the only address runners can reach; forwards to the server after dropping every identity header, and forwards `POST /board` to the board | stops code in a sandbox from posing as a user |
| **Sandbox namespace** | runner pods, per-launch token Secrets, the credentials Secret | Pod Security `restricted`, ResourceQuota, default-deny-ish egress, no ServiceAccount token |
| **Reaper** | CronJob that deletes sandbox Jobs nothing ended | upstream caps a Job at 7 days and `keep_warm_s` only stops the runner process |
| **factory-board** | board + factory loop | below |

## The factory loop

Each run is one attempt at one ticket on one branch. State changes only in `reconcile()`, every
`board.pollSeconds`:

```
queued ─claim─▶ claimed ─Omnigent task created─▶ running ─MR found + agent done─▶ reviewing ─▶ succeeded (ticket: in review)
   ▲                                                │                                  │
   └──── retry with backoff / infra retry ──────────┴──────────── changes requested ───┘ (next attempt, same branch, with the feedback)
```

- **Duplicates are impossible:** a unique index allows one live run per ticket; Omnigent tasks are named
  `factory:<runId>`, so a crash between "created in Omnigent" and "saved here" adopts the task, never re-creates it.
- **Infrastructure is not the agent's fault:** a sandbox that never started (no pod, quota, Omnigent down) is retried
  with back-off (2, 5, 10, 20 min) without using an attempt, up to `BOARD_MAX_INFRA_RETRIES`, then the ticket is blocked.
- **Attempts:** `board.limits.maxAttempts` per ticket, including review rounds. Then the ticket is blocked for a person.
- **Limits:** `maxRunning` sandboxes at once, `perRepo` agents in one repository, `maxCostUsd` per run (Omnigent enforces it), `runTimeoutMinutes`.
- **Agents report in** with `POST /board` using a per-run token (stored hashed; it only opens its own ticket and only while the run is live).
- **Review:** once CI on the *current head* has finished, the diff and the ticket go to your review model. Verdicts:
  `approve`, `changes` (the run is retried with the problems as feedback), or `unreviewed` (no model, no key, no usable answer:
  labelled `review-skipped` and handed over as CI-only; **never counted as an approval**).
- **Merge:** a person merges, or, with `board.automerge.enabled`, the factory merges the exact sha CI and the review saw, one merge at a time per repository, after bringing the branch up to date, and only for repositories matching `repoAllow` and not `repoDeny`.
- **After the merge:** the default-branch pipeline is watched (jobs listed in `BOARD_POST_MERGE_IGNORE_JOBS` are ignored), then
  the deploy check below. A failure reopens the ticket, blocked, with a proposal to revert (never reverted automatically).

## Deploy checks

For repositories listed in `board.deployChecks.targets`, after the pipeline is green the board verifies, read-only:

1. (Argo CD, optional) the application is `Synced` + `Healthy` at a revision containing the merge,
2. the Deployment runs an image containing the merge (tag = commit sha, or a later build that includes it), and its rollout is complete with all replicas ready,
3. the smoke URL answers 2xx.

The chart grants the board `get/list` on deployments, replicasets, pods and events **only in the namespaces you list**
(`board.deployChecks.readNamespaces`), plus Argo applications if enabled.

## What the board service covers

Included: board (projects, keys like `FAC-12`, epics/stories/tasks/bugs, one workflow, history, comments), factory runs,
AI review, opt-in auto-merge (GitLab and GitHub), post-merge pipeline watch, deploy checks, a generic notification webhook
(`BOARD_NOTIFY_WEBHOOK`, JSON `{"text": ...}`), a single-file UI and a REST API.

Not included (documented subset): planning from a conversation (idea → epic → tasks), ticket links and dependencies,
multi-harness budget routing and usage-limit fallback, chat/voice front-ends, analytics and "lessons learned" memory.
Create tickets in the UI or API; the Omnigent UI remains available for interactive sessions.

## Git providers

| | GitLab | GitHub |
|---|---|---|
| find the MR/PR by branch | merge requests API | pulls API |
| CI status | head pipeline | check runs + commit statuses |
| keep up to date | rebase | `update-branch` (merges the base in) |
| merge | `PUT .../merge` with `sha` | `PUT .../merge` with `sha`, squash |
| after-merge cleanup | removes source branch | enable "delete head branches" in the repository |

Self-managed instances: set `board.git.web` (and `board.git.api` if it is not the default path).
