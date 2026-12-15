# Build the hydra image of a pull request without pull_request_target

**Jira:** SCT-1570

**Status:** draft

## Overview

The hash tag of #17493 (SCT-1496) becomes the image flow of `master` and of
every active release branch with the root `Dockerfile` layout. No image of an
unmerged pull request is published there. Jenkins builds the image locally
when its tag is not on Docker Hub, and a push to the branch publishes it.
`branch-2025.1` keeps the `New Hydra Version` label and the version commit,
but the build and the publish run in two workflows. An unprivileged
`pull_request` workflow builds the image and uploads it as an artifact. A
privileged `workflow_run` workflow from `master` checks the pull request
through the API, pushes the image, and commits the version. It runs no code
from the pull request. `build-docker-image.yaml` goes away.

## Constraints

- `pull_request` and `push` runs take the workflow file from the branch, so
  each branch that needs a workflow carries its own copy. `workflow_run` runs
  take the file from `master` only.
- `workflow_run.pull_requests` is empty for pull requests from forks (47 of
  the last 60 labeled pull requests). The publish reads the pull request
  number from an artifact and checks it through the API.
- The Dockerfile on each root-layout branch reads only `uv.lock` and
  `pyproject.toml` from the build context, so the #17493 hash covers the
  whole input on every such branch (checked on 2026-12-15).
- `branch-2025.1` builds from `docker/env/Dockerfile`, and its
  `build_n_push.sh` compiles `requirements.txt` from `requirements.in` before
  the build. The version commit carries that file too.
- `branch-2024.1` has no image workflow today. Its images stay manual.

## Design

### Branches and flows

