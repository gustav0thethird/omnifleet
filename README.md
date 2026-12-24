# Omnifleet

> **A fleet of [Omnigent](https://github.com/omnigent-ai/omnigent) coding agents on your own Kubernetes cluster.**
> Tickets in, merge requests out. Every agent in its own locked-down pod, on your keys, against your Git server.
> A person merges by default; nothing is ever reverted or force-pushed behind your back.

<p align="center">
  <a href="https://github.com/gustav0thethird/omnifleet/actions/workflows/ci.yml">
    <img src="https://github.com/gustav0thethird/omnifleet/actions/workflows/ci.yml/badge.svg" alt="CI">
  </a>
  <a href="https://github.com/gustav0thethird/omnifleet/releases">
    <img src="https://img.shields.io/github/v/release/gustav0thethird/omnifleet" alt="Latest release">
  </a>
  <a href="https://github.com/gustav0thethird/omnifleet/pkgs/container/omnifleet-board">
    <img src="https://img.shields.io/badge/container-ghcr.io-blue" alt="GHCR">
  </a>
  <img src="https://img.shields.io/badge/kubernetes-1.27%2B-blue" alt="Kubernetes 1.27+">
  <img src="https://img.shields.io/badge/omnigent-v0.20.0-blue" alt="Omnigent v0.20.0">
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License">
  </a>
</p>

Omnifleet is a Helm chart and a small service that turn Omnigent into a software factory. You write a
ticket on a board. The board starts an Omnigent session; Omnigent runs Claude Code or opencode in a
throwaway sandbox pod; the agent works on a branch and opens a merge request. CI runs, an AI reviewer
checks the diff against the ticket, and a person merges (or, if you opt in, the factory merges the exact
commit CI and the reviewer saw). After the merge the factory watches the default-branch pipeline and the
rollout, and reopens the ticket if either breaks.

Everything is yours: the cluster, the model keys (Anthropic or any LiteLLM endpoint), the Git server
(GitLab or GitHub), the registry. Nothing in the chart belongs to anyone else: no keys, no hostnames,
no subscription tokens.

---

> **Pre-1.0.** Releases are versioned and the chart is tested on every change (render matrix, policy
> tests, a full install on kind), but values and the board API may still change between minor versions.
> Read the release notes before upgrading.

---

## Contents

- [Why Omnifleet](#why-omnifleet)
- [How it works](#how-it-works)
- [Architecture](#architecture)
- [End-to-end flow](#end-to-end-flow)
- [Object sequence](#object-sequence)
- [Components](#components)
- [What does what, and where](#what-does-what-and-where)
- [The factory loop](#the-factory-loop)
- [Ticket workflow](#ticket-workflow)
- [Data model](#data-model)
- [What an agent sees](#what-an-agent-sees)
- [Agents: Claude Code and opencode](#agents-claude-code-and-opencode)
- [Driving it from another agent (MCP)](#driving-it-from-another-agent-mcp)
- [Concepts](#concepts)
- [Quick start](#quick-start)
- [Installing on a real cluster](#installing-on-a-real-cluster)
- [Configuration](#configuration)
  - [Required values](#required-values)
  - [Common values](#common-values)
  - [Board values](#board-values)
  - [Board environment variables](#board-environment-variables)
- [Root token](#root-token)
- [Board API reference](#board-api-reference)
- [Using it without the board UI](#using-it-without-the-board-ui)
- [Board UI](#board-ui)
- [AI review](#ai-review)
- [Auto-merge](#auto-merge)
- [After the merge: pipeline watch and deploy checks](#after-the-merge-pipeline-watch-and-deploy-checks)
- [Decision trees](#decision-trees)
- [Notifications](#notifications)
- [Git providers](#git-providers)
- [Security model](#security-model)
- [Kyverno policies](#kyverno-policies)
- [Credentials](#credentials)
- [Operations](#operations)
- [Troubleshooting](#troubleshooting)
- [Development and testing](#development-and-testing)
- [CI, releases and mirroring](#ci-releases-and-mirroring)
- [Project structure](#project-structure)
- [What Omnifleet does not do](#what-omnifleet-does-not-do)
- [Licence and attribution](#licence-and-attribution)

---

## Why Omnifleet

Coding agents are good at well-scoped tickets and bad at being trusted with a laptop. Running them
yourself usually means one of two things: an agent on a developer's machine with that developer's
credentials, or a hosted service that holds your code and your keys. Omnifleet is the third option:

- **Your infrastructure.** Any conformant Kubernetes (k3s, RKE2, kind, managed). Your Git server, your
  model endpoint, your registry. Works air-gapped from the internet if you point egress at your own mirrors.
- **One pod per run, nothing shared.** Each attempt at a ticket is a fresh pod in a separate namespace
  with Pod Security `restricted`, no Kubernetes API token, a resource quota and a network policy. The pod
  is deleted when the session ends, and a reaper deletes anything that was not.
- **Small, scoped credentials.** The agents get a Git token that cannot push to protected branches and a
  model key with a spend limit. The board has its own Git token that never enters a sandbox.
- **People stay in charge.** A person merges by default. A review that could not run never counts as
  an approval. After a bad merge the ticket is reopened with a revert proposal; nothing is reverted
  automatically.
- **No black box.** The board is under 2,000 lines of standard-library Python with one SQLite file. The chart
  deploys upstream Omnigent unmodified. Read it all in an afternoon.

## How it works

```mermaid
flowchart LR
    T["Ticket<br/>UI, API or MCP"] --> B["Board<br/>queues a run"]
    B --> O["Omnigent session"]
    O --> S["Sandbox pod<br/>Claude Code or opencode"]
    S --> MR["Branch and<br/>merge request"]
    MR --> R["CI and<br/>AI review"]
    R -->|approved| M{"Merge"}
    R -->|"changes requested"| B
    M -->|"a person, or auto-merge"| D["Default-branch CI"]
    D --> K["Deploy check"]
    K -->|"broken: reopen, propose revert"| T
```

1. You create a ticket (UI or API) with a repository, a description and acceptance criteria, and press **Build**.
2. The board queues a **run**: one attempt at one ticket on one branch.
3. The board asks Omnigent for a session (`execution_target: managed_sandbox`, a cost cap, a timeout).
   Omnigent creates a Kubernetes Job in the sandbox namespace; the runner starts Claude Code or opencode.
4. The agent clones the repository, works on `feature/<KEY>-...`, runs the repository's own checks, pushes
   and opens a merge request. It reports progress to the board as it goes (*started*, comments, questions,
   *done* with the MR link, or *blocked*).
5. Once CI on the MR's current head has finished, the board sends the diff and the ticket to your review
   model. *Changes requested* starts the next attempt on the same branch with the problems as feedback.
6. *Approved* moves the ticket to **in review**. A person merges, or the factory does if auto-merge is on.
7. After the merge the board watches the default-branch pipeline and, if configured, the rollout. A failure
   reopens the ticket, blocked, with a proposal to revert.

## Architecture

```mermaid
flowchart TB
    you(["You"]) --> ing["Ingress and SSO<br/>or kubectl port-forward"]

    subgraph F["namespace factory: long-lived, you name it"]
        ing --> board["factory-board<br/>board, factory loop, UI, API<br/>SQLite, one replica"]
        board -->|"identity header or<br/>signed 5-minute bearer"| srv["Omnigent server<br/>upstream, unmodified"]
        srv --- pg[("Postgres")]
        gw["Sandbox gateway<br/>nginx: drops identity headers,<br/>exposes the Omnigent API and POST /board"]
        gw -->|"headers stripped"| srv
        gw -->|"POST /board only"| board
        reaper["Reaper CronJob<br/>deletes leaked sandbox Jobs"]
    end

    subgraph SB["namespace factory-sandboxes: Pod Security restricted, ResourceQuota, NetworkPolicy"]
        pod["Runner pod, one per run<br/>Claude Code or opencode<br/>no Kubernetes API token<br/>nothing connects in"]
    end

    srv -->|"creates a Job per session"| pod
    pod -->|"dials back: the only cluster address it can reach"| gw
    reaper -.-> pod

    board -->|"Git API, board token"| git[("GitLab or GitHub")]
    pod -->|"clone, push, open MR<br/>agents' token"| git
    pod -->|"model key with a spend limit"| llm["Model endpoint<br/>Anthropic or LiteLLM"]
    board -->|"review request"| llm
    board -.->|"read-only deploy checks"| kube[("Kubernetes API and Argo CD<br/>only in the namespaces you list")]
```

Two namespaces. `factory` (yours to name) holds everything long-lived: the Omnigent server and its
Postgres, the sandbox gateway, the board. `factory-sandboxes` holds only runner pods, their per-launch
token Secrets and the credentials Secret, under Pod Security `restricted`, a `ResourceQuota` and a
`NetworkPolicy`. Runners never talk to the Omnigent server directly: they dial back through the gateway,
which strips every identity header so code in a sandbox cannot pose as a user.

More detail: [guides/architecture.md](guides/architecture.md).

## End-to-end flow

One ticket from idea to verified deploy, by who does each step. Dotted lines are the paths that need a person.

```mermaid
flowchart TD
    subgraph PERSON["Person"]
        p1["Write the ticket<br/>repo, description, acceptance criteria"]
        p2["Answer a question,<br/>or request changes"]
        p3["Merge the MR<br/>(skipped when auto-merge is on)"]
        p4["Decide: fix forward or revert"]
    end

    subgraph BOARD["Board (factory loop, every board.pollSeconds)"]
        b1["Queue a run"]
        b2["Start the run<br/>maxRunning and perRepo limits"]
        b3["Wait for CI on the<br/>current head, then AI review"]
        b4["Auto-merge gate<br/>(only if enabled)"]
        b5["Watch the default-branch<br/>pipeline"]
        b6["Deploy check<br/>(only for configured repos)"]
        b7["Ticket done and verified"]
    end

    subgraph CLUSTER["Cluster: sandbox namespace"]
        c1["Omnigent creates a Job<br/>and one pod"]
        c2["Agent clones, works on a branch,<br/>runs the repository's checks"]
    end

    subgraph GIT["Git server"]
        g1["Branch and merge request"]
        g2["CI on the merge request"]
        g3["Merged into the default branch"]
        g4["CI on the default branch"]
    end

    p1 --> b1 --> b2 --> c1 --> c2 --> g1 --> g2 --> b3
    b3 -->|approved| p3
    b3 -->|approved| b4
    b3 -->|"changes requested or CI failed:<br/>next attempt, same branch"| b1
    p3 --> g3
    b4 -->|"merges the exact sha CI and the review saw"| g3
    g3 --> b5 --> g4 --> b6 --> b7
    c2 -.->|"question, or blocked"| p2
    p2 -.-> b1
    b5 -.->|"default branch broken"| p4
    b6 -.->|"deploy failed"| p4
```

## Object sequence

The same flow as messages between the objects involved. Everything the sandbox says to the board goes
through the gateway; the board is the only thing that writes to SQLite.

```mermaid
sequenceDiagram
    autonumber
    actor P as Person
    participant B as Board (API and factory loop)
    participant DB as SQLite
    participant O as Omnigent server
    participant GW as Sandbox gateway
    participant R as Runner pod (agent)
    participant G as Git server
    participant M as Review model
    participant K as Cluster (read-only)

    P->>B: create ticket, press Build
    B->>DB: insert run (queued)
    Note over B: reconcile() runs every board.pollSeconds
    B->>DB: claim run, store the hashed run token
    B->>O: create task factory:RUN_ID (prompt, cost cap, timeout)
    O->>R: create a Kubernetes Job, start Claude Code or opencode
    R->>GW: POST /board action start (run token)
    GW->>B: forward POST /board
    R->>G: clone, push feature branch, open merge request (agents' token)
    R->>GW: POST /board action done with the MR link
    GW->>B: forward POST /board
    B->>O: end the session, the slot is free
    loop until CI has finished on the current head
        B->>G: find the MR, read its pipeline
    end
    B->>G: fetch the diff
    B->>M: ticket, diff and review rules
    M-->>B: verdict JSON (approve, changes or unreviewed)
    alt approve
        B->>DB: ticket to in review, run succeeded
        B-->>P: webhook: ready for review
        P->>G: merge (or the board merges the pinned sha)
    else changes requested
        B->>DB: queue the next attempt with the feedback
        Note over B,R: same branch, a new sandbox
    end
    loop after the merge
        B->>G: default-branch pipeline for the merge commit
    end
    B->>K: deployment image, rollout and smoke URL
    alt deploy or pipeline failed
        B->>DB: reopen ticket, blocked
        B-->>P: webhook with a revert proposal
    else healthy
        B->>DB: post_merge deployed
    end
```

## Components

| component | what it does | notes |
|---|---|---|
| **Omnigent server** | runs agent sessions; one Kubernetes Job (one pod) per managed-sandbox session | upstream, unmodified, pinned (`Chart.yaml` `appVersion`) |
| **Postgres** | Omnigent's database | bundled StatefulSet (`postgres:16.6-alpine`), or your own (`postgres.external`) |
| **Sandbox gateway** | the only address runners can reach; forwards to the server after dropping identity headers; forwards `POST /board` to the board | `nginx-unprivileged` |
| **Sandbox namespace** | runner pods, per-launch Secrets, the credentials Secret | PSS `restricted`, `ResourceQuota`, network policy, no ServiceAccount token |
| **Reaper** | CronJob that deletes sandbox Jobs nothing ended | upstream caps a Job at 7 days; the reaper removes orphans and anything older than `runner.reaper.maxAgeS` |
| **Runner image** | upstream Omnigent host image + opencode + house rules + a native build toolchain | optional; the upstream host image works unmodified |
| **factory-board** | the board, the factory loop, the AI review, auto-merge, deploy checks, a single-file UI and a REST API | Python standard library only; SQLite on a `ReadWriteOnce` volume; always one replica |
| **Kyverno policies** | optional admission policies on top of Pod Security | `policies.kyverno.enabled` |
| **Ingress** | optional: `/` is Omnigent, `/factory/` is the board | off by default; put your SSO in front |

## What does what, and where

### Responsibilities

| concern | owned by | runs in | lives in the repo |
|---|---|---|---|
| tickets, comments, history, the UI, the REST API and MCP | factory-board | `factory` namespace | `services/board/omnifleet_board/` (`server.py`, `mcp.py`, `store.py`, `ui.html`) |
| deciding what happens next: queue, limits, retries, hand-offs | the factory loop in the board | `factory` | `factory.py` (`reconcile()`) |
| agent sessions and one pod per session | Omnigent server | `factory` | upstream image, deployed by `chart/omnifleet/templates/` |
| running the agent against your repository | runner pod (Claude Code or opencode) | `factory-sandboxes` | `images/runner/` |
| being the only door out of a sandbox | sandbox gateway | `factory` | `chart/omnifleet/templates/` |
| containing a hostile sandbox | Pod Security, `ResourceQuota`, `NetworkPolicy`, optional Kyverno | `factory-sandboxes` | `chart/omnifleet/templates/`, `ci/policy-test.sh` |
| removing leaked sandbox Jobs | reaper CronJob | `factory` | `chart/omnifleet/files/reaper.py` |
| reviewing the diff | your review model, called by the board | your endpoint | `review.py` |
| merging | a person, or the board with its own Git token | your Git server | `automerge.py`, `providers.py` |
| verifying after the merge | the board, read-only | the namespaces you list | `deploycheck.py` |
| releases and the GitHub mirror | CI | GitLab CI and GitHub Actions | `.gitlab-ci.yml`, `.github/workflows/` |

### Who can reach what

| from | to | how |
|---|---|---|
| you | board | ingress with your SSO, or `kubectl port-forward`; the root token for the API |
| board | Omnigent server | identity header, or a signed 5-minute bearer in `oidc` mode |
| board | Git server | the **board's** token: opens and merges MRs, reads pipelines. It never enters a sandbox |
| board | Kubernetes | `get` and `list` on deployments, replicasets, pods and events in the namespaces you list, and Argo CD applications if enabled |
| Omnigent server | Kubernetes | a Role in the sandbox namespace only: Jobs, pods, per-launch Secrets, events |
| runner pod | Omnigent server | only through the gateway, with a per-launch token |
| runner pod | board | exactly one path, `POST /board`, accepted only with a live run token that opens only its own ticket |
| runner pod | Git server | the **agents'** token, Developer level: it cannot push to protected branches and cannot merge |
| runner pod | model endpoint | a key with a spend limit |
| runner pod | everything else | denied: no ingress, no Kubernetes API token, no private or link-local ranges, internet only if `egress.internet` allows it |

### Where a ticket is, and who is acting on it

| ticket state | who is acting | where the work is |
|---|---|---|
| backlog, todo | nobody | the board's SQLite |
| in progress, run queued | the board | waiting for a free slot (`maxRunning`, `perRepo`) |
| in progress, run running | the agent | a runner pod in `factory-sandboxes` |
| in progress, run reviewing | the board and CI | the Git server and your review model |
| in review | a person, or auto-merge | the Git server |
| done, post-merge pending | the board | the default-branch pipeline, then the deploy check |
| blocked (a flag on any state) | a person | the ticket's comments say why |

## The factory loop

State changes only in the board's `reconcile()`, every `board.pollSeconds` (default 60).

```mermaid
stateDiagram-v2
    [*] --> queued: Build
    queued --> claimed: a slot is free
    claimed --> running: Omnigent task created
    claimed --> running: stale claim, existing task adopted
    claimed --> queued: stale claim with no task, or the launch failed (infra retry)
    running --> reviewing: MR open and the agent is done
    running --> queued: sandbox never started (infra retry with back-off)
    running --> failed: agent failed, said blocked, or ran out of time
    reviewing --> succeeded: approved (ticket moves to in review), or merged
    reviewing --> failed: changes requested, or CI failed
    reviewing --> cancelled: MR closed without merging
    failed --> queued: new attempt on the same branch, with the feedback
    failed --> [*]: out of attempts, ticket blocked
    succeeded --> [*]
    cancelled --> [*]
```

| guarantee | how |
|---|---|
| **one live run per ticket** | a unique index (`one_live_run`) on runs in `queued`, `claimed`, `running`, `reviewing` |
| **no duplicate sessions after a crash** | Omnigent tasks are named `factory:<runId>`; a crash between "created in Omnigent" and "saved here" adopts the existing task |
| **infrastructure is not the agent's fault** | a sandbox that never started (no pod, quota, Omnigent down) is retried with back-off (2, 5, 10, 20 min) without using an attempt, up to `BOARD_MAX_INFRA_RETRIES` (6), then the ticket is blocked |
| **bounded attempts** | `board.limits.maxAttempts` (3) per ticket, review rounds included; then the ticket is blocked for a person |
| **bounded concurrency and cost** | `maxRunning` (2) sandboxes at once, `perRepo` (1) agent per repository, `maxCostUsd` (5) per run enforced by Omnigent, `runTimeoutMinutes` (180) |
| **stale claims recover** | a run claimed but not started within `BOARD_CLAIM_STALE_MS` (2 min) adopts its Omnigent task if one exists, otherwise goes back to the queue; if Omnigent is unreachable nothing is guessed |

## Ticket workflow

Statuses: `backlog`, `todo`, `in_progress`, `in_review`, `done`, `cancelled`. Types: `epic`, `story`,
`task`, `bug`. Priorities: `highest` to `lowest`. Keys are per project (`FAC-12`).

| from | allowed moves |
|---|---|
| `backlog` | `todo`, `in_progress`, `cancelled` |
| `todo` | `backlog`, `in_progress`, `cancelled` |
| `in_progress` | `todo`, `in_review`, `cancelled` |
| `in_review` | `in_progress`, `done`, `cancelled` |
| `done` | `todo`, `in_progress` (reopen) |
| `cancelled` | `backlog`, `todo` |

```mermaid
stateDiagram-v2
    [*] --> backlog
    [*] --> todo
    backlog --> todo
    backlog --> in_progress
    backlog --> cancelled
    todo --> backlog
    todo --> in_progress
    todo --> cancelled
    in_progress --> todo
    in_progress --> in_review: review approved
    in_progress --> cancelled
    in_review --> in_progress: changes requested
    in_review --> done: merged
    in_review --> cancelled
    done --> todo: reopened
    done --> in_progress: reopened
    cancelled --> backlog
    cancelled --> todo
```

`blocked` is a flag, not a status: the factory sets it when it needs a person (attempts used up, infra
retries used up, a question from the agent, a failed post-merge check) and clears it when you build again.

## Data model

One SQLite file (`/data/board.db`):

| table | holds |
|---|---|
| `projects` | key, name, next issue number |
| `issues` | key, type, title, description, acceptance, status, blocked, priority, assignee, reporter, labels, parent, repo, branch, harness, MR URL, resolution, merge sha, post-merge state, timestamps |
| `comments` | per-issue comments from people, agents and the factory |
| `history` | every field change with actor and time |
| `runs` | one row per attempt: status, Omnigent task and conversation, hashed agent token, feedback, base sha, agent started/done, review verdict, error, infra retries, back-off, timestamps |
| `kv` | small factory state (cursors, flags) |

```mermaid
erDiagram
    projects ||--o{ issues : "issue keys, e.g. FAC-12"
    issues ||--o{ comments : "people, agents and the factory"
    issues ||--o{ history : "every field change"
    issues ||--o{ runs : "one row per attempt"
    issues |o--o{ issues : "parent (epic)"
    projects {
        text key
        text name
        int next_num
    }
    issues {
        text key
        text type
        text status
        int blocked
        text repo
        text branch
        text harness
        text mr_url
        text merge_sha
        text post_merge
    }
    runs {
        int attempt
        text status
        text omnigent_task
        text agent_token_hash
        text feedback
        text review_verdict
        int infra_retries
        int not_before
    }
```

Back it up by copying `/data/board.db` with the board stopped, or snapshot the `factory-board-data` volume.

## What an agent sees

Each run's prompt contains the ticket (title, description, acceptance criteria, any reviewer feedback
from the previous attempt), the branch to use, the merge-request title format (`KEY: title`), and a
one-run token for reporting back:

```bash
curl -s -X POST $BOARD/board -H "Authorization: Bearer $RUN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"start","note":"<plan in one line>"}'
#   {"action":"comment","note":"<progress>"}
#   {"action":"question","note":"<what a person must decide>"}     (blocks the ticket until answered)
#   {"action":"done","mr_url":"<url>","note":"<what changed, how tested>"}
#   {"action":"blocked","note":"<why>"}
```

The token is random, stored hashed, valid only while the run is live, and opens only its own ticket. The
runner image also carries house rules in `/etc/claude-code/CLAUDE.md`: stay on the ticket, run the
repository's checks and report the real result, fill in the repository's MR template, never add a
release token, never commit secrets. Claude Code loads that file itself (managed memory); every run's
prompt also tells the agent to follow it, which is how opencode gets the same rules (see below).

## Agents: Claude Code and opencode

Each run uses one of Omnigent's two built-in harnesses:

| | Claude Code (`claude`) | opencode (`opencode`) |
|---|---|---|
| Omnigent agent | `claude-native` | `opencode-native` |
| model access | `credentials.anthropic.apiKey`, or `credentials.anthropic.baseUrl` for a gateway that speaks the Anthropic API | `credentials.litellm.baseUrl` + `apiKey` (any OpenAI-compatible endpoint) |
| model | Claude Code's default, or `ANTHROPIC_MODEL` via `credentials.extraEnv` | `credentials.litellm.model`, the alias your LiteLLM serves (e.g. `my-coder-model`) |
| permissions | `bypassPermissions` (the sandbox is the boundary) | Omnigent's opencode policy |
| house rules | loaded automatically from `/etc/claude-code/CLAUDE.md` | read by the agent because the prompt points at the file |

**Choosing the agent.** `board.defaultHarness` (`claude` or `opencode`) applies to every ticket that
does not choose. A ticket chooses with its `harness` field (`POST`/`PATCH /api/issues`), or the agent
dropdown next to **Build** in the UI. The board refuses to build an opencode ticket when no model is
configured, rather than starting a sandbox that cannot answer.

**opencode's config: built in, and yours on top.** Every sandbox gets an `opencode.json` from the
chart, mounted at `$XDG_CONFIG_HOME/opencode` (`/factory/config/opencode`) through Omnigent's
`sandbox.kubernetes.secret_mounts`. It is the built-in LiteLLM provider deep-merged with your
`runner.opencode.config`:

```yaml
credentials:
  litellm: { baseUrl: "https://llm.example.com/v1", apiKey: "sk-...", model: "coder-small" }
runner:
  opencode:
    config:
      model: litellm/coder-big                 # default for opencode runs (provider/model)
      provider:
        litellm:
          models:
            coder-big: { name: "Big coder", tool_call: true }
        other:                                 # a second OpenAI-compatible endpoint
          npm: "@ai-sdk/openai-compatible"
          options: { baseURL: "https://other.example.com/v1", apiKey: "{env:OTHER_KEY}" }
          models:
            reasoning: { tool_call: true }
```

- The built-in part declares `litellm/<credentials.litellm.model>` as the default; anything in
  `runner.opencode.config` wins. `{env:NAME}` is substituted by opencode: put the variable in
  `credentials.extraEnv` (it is added to the sandbox Secret and the runner's passthrough list).
- The board pins every opencode run to `runner.opencode.config.model` if set, else
  `litellm/<credentials.litellm.model>`.
- It is a Secret (a provider block can hold a key), and the kubelet refreshes mounted Secrets in
  place: a `helm upgrade` reaches running sandboxes within about a minute, no image rebuild.
- `XDG_CONFIG_HOME=/factory/config` comes from the sandbox credentials Secret, so this works with the
  upstream host image too. (Omnigent refuses mounts under `/opt`, `/etc`, `/home/omnigent` and the
  system directories, which is why the path is `/factory/config`.)

What Omnigent (v0.20.0) does with that file decides what is worth putting in it:

- It starts each session's `opencode serve` with its **own** per-session `XDG_CONFIG_HOME` and writes a
  fresh `opencode.json` there. From the mounted file it carries over **only `provider`, `model` and
  `plugin`**; everything else (`instructions`, `mcp`, `permission`, ...) is ignored.
- It removes `OPENCODE_CONFIG` and `OPENCODE_CONFIG_CONTENT` from the session environment, so those
  cannot inject config.
- Keep `tool_call: true` on models: opencode only uses tools with models that declare it.

## Driving it from another agent (MCP)

The board speaks the Model Context Protocol at `/api/mcp` (streamable HTTP, JSON responses, the
root token as bearer), so another agent (Claude, opencode, a planner such as a chat front-end) can
hand work to the factory and follow it:

| tool | does |
|---|---|
| `omnifleet_create_task` | create a task (title, repo, description, acceptance, optional agent) and queue its run |
| `omnifleet_get_task` | status, blocked flag, branch, MR, post-merge state, runs, the last comments |
| `omnifleet_list_tasks` | tasks, newest first, by status or project |
| `omnifleet_comment` | answer an agent's question or add context for the next run |
| `omnifleet_build` | run again, optionally with feedback (changes to make) |
| `omnifleet_status` | Omnigent and Git reachability, default agent, runs by state |

```bash
T=$(kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d)
claude mcp add --transport http omnifleet https://factory-api.example.com/api/mcp --header "Authorization: Bearer $T"
```

opencode (`opencode.json` of the agent doing the driving):

```json
{ "mcp": { "omnifleet": { "type": "remote", "url": "https://factory-api.example.com/api/mcp",
                          "headers": { "Authorization": "Bearer {env:OMNIFLEET_TOKEN}" } } } }
```

In-cluster callers reach `http://factory-board.<namespace>.svc/api/mcp` once listed in
`board.apiClients`; from outside use `apiIngress` (it routes `/api`, so `/api/mcp` too). The token is
the root token: whoever holds it can create work in every allowed repository, so give an agent the
endpoint only with the `board.repoAllow` you are happy for it to use.

## Concepts

| term | meaning |
|---|---|
| **ticket / issue** | a unit of work on the board, with a repository and acceptance criteria |
| **run** | one attempt at one ticket on one branch; a ticket can have several runs over its life |
| **harness** | the agent CLI in the sandbox: `claude` (Claude Code) or `opencode` |
| **sandbox** | the pod Omnigent creates for one session, in `runner.namespace` |
| **gateway** | the nginx in front of Omnigent that sandboxes dial back through |
| **actAs** | the identity the board uses when it calls Omnigent |
| **repoAllow / repoDeny** | glob lists of repositories the factory may and may never change; deny wins |
| **review verdict** | `approve`, `changes`, or `unreviewed` (the review could not run; never an approval) |
| **post-merge** | the pipeline watch and deploy check after a merge: `pending`, `passed`, `deploying`, `deployed`, `failed`, `deploy_failed` (and `none`/`unknown` where nothing is checked) |

## Quick start

A working factory on a laptop in about 15 minutes, with `kind`. You need Docker, `kind`, `kubectl`,
`helm` 3.12+, 8 GB of free RAM, a model key, two Git tokens (one for the agents, one for the board) and
a test repository.

```bash
kind create cluster --name factory
docker build -f images/board/Dockerfile -t omnifleet-board:quickstart .
kind load docker-image omnifleet-board:quickstart --name factory
```

`my-values.yaml`, kept **outside** the repository:

```yaml
credentials:
  anthropic: { apiKey: "sk-ant-..." }          # or: litellm: { baseUrl: "https://llm.example.com/v1", apiKey: "..." }
  git: { token: "glpat-...", username: oauth2 } # GitHub: username x-access-token
board:
  image: omnifleet-board:quickstart
  actAs: you@example.com
  git: { provider: gitlab, web: https://gitlab.example.com, token: "glpat-..." }   # the board's own token
  repoAllow: "mygroup/playground"
  review: { model: "claude-sonnet-5-5" }        # any model your key can call
omnigent:
  users: [{ email: you@example.com, admin: true }]
```

```bash
helm install omnifleet chart/omnifleet -n factory --create-namespace -f my-values.yaml --wait --timeout 12m
kubectl -n factory port-forward svc/factory-board 8081:80 &
kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d; echo
```

For opencode instead of Claude Code, swap the model block:

```yaml
credentials:
  litellm: { baseUrl: "https://llm.example.com/v1", apiKey: "sk-...", model: "my-coder-model" }
board:
  defaultHarness: opencode
  review: { format: openai, model: "my-coder-model" }
```

Open <http://localhost:8081>, **Set token**, create a ticket for `mygroup/playground`, open it, **Build**.
The full walkthrough, including Omnigent's own UI: [guides/quickstart.md](guides/quickstart.md).

Released images and the chart are published to GHCR, so you can skip the build:

```bash
helm install omnifleet oci://ghcr.io/gustav0thethird/charts/omnifleet --version <x.y.z> -n factory --create-namespace \
  -f my-values.yaml --set board.image=ghcr.io/gustav0thethird/omnifleet-board:<x.y.z> \
  --set runner.image=ghcr.io/gustav0thethird/omnifleet-runner:<x.y.z>
```

## Installing on a real cluster

[guides/install.md](guides/install.md) covers a fresh k3s or RKE2 cluster end to end: sizing
(4 vCPU / 8 GiB minimum, 8 / 16 comfortable), secrets encryption at rest, storage classes (RKE2 ships
none), building and hosting the two images, a minimal values file, exposing the board and Omnigent
behind SSO, and day-two operations.

| | minimum | comfortable |
|---|---|---|
| node | 4 vCPU / 8 GiB / 60 GB | 8 vCPU / 16 GiB / 100 GB |
| why | server 0.5-1 GiB, Postgres 0.25-1 GiB, board 0.1-0.5 GiB, each sandbox 1-3 GiB | `runner.quota` allows 3 sandboxes at once by default |

Requirements that are easy to miss:

- **Your CNI must enforce `NetworkPolicy`.** k3s (kube-router) and RKE2 (Canal) do. Without enforcement
  the sandbox egress and ingress rules are decoration.
- **Pod Security Admission** must be on (it is, from Kubernetes 1.25).
- The **identity header** in `header` auth mode is trusted as-is. Whatever sets it must strip
  client-supplied copies. Without a proxy, use `omnigent.auth.mode: oidc`.

## Configuration

Everything is a Helm value; [`chart/omnifleet/values.yaml`](chart/omnifleet/values.yaml) is the
commented reference and [guides/configuration.md](guides/configuration.md) the guide. The chart refuses
to render without the required values, with a message naming what is missing.

### Required values

| value | meaning |
|---|---|
| `credentials.anthropic.apiKey` **or** `credentials.litellm.apiKey` + `credentials.litellm.baseUrl` | model access for the agents. `anthropic.baseUrl` points Claude Code at any gateway that speaks the Anthropic API; `litellm.*` is what opencode uses (OpenAI-compatible) |
| `credentials.git.token`, `credentials.git.username` | the agents' Git token (`oauth2` for GitLab, `x-access-token` for GitHub) |
| `board.image` | the board image |
| `board.actAs` | the identity the board acts as in Omnigent (registered automatically) |
| `board.git.web`, `board.git.token`, `board.git.provider` | your Git server, the board's token, `gitlab` or `github` |
| `board.repoAllow` | comma-separated globs of repositories the factory may change (`group/**`). Empty allows nothing |
| `board.review.model` | the model that reviews merge requests (when `board.review.enabled`) |
| `credentials.litellm.model` | only for opencode: the LiteLLM model alias it runs with |

Or reference Secrets you manage: `credentials.existingSecret` (sandbox namespace), `board.existingSecret`
(`BOARD_GIT_TOKEN`, `BOARD_REVIEW_API_KEY`, `BOARD_NOTIFY_WEBHOOK`), `omnigent.auth.oidc.existingSecret`.
The root token has its own setting: [Root token](#root-token).

### Common values

| value | default | meaning |
|---|---|---|
| `omnigent.auth.mode` | `header` | `header` (your proxy sets the identity header) or `oidc` (Omnigent logs users in; HTTPS) |
| `omnigent.users` | `[]` | extra identities registered in Omnigent (the board's `actAs` always is) |
| `board.repoDeny` | `""` | globs never changed; deny wins. Keep shared CI and secrets repositories here |
| `board.review.format` | `anthropic` | `openai` for LiteLLM / OpenAI-compatible endpoints; `baseUrl`, `apiKey` to point elsewhere |
| `board.automerge.enabled` | `false` | merge approved MRs whose CI is green on the exact head |
| `board.deployChecks.*` | off | targets, namespaces and Argo CD gate for post-merge verification |
| `board.limits.*` | 3 / 2 / 1 / 5 / 180 | attempts, parallel runs, runs per repository, cost per run (USD), run timeout (min) |
| `runner.image` | upstream host image | your runner image |
| `runner.opencode.config` | `{}` | opencode config merged over the built-in one, see [Agents](#agents-claude-code-and-opencode) |
| `runner.quota.*` | 3 pods, 6 CPU, 9 GiB | the sandbox namespace's total |
| `runner.keepWarmS`, `runner.reaper.maxAgeS` | | how long an idle runner lives; the age at which the reaper deletes a Job |
| `egress.internet` / `egress.privateHosts` / `egress.exceptCidrs` | `true` / `[]` / private + link-local | what sandboxes may reach besides DNS and the gateway |
| `egress.inCluster` | `[]` | in-cluster services sandboxes may reach (`{namespace, podLabels, ports}`, pod ports), e.g. a LiteLLM proxy in the same cluster |
| `ingress.*` | off | see [install](guides/install.md#expose-it) |
| `policies.kyverno.enabled` | `false` | see [Kyverno policies](#kyverno-policies) |
| `postgres.external.*` | off | your own Postgres (`DATABASE_URL` in a Secret) |
| `generatedSecrets` | `helm` | `externalSecret`: the Postgres password, cookie and session secrets (and an ESO root token) are generated in-cluster by External Secrets Operator. **Use it with Argo CD or any `helm template` flow**: Helm's `lookup` is not available there, so `helm` mode would regenerate them on every sync |
| `apiIngress.*` | off | an API-only Ingress on its own host, see [below](#using-it-without-the-board-ui) |
| `omnigent.server.storageClass`, `postgres.storageClass`, `board.storageClass` | cluster default | for clusters without a default StorageClass |

### Board values

| value | meaning |
|---|---|
| `board.git.reviewer` | user added as reviewer on approved merge requests |
| `board.git.api` | API base for self-managed instances whose API is not at the default path |
| `board.review.rules` | extra rules for the AI reviewer, free text |
| `board.notify.webhook` | Slack/Teams-style incoming webhook; receives `{"text": "..."}` when a ticket needs a person |
| `board.postMergeIgnoreJobs` | default-branch jobs whose failure says nothing about the merged code (docs, mirror) |
| `board.branchPrefix` | prefix of agent branches (default `feature/`) |
| `board.defaultHarness` | `claude` (default) or `opencode`, for tickets that do not choose |
| `board.rootToken.mode` / `.secretName` | `generate` / `factory-board-root`, see [Root token](#root-token) |
| `board.ui.enabled` | `false` serves the API only |
| `board.apiClients` | other pods allowed to call the board API in-cluster (`{namespace, podLabels}`) |
| `board.pollSeconds` | how often the factory loop runs (default 60) |
| `board.extraEnv` | any other variable from the table below |

### Board environment variables

The chart sets these from the values above; `board.extraEnv` sets the rest.
Source: [`services/board/omnifleet_board/config.py`](services/board/omnifleet_board/config.py).

| variable | default | meaning |
|---|---|---|
| `BOARD_DB` | `/data/board.db` | SQLite file |
| `BOARD_PORT` | `8080` | listen port |
| `BOARD_POLL_SECONDS` | `60` | factory loop interval |
| `BOARD_ADMIN_TOKEN` | | the root token, when it comes from a Secret (`rootToken.mode` `externalSecret`/`existing`) |
| `BOARD_ROOT_TOKEN_SECRET` | | `generate` mode: the Secret the board seeds its root token into |
| `BOARD_UI` | `1` | `0` turns the UI off (API only) |
| `OMNIGENT_URL` | `http://omnigent` | Omnigent server |
| `OMNIGENT_ACT_AS` | | identity the board uses in Omnigent |
| `OMNIGENT_AUTH_MODE` | `header` | `header` or `oidc` |
| `OMNIGENT_AUTH_HEADER` | `X-Forwarded-Email` | identity header in `header` mode |
| `OMNIGENT_SESSION_SECRET` | | signs the 5-minute bearer in `oidc` mode |
| `BOARD_AGENT_URL` | `http://omnigent-sandbox-gw/board` | the address agents report to |
| `BOARD_GIT_PROVIDER` / `BOARD_GIT_WEB` / `BOARD_GIT_API` / `BOARD_GIT_TOKEN` | `gitlab` | Git server and the board's token |
| `BOARD_REVIEWER` | | reviewer added to approved MRs |
| `BOARD_REPO_ALLOW` / `BOARD_REPO_DENY` | | repository globs |
| `BOARD_BRANCH_PREFIX` | `feature/` | agent branch prefix |
| `BOARD_DEFAULT_HARNESS` | `claude` | agent for tickets that do not choose |
| `BOARD_OPENCODE_MODEL` | | LiteLLM model alias for opencode runs (from `credentials.litellm.model`) |
| `BOARD_REVIEW_ENABLED` | `1` | AI review on or off |
| `BOARD_REVIEW_FORMAT` / `_BASE_URL` / `_API_KEY` / `_MODEL` / `_RULES` | `anthropic` | review endpoint |
| `BOARD_AUTOMERGE` | `0` | auto-merge |
| `BOARD_AUTOMERGE_GATE_ARGO` / `BOARD_ARGO_NAMESPACE` | `0` / `argocd` | require Argo CD health before auto-merge |
| `BOARD_DEPLOY_CHECKS` | `{}` | deploy-check targets (JSON) |
| `BOARD_DEPLOY_WAIT_MS` | 30 min | how long a rollout may take |
| `BOARD_POST_MERGE_IGNORE_JOBS` | | comma list of ignored default-branch jobs |
| `BOARD_POST_MERGE_WAIT_MS` | 30 min | how long the default-branch pipeline may take |
| `BOARD_NOTIFY_WEBHOOK` | | notification webhook |
| `BOARD_MAX_ATTEMPTS` / `BOARD_MAX_RUNNING` / `BOARD_PER_REPO` / `BOARD_MAX_COST_USD` | 3 / 2 / 1 / 5 | limits |
| `BOARD_RUN_TIMEOUT_MS` / `BOARD_START_TIMEOUT_MS` | 180 / 20 min | run and sandbox-start timeouts |
| `BOARD_CLAIM_STALE_MS` | 2 min | stale-claim recovery |
| `BOARD_CI_WAIT_MS` | 60 min | how long to wait for MR CI before reviewing anyway |
| `BOARD_MAX_INFRA_RETRIES` / `BOARD_BACKOFF_SCALE` | 6 / 1 | infrastructure retries and back-off multiplier |

## Root token

The board's API and UI take one bearer token, the **root token**. Like Vault's initial root token or a package registry's first admin password, it exists before anyone logs in, it is never written into values or
Git, and you read it from the cluster. `board.rootToken.mode` decides where it comes from:

| mode | what happens | use it when |
|---|---|---|
| `generate` (default) | On its first start the board creates Secret `factory-board-root` (key `BOARD_ADMIN_TOKEN`) with 256 random bits, and reads it back on every later start. It never updates or deletes it. The token is never logged; the log says where to find it | you want nothing to set up; works the same with `helm install` and Argo CD |
| `externalSecret` | The chart renders an External Secrets Operator `Password` generator and an `ExternalSecret` (`refreshInterval: "0"`) that creates the Secret once | ESO already runs in the cluster and you want ESO to own every generated secret (pair with `generatedSecrets: externalSecret`) |
| `existing` | You create `rootToken.secretName` with key `BOARD_ADMIN_TOKEN` (an ExternalSecret from Vault or a cloud store, sealed-secrets, ...) | the token must come from your secret store, e.g. to share it with CI |

```bash
kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d; echo
```

- **Rotate:** delete the Secret and restart the board (`generate`); delete the Secret and let ESO
  recreate it, then restart the board (`externalSecret`); change it in your store (`existing`).
- **`generate` RBAC:** the board may `get` that one Secret and `create` Secrets in its own namespace
  (Kubernetes cannot limit `create` to a name). It creates only the root-token Secret.
- **Uninstall keeps it:** the Secret was created by the board, not Helm, so `helm uninstall` leaves
  it and a reinstall reuses the same token. Delete it to start over.
- In `externalSecret`/`existing` modes the board pod waits (`CreateContainerConfigError`) until the
  Secret exists.

## Board API reference

Base path `/api` (`/factory/api` behind the main ingress). Every call needs
`Authorization: Bearer <root token>`, except `/healthz` and the agent endpoint.

| method | path | body / query | returns |
|---|---|---|---|
| `GET` | `/healthz` | | `{"ok": true}` (liveness) |
| `GET` | `/api/status` | | `{omnigent, git}` reachability, `identity` and `review_model` configured, `automerge` on/off, `default_harness`, `opencode` (model configured), run counts by status |
| `GET` | `/api/issues` | `?status=&project=` | list of issues |
| `POST` | `/api/issues` | `{title, repo, description, acceptance, type, priority, labels, project, harness}` | the created issue (`201`); `400` if the repository is not allowed |
| `GET` | `/api/issues/{KEY}` | | the issue with `comments`, `history` and `runs` |
| `PATCH` | `/api/issues/{KEY}` | editable fields only (`status`, `title`, `harness`, ...) | the updated issue; moves must follow the [workflow](#ticket-workflow) |
| `POST` | `/api/issues/{KEY}/comments` | `{body}` | `201` |
| `POST` | `/api/issues/{KEY}/build` | `{feedback?}` | queues a run (clears `blocked`) |
| `POST` | `/api/tasks` | `{title, repo, description, acceptance, harness, type, priority, labels, project, feedback?}` | creates the ticket and queues its run in one call: `201 {key, queued, skipped, task}` |
| `GET` | `/api/tasks/{KEY}` | | compact progress: `status`, `blocked`, `branch`, `mr_url`, `resolution`, `merge_sha`, `post_merge`, and `runs` (attempt, status, harness, review verdict, error) |
| `POST` | `/api/mcp` | MCP JSON-RPC | the MCP endpoint, [below](#driving-it-from-another-agent-mcp) |
| `POST` | `/api/agent` | agent actions (above) | agents only, per-run token; exposed to sandboxes as `POST /board` via the gateway, at most 64 KiB |

Errors are JSON `{"error": "..."}` with `400`, `401`, `403`, `404`; internals are never returned (`500`
with `"internal error"`, details in the board log).

```bash
B=http://localhost:8081; T=$(kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d)
curl -s -X POST $B/api/issues -H "Authorization: Bearer $T" -H 'Content-Type: application/json' \
  -d '{"title":"Add a README badge","repo":"mygroup/playground","acceptance":"CI badge at the top of README.md"}'
curl -s -X POST $B/api/issues/FAC-1/build -H "Authorization: Bearer $T"
curl -s $B/api/issues/FAC-1 -H "Authorization: Bearer $T" | jq '.status, .runs[-1].status, .mr_url'
```

## Using it without the board UI

The board UI is optional: everything it does is the API, and the factory loop runs the same either
way. To drive Omnifleet from your own tools (a CI job, a chat bot, another planner):

```yaml
board:
  ui: { enabled: false }          # / answers 404; the API stays
  apiClients:                     # in-cluster callers (NetworkPolicy)
    - { namespace: ci, podLabels: { app: gitlab-runner } }
apiIngress:                       # and/or from outside the cluster, API paths only
  enabled: true
  host: factory-api.example.com
  tls: { enabled: true }
  annotations: { cert-manager.io/cluster-issuer: letsencrypt }
```

`apiIngress` is a second Ingress that routes only `/api` and `/healthz` to the board, on its own
host, without the SSO annotations of the main Ingress (machine clients cannot do an SSO login). It
never exposes the UI or Omnigent. Keep TLS on: the root token is the only credential.

```bash
T=$(kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d)
curl -s -X POST https://factory-api.example.com/api/tasks -H "Authorization: Bearer $T" -H 'Content-Type: application/json' \
  -d '{"title":"Bump the base image","repo":"platform/api","acceptance":"CI green on the new image","harness":"opencode"}'
# {"key": "FAC-7", "queued": true, "skipped": [], "task": {...}}
curl -s https://factory-api.example.com/api/tasks/FAC-7 -H "Authorization: Bearer $T" | jq '.status, .mr_url, .runs[-1]'
```

A task is a ticket underneath, so the UI, notifications, review, auto-merge and deploy checks all
behave the same. Omnigent's own API (`/` on the main host) is a different thing: it runs one agent
session, with no review, merge or deploy loop around it.

## Board UI

A single HTML file served at `/` (`/factory/` behind the ingress). **Set token** once per browser; the
token stays in that browser only. The header shows whether Omnigent and the Git server are reachable and the review model is configured. Tickets
are grouped by status; a ticket shows its description, acceptance criteria, comments (yours, the agent's
and the factory's), history, runs with their verdicts and errors, and the MR link. **Build** queues a
run; **Request changes** queues a run with your comment as feedback for the next attempt.

## AI review

Once CI has finished on the merge request's **current head**, the board sends the diff, the ticket and
your `board.review.rules` to `board.review.model` and asks for a JSON verdict:

| verdict | effect |
|---|---|
| `approve` | ticket to *in review*; optional reviewer added; eligible for auto-merge |
| `changes` | the problems become feedback for the next attempt on the same branch (uses an attempt) |
| `unreviewed` | no model, no key, or no usable answer: labelled `review-skipped`, handed over as CI-only; **never an approval and never auto-merged** (a person merges it, or removes the label after reviewing it) |

The reviewer is told to request changes only for real problems: unmet acceptance criteria, broken or
unsafe code, secrets, changes outside the ticket's scope, missing tests the repository expects. Point
it at Anthropic (`format: anthropic`) or any OpenAI-compatible endpoint (`format: openai`).

## Auto-merge

Off by default. With `board.automerge.enabled: true` the factory merges an approved MR when all of these hold:

- the repository matches `board.repoAllow` and not `board.repoDeny`, and the MR is not a draft;
- the ticket does not carry the `review-skipped` label: a review that could not run is never an approval. A person merges it, or removes the label after reviewing it themselves. A later attempt that the AI review approves clears the label;
- CI passed on the **exact head sha** the review saw (the merge call pins that sha);
- the branch is up to date with its base: the factory asks for a rebase (GitLab) or a base merge
  (GitHub) and waits for CI on the new head; on conflicts it sends the ticket back to the agent to
  merge the default branch in;
- no earlier merge in that repository is still being verified (one at a time per repository);
- optionally (`BOARD_AUTOMERGE_GATE_ARGO=1`) no Argo CD application that was healthy has become unhealthy.

A failed pipeline on the MR is retried before anything else happens.

## After the merge: pipeline watch and deploy checks

After any merge (by a person or the factory) the board watches the default-branch pipeline for the merge
commit, ignoring jobs listed in `board.postMergeIgnoreJobs`. For repositories listed in
`board.deployChecks.targets` it then verifies, read-only:

1. (optional) the Argo CD application is `Synced` and `Healthy` at a revision containing the merge;
2. the Deployment runs an image containing the merge (tag = commit sha, or a later build that includes
   it) and its rollout is complete with every replica ready;
3. the smoke URL answers 2xx.

The chart grants the board `get`/`list` on deployments, replicasets, pods and events **only in the
namespaces you list** (`board.deployChecks.readNamespaces`), plus Argo CD applications if enabled. A
failure marks the ticket `deploy_failed`, reopens it blocked, and proposes reverting the merge commit.
Nothing is reverted automatically.

## Decision trees

How the board decides, in the order it checks. These follow `factory.py`, `automerge.py` and
`deploycheck.py`; the numbers are the defaults.

### Can a ticket be built, and with which agent?

```mermaid
flowchart TD
    A["Build pressed"] --> B{"Ticket done or cancelled,<br/>repo not allowed by<br/>board.repoAllow / repoDeny,<br/>or a run is already live?"}
    B -->|yes| X["Skipped, the reason is shown"]
    B -->|no| C{"Ticket has its own agent<br/>claude or opencode?"}
    C -->|yes| D["Use it"]
    C -->|no| E["Use board.defaultHarness"]
    D --> F{"opencode?"}
    E --> F
    F -->|no| G["Claude Code<br/>default model, or ANTHROPIC_MODEL"]
    F -->|yes| H{"A model is configured?<br/>credentials.litellm.model or<br/>runner.opencode.config.model"}
    H -->|no| X2["Skipped: no sandbox is started<br/>for a model that cannot answer"]
    H -->|yes| I["opencode, pinned to<br/>runner.opencode.config.model,<br/>else litellm/ + credentials.litellm.model"]
    G --> Q["Run queued"]
    I --> Q
```

### When does a queued run start?

```mermaid
flowchart TD
    A["Queued run"] --> B{"Back-off over?<br/>(not_before has passed)"}
    B -->|no| W["Wait"]
    B -->|yes| C{"Sandboxes running<br/>below maxRunning (2)?"}
    C -->|no| W
    C -->|yes| D{"Agents on this repo<br/>below perRepo (1)?"}
    D -->|no| W2["Skip this run, try the next"]
    D -->|yes| E{"Ticket done or cancelled<br/>since it was queued?"}
    E -->|yes| X["Run cancelled"]
    E -->|no| F["Claim, create the Omnigent task,<br/>start the sandbox"]
```

### A run failed: retry, or hand over?

```mermaid
flowchart TD
    A["Run failed"] --> B{"Did the agent ever start?<br/>Launch error, no start within BOARD_START_TIMEOUT_MS (20 min),<br/>task deleted before it ran,<br/>or a failed session with no agent output"}
    B -->|"no: infrastructure"| C{"Infra retries used<br/>above 6?"}
    C -->|no| D["Same run requeued after<br/>2, 5, 10, then 20 min.<br/>No attempt is used"]
    C -->|yes| E["Ticket blocked, person notified:<br/>check Omnigent, the quota, the cluster"]
    B -->|"yes: the agent's outcome"| F{"Attempt is the last one?<br/>board.limits.maxAttempts (3)"}
    F -->|yes| G["Ticket back to todo and blocked,<br/>person notified"]
    F -->|no| H["New attempt, same branch, with the feedback.<br/>Waits 5 min after attempt 1, 20 min after attempt 2"]
```

An agent that says `blocked`, a run that ends in an error after it started, no merge request before
`runTimeoutMinutes`, a review that requests changes and a failed CI pipeline all take the "the agent's
outcome" branch.

### What does the AI review decide?

```mermaid
flowchart TD
    A["Run is reviewing"] --> B{"MR state"}
    B -->|merged| S["Run succeeded"]
    B -->|closed| X["Run cancelled, comment on the ticket"]
    B -->|open| C{"Pipeline on the MR's<br/>current head finished?"}
    C -->|"no, and under BOARD_CI_WAIT_MS (60 min)"| W["Wait, look again next pass"]
    C -->|"yes, or the wait ran out"| D["Send diff, ticket and<br/>board.review.rules to the review model"]
    D --> E{"CI failed or cancelled?"}
    E -->|yes| CH["Changes requested.<br/>Feedback: CI failed, plus the model's problems"]
    E -->|no| F{"Verdict"}
    F -->|changes| CH
    F -->|unreviewed| U["Label review-skipped.<br/>Ticket to in review as CI only.<br/>A person must review it fully.<br/>Auto-merge never touches it"]
    F -->|approve| AP["Ticket to in review,<br/>reviewer assigned, person notified"]
    CH --> N["An attempt is used: next attempt on the<br/>same branch, or blocked at maxAttempts"]
```

### Will auto-merge merge it?

Only for a ticket **in review** that is not labelled `review-skipped`, whose repository matches
`board.repoAllow` and not `board.repoDeny`, with `board.automerge.enabled: true`. The board then walks this list on every pass and stops at the
first answer:

```mermaid
flowchart TD
    A["Ticket in review, MR open"] --> Z{"Labelled review-skipped?"}
    Z -->|yes| NM["Never auto-merged:<br/>a person merges it, or clears<br/>the label after reviewing"]
    Z -->|no| B{"Draft?"}
    B -->|yes| W["Wait"]
    B -->|no| C{"Another merge in this repo<br/>still being verified?"}
    C -->|yes| W
    C -->|no| D{"Argo gate on, and a previously<br/>healthy app now unhealthy?"}
    D -->|yes| W
    D -->|no| E{"Git server still<br/>checking the MR?"}
    E -->|yes| W
    E -->|no| F{"Conflicts with the<br/>default branch?"}
    F -->|"yes, agent not asked yet"| REV["Send the ticket back to the agent:<br/>merge the default branch in"]
    F -->|"yes, agent already asked"| W
    F -->|no| G{"Behind the default branch?"}
    G -->|"yes, rebase not asked yet"| RB["Ask for a rebase (GitLab)<br/>or a base merge (GitHub)"]
    G -->|"yes, already asked"| W
    G -->|no| H{"Pipeline for the<br/>current head"}
    H -->|"not started or running"| W
    H -->|"failed or cancelled"| RT["Retry the pipeline"]
    H -->|success| I{"Git server says mergeable?"}
    I -->|no| W
    I -->|yes| M["Merge, pinned to that exact sha"]
```

### What happens after a merge?

```mermaid
flowchart TD
    A["Merged, by a person or the board"] --> B{"Pipeline on the default<br/>branch for the merge commit"}
    B -->|"none after BOARD_POST_MERGE_WAIT_MS (30 min)"| N["post_merge: none<br/>comment on the ticket"]
    B -->|running| W["Wait"]
    B -->|"passed, or only<br/>postMergeIgnoreJobs failed"| C{"Deploy check configured<br/>for this repo?"}
    B -->|"real jobs failed"| F1["Ticket reopened and blocked,<br/>person notified:<br/>fix forward or revert"]
    C -->|no| P["post_merge: passed"]
    C -->|yes| D{"Argo app Synced and Healthy,<br/>image contains the merge,<br/>rollout complete,<br/>smoke URL 2xx"}
    D -->|"not yet, within<br/>BOARD_DEPLOY_WAIT_MS (30 min)"| W
    D -->|all true| OK["post_merge: deployed"]
    D -->|"failed or timed out"| F2["deploy_failed, ticket blocked,<br/>proposal to revert the merge commit.<br/>Nothing is reverted automatically"]
```

### Does a ticket need a person?

| situation | what the board does | who is told |
|---|---|---|
| the agent asks a question | records it on the ticket | webhook |
| out of attempts | ticket to `todo`, blocked | webhook |
| infrastructure retries used up | ticket blocked | webhook |
| review is `unreviewed` | labels `review-skipped`, hands over as CI only; auto-merge skips it | the reviewer, if set |
| MR closed without merging | ticket to `todo`, blocked | webhook |
| merge broke the default branch | ticket reopened, blocked | webhook |
| deploy failed | ticket blocked, revert proposed | webhook |
| everything passed | nothing: it is `done` | webhook on ready for review and on merge |

## Notifications

`board.notify.webhook` receives `POST {"text": "..."}` (Slack and Teams incoming-webhook format) when:

- a ticket is **ready for review** (CI passed and the AI review is done) or was **merged**;
- a ticket needs a person: out of attempts, blocked on infrastructure, its MR was closed, or the agent
  asked a question;
- a merge **broke the default branch** or its **deploy failed**.

## Git providers

| | GitLab | GitHub |
|---|---|---|
| find the MR/PR by branch | merge requests API | pulls API |
| CI status | head pipeline | check runs + commit statuses |
| keep up to date | rebase | `update-branch` (merges the base in) |
| merge | `PUT .../merge` with `sha` | `PUT .../merge` with `sha`, squash |
| after-merge cleanup | removes the source branch | enable "delete head branches" on the repository |

Self-managed instances: set `board.git.web` (and `board.git.api` if the API is not at the default path).

## Security model

The factory runs code written by an AI agent, from prompts that include repository content, with
credentials that can push to your Git server. Every sandbox is treated as hostile.

| control | how |
|---|---|
| one pod per run, deleted with its session | Omnigent managed sandbox (Kubernetes Job) plus the reaper CronJob |
| Pod Security `restricted` | namespace labels `enforce`/`warn`/`audit`: non-root, no privilege escalation, capabilities dropped, seccomp `RuntimeDefault`, no host namespaces or paths |
| no Kubernetes API access | runner ServiceAccount has `automountServiceAccountToken: false`; the server's Role covers Jobs, Pods, per-launch Secrets and events in the sandbox namespace only; no cluster-wide role anywhere in the chart |
| bounded resources | pod requests/limits and ephemeral storage, plus a namespace `ResourceQuota` |
| nothing connects in | `NetworkPolicy` denies all ingress to the sandbox namespace |
| limited egress | DNS, the gateway, your private Git hosts, and the internet **except** private and link-local ranges (cloud metadata, other pods and nodes) |
| runners cannot pose as users | they reach Omnigent only through the gateway, which drops identity headers, and authenticate with a per-launch token in a per-Job Secret |
| the board is not exposed to sandboxes | sandboxes reach exactly one board path, `POST /board`, accepting only live run tokens |
| agents cannot merge | the agents' Git token should be Developer-level (cannot push to protected branches); merging uses the board's separate token |

**What this does not stop:** an agent can read what it has cloned and send it anywhere the internet
allows. If that matters, set `egress.internet: false` and list your Git host, package mirrors and model
endpoint in `egress.privateHosts`. Prompt injection (instructions hidden in an issue, README or
dependency) is possible: the controls limit the damage, the review and CI catch some of it, a person
merging catches the rest. Never give the agents' token access to repositories that hold secrets.

Full detail: [guides/security.md](guides/security.md). Reporting vulnerabilities: [SECURITY.md](SECURITY.md).

## Kyverno policies

Optional admission policies on top of Pod Security Admission (`policies.kyverno.enabled`), in `Audit` by default:

| policy / rule | rejects |
|---|---|
| `factory-sandbox-hardening` / `no-privileged-or-host` | host network/PID/IPC, `hostPath`, privileged containers (init containers too) |
| `run-as-non-root` | pods that are not non-root |
| `no-escalation-drop-all` | containers that allow privilege escalation or do not drop `ALL` |
| `default-no-service-account-token` (mutate) | sets `automountServiceAccountToken: false` where unset |
| `no-service-account-token` | pods with a ServiceAccount token, automounted or projected |
| `resource-limits` | containers without CPU and memory limits |
| `factory-pinned-images` | images without an explicit tag or digest, or tagged `latest` (a registry port is not a tag) |

```bash
helm upgrade omnifleet chart/omnifleet -n factory -f my-values.yaml --set policies.kyverno.enabled=true
kubectl get policyreport -A          # what would have been blocked
helm upgrade ... --set policies.kyverno.validationFailureAction=Enforce
```

The policies are tested against good and bad sample pods in CI (`ci/policy-test.sh`).

## Credentials

| credential | used by | recommendation |
|---|---|---|
| agents' Git token | every sandbox | GitLab project/group access token, **Developer**, `api` + `write_repository`, expiry ≤ 30 days; GitHub fine-grained token or App installation token on the chosen repositories, `contents:write` + `pull_requests:write`. Never an admin or personal token |
| board's Git token | the board only | opens and merges MRs, reads pipelines; separate from the agents' token |
| model key | sandboxes (and the review unless `board.review.apiKey` is set) | a key made for the factory with a **spend limit** (Anthropic workspace limit, or a LiteLLM virtual key with `max_budget`). Never a person's subscription |
| root token | you, automation | seeded once into a Secret by the board or ESO, or from your store; see [Root token](#root-token) |
| per-run agent token | one sandbox, one ticket | random, hashed at rest, valid only while the run is live |
| Omnigent bearer (`oidc` mode) | the board | HS256, 5-minute lifetime, minted per call |

Sandboxes read their credentials Secret at start, so rotation affects every new sandbox. For hour-long
tokens (GitHub App installation tokens) keep the Secret fresh with External Secrets or a small CronJob
and set `runner.reaper.maxAgeS` and `runner.keepWarmS` below the token lifetime.

## Operations

| task | how |
|---|---|
| **upgrade** | `helm upgrade omnifleet chart/omnifleet -n factory -f my-values.yaml --wait`. Generated secrets (database password, session secret, admin token) survive upgrades |
| **upgrade Omnigent** | change the three pins together (`Chart.yaml` `appVersion`, the server and runner image tags in `values.yaml`, `OMNIGENT_VERSION` in `images/runner/Dockerfile`), refresh `third_party/omnigent/{LICENSE,NOTICE,SHA256SUMS}` from the same tag, run `ci/check-attribution.sh` |
| **GitOps (Argo CD, Flux)** | set `generatedSecrets: externalSecret` (needs ESO) so generated secrets are not re-rolled on every sync; the root token's default `generate` mode is already GitOps-safe |
| **back up** | three volumes hold state: `omnigent-artifacts`, the Postgres volume, `factory-board-data`. Snapshot them, or `pg_dump` and copy `/data/board.db` with the board stopped |
| **rotate tokens** | change the value or your Secret, `helm upgrade`; new sandboxes pick it up |
| **more parallel agents** | raise `runner.quota.*` and `board.limits.maxRunning` together |
| **pause the factory** | `kubectl -n factory scale deploy/factory-board --replicas=0` (running sandboxes finish; nothing new starts) |
| **health** | `GET /healthz` (liveness), `GET /api/status` (dependencies) |
| **uninstall** | `helm uninstall omnifleet -n factory`; PVCs remain until you delete them; the sandbox namespace goes with the release |

## Troubleshooting

| symptom | look at |
|---|---|
| ticket stays *queued* | `kubectl -n factory logs deploy/factory-board`; `omnigent: DOWN` in the header means the server is not ready |
| *could not start* comments | `kubectl -n factory-sandboxes get pods,events`: image pull, quota, or the credentials Secret |
| *repo is not allowed* | `board.repoAllow` / `board.repoDeny` |
| `git: DOWN` | the board token's scope, or `board.git.web` |
| label `review-skipped`, no review comment | `board.review.model`, or no key for the review endpoint |
| *opencode needs a model* on Build | set `credentials.litellm.model` (and `baseUrl`, `apiKey`) |
| opencode session answers nothing or uses the wrong model | the alias in `credentials.litellm.model` must exist on your LiteLLM (`GET /v1/models`); the header shows `opencode: no model` when it is unset |
| sandboxes cannot reach Git | `egress.privateHosts` (Git hosts on private addresses are excluded from the internet rule) |
| sandboxes never cleaned up | `kubectl -n factory get cronjob`, reaper logs; `runner.reaper.*` |
| Omnigent UI shows nothing on port-forward | `header` mode needs the identity header; see the [quickstart](guides/quickstart.md#open-omnigents-own-ui-optional) |

## Development and testing

```bash
python3 -m unittest discover -s tests                              # chart helpers: reaper, site-content check
(cd services/board && python3 -m unittest discover -s tests -t .)  # board: factory loop, providers, store, auto-merge
ci/render-matrix.sh      # helm lint + template for 13 option sets, validated with kubeconform
ci/policy-test.sh        # Kyverno policies against good and bad sample pods
ci/kind-install.sh       # fresh kind cluster, install with throwaway keys, smoke test, uninstall
ci/check-attribution.sh  # Omnigent LICENSE/NOTICE intact and versions consistent
```

The board has no dependencies beyond the Python 3.12 standard library; its tests fake Omnigent, the Git
providers and Kubernetes. `ci/kind-install.sh` checks that the board comes up guarded, is reachable
through a real ingress-nginx at `/factory/`, that Omnigent answers, that user secrets land where they
should, that generated secrets are stable across `helm upgrade`, and that uninstall is clean.

Contributing: [CONTRIBUTING.md](CONTRIBUTING.md).

## CI, releases and mirroring

The repository lives on GitLab and is fast-forward mirrored, with its tags and the generated
documentation, to GitHub; changes can land on either side.

| | GitHub Actions (`.github/workflows/`) | GitLab CI (`.gitlab-ci.yml`) |
|---|---|---|
| quality and security | `ci.yml` → [ci-templates](https://github.com/gustav0thethird/ci-templates) `github/quality`: gitleaks, semgrep, trivy, ruff, vulture, shellcheck, hadolint, yamllint | `quality.yml` from ci-templates |
| PR/MR description | `github/mr-checks` | `gitlab/mr-checks.yml` |
| tests | unit tests, render matrix, Kyverno, attribution, site-content check, kind install | |
| documentation | | `ai-docs.yml`: regenerates the MkDocs site in `docs/` and `catalog-info.yaml` |
| mirror | | `mirror.yml`: FF-only push of branches and tags to GitHub |
| releases | `release.yml` (PRs merged on GitHub) and `publish.yml` (images, chart, GitHub release on every `v*` tag) | `gitlab/release.yml` (MRs merged on GitLab) |

**Releases are cut from the merge request title.** `[release:patch]`, `[release:minor]` or
`[release:major]` in the title of a merged MR/PR tags the next `vX.Y.Z` once CI passes, with notes that
list every MR/PR merged since the previous release, grouped into breaking changes, additions and fixes,
plus each one's operational impact. Without a token a change simply waits for the next release. Every
`v*` tag then publishes `ghcr.io/<owner>/omnifleet-board`, `ghcr.io/<owner>/omnifleet-runner` and the
chart at `oci://ghcr.io/<owner>/charts/omnifleet`, and attaches the chart to the GitHub release.

Every MR/PR fills in the description template (`.github/pull_request_template.md` and
`.gitlab/merge_request_templates/Default.md`, the same file): summary, why, ticket, change type,
components, operational impact, implementation plan, testing, backout plan, breaking changes and a
checklist. CI rejects an incomplete one.

## Project structure

```
.
├── chart/omnifleet/            Helm chart
│   ├── Chart.yaml              chart version, Omnigent appVersion
│   ├── values.yaml             the commented configuration reference
│   ├── files/reaper.py         the sandbox reaper (CronJob)
│   └── templates/              server, postgres, gateway, sandboxes, networkpolicy, secrets, board,
│                               ingress, kyverno, reaper, users-job, NOTES.txt
├── services/board/             the board and factory service (standard-library Python)
│   ├── omnifleet_board/        server, factory loop, store, review, automerge, deploycheck, providers, omnigent client, ui.html
│   └── tests/
├── images/
│   ├── board/Dockerfile        board image
│   └── runner/                 runner image: Dockerfile, house rules (rootfs/), native-build smoke test
├── guides/                     quickstart, install, architecture, configuration, security
├── docs/                       generated MkDocs site (TechDocs)
├── ci/                         render matrix, kind install, Kyverno policy tests, attribution and site-content checks
├── tests/                      tests for the chart's scripts and the CI checks
├── third_party/omnigent/       Omnigent's LICENSE and NOTICE for the pinned version, with checksums
├── .github/                    workflows and the PR template
├── .gitlab/                    the MR template
└── .gitlab-ci.yml              GitLab CI: quality, AI docs, mirror
```

## What Omnifleet does not do

The board is a deliberately small factory, not a project-management tool. Not included: planning from a
conversation (idea → epic → tasks), ticket links and dependencies, multi-harness budget routing and
usage-limit fallback, chat or voice front-ends, analytics. Create tickets in the UI or API; Omnigent's
own UI remains available for interactive sessions.

## Licence and attribution

Omnifleet is licensed under [Apache-2.0](LICENSE).

It deploys [Omnigent](https://github.com/omnigent-ai/omnigent) (Apache-2.0, Copyright Databricks, Inc.)
unmodified, at a pinned version; its `LICENSE` and `NOTICE` ship in
[`third_party/omnigent/`](third_party/omnigent/) and in every image under `/licenses/`. Claude Code,
inside the upstream Omnigent host image, is Anthropic's software under Anthropic's terms and is not
redistributed by Omnifleet. Other components are listed in [`NOTICE`](NOTICE).

Omnifleet is an independent project. It is not made, endorsed or supported by the Omnigent authors or
by Databricks.
