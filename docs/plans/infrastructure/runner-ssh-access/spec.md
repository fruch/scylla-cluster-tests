# Limit SSH to the SCT runners to known sources

**Jira:** SCT-1421

**Status:** draft

## Overview

The runner gets the ingress of the Jenkins builder from SCT-1422: SSH from the
Jenkins controller, all traffic from the SCT networks, nothing else from the
internet. The pipelines connect to the runner on its private IP.

People connect through the company Cloudflare Zero Trust: the company VPN
client on the laptop, a Gateway policy that admits the QA group, and a Cloudflare Tunnel
connector in each SCT network. The connector is stopped by default: a person
starts it when needed, and it stops by itself after 4 hours. People reach the
runners and the test nodes on their private IPs. There is no bastion hop, and
no address of a person is in a firewall rule.

Azure, where the networks overlap, keeps a public path to the runner, pinned
to the builder that created it and to the region connector. A restored monitor
runner also opens Grafana port 3000 to anyone, and nothing else. `hydra
prepare-regions` removes the rules that it does not own from `SCT-2-sg`.

Visual overview: https://claude.ai/artifact/B3P9qHDxkFXQENHjCfuPas

## Constraints

- The runner keeps its public IP for egress: it pulls images and packages,
  and it talks to Argus. Only the ingress changes.
- A runner and its builder are in the same region: `getJenkinsLabels`
  returns one region, and `createSctRunner` uses it.
- A runner that runs now keeps its rules until it ends. The change applies to
  new runners.
- IT owns the Cloudflare Zero Trust account. The tunnels, the virtual
  networks, the device profile and the Gateway policies are configured there,
  not in SCT.
- The device profile of the QA group must send the SCT ranges through the
  VPN client.
- The pipelines and people lose the public path when the runner rules change.
  The connectors and the virtual networks must work before the new runner
  rules go live.

## Design

### Ingress per cloud

| Cloud | Runner today | Runner after the change |
|---|---|---|
| AWS | `SCT-2-sg` + `SCT-ssh-sg` | `SCT-2-sg` + `SCT-builder-sg` |
| GCE | no network tag | network tag `sct-runner`, a target of the builder rules |
| OCI | public subnet, security list `SCT-2-sl` | builder subnet, security list `SCT-2-sl-builder` |
| Azure | per-test NSG, SSH from any source | per-test NSG, SSH from the creating builder and the region connector |

The runner keeps `SCT-2-sg` on AWS: the test nodes accept the runner through
the self-reference rule of that group.

`SCT-builder-sg`, the `sct-builder` firewall rules and `SCT-2-sl-builder`
allow SSH from the sources in `builder_ssh_sources.json` and all traffic from
`10.0.0.0/8`. The runner adds no source to that keystore entry. The GCE rules
have priority 50 and 60, so their deny-all overrides the untagged `0.0.0.0/0`
rules of the SCT network.

### Builder to runner

```mermaid
sequenceDiagram
    participant B as Jenkins builder
    participant H as hydra create-runner-instance
    participant C as Cloud API
    participant R as SCT runner
    B->>H: create a runner
    H->>C: create the runner (restricted ingress)
    C-->>H: instance (public and private IP)
    H->>R: SSH check on the private IP
    H-->>B: private IP in sct_runner_ip
    B->>R: hydra.sh --execute-on-runner (SSH, rsync, docker over SSH)
```

`create-runner-instance` and `find-runner-instance` write the private IP to
`sct_runner_ip` on AWS, GCE and OCI, and the public IP on Azure.
`list_sct_runners` matches the runner IP against the public and the private
IPs, so the tag updates and the runner cleanup find a runner by either IP.

### People through Cloudflare

```mermaid
flowchart LR
    L[Laptop<br/>VPN client] --> G{Gateway policy}
    G -- QA group --> V[virtual network<br/>sct-aws, sct-gce, sct-oci, sct-azure-region]
    G -- anyone else --> X[blocked]
    V --> T[Cloudflare Tunnel]
    T --> C[access connector<br/>outbound only, started on demand]
    C --> R[runner, private IP]
    C --> N[test nodes, private IP]
```

- **Access connector:** a small VM in each SCT network that runs
  `cloudflared`. It makes only outbound connections to Cloudflare, on port
  7844, and opens no port. The SCT networks accept all traffic from
  `10.0.0.0/8`, so the runner and the test nodes accept the connector with no
  new rule.
- **Where:** one connector per region VPC on AWS, one for the global `qa-vpc`
  on GCE, one per region VCN on OCI, and one per region VNet on Azure.
- **Setup:** `hydra configure-access-connectors` creates the connector VM once,
  with `cloudflared` installed as a service and the tunnel token on its disk,
  and leaves it stopped. It recreates the VM at each new connector version, as
  `configure-jenkins-builders` does for the builders. It reads the tunnel token
  of each network from a new keystore entry, `cloudflare_tunnels.json`. The
  VM carries `keep=alive`, so the SCT cleanup never terminates it.
