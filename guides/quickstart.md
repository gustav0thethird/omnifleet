# Quickstart: a working factory in 15 minutes

You end with the board open in your browser, a ticket queued, and an agent starting in a sandbox pod.
Everything runs on a local `kind` cluster; the same steps work on any cluster (see [install](install.md)).

**You need:** Docker, `kind`, `kubectl`, `helm` (3.12+), 8 GB free RAM, and three things of your own:

| what | where it goes |
|---|---|
| an Anthropic API key (or a LiteLLM endpoint + key) | `credentials.anthropic.apiKey` (or `credentials.litellm.*`) |
| a GitLab or GitHub **token for the agents** (can push branches and open merge requests, cannot push to protected branches) | `credentials.git.token` |
| a second token for the **board** (opens/merges MRs, reads pipelines; see [security](security.md#tokens-and-credentials)) | `board.git.token` |

and a test repository the agents may work in (`group/project` on your Git server).

## 1. Cluster and image (3 min)

```bash
kind create cluster --name factory
docker build -f images/board/Dockerfile -t omnifleet-board:quickstart .
kind load docker-image omnifleet-board:quickstart --name factory
```

## 2. Your settings (2 min)

Create `my-values.yaml` **outside the repository** (it holds secrets):

```yaml
credentials:
  anthropic: { apiKey: "sk-ant-..." }          # or: litellm: { baseUrl: "https://llm.example.com/v1", apiKey: "..." }
  git: { token: "glpat-...", username: oauth2 } # GitHub: username x-access-token
board:
  image: omnifleet-board:quickstart
  actAs: you@example.com                        # the identity the board uses in Omnigent
  git:
    provider: gitlab                            # or github
    web: https://gitlab.example.com             # or https://github.com
    token: "glpat-..."                          # the board's own token
  repoAllow: "mygroup/playground"               # the only repository agents may change
  review: { model: "claude-sonnet-5-5" }        # the model that reviews merge requests
omnigent:
  users:
    - { email: you@example.com, admin: true }
```

(Model ids change; use one your key can call. With `review.format: openai` any LiteLLM alias works.)

## 3. Install (5 min)

```bash
helm install omnifleet chart/omnifleet -n factory --create-namespace -f my-values.yaml --wait --timeout 12m
```

First start pulls the Omnigent images and Postgres; the install finishes when the server, gateway,
board and database are ready.

## 4. Open the board (1 min)

```bash
kubectl -n factory port-forward svc/factory-board 8081:80 &
kubectl -n factory get secret factory-board-root -o jsonpath='{.data.BOARD_ADMIN_TOKEN}' | base64 -d; echo
```

Open <http://localhost:8081>, click **Set token**, paste the token.

## 5. First ticket (4 min)

1. **New ticket**: title "Add a README badge", repository `mygroup/playground`, a sentence of description.
2. Open it, **Build**. The board queues a run, creates an Omnigent session, and the ticket moves to *in progress*.
3. Watch the comments: the agent posts *Started*, progress, then the merge request link. CI runs, the AI
   review comments on the merge request, and the ticket moves to *in review*.
4. Merge it yourself. The ticket goes to *done*; the board then watches the default-branch pipeline.

`GET /api/status` (or the line at the top of the UI) shows whether Omnigent, the Git server and the
review model are reachable.

## If something is off

| symptom | look at |
|---|---|
| ticket stays *queued* | `kubectl -n factory logs deploy/factory-board`; `omnigent: DOWN` in the header means the server is not ready |
| *could not start* comments | `kubectl -n factory-sandboxes get pods,events`: image pull, quota, or the credentials Secret |
| *repo is not allowed* | `board.repoAllow` / `board.repoDeny` |
| `git: DOWN` | token scope or `board.git.web` |
| no review comment, label `review-skipped` | `board.review.model`, or no key for the review endpoint |

## Open Omnigent's own UI (optional)

Omnigent in `header` mode rejects requests without the identity header, so a bare port-forward shows
nothing. Either put your SSO proxy in front (see [install](install.md#expose-it)) or use a local
reverse proxy that adds the header, e.g. Caddy:

```
:8000 {
    reverse_proxy localhost:8001 {
        header_up X-Forwarded-Email you@example.com
    }
}
```

with `kubectl -n factory port-forward svc/omnigent 8001:80`. Never do this on a shared machine.

## Clean up

```bash
helm uninstall omnifleet -n factory && kind delete cluster --name factory
```
