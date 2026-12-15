# Make ECDSA P-384 the default TLS key type of SCT

**Status:** draft

## Overview

The `tls_key_type` option selects the key type of the CA that SCT generates.
Each certificate that the CA signs takes the key type of the CA. A small
configuration overlay sets `ecdsa-p384`, and existing Jenkins jobs run with
it on staging until the coverage matrix below is green. A new nemesis moves
a cluster under load from one key type to the other. Then the default
changes to `ecdsa-p384`, and one recurring job stays on `rsa`.

## Constraints

- The behavior of existing test cases does not change before the default
  changes.
- No new Jenkins job. The coverage runs are staging copies of existing jobs.
- The coverage runs use SCT master with the `scylla_version` of each
  release. The release branches of SCT do not need the option for them.
- No performance test turns on TLS today. The default change thus moves no
  performance baseline.
- cql-stress with client mTLS is not a gate. It fails with RSA also.

## Design

| Component | What it does |
|---|---|
| CA creation | Reads `tls_key_type`. Makes an RSA 4096 CA with SHA-256, or a P-384 CA with SHA-384 |
| Certificate creation | Makes the node, client, loader, and SCT agent certificates with the key type of the CA key |
| Certificate update nemesis | Signs with the hash that goes with the CA key |
| Overlays | `configurations/tls/ecdsa-p384.yaml` and `configurations/tls/rsa.yaml` set only `tls_key_type` |
| Key type switch nemesis | Moves each node to certificates of the other key type, under load |

The order of the work:

```mermaid
flowchart LR
    A[tls_key_type option<br/>default rsa] --> B[Coverage matrix<br/>on staging, ecdsa-p384 overlay]
    B --> C[Key type switch nemesis]
    C --> D[Default ecdsa-p384<br/>one job pinned to rsa]
    D --> E[Backport decision]
    B -- a failure --> F[Fix in SCT, or<br/>issue on the tool] --> B
```

### Coverage matrix

Each row is one staging run with the `ecdsa-p384` overlay. The row is green
when the run has no failure that the key type causes.

| Requirement of the intent | Test case | Where |
|---|---|---|
| Tools, backends | `longevity-10gb-3h` | AWS, GCE, Azure, OCI, docker |
| Releases | `longevity-10gb-3h` | AWS, each supported release |
| FIPS | `artifacts/ubuntu2004-fips` | AWS |
| Client and internode mTLS | `longevity-200GB-48h-verifier-LimitedMonkey-tls` | AWS |
| Rolling upgrade | `upgrades/rolling-upgrade` | AWS, from the oldest supported release |
| Certificate nemeses | `longevity-5gb-1h-nemesis` with `SslHotReloadingNemesis` | AWS |
| Manager | `manager-regression-singleDC-set-distro` | AWS |
| Performance | One latency test with `client_encrypt`, once for each key type | AWS |

### Key type switch

The run creates a second CA, of the other key type, at setup. The trust
files of the nodes and of the loaders hold the two CA certificates from the
start. The load thus continues when the server certificates change.

```mermaid
sequenceDiagram
    participant N as Nemesis
    participant CA as CA of the other key type
    participant DB as Each DB node, one at a time
    participant L as Running load
    N->>CA: sign new node certificates
    N->>DB: replace key and certificates
    DB-->>N: hot reload done
    N->>DB: read the served certificate
    DB-->>N: key type is the new one
    L-->>N: no new errors
```

| Condition | Behavior |
|---|---|
| The CA files on the runner are of another key type than `tls_key_type` | Make a new CA and delete the JKS truststore |
| A certificate has no CA (self-signed) | RSA 4096 |
| The run has no second CA | The key type switch nemesis skips |
| A node serves the old key type after the reload | The nemesis fails |

## Contracts

### Configuration

```python
tls_key_type: Literal["rsa", "ecdsa-p384"] = SctField(
    description="""Key type of the TLS CA and of the node and client certificates that SCT generates:
        'rsa' (RSA 4096) or 'ecdsa-p384' (ECDSA on the P-384 curve)""",
)
```

```yaml
# defaults/test_default.yaml, until the default changes
tls_key_type: 'rsa'
```

```yaml
# configurations/tls/ecdsa-p384.yaml
tls_key_type: 'ecdsa-p384'
```

### Module API

```python
def create_ca(localhost, key_type: str = "rsa") -> None: ...
```

```python
def disrupt_switch_tls_key_type(self) -> None: ...
```

## Risks

| Risk | Response |
|---|---|
| A tool does not accept an EC key or a trust file with two CA certificates | The coverage matrix finds it before the default changes. The tool goes to the list of the intent, with an issue |
| The default change breaks many jobs at one time | The default changes only after the matrix is green. A revert is one line in `defaults/test_default.yaml` |
| A failure of the pinned `rsa` job is read as a general TLS failure | The job name and its Argus description say `rsa` |
| The staging runs cost money | Each row runs one time. A row runs again only after a fix |

## Deferred work

- The default on the release branches of SCT. It follows the decision that
  the intent asks for.
- Removal of the `rsa` value. Clusters with RSA 4096 certificates continue
  to exist, so no date exists.

## Decisions

- The option is read only at CA creation, and the certificates follow the CA key. One place holds the key type, and a mix of key types under one CA cannot occur. (spec)
- The first commit of the pull request holds the intent and the spec. The implementation commits follow in the same pull request. (spec)
- cql-stress client mTLS gets no fix. cql-stress is planned to be deprecated by the end of Q1 2027. (spec)
- The second CA exists in each run with TLS, or only in a run that asks for it. (open)
- Which TLS longevity stays pinned to `rsa` after the default changes. (open)
- The steps of the key type switch follow the procedure that production clusters use, or the design above. (open)
