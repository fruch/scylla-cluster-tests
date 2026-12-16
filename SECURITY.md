# Security Policy

## Supported versions

SCT is not released as versioned packages. Security fixes go to the `master` branch, and to the
`branch-*` release branches that are still in use when the fix applies to them.

## Reporting a vulnerability

Please do not open a public issue or pull request for a security problem.

Email **fruch@scylladb.com** with:

- what is affected (file, function or feature) and the commit you tested;
- the impact and a realistic attack scenario;
- steps or a minimal proof of concept to reproduce it;
- any mitigation or workaround you know of.

We will acknowledge the report, work on a fix, and agree on a disclosure timeline with you. Please keep
the details private until then.

Vulnerabilities in ScyllaDB itself, rather than in this test framework, go through the
[ScyllaDB security policy](https://www.scylladb.com/security-policy/).
