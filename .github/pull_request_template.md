<!--
Title: what changes, in a few words. To cut a release when this merges, add ONE token:
  [release:patch]  fixes only
  [release:minor]  new, backwards-compatible behaviour or values
  [release:major]  breaking: renamed/removed values, new required values, manual upgrade steps
No token: it merges and is listed in the next release's notes.

CI (mr_description / pr-description) fails if a required section is empty, if no change type is
ticked, or if a Checklist box is unticked. Write "None" where that is the honest answer; delete the
prompts (the HTML comments) as you go or leave them, they are ignored.
Same file: .github/pull_request_template.md (GitHub) and .gitlab/merge_request_templates/Default.md (GitLab).
-->

## Summary

<!-- What changes, in two to four sentences, then one bullet per file or area touched:
     * `chart/omnifleet/templates/x.yaml`: what and why
     * `services/board/omnifleet_board/y.py`: ...
-->

## Why

<!-- The problem this solves, for whom, and why now. Link evidence: an issue, a log, a failing run. -->

## Ticket

<!-- Issue link (#123) and its approval state. Larger or directional changes (new components,
     dependencies, security model, defaults) need a maintainer's yes on the issue first. -->

## Change type

- [ ] Bug fix (reproducible; linked above)
- [ ] Security fix or hardening
- [ ] New feature or new Helm value (backwards-compatible)
- [ ] Breaking change (values renamed/removed, new required value, manual upgrade step)
- [ ] Omnigent version bump (chart appVersion, images, `third_party/omnigent/`)
- [ ] Docs or guides only
- [ ] CI, tests or maintenance only (no change to what gets deployed)

## Components

<!-- Tick what this touches; say "None" under any you are unsure of rather than guessing. -->

- [ ] Helm chart (`chart/omnifleet/`)
- [ ] Board service (`services/board/`)
- [ ] Runner image or agent house rules (`images/runner/`)
- [ ] Board image (`images/board/`)
- [ ] Sandbox security: NetworkPolicy, Pod Security, RBAC, quota, Kyverno, gateway
- [ ] This repo's CI (`.github/`, `ci/`)
- [ ] Docs (`guides/`, `README.md`)

## Operational impact

<!-- What changes for someone running Omnifleet. Cover each, or write "None":
     - Values: new, renamed, removed or changed defaults (name them).
     - Upgrade: does `helm upgrade` just work? Restarts, Job reruns, migrations, data/volume changes.
     - Security: new permissions, RBAC, egress, secrets, anything sandboxed agents can now reach.
     - Resources and cost: CPU/memory, sandbox quota, model spend per run.
     - Compatibility: Kubernetes versions, Git providers (GitLab/GitHub), model backends. -->

## Implementation plan

<!-- How it is built and the order it lands in: approach, alternatives rejected and why, follow-ups
     split out of this MR. For a rollout across several releases, say what ships in which. -->

## Testing

<!-- What was run, where, and the result. Name the commands:
     - unit tests: `python3 -m unittest` (repo and services/board)
     - chart: `ci/render-matrix.sh`, `ci/policy-test.sh`
     - install: `ci/kind-install.sh`, or a real cluster (distribution, version)
     - by hand: what you clicked or curled, and what came back
     Then state plainly what was NOT tested and why. -->

## Backout plan

<!-- How to undo it after release, step by step: `helm rollback omnifleet <rev>`, values to restore,
     data or resources to clean up (PVCs, Jobs, Secrets, sandboxes), and how long it takes.
     If it cannot be undone cleanly (a migration, deleted data), say so here. -->

## Breaking changes

<!-- "None", or exactly what breaks and the upgrade steps a user must take. Needs [release:major]. -->

## Scope boundaries

<!-- Optional. What this deliberately does not change, known limitations, and follow-ups. -->

## Screenshots / logs

<!-- Optional. Board UI changes need a before/after; behaviour changes a log excerpt or run link. -->

## Checklist

- [ ] Small and focused on one problem; no unrelated refactors or drive-by changes.
- [ ] No secrets, internal hostnames, addresses or names; every site-specific value is a Helm value.
- [ ] New dependencies, components or security-model changes have maintainer approval on the ticket.
- [ ] Tests added or updated for the changed behaviour, and the testing above is real.
- [ ] Docs and `values.yaml` comments updated for any new or changed value.
- [ ] Omnigent attribution intact (`ci/check-attribution.sh`) if images or the Omnigent version changed.
