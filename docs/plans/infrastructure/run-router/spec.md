# A router for every SCT run

**Jira:** SCT-587

**Status:** draft

## Overview

Each shared pipeline calls one new step, the run router, before it selects a
Jenkins agent. The router reads a route table from the `master` branch of the
SCT repository and looks up its own job. A match gives a route: a different
backend, region, minicloud mode, agent label, config files, or `SCT_*`
values. The pipeline then runs with the routed parameters.

An operator writes rules in one YAML file on `master`. A `hydra` command
compiles the rules into the route table, one entry for each job that moves.
The pull request shows the table diff, which is the list of the jobs that
move. A merge applies to the next build of each job on each branch.

## Constraints

- The decision comes before the agent label. At that point the build runs on
  the Jenkins controller, with no checkout, no shell, and no Python.
- A release branch loads the pipeline library from its own branch. The
  pipeline change needs one backport to each maintained branch. After that,
  the rules on `master` control all branches.
- No Groovy code in `vars/` has a unit test. The logic in Groovy must stay a
  lookup and a merge. The matching logic is in Python.
- A rule selects by `test_metadata`, which is in the test-case files. The
  controller cannot read them, so Python resolves them before the build.
- Three pipelines can run on minicloud: longevity, artifacts, and rolling
  upgrade. They cover 1022 of the 1193 jenkinsfiles. Minicloud has an overlay
  for `aws`, `gce`, and `azure` only, so a job on a different backend in these
  pipelines cannot move to it.
- The route table is a static file. A rule that depends on the date needs a
  check in the build, not only in the compiler.

## Design

| Component | Where | What it does |
|---|---|---|
| Rules file | `configurations/run-router/rules.yaml` on `master` | The one place an operator edits: targets and rules |
| Compiler | `hydra run-router compile`, as a pre-commit hook | Expands the rules over all jenkinsfiles and test-cases, drops the runs that cannot move, writes the route table |
| Route table | `configurations/run-router/routes.json` on `master` | Generated. One entry for each routed job, with the route and the rule name |
| Router step | `vars/routeSctRun.groovy` | Fetches the table, looks up the job, applies the precedence, returns the routed parameters |
| Shared pipelines | `vars/*Pipeline.groovy` | Call the router first, then give the routed parameters to each helper |

```mermaid
sequenceDiagram
    participant O as Operator
    participant M as SCT master
    participant J as Jenkins build (any branch)
    participant G as GitHub API
    participant S as SCT (hydra)
    O->>M: PR: rules.yaml + compiled routes.json
    Note over M: The diff of routes.json lists each job that moves
    J->>G: get routes.json at master
    G-->>J: route table
    J->>J: look up the job, apply the precedence
    J->>J: select the agent from the routed backend and label
    J->>S: SCT_CLUSTER_BACKEND, SCT_CONFIG_FILES, SCT_* of the route
    J->>J: write the route to the build description
```

The decision for one build:

```mermaid
flowchart TD
    A[Build starts] --> B{run_router is off?}
    B -- yes --> Z[Run as the jenkinsfile says]
    B -- no --> C{Table fetched?}
    C -- no --> Z
    C -- yes --> D{Entry for this job and branch folder, not expired?}
    D -- no --> Z
    D -- yes --> E{A build parameter differs from the jenkinsfile default?}
    E -- "yes, for a field of the route" --> Z
    E -- no --> F{Build sets an image of one cloud, and the route changes the backend?}
    F -- yes --> Z
    F -- no --> R[Run with the route]
```

The compiler decides which jobs can move. It keeps a job on its own target
when:

- The route names minicloud, and the pipeline of the job cannot run on it.
- The route names minicloud, and the backend of the job has no minicloud
  overlay.
- The route names minicloud, and the test-case needs a service that minicloud
  does not have, for example KMS.
- The route names a different cloud, and `supported_backends` does not list it.
- The route names a different cloud, and the test-case has a literal instance
  type.
- The route names a different cloud, and `test_type` is `performance`.

The compiler prints each job that it keeps, with the reason.

The trigger matrix does not change. It starts a job, and the job routes
itself. This is also true for a manual build, a timer, and Argus.

| Condition | Behavior |
|---|---|
| GitHub does not answer in 30 seconds, or the table is not valid | Run as the jenkinsfile says. Print a warning. Write `router: not available` to the build description |
| The table has a field that this branch does not know | Ignore the field, print a warning, apply the other fields |
| The route names an agent label that is not approved | Fail the build. `getJenkinsLabels` does this check today |
| The run fails on the routed target | The build fails. There is no second target |
| The entry is past its `expires` date | The router step ignores the entry. The run uses its jenkinsfile. The compiler prints a warning for the expired rule, and does not fail |
| `rules.yaml` and `routes.json` do not agree | The pre-commit hook and the CI check fail |

### Router in the pipeline, or router in Argus

| | Pipeline router (this design) | Argus router |
|---|---|---|
| Runs that it sees | All: trigger matrix, timer, manual, Argus | Only the runs that Argus starts |
| What it can change | Each field of the route | Build parameters only. The agent label and the minicloud mode still need the pipeline change |
| Where the rules are | A reviewed file, with git history | The Argus database |
| Work in SCT | The router step and one backport per branch | The same pipeline change, to accept the new parameters |
| Work in Argus | None | A rule store, a rule editor, and a hook in each trigger path |
| When the source is down | The run uses its jenkinsfile | Each start needs Argus. A fallback needs a second trigger path |