- **On demand:** `hydra access-connector up` sets the tag `stop_at` of the VM
  to 4 hours from now, or later when asked, and starts the VM when it is
  stopped. A second `up` while it runs only moves `stop_at`. `cloudflared`
  starts at boot, so SSH works about one minute later. `hydra access-connector
  down` stops it at once. One VM serves every person in the network.
- **Stops by itself:** a timer on the VM reads `stop_at` from the instance
  metadata every 5 minutes and powers the VM off when the time has passed.
  AWS, GCE and OCI then stop the VM and bill only its disk. Azure keeps
  billing a powered-off VM until it is deallocated, so the Azure cleanup
  deallocates a connector that is powered off. On every cloud, the SCT cleanup
  also stops a connector that runs past `stop_at`, in case the timer failed.
- **Updates:** the VM installs the security updates at boot, before it starts
  `cloudflared`.
- **Pipelines:** they never use the connector, so a stopped connector affects
  people only.
- **Virtual networks:** the clouds reuse private ranges, so each cloud gets
  its own Cloudflare virtual network. A person picks the one of the cloud in
  the VPN client. The names below are placeholders; IT picks the final names.

  | Virtual network | Routes |
  |---|---|
  | `sct-aws` | `10.<region index>.0.0/16` of each region VPC |
  | `sct-gce` | `10.128.0.0/9` and `10.100.0.0/16` |
  | `sct-oci` | `10.<region index>.0.0/16` of each region VCN |
  | `sct-azure-<region>` | `10.0.0.0/16` of the region VNet; every Azure region uses the same range |

- **Gateway policies:** allow the QA group to the SCT virtual networks, on
  all ports. Block every other user. Without the block, every enrolled device
  of the company reaches the routed networks. A device posture check is
  optional.

### hydra ssh and hydra tunnel

- On AWS, GCE and OCI, `hydra ssh` and `hydra tunnel` connect straight to the
  private IP of the node. They do not look up a bastion.
- Before they connect, they check port 22 of the private IP for 5 seconds. On
  a failure they look at the connector of the network. When it is stopped,
  they print the `hydra access-connector up` command; with
  `--start-connector` they start it and wait for it. When it runs, they print:
  "connect the VPN client and pick the `sct-<cloud>` virtual network".
- `--force-use-public-ip` keeps its meaning, for test nodes with public IPs.
- On Azure, they jump through the region connector, then the public IP of the
  runner, then the private IP of the node.

### Azure

The Azure runner shares a per-test resource group, VNet and network security
group with the test nodes. The per-test VNet is always `10.0.0.0/16`, the same
range as the region VNet of the builder and the connector. The networks cannot
be peered, so nothing in the region VNet has a private path to the runner.

The runner keeps a public path, pinned to two hosts:

- The creating builder. `hydra create-runner-instance` reads the public IP of
  the builder from the Azure instance metadata.
- The region connector. `hydra create-runner-instance` finds it by tag. A
  deallocated Azure VM loses a dynamic public IP, so the connector has a
  static public IP. The rule then holds while the connector is stopped.

The per-test network security group allows SSH from these two `/32`, at a
higher priority than its open ports, and denies SSH from any other source.
The rule goes away with the resource group of the test. No region network
changes.

### Restored monitor

`prepare-regions` creates one more region group, `SCT-grafana-sg`: TCP 3000
from `0.0.0.0/0`, nothing else. The `hydra-show-monitor` job gives it to
`hydra attach-test-sg`, which then adds it in place of the per-test group. The
Grafana link stays public. Any other port of the restored monitor, such as
Prometheus, is reached through the VPN client on the private IP. The job runs on AWS
only.

### Shared group clean-up

`hydra prepare-regions` keeps only the self-reference rule in `SCT-2-sg`, the
rule that `create_sct_security_group` creates. It removes the other ingress
rules and logs each one. This closes the rules from the SCT-1421 comment.

| Condition | Behavior |
|---|---|
| `builder_ssh_sources.json` is missing | `prepare-regions` and `create-runner-instance` fail at once, as for the builders |
| `SCT-builder-sg`, the GCE rules or `SCT-2-sl-builder` are missing in the region | `create-runner-instance` fails and names `hydra configure-jenkins-builders` |
| The private IP does not answer SSH | `create-runner-instance` fails, as for a public IP today |
| The Azure instance metadata gives no public IP | `create-runner-instance` fails before it creates the runner |
| The Azure region has no connector | `create-runner-instance` fails and names `hydra configure-access-connectors` |
| `cloudflare_tunnels.json` has no token for a network | `configure-access-connectors` fails for that network |
| The VPN client is off, the virtual network is wrong, or the person is not in the QA group | `hydra ssh` fails the port check and prints the VPN hint |
| The connector is stopped | `hydra ssh` prints the `hydra access-connector up` command, or starts it with `--start-connector`; the pipelines do not use it |
| A connector runs past `stop_at` | Its timer powers it off; if the timer failed, the SCT cleanup stops it |
| `access-connector up` finds no connector VM | It fails and names `hydra configure-access-connectors` |