| Branch | Flow | Tag that `hydra.sh` uses |
|---|---|---|
| `master` | hash (#17493) | `h-<12 hex>` |
| `branch-2026.1` to `branch-2026.4` | hash, backport of #17493 | `h-<12 hex>` |
| `branch-perf-v17`, `branch-perf-v18` | hash, backport of #17493 | `h-<12 hex>` |
| `manager-3.10` to `manager-3.14` | hash, backport of #17493 | `h-<12 hex>` |
| `branch-2025.1` | label, split build and publish | `v<docker/env/version>` |
| `branch-2024.1` | manual, unchanged | `v<docker/env/version>` |

### Hash flow (all root-layout branches)

```mermaid
sequenceDiagram
    participant PR as Pull request
    participant HI as hydra-image.yaml (branch copy)
    participant J as Jenkins PR build
    participant DH as Docker Hub
    PR->>HI: pull_request (image inputs changed)
    HI->>HI: buildx build, no secrets, no push (cache only)
    PR->>J: PR build
    J->>DH: pull h-<hash>
    DH-->>J: not found
    J->>J: hydra.sh builds h-<hash> on the builder
    Note over PR: merge
    PR->>HI: push to the branch
    HI->>DH: login, build, push h-<hash> (skip when it exists)
```

`hydra.sh` falls back to `v<docker/env/version>` when the local build fails,
and `HYDRA_IMAGE_TAG=version` forces that tag. `docker/env/version` stops
changing on these branches.

The label flow runs `uv lock` before the build and commits the result, so it
repairs a stale `uv.lock` today. The hash flow commits nothing, and the
Dockerfile runs `uv sync --frozen`, which does not check the lock. So the
pull request job of `hydra-image.yaml` runs `uv lock --check` with the pinned
uv, and fails when `uv.lock` does not match `pyproject.toml`.

### Split flow (`branch-2025.1`)

```mermaid
sequenceDiagram
    participant M as Maintainer or backport fixup
    participant B as hydra-image-pr-build.yaml (branch-2025.1 copy)
    participant R as pr-event-read.yaml (master)
    participant P as hydra-image-publish.yaml (master)
    participant DH as Docker Hub
    participant H as PR head branch
    M->>B: add 'New Hydra Version' (pull_request: labeled)
    B->>B: checkout PR head, build_n_push.sh with no push, no secrets
    B->>B: upload artifacts pr-event and hydra-image
    B-->>P: workflow_run completed (success)
    P->>R: read pr-event of the run
    R-->>P: PR JSON, current false when the head moved
    P->>P: gate (base, label, author, tag)
    P->>DH: docker load, login, push v<tag>
    P->>H: commit docker/env/version and requirements.txt on the head SHA, push
```

The build job holds no secret and a read-only token. The publish job never
checks out the pull request and never runs a file from it. It loads the image
tarball, which runs nothing, and writes two text files from the artifact into
a commit on top of the head SHA.

The publish gate:

```mermaid
flowchart TD
    A[workflow_run of the build, conclusion success] --> B{pr-event-read: head SHA still the PR head?}
    B -- no --> X[stop: the newer head gets its own run]
    B -- yes --> C{label is 'New Hydra Version' and the PR has it?}
    C -- no --> X2[stop]
    C -- yes --> D{base is branch-2025.1?}
    D -- no --> X2
    D -- yes --> E{author is a Bot, or a member of team dev?}
    E -- no --> X2
    E -- yes --> F{artifact tag equals the tag computed from the API data?}
    F -- no --> FAIL[fail the run]
    F -- yes --> G[push image, commit, push branch]
```

| Condition | Behavior |
|---|---|
| The PR head moves during the build | `pr-event-read.yaml` gives `current: false`. Nothing is published. The maintainer adds the label again. |
| The head branch already has a `chore(hydra): create image` commit after the base | The build workflow skips the build, as today. |
| The tag is on Docker Hub already | The publish does not push the image again, and still commits the version. |
| The push to the head branch is refused (another fork, maintainer edits off) | The run fails. Its log gives the tag, which is on Docker Hub already, and the author commits `docker/env/version` by hand. |
| The image build fails | No artifact. The publish does not run. |

### Backport fixup

`backport-hydra-fixup.yaml` keeps the `uv.lock` re-lock. It adds
`New Hydra Version` only to a backport into a branch without
`hydra-image.yaml`: `branch-2025.1`, and each root-layout branch until its
#17493 backport lands. It still drops a
cherry-picked `chore(hydra): create image` commit, for the pull requests that
merged on `master` before the switch.

### Renovate

Renovate opens its pull requests on `master` only. Its four package rules stop
adding `New Hydra Version`: on the hash flow the label does nothing, and while
`build-docker-image.yaml` exists it would still bump `docker/env/version`.
The uv custom manager drops its `build-docker-image.yaml` pattern together
with that file.

### Handbook

`docs/contribution-handbook.md` describes both flows: on the hash-flow
branches a pull request changes the image inputs and CI builds the image
locally until the merge publishes it; on `branch-2025.1` a maintainer adds
`New Hydra Version`, as today. The workflow and label tables point at
`hydra-image.yaml`, `hydra-image-pr-build.yaml` and `hydra-image-publish.yaml`.

## Contracts

### Inputs

```
gh run download <workflow_run.id> --name pr-event      # number, action, label (untrusted)
gh run download <workflow_run.id> --name hydra-image   # image.tar.zst, tag, requirements.txt (untrusted)
GET repos/{repo}/pulls/{n}       # head.sha, head.ref, head.repo.full_name, user.type, user.login, base.ref, labels
GET repos/{repo}/contents/docker/env/version?ref=<head.sha>   # major.minor for the tag
GET orgs/scylladb/teams/dev/memberships/{login}               # state == active; AUTO_BACKPORT_TOKEN, as today
```

`pr-event-read.yaml` (from #17980) adds `head_repo`, `head_ref`, `head_sha`
and `author_type` to its JSON output, from the same `pulls/{n}` response.

### Outputs

The `hydra-image` artifact of the build workflow:

```
hydra-image/
  image.tar.zst      # docker save scylladb/hydra:v<tag>, the name build_n_push.sh gives it
  tag                # <major>.<minor+1>-PR<number>-<head sha7>, as today
  requirements.txt   # the file build_n_push.sh compiled
```

The tag must match `^[0-9]+\.[0-9]+-PR[0-9]+-[0-9a-f]{7}$` and equal the tag
that the publish computes from the API data.

The commit on the head branch is the same as today:
`chore(hydra): create image <tag>`, author `scylla-sct[bot]`, with only
`docker/env/version` and `requirements.txt`.

### Workflow names

```yaml
# hydra-image-pr-build.yaml (branch-2025.1)
name: Build hydra image for a PR
on:
  pull_request:
    types: [labeled]
    paths: ['docker/env/Dockerfile', 'docker/env/build_n_push.sh', 'requirements.in', 'requirements.txt', 'pyproject.toml']
permissions:
  contents: read

# hydra-image-publish.yaml (master)
on:
  workflow_run:
    workflows: ['Build hydra image for a PR']   # a rename stops the publish
    types: [completed]
permissions: {}   # jobs: actions read, pull-requests read
```

The push of the version commit takes its token from the head repository:

| Head repository | Token |
|---|---|
| `scylladb/scylla-cluster-tests` | `GITHUB_TOKEN`, `contents: write` |
| `scylladbbot/scylla-cluster-tests` (the backports) | `AUTO_BACKPORT_TOKEN`, which owns that fork; `backport-hydra-fixup.yaml` pushes to it the same way |
| any other fork | `GITHUB_TOKEN`; GitHub accepts it only when the author allows edits from maintainers |

The first pull request from `scylladbbot` after the merge proves the fork
push, before `build-docker-image.yaml` is deleted.

## Risks

| Risk | Response |
|---|---|
| The image of a pull request carries code from the pull request to Docker Hub | The same as today, under the same gate (`dev` team or bot, label). The tag is per pull request; `hydra.sh` on the branch uses only the tag in `docker/env/version`. |
| A Jenkins builder without BuildKit cannot build the `master` Dockerfile (`TARGETARCH`) | `hydra.sh` falls back to the `v` tag with a warning. Check the builders before the merge of #17493. |
| Each pull request that changes the image inputs builds the image on the builder (about 3-4 minutes per builder) | Accepted. The push to the branch publishes it, so it is once per pull request. |
| The image tarball is large for an artifact | Compressed with zstd, kept 1 day. Measure it on the fork test. |
| The backports of `hydra.sh` conflict: its content differs on each branch | Each backport is resolved by hand and checked with `hydra.sh --print-image` on the branch. |
| A Renovate uv bump needs a new `uv.lock` format, and nothing re-locks it | `uv lock --check` fails the pull request job; the author or Renovate re-locks. |
| `branch-2025.1` loses its images if `build-docker-image.yaml` goes away first | The deletion is the last step, after the split flow works on a fork and on `branch-2025.1`. |

## Deferred work

- Moving `branch-2025.1` to the hash flow, if its layout moves to the root
  `Dockerfile`. The split flow then goes away.
- arm64 images (#17493 builds amd64 only).

## Decisions

- The hash flow for `master` and every active root-layout branch; the split
  label flow only for `branch-2025.1`. (spec, fruch)
- #17493 is backported to every active root-layout branch: 2026.1 to 2026.4,
  perf-v17, perf-v18, manager-3.10 to 3.14. (spec, fruch)
- The SCT-1496 experiment ends with "keep": the hash tag is the image flow.
  (spec)
- No image of an unmerged pull request is published on the hash-flow
  branches. (spec)
- `branch-2025.1` keeps an automatic image flow (the split flow), though it
  gets about one labeled pull request a month (5 in the 6 months to
  2026-12-17). (review, fruch)
- The publish gate checks the author of the pull request, as today. (review)
- The implementation builds on #17980 and #17493 and merges after them.
  (review, fruch)
- The split flow reuses `pr-event-read.yaml` of #17980 for the number and
  head checks, with its own `pr-event` artifact. It does not need the
  `PR event` recorder. (spec)
- `branch-2024.1` stays manual. (spec)
- Are the Jenkins builders on BuildKit, so that a local build of the
  `master` Dockerfile works? (open)
