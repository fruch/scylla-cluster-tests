# Build the hydra image of a pull request without pull_request_target

**Jira:** SCT-1570

## Problem

`.github/workflows/build-docker-image.yaml` builds the hydra image for a pull
request. It runs on `pull_request_target`, when a member of the `dev` team
adds the `New Hydra Version` label. It checks out the head of the pull
request, builds the image with `docker/env/build_n_push.sh`, pushes it to
Docker Hub, and commits `chore(hydra): create image <version>` with a new
`docker/env/version` back to the branch of the pull request.

This has two problems:

1. Since 2026-12-02, GitHub blocks `pull_request_target` in public
   repositories, unless an Actions policy of the organization allows it.
   The workflow runs today only because of such a policy. SCT-1570 removes
   SCT's need for that policy.
2. The job runs code from the pull request next to secrets. The Dockerfile
   and `build_n_push.sh` come from the pull request. The same job logs in to
   Docker Hub before the build, so the credentials are on the disk of the
   runner while that code runs. Its token has `contents: write` and
   `actions: write`. The `dev` team gate limits who
   can start it, but not what the code does after the start. A move to
   `workflow_run` alone keeps this problem: the job must still check out and
   build the code of the pull request.

The image of a pull request is necessary before its merge. `hydra.sh` pulls
`scylladb/hydra:v<docker/env/version>`. When that tag is not on Docker Hub,
all the Jenkins stages of the pull request (precommit, unit tests, test-case
lint, integration tests) fail with no test output.

`.github/workflows/backport-hydra-fixup.yaml` depends on this flow. It drops
the `chore(hydra): create image` commits from the backport pull requests and
adds `New Hydra Version`, so that this workflow builds an image for the
release branch.

## Who it affects

- Each pull request that changes an image input: `Dockerfile`, `uv.lock`,
  `pyproject.toml`, `docker/env/build_n_push.sh`, and on `branch-2025.1`
  `docker/env/Dockerfile`, `requirements.in` and `requirements.txt`.
- Most of them come from bots. Of the last 60 pull requests with
  `New Hydra Version`, 47 are backports from the `scylladbbot` fork, 9 come
  from Renovate on a branch of this repository, and 4 come from the forks of
  maintainers.
- The backport flow of dependency changes to the release branches
  (`backport-hydra-fixup.yaml`).
- The Jenkins CI of these pull requests, which uses the image.
- The owners of the Docker Hub credentials and of the organization policy.

## Evidence

SCT-1570, row `build-docker-image.yaml`:

> DockerHub creds, contents: write, runs PR code (allow-unsafe-pr-checkout)
> Decide after draft PR #17493 (hydra image tagged by an input hash): it may
> remove the need to build and commit the image from the PR. Otherwise move it
> to the Jenkins PR build, or workflow_run on the recorder with the dev team
> gate re-read from the API (same pwn-request shape, still needs
> allow-unsafe-pr-checkout). Needs an intent/spec.

SCT-1570, description:

> From 2026-12-02 GitHub blocks pull_request_target in public repositories
> unless an Actions event policy allows it (changelog).

> In the brownout of 2026-11-16, 16:00-18:00 UTC, these runs ended in
> startup_failure.

`.github/workflows/build-docker-image.yaml` on `master` (9f67eb4998):

```yaml
on:
  pull_request_target:
    types: [labeled]
...
permissions:
  actions: write
  contents: write
...
      - name: Checkout repository
        uses: actions/checkout@...
        with:
          repository: ${{ github.event.pull_request.head.repo.full_name }}
          ref: ${{ github.event.pull_request.head.sha }}
          persist-credentials: false
          allow-unsafe-pr-checkout: true
...
      - name: Log in to Docker Hub
        uses: docker/login-action@...
        with:
          username: ${{ secrets.DOCKERHUB_USERNAME }}
          password: ${{ secrets.DOCKERHUB_TOKEN }}

      - name: Build Docker image
        run: |
          ./docker/env/build_n_push.sh
```

The pull requests with `New Hydra Version`, grouped by author and head
repository (`gh pr list --state all --label "New Hydra Version" -L 60`, on
2026-12-15):

```
app/renovate  same repository  scylladb     9
scylladbbot   fork             scylladbbot  47
fruch         fork             fruch        3
soyacz        fork             soyacz       1
```

`docker/env/hydra.sh`, line 15:

```bash
VERSION=v$(cat "${DOCKER_ENV_DIR}/version")
```

Draft pull request #17493 ("feature(hydra): tag the hydra image with a hash
of its inputs", SCT-1496) is an experiment. It tags the image with a hash of
`Dockerfile`, `uv.lock` and `pyproject.toml`, builds pull requests with no
secrets on `pull_request`, and publishes only on a push to `master` or a
release branch. From its description:

> `build-docker-image.yaml` and `docker/env/version` are untouched, so release
> branches keep working as today.

> Not for `branch-2025.1` / `2024.1`: their Dockerfile is
> `docker/env/Dockerfile`.

## Definition of done

- No SCT workflow builds the hydra image on `pull_request_target`, and
  `build-docker-image.yaml` no longer needs the organization policy.
- No job that holds the Docker Hub credentials or a token with write access
  runs code from an unmerged pull request. This includes the Dockerfile and
  the build script of the pull request.
- A pull request that changes an image input gets a usable image before its
  merge, and its Jenkins stages pass the image pull. This works for pull
  requests from forks, from `scylladbbot`, and from Renovate.
- A member of the `dev` team still decides when an image of an unmerged pull
  request is published, or no image of an unmerged pull request is published
  at all. The image matches the head commit of the pull request at that
  decision.
- Pull requests into each live release branch get an image, including the
  `branch-2025.1` layout, or the change states which branches keep the old
  flow and why.
- The backport flow of dependency changes still ends with a usable image on
  each backport pull request. `backport-hydra-fixup.yaml` changes in the same
  change when it must.
- The relation to #17493 is decided: this change replaces it, builds on it,
  or works without it.
- `docs/contribution-handbook.md` describes how to get a new image.
- A pull request from a fork, after the merge, gets its image through the new
  flow.

## Out of scope

- `call_backport_with_jira.yaml` and `call_jira_sync.yml`, which call
  `scylladb/github-automation` (RELENG-1292).
- The generic `PR event` recorder itself (SCT-1570, PR B1).
- arm64 images and the Jenkins builders.
- Manual images for `branch-2024.1`, which has no image workflow.
