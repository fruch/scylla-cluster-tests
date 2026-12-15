# Make ECDSA P-384 the default TLS key type of SCT

## Problem

ScyllaDB clusters run with ECDSA P-384 TLS certificates as well as with
RSA 4096 certificates. SCT tests TLS with RSA 4096 only. Each run with
`client_encrypt`, `server_encrypt`, or `internode_encryption` generates an
RSA 4096 CA and RSA 4096 node and client certificates, and no option changes
that. Thus no SCT job tests a cluster with ECDSA P-384 certificates.

An option for the key type is not sufficient to change the default. Only a
small part of SCT was run with ECDSA P-384:

- One backend (docker), one ScyllaDB version (master), one or two nodes, runs
  of 7 minutes.
- No run with a nemesis, an upgrade, the manager, or a FIPS image.
- No run that moves a cluster from RSA 4096 to ECDSA P-384.
- No performance run. The TLS handshake cost is different between the two
  key types, so the results of a test that opens many connections can move.

We do not know what fails when the default changes. A default change with
these unknowns can break many jobs at the same time, and each failure looks
like a product bug.

## Who it affects

- Each test that turns on TLS: more than 50 test-cases and configurations,
  among them the TLS longevities, the rolling upgrades, and the manager
  tests.
- Each tool that gets TLS material from SCT: cassandra-stress, scylla-bench,
  latte, cql-stress, cqlsh, the manager, and the Python driver sessions of
  SCT.
- Each backend where SCT generates the certificates: AWS, GCE, Azure, OCI,
  docker, and baremetal.
- Each user of a cluster with ECDSA P-384 certificates, a configuration that
  has no SCT coverage today.

## Evidence

`sdcm/provision/helpers/certificate.py` on master, in `_create_ca()` and in
`create_certificate()`:

```python
private_key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
```

Docker runs with `tls_key_type: ecdsa-p384`, on
`scylladb/scylla-nightly:2027.1.0-dev-0.20261214.d50486bab253`:

| Case | Result |
|---|---|
| Internode TLS with mTLS, 2 nodes, RF=2 QUORUM writes | Passed |
| scylla-bench, client mTLS | Passed |
| cassandra-stress 4.2.0, client mTLS | Passed |
| latte 0.61.0-scylladb, client mTLS | Passed |
| cql-stress 0.2.4, client TLS, no client certificate | Passed |
| cql-stress 0.2.4, client mTLS | Failed, with RSA also |

The certificate that SCT installed on the node in these runs:

```
Public Key Algorithm: id-ecPublicKey
ASN1 OID: secp384r1
Signature Algorithm: ecdsa-with-SHA384
```

The cql-stress failure with client mTLS, from the ScyllaDB log:

```
Inspecting TLS connection failed: Certificate is required
```

## Definition of done

1. An option selects the key type of the certificates that SCT generates:
   RSA 4096 or ECDSA P-384.
2. Each tool that gets TLS material from SCT connects to a cluster with
   ECDSA P-384 certificates, with and without client mTLS. A tool that cannot
   is in a list, with the reason and the issue.
3. A test with TLS passes with ECDSA P-384 on each backend where SCT
   generates the certificates.
4. A test with TLS passes with ECDSA P-384 on each supported ScyllaDB
   release, and on a FIPS image.
5. A rolling upgrade with TLS passes with ECDSA P-384.
6. The nemeses that change or reload certificates pass with ECDSA P-384.
7. The manager tests with TLS pass with ECDSA P-384.
8. A test moves a cluster under load from RSA 4096 to ECDSA P-384
   certificates. The load continues without new errors.
9. One performance test with TLS has results for the two key types. A
   difference is known and recorded before the default changes.
10. The default key type is ECDSA P-384. One full cycle of the tier1 jobs
    with TLS passes with it, with no new failure caused by the key type.
11. RSA 4096 stays covered: a recurring job runs with RSA 4096, because
    clusters with RSA 4096 certificates continue to exist.
12. The release branches that get the new default are decided and written
    down.

## Out of scope

- Client mTLS for cql-stress. cql-stress is planned to be deprecated by the
  end of Q1 2027.
- The certificates that SCT does not generate, such as those of the
  Kubernetes backends, which the operator makes.
- Post-quantum certificates, other curves, and other RSA key sizes.
- Encryption at rest and KMS.