Argus gets the rule name in the config of the run. It can become an editor
of `rules.yaml` later, with no change to this design.

## Contracts

### Configuration

```python
run_route_rule: str = SctField(
    description="The run-router rule that changed this run, or empty. Set by the pipeline.",
)
```

```yaml
# defaults/test_default.yaml
run_route_rule: ''
```

Each shared pipeline gets one build parameter:

```groovy
string(name: 'run_router', defaultValue: 'master',
       description: 'off | a git ref of the route table | <fork owner>:<ref>')
```

### Inputs

```yaml
# configurations/run-router/rules.yaml
targets:
  minicloud-lab:
    minicloud: true
    local_agent: true
    config_files: [configurations/minicloud.yaml]
  gce-us-east1:
    backend: gce
    region: us-east1
    env: {SCT_GCE_PROJECT: gcp-sct-project-1}

rules:                       # the first match wins
  - name: aws-eu-west-1-outage
    reason: "SCT-xxxx capacity incident"
    expires: 2027-01-15      # the router step ignores the rule after this date
    match:
      folders: ["scylla-master/*", "scylla-2026.4/*"]
      jobs: ["longevity/*"]
      backend: aws
      pipeline: longevityPipeline
      test_metadata: {tier: tier1}
    target: gce-us-east1
```

```
GET https://api.github.com/repos/scylladb/scylla-cluster-tests/contents/configurations/run-router/routes.json?ref=<run_router>
# credential: github-api-access-token; fields: content
```

### Outputs

```json
{
  "version": 1,
  "routes": {
    "longevity/longevity-100gb-4h-test": [
      {"folders": ["scylla-master/*"], "rule": "aws-eu-west-1-outage",
       "expires": "2027-01-15",
       "route": {"backend": "gce", "region": "us-east1",
                 "env": {"SCT_GCE_PROJECT": "gcp-sct-project-1"}}}
    ]
  }
}
```

```
# build description
router: aws-eu-west-1-outage -> gce us-east1 (SCT-xxxx capacity incident)
router: skipped, build parameter 'backend' set by hand
```

The pipeline sets `SCT_RUN_ROUTE_RULE`. SCT reads it as `run_route_rule`, so
the rule is in the config of the run and in its logs.

### Module API

```groovy
// vars/routeSctRun.groovy
// Returns params with the route applied, and the keys `route_rule` and `route_note`.
Map call(Map params, Map pipelineParams)
```

```
hydra run-router compile [--check]     # rules.yaml -> routes.json; --check fails on a difference
hydra run-router explain <job path> [--folder <folder>]   # the route, the rule, or the reason for none
```

## Risks

| Risk | Response |
|---|---|
| An error in the router step stops each job on a branch | The step catches each exception and returns the parameters unchanged. One staging job per pipeline type runs before the merge |
| A wide rule moves more jobs than the author wanted | The diff of `routes.json` lists each job. `expires` is mandatory, so no rule stays by accident |
| A new jenkinsfile or a `test_metadata` edit that matches a live rule changes `routes.json` | The pre-commit hook writes the file again. The author of the unrelated change commits it |
| The trigger matrix resolves the full Scylla version on the backend of its entry. The routed cloud can have no image for that version | The staging demo for the cross-cloud rule starts its jobs through the trigger matrix |
| A routed run mixes with the history of the cloud run in Argus | The rule name is in the run config. A filter in Argus is deferred work |
| `test_metadata` on a release branch differs from `master` | The compiler reads `master` only. A rule names the folders it applies to |
| The job path does not map to one jenkinsfile, because of symlinked jobs and name suffixes | The plan verifies the mapping against the job creation code before the compiler is built |
| A redirect needs a merge, which is slow in an incident | A Core Test Infra member merges a rules-only PR with one approval. An S3 override is deferred work |
| A branch without the backport ignores the rules | `hydra run-router explain` prints the branches that have the router step |

## Deferred work

- An automatic choice of the target by cost, by weight, or by budget. A
  strategy writes rules, or becomes a new target type.
- Removal of the 18 minicloud twin jenkinsfiles and their trigger entries.
- A minicloud mode for the performance, manager, and other pipelines.
- A filter for routed runs in Argus, and a rule editor in Argus.
- An override object in the KeyStore, for a redirect with no merge.

## Decisions

- The rules are a file on `master` of the SCT repository. A change gets a review and a history, and all branches read one source. (spec)
- The matching runs in Python at commit time, not in the build. The controller has no test-case files, and Groovy has no unit tests. (spec)
- The router step fetches through the GitHub API with the credential that `getBillingProjectChoices` uses. The controller has no AWS credential for the KeyStore. (spec)
- A build parameter that differs from the jenkinsfile default wins over the route. A person or a trigger entry that sets a value knows more than a rule. (spec)
- `expires` is mandatory on each rule. (open)
- The router step ignores an entry after its `expires` date. A static table with a check only in the compiler keeps a route after its date, and fails unrelated commits. (spec)
- The route table is public, because the repository is public. It holds agent labels, region names, project names, and `SCT_*` values. It must hold no secret. (open)
- A trigger entry that sets a parameter of the route to a value that differs from the jenkinsfile default counts as a parameter set by hand, and the run is not routed. 83 trigger entries set `region`. (open)
- Argus shows `run_route_rule` with no change in Argus. This is not verified. (open)
- A routed run has no fallback to its own target when the routed target fails. (open)
- The maintained branches that get the backport are the four newest `branch-2026.*` and `branch-perf-v18`. (open)
