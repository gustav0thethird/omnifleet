# Install on a fresh k3s or RKE2 cluster

For production-shaped use: one or three nodes, persistent storage, TLS, your SSO in front.

## Sizing

| | minimum | comfortable |
|---|---|---|
| node | 4 vCPU / 8 GiB / 60 GB | 8 vCPU / 16 GiB / 100 GB |
| why | server 0.5-1 GiB, Postgres 0.25-1 GiB, board 0.1-0.5 GiB, each sandbox 1-3 GiB | `runner.quota` allows 3 sandboxes at once by default |

Raise `runner.quota.*` and `board.limits.maxRunning` together if you want more parallel agents.

## 1. The cluster

### k3s

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="server --secrets-encryption" sh -
sudo cat /etc/rancher/k3s/k3s.yaml     # copy to ~/.kube/config on your workstation, replace 127.0.0.1 by the node address
```

k3s brings a default StorageClass (`local-path`), Traefik as ingress, and enforces `NetworkPolicy`
(the kit relies on it, see [security](security.md)). Pod Security Admission is built in.

### RKE2

```bash
curl -sfL https://get.rke2.io | sudo sh -
sudo mkdir -p /etc/rancher/rke2 && printf 'secrets-encryption: true\n' | sudo tee /etc/rancher/rke2/config.yaml
sudo systemctl enable --now rke2-server
```

RKE2 uses the Canal CNI (enforces `NetworkPolicy`) and ingress-nginx, but ships **no default
StorageClass**: install one (for example Rancher's local-path-provisioner) and mark it default, or set
`omnigent.server.storageClass`, `postgres.storageClass` and `board.storageClass`.

Check the basics on either: `kubectl get nodes`, `kubectl get storageclass`.

## 2. Tools on your workstation

`kubectl`, `helm` 3.12+, and Docker (or any builder) to build the board image.

## 3. Images

The chart pulls Omnigent and Postgres from their public registries at the pinned versions. Two images
are yours to build and host, because they are yours to change:

```bash
REG=registry.example.com/platform            # your registry
docker build -f images/board/Dockerfile  -t $REG/omnifleet-board:0.1.0  . && docker push $REG/omnifleet-board:0.1.0
docker build -f images/runner/Dockerfile -t $REG/omnifleet-runner:0.1.0 . && docker push $REG/omnifleet-runner:0.1.0
```

(The runner image is optional: without it `runner.image` defaults to the unmodified upstream host image,
which works but lacks the house rules, opencode and the build toolchain.) Prebuilt images of each release are
published as `ghcr.io/<owner>/omnifleet-board` and `ghcr.io/<owner>/omnifleet-runner` by the repository's
GitHub Actions workflow; a fork publishes its own under its owner.
Registry needs credentials? Create a pull Secret and list it in `board.imagePullSecrets` (namespace
`factory`) and `runner.imagePullSecrets` (namespace `factory-sandboxes`, created by the chart: create the
Secret there after the first `helm install`, or pre-create the namespace).

Build args for the runner image: `OMNIGENT_VERSION`, `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL` (the agents'
commit identity).

## 4. Your values

Start from [`configuration.md`](configuration.md). Keep the file out of Git, or encrypt it
(SOPS, sealed-secrets), or keep the secrets in Secrets you manage and reference them
(`credentials.existingSecret`, `board.existingSecret`, `omnigent.auth.oidc.existingSecret`).

Minimum:

```yaml
credentials:
  anthropic: { apiKey: "..." }                 # or litellm.baseUrl + litellm.apiKey
  git: { token: "...", username: oauth2 }
runner:
  image: registry.example.com/platform/omnifleet-runner:0.1.0
board:
  image: registry.example.com/platform/omnifleet-board:0.1.0
  actAs: admin@example.com
  git: { provider: gitlab, web: https://gitlab.example.com, token: "..." }
  repoAllow: "platform/**"
  repoDeny: "platform/ci-templates,platform/secrets-*"   # keep shared CI and secrets repos human-only
  review: { model: "<a model your key can call>" }
omnigent:
  users: [{ email: admin@example.com, admin: true }]
```

## 5. Install

```bash
helm install omnifleet chart/omnifleet -n factory --create-namespace -f my-values.yaml --wait --timeout 12m
kubectl -n factory get pods
kubectl -n factory-sandboxes get resourcequota
```

## Expose it

The default install has **no ingress**: reach the board by `kubectl port-forward` (see the quickstart).
To publish it:

1. Put an SSO proxy in front of the host. Omnigent's `header` mode trusts the identity header, so the proxy
   **must** set it and **must** strip any client-supplied copy. Common choices: oauth2-proxy with your
   IdP, Cloudflare Access, a cloud load balancer with OIDC.
2. Enable the ingress:

   ```yaml
   ingress:
     enabled: true
     className: traefik            # k3s default; RKE2: nginx
     host: factory.example.com
     tls: { enabled: true, secretName: factory-tls }
     annotations:                  # your proxy's auth annotations and your cert issuer
       cert-manager.io/cluster-issuer: letsencrypt
     controller:                   # which pods are your ingress controller (NetworkPolicy allows them)
       namespace: kube-system      # k3s Traefik; RKE2: kube-system with label app.kubernetes.io/name=rke2-ingress-nginx
       podLabels: { app.kubernetes.io/name: traefik }
   ```

   `/` is Omnigent, `/factory/` is the board. The board also has its own bearer token, so a proxy mistake
   does not hand out the board.
3. Prefer `omnigent.auth.mode: oidc` if you have no proxy: Omnigent then logs users in against your IdP
   (HTTPS required; set `omnigent.auth.oidc.*`).

## Day two

- **Upgrade:** `helm upgrade omnifleet chart/omnifleet -n factory -f my-values.yaml --wait`. Generated secrets (database
  password, session secret, admin token) are kept across upgrades. Bump Omnigent by changing the three pins
  together (`Chart.yaml` appVersion, `values.yaml` server and runner image tags, `images/runner/Dockerfile`
  `OMNIGENT_VERSION`), refresh `third_party/omnigent/{LICENSE,NOTICE,SHA256SUMS}` from the same upstream tag,
  and run `ci/check-attribution.sh`.
- **Backups:** three volumes hold state: `omnigent-artifacts`, the Postgres volume, `factory-board-data` (SQLite).
  Snapshot them (or `pg_dump` the database and copy `/data/board.db` with the board stopped).
- **Rotate tokens:** change the value, `helm upgrade`; new sandboxes pick the Secret up. See [security](security.md).
- **Uninstall:** `helm uninstall omnifleet -n factory`. PVCs remain until you delete them; the sandbox
  namespace goes with the release.

## CI for the kit itself

`.github/workflows/ci.yml` runs: unit tests, the chart render matrix (13 option sets, validated with kubeconform),
the no-site-specific-content check, the Omnigent attribution check, and `kind-install`: a fresh kind
cluster, the kit installed with random throwaway keys, then smoke-tested (board up and guarded, reached through a real
ingress-nginx at `/factory/`, Omnigent reachable, user secrets in place, generated secrets stable across `helm upgrade`, clean uninstall).
`kind-install` runs on a standard GitHub-hosted runner. Run the same
script locally with `ci/kind-install.sh`.
