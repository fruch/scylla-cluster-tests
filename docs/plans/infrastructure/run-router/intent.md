# A router for every SCT run

**Jira:** SCT-587

## Problem

The place where an SCT run executes is fixed in the job. Each jenkinsfile
names one backend, one region, and one set of config files. An operator has
no single control that moves many jobs at the same time.

To move a group of jobs to minicloud, to a different cloud, or to a different
region, an engineer must do one of these:

- Edit each jenkinsfile and backport the edit to each release branch.
- Add a twin jenkinsfile and a twin trigger entry for each job.
- Start each build by hand with different parameters.

Four gaps cause this:

1. **No step sees every run.** The 13 shared pipelines repeat the same
   sequence, but they share no common entry function. `SCTConfiguration` reads
   local files and the `SCT_*` environment only.
2. **The free-form parameter cannot redirect a run.** A job accepts
   `extra_environment_variables`, but each pipeline helper exports the backend
   and the config files again from the job parameters, after that parameter is
   applied.
3. **Minicloud is a property of the jenkinsfile.** The pipeline reads the
   minicloud switch from the jenkinsfile map, not from a build parameter. A
   job without `minicloud: true` cannot run on minicloud.
4. **The backend defaults follow the environment only.** SCT selects the
   backend default files from `SCT_CLUSTER_BACKEND` before it reads a config
   file. A later config layer cannot change the backend.

## Who it affects

- The Core Test Infra team, which answers for cloud cost, quota, and capacity
  incidents.
- Each team that owns jobs: a cloud or region outage stops their runs until
  somebody edits the jobs.
- All 1193 jenkinsfiles on `master`, and the same jobs on each maintained
  release branch and `branch-perf-v*` branch.
- Each trigger path: the trigger matrix, a manual build, Argus, and a timer.

## Evidence

Jira SCT-587, description:

> Replace ad-hoc per-test cloud defaults with a centralized cloud selection
> policy stored in S3/keystore. When a test does not explicitly specify a
> cloud backend, SCT consults the central config to determine which cloud and
> region to use.

The backend is a literal in each jenkinsfile. Count of `backend:` values in
`jenkins-pipelines/` on `master` at `10446f04f5`:

| Backend | Jenkinsfiles |
|---|---|
| aws | 508 |
| gce | 216 |
| azure | 130 |
| oci | 126 |
| docker | 117 |
| k8s-eks, k8s-gke, k8s-local-kind-* | 61 |
| xcloud | 12 |
| baremetal | 2 |

No step is common to all pipelines. Count of jenkinsfiles for each shared
pipeline: `longevityPipeline` 919, `perfRegressionParallelPipeline` 109,
`artifactsPipeline` 78, `managerPipeline` 27, `rollingUpgradePipeline` 25,
`rollingOperatorUpgradePipeline` 10, and 7 more pipelines with 1 to 8 each.

The helpers export the backend again. `vars/runSctTest.groovy:31`, and the
same two lines in `vars/provisionResources.groovy:22` and
`vars/createSctRunner.groovy:46`:

```groovy
    export SCT_CLUSTER_BACKEND="${params.backend}"
    export SCT_CONFIG_FILES=${test_config}
```

The minicloud switch comes from the jenkinsfile.
`vars/longevityPipeline.groovy:11`:

```groovy
    // `params` is still empty on build #1. Never read params.minicloud in a when{} guard:
    ...
    def minicloudEnabled = pipelineParams.get('minicloud', false)
```

18 jenkinsfiles set `minicloud: true`. Each one is a twin of a cloud job.
`configurations/triggers/rolling-upgrade.yaml` passes `minicloud`,
`local_agent`, `jenkins_label`, `test_config`, and
`extra_environment_variables` to each twin.

The backend defaults follow the environment.
`sdcm/sct_config/config.py:525`:

```python
        backend = env.get("cluster_backend")
        backend_config_files = [sct_abs_path("defaults/test_default.yaml")]
        if backend:
            ...
            backend_config_files += self.defaults_config_files[str(backend)]
```

The portability data exists, but no run reads it. 185 test-cases set
`test_metadata.supported_backends`. The readers are the docs linter
(`sdcm/utils/lint/docs_linter.py:82`) and the job description
(`sdcm/utils/build_system/create_test_release_jobs.py:416`).

The repository holds no code that lets Argus pass a parameter to a job. It
reports to Argus only (`vars/createArgusTestRun.groovy`,
`vars/finishArgusTestRun.groovy`).

## Definition of done

1. Each SCT run asks one router where to execute, before it selects a Jenkins
   agent and before it creates a resource. This is true for each shared
   pipeline and for each trigger path.
2. The router can change, for one run: the backend, the region, the minicloud
   mode, the Jenkins agent label, the config files, and `SCT_*` values.
3. An operator changes the rules in one place. The change applies to the next
   run. It needs no edit to a jenkinsfile, no edit to a Jenkins job, no edit
   in Argus, no SCT release, and no backport.
4. A rule selects runs by properties that exist today: the job name or
   folder, the SCT branch, the backend, the pipeline type, and the
   `test_metadata` fields.
5. With no rules, each run executes as it does today.
6. When the router cannot read the rules, the run executes as its jenkinsfile
   says, and the build log states this.
7. A parameter that a person sets on a build wins over the router.
8. Each build shows the decision of the router and the rule that caused it,
   in the build description and in Argus.
9. An operator can ask what the router decides for a job without a build.
10. A run that cannot execute on the selected target stays on its own target,
    and the decision gives the reason. Examples: a test that needs KMS and a
    minicloud target, a performance test and a different cloud.
11. One rule change moves a group of cloud jobs to minicloud, and a second
    rule change moves a group of jobs to a different cloud. Both are shown on
    staging jobs.

## Out of scope

- An automatic selection by cost, by weight, or by budget. This change gives
  the control. A selection strategy can use it later.
- The sizing rollout (SCT-586). A test-case with a literal instance type can
  move to minicloud, but not to a different cloud.
- A change in Argus. The comparison of a router in SCT with a router in Argus
  belongs to the spec.
- Runs that somebody starts with `hydra` on a workstation.
- A fallback to a different target after provisioning starts.
- Removal of the minicloud twin jobs. This follows after the router is in use.
