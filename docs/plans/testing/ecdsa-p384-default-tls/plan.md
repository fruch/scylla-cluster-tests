# Make ECDSA P-384 the default TLS key type of SCT — plan

**Spec:** `docs/plans/testing/ecdsa-p384-default-tls/spec.md`

A decision during the build that changes what the spec states updates the
spec in the same commit. A line in its `Decisions` section records the
decision when the Design section does not state the reason.

## Rules

- Each task is one commit in the same pull request, after the commit of the
  intent and the spec.
- The standards in `docs/INDEX.md` apply, mainly `docs/standards/config/`
  and `docs/standards/testing/`.
- A code task is proven on the docker backend before a staging run.
- A staging run is a copy of an existing job, made with the
  `running-staging-jobs` skill. Its Argus link goes to the Testing section of
  the pull request.
- Task 4 does not start before the open decisions of the spec about the
  second CA and the switch procedure have an answer.

## Task 1 — The `tls_key_type` option

**Files:**
- Modify: `sdcm/provision/helpers/certificate.py` (`_create_ca`, `create_certificate`, `update_certificate`, `create_ca`)
- Modify: `sdcm/tester.py` (the call of `create_ca`)
- Modify: `sdcm/sct_config/mixins/scylla.py` (`ScyllaConfigMixin.tls_key_type`)
- Modify: `defaults/test_default.yaml`
- Test: `unit_tests/unit/test_certificate.py`

- [x] Write the failing test.
- [x] Write the smallest change that makes it pass.
- [x] Run `uv run sct.py update-conf-docs` and `uv run sct.py pre-commit`.
- [x] Run on docker with `tls_key_type: ecdsa-p384`: internode mTLS, scylla-bench, cassandra-stress, latte, cql-stress.
- [x] Commit the task.

## Task 2 — The default and the `rsa` overlay

**Files:**
- Modify: `defaults/test_default.yaml` (`tls_key_type: 'ecdsa-p384'`)
- Create: `configurations/tls/rsa.yaml`

- [x] Change the default, and write the overlay. It sets only `tls_key_type`.
- [x] Run `uv run sct.py conf` with `test-cases/PR-provision-test-docker.yaml`, with and without the overlay, and confirm the value.
- [x] Run `uv run sct.py update-conf-docs`, `uv run sct.py pre-commit`, and `uv run sct.py unit-tests -t unit/config`.
- [x] Commit the task.

## Task 3 — The coverage matrix

No code. Each box is one run with the default: a recurring job after the
merge, or a staging run. A failure that the key type causes puts
`configurations/tls/rsa.yaml` on the job. It then gets a fix, or an issue on
the tool and a line in the list of the intent. Then the row runs again.

- [x] `test-cases/longevity/longevity-10gb-3h.yaml` on AWS, master
- [ ] The same on GCE
- [ ] The same on Azure
- [ ] The same on OCI
- [ ] The same on AWS, once for each supported release
- [ ] `test-cases/artifacts/ubuntu2004-fips.yaml` on AWS
- [ ] `test-cases/longevity/longevity-200GB-48h-verifier-LimitedMonkey-tls.yaml` on AWS
- [ ] `test-cases/upgrades/rolling-upgrade.yaml` on AWS, from the oldest supported release
- [ ] `configurations/nemesis/longevity-5gb-1h-nemesis.yaml` with `configurations/nemesis/SslHotReloadingNemesis.yaml` on AWS
- [ ] `test-cases/manager/manager-regression-singleDC-set-distro.yaml` on AWS
- [ ] One latency performance test with `client_encrypt`, once with each key type. Record the two results in the pull request.
- [ ] Read one full cycle of the tier1 jobs with TLS.

## Task 4 — The key type switch nemesis

**Files:**
- Modify: `sdcm/provision/helpers/certificate.py` (the second CA and the trust files with the two CA certificates)
- Modify: `sdcm/nemesis/__init__.py` (`disrupt_switch_tls_key_type`)
- Modify: `sdcm/nemesis/monkey/__init__.py` (`SwitchTlsKeyTypeNemesis`)
- Create: `configurations/nemesis/SwitchTlsKeyTypeNemesis.yaml`
- Test: `unit_tests/unit/test_certificate.py`

**Internals:** a function that signs the certificates of one node with the
CA of the other key type, and a check of the key type that a node serves.

- [ ] Write the failing test: a certificate from each CA verifies against the trust file with the two CA certificates.
- [ ] Run it with `uv run sct.py unit-tests -t unit/test_certificate.py` and confirm that the assertion fails.
- [ ] Write the smallest change that makes it pass.
- [ ] Write the nemesis. It skips when the run has no second CA or no TLS.
- [ ] Run `uv run sct.py pre-commit`. It makes the nemesis list and the nemesis pipelines again.
- [ ] Run the nemesis on docker under cassandra-stress load, in the two directions.
- [ ] Run it one time on staging, on AWS.
- [ ] Commit the task.

## Task 5 — The job that stays on `rsa`

**Files:**
- Modify: the test case of the TLS job that stays on `rsa`, per the decision in the spec

- [ ] Add `configurations/tls/rsa.yaml` to the job.
- [ ] Run `uv run sct.py pre-commit`.
- [ ] Commit the task.

## Task 6 — The release branches

- [x] Decide which release branches of SCT get the option and the default: none.
- [x] Write the decision in the `Decisions` section of the spec, and set the `backport` labels of the pull request.
