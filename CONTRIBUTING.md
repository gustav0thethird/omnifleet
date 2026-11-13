# Contributing

Issues and pull requests are welcome. Larger or directional changes (new components or
dependencies, changes to the security model or to defaults) need a maintainer's yes on an issue
before the pull request.

## Pull requests

- Fill in every section of the pull request template. CI (`pr-description`) fails on an empty
  section, on no "Change type" or "Components" box ticked, or on an unticked "Checklist" box.
  Write "None" where that is the honest answer.
- Keep each pull request to one problem.
- Run what CI runs before pushing:

  ```bash
  python3 -m unittest discover -s tests
  (cd services/board && python3 -m unittest discover -s tests -t .)
  ci/render-matrix.sh        # needs helm and kubeconform
  ci/policy-test.sh          # needs helm and the kyverno CLI
  ci/kind-install.sh         # needs docker, kind, kubectl, helm
  ```

## Releases

Maintainers cut releases from the pull request title: `[release:patch]`, `[release:minor]` or
`[release:major]`. When that pull request merges and CI passes on `main`, the next version is
tagged, release notes list every pull request merged since the previous release, and the images
and chart are published. Contributors leave the token out; a maintainer adds it.

## Licence

By contributing you agree that your contribution is licensed under the Apache License 2.0, the
licence of this repository.