## Contracts

### Configuration

No new SCT configuration parameter. `builder_ssh_sources.json` does not
change. One new keystore entry, in both keystore backends:

```json
// cloudflare_tunnels.json: tunnel token per SCT network
{
  "aws/eu-west-1": "<tunnel token>",
  "gce": "<tunnel token>",
  "oci/us-ashburn-1": "<tunnel token>",
  "azure/eastus": "<tunnel token>"
}
```

### Inputs

```
hydra configure-access-connectors --cloud aws --region eu-west-1   # new: create the stopped VM
hydra access-connector up --cloud aws --region eu-west-1 [--hours 4]   # new: start, or extend
hydra access-connector down --cloud aws --region eu-west-1         # new: stop now
hydra ssh <node> --start-connector                                 # new option
hydra attach-test-sg -t <test-id> --group-id <SCT-grafana-sg id>   # existing option
```

### Outputs

```python
@dataclass
class SctRunnerInfo:
    ...
    public_ips: list[str]
    private_ips: list[str]  # new
```

`sct_runner_ip` holds the private IP on AWS, GCE and OCI, and the public IP on
Azure.

`hydra list-resources` gets a `PrivateIP` column, because people connect to
the private IP.

## Risks

| Risk | Response |
|---|---|
| A pipeline step outside `hydra.sh` uses the runner IP from a host outside the SCT network | Search the pipelines for `sct_runner_ip`; prove the main pipelines on staging per cloud |
| The live `SCT-2-sg` rules carry access that a team needs | Log each removed rule; run `prepare-regions` in one region first and keep the removed rules for rollback |
| IT does not allow connectors in the QA cloud accounts | Fall back to dedicated egress IPs of the Zero Trust account, limited to the QA group, in a `developers` role of `builder_ssh_sources.json`. Not the shared default pool |
| The Gateway block policy is missing, so every enrolled device reaches the SCT networks | IT confirms the policies before the routes go live; check from a non-QA account |
| The device profile excludes the SCT ranges from the tunnel | The docs tell a person how to check the routes of the VPN client |
| A connector that is mostly stopped misses security updates | It installs them at boot; `configure-access-connectors` recreates it at each version; it opens no port |
| A person waits for the connector to boot | About one minute; `hydra ssh --start-connector` waits for it |
| A cloud stops billing only after a deallocation (Azure) | The Azure cleanup deallocates a powered-off connector; check the GCE and OCI stop states on first use |
| A person needs cloud rights to start the connector | Allow start and stop of instances with the connector tag only |
| A person who works on two clouds switches virtual networks | `hydra ssh` prints the virtual network to pick |

## Deferred work

- Access for Infrastructure: short-lived SSH certificates per person and
  command logs, on top of the tunnels. It needs a Cloudflare Enterprise plan
  and a runner image that trusts the Cloudflare SSH CA.
- A private path to the Azure runner: a unique range per test VNet and a
  peering per test.
- The same restriction on the test nodes and the monitor nodes. Their
  rules must keep `10.0.0.0/8`, for the connector.

## Decisions

- The runner uses the builder groups, rules and security list. They hold the
  same rule set, and `configure-jenkins-builders` already maintains them. (spec)
- People come in through a Cloudflare Tunnel, not through a list of public
  addresses. The access follows the identity and the device of the person,
  and no address of a person is in a firewall rule. (review)
- A dedicated connector VM in each network, not the builders. The builders
  are replaced at each image version and are CI capacity. (spec)
- The connector VM is stopped by default, started on demand, and stops after
  4 hours. There is no long-lived running host, a person waits about one
  minute, and a stopped VM costs its disk only. Not a new VM per session: that
  installs `cloudflared` each time. Not `cloudflared` on the runners: the
  tunnel token would sit on every runner, and on Azure one tunnel across the
  identical test VNets sends a person to a random test. (review)
- `sct_runner_ip` is the private IP, with no option. With public SSH closed,
  only hosts in the SCT networks or on the VPN can connect, and both reach the
  private IP. (spec)
- One virtual network per cloud, and one per region on Azure. AWS, GCE and
  OCI give each region its own range; Azure gives every region the same
  range. (spec)
- The restored monitor keeps Grafana port 3000 public, and only that port.
  People open the Grafana link without the VPN. (review)
- Azure keeps the public path, pinned to the creating builder and the region
  connector. (open)
- Who owns the tunnels and the Gateway policies: IT, or QA with delegated
  access. (open)
