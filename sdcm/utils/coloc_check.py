"""Find DB nodes that share a physical host, before Scylla starts (SCT-1767).

Each node in turn runs a memory-bandwidth aggressor (parallel ``dd``) while the others measure
their own single-thread bandwidth. A node that slows down shares memory hardware with the
aggressor. Calibrated on AWS i8g and i9g: same-host pairs drop 41-45%, all other pairs 0-1%.
"""

import logging
import re
import shlex
import statistics
from dataclasses import dataclass, field

from sdcm.utils.parallel_object import ParallelObject

LOGGER = logging.getLogger(__name__)

# Args: <my_index> <n_nodes> <t0_epoch> <slot_seconds> <cycles>. Slot 0: all measure (baseline).
# Slot k > 0: node (k-1) % n runs the aggressor, the others measure. One line per slot.
SCRIPT = r"""
ME=$1; N=$2; T0=$3; SLOT=$4; CYCLES=$5
AGG_THREADS=$(( $(nproc) - 1 ))
measure() {
  local end=$1 vals=()
  while [ "$(date +%s)" -lt "$end" ]; do
    out=$(dd if=/dev/zero of=/dev/null bs=64M count=8 2>&1 | tail -1)
    v=$(echo "$out" | awk '{for(i=1;i<=NF;i++) if($i=="copied,") {printf "%d", $1/$(i+1)/1000000; exit}}')
    [ -n "$v" ] && vals+=("$v")
  done
  if [ ${#vals[@]} -eq 0 ]; then echo 0; return; fi
  printf '%s\n' "${vals[@]}" | sort -n | awk '{a[NR]=$1} END{print a[int((NR+1)/2)]}'
}
aggress() {
  local end=$1 pids=()
  for _ in $(seq $AGG_THREADS); do
    ( while [ "$(date +%s)" -lt "$end" ]; do dd if=/dev/zero of=/dev/null bs=64M count=8 2>/dev/null; done ) &
    pids+=($!)
  done
  wait "${pids[@]}"
}
echo "COLOC idx=$ME dd=$(dd --version 2>&1 | head -1)"  # baselines differ by dd: uutils on Ubuntu 26.04 is ~2x slower
for k in $(seq 0 $(( N * CYCLES ))); do
  start=$(( T0 + k * SLOT )); end=$(( start + SLOT - 5 ))
  now=$(date +%s); [ "$now" -lt "$start" ] && sleep $(( start - now ))
  if [ "$k" -gt 0 ] && [ $(( (k - 1) % N )) -eq "$ME" ]; then
    aggress "$end"
  else
    echo "COLOC idx=$ME slot=$k role=measure mbps=$(measure "$end")"
  fi
done
"""
LINE_RE = re.compile(r"COLOC idx=(\d+) slot=(\d+) role=measure mbps=(\d+)")
DD_RE = re.compile(r"COLOC idx=(\d+) dd=(.*)")


class ColocCheckError(Exception):
    pass


@dataclass
class ColocResult:
    names: list[str]
    baselines: dict[int, float]  # MB/s, median over every measure slot of the node
    drops: dict[tuple[int, int], list[float]]  # (victim, aggressor) -> drop per cycle, 0.45 = 45%
    max_drop: float
    min_baseline: float = 0  # MB/s, 0 = no floor
    dd_versions: dict[int, str] = field(default_factory=dict)  # first line of `dd --version` per node

    @property
    def slow_nodes(self) -> list[str]:
        """Nodes whose own baseline is below min_baseline: a busy host slows every node alike, which drops can't show."""
        return [self.names[i] for i, b in sorted(self.baselines.items()) if b < self.min_baseline]

    @property
    def shared_pairs(self) -> list[tuple[str, str]]:
        """Pairs (victim, aggressor) that dropped more than max_drop in every cycle."""
        return [
            (self.names[v], self.names[a])
            for (v, a), ds in sorted(self.drops.items())
            if ds and all(d > self.max_drop for d in ds)
        ]

    def summary(self) -> str:
        lines = [f"DB co-location check (threshold {self.max_drop:.0%}):"]
        lines += [
            f"  {self.names[i]}: baseline {b:.0f} MB/s, {self.dd_versions.get(i, 'dd version unknown')}"
            for i, b in sorted(self.baselines.items())
        ]
        for (v, a), ds in sorted(self.drops.items()):
            lines.append(
                f"  {self.names[v]} while {self.names[a]} loads memory: " + " / ".join(f"{d:+.1%}" for d in ds)
            )
        shared = self.shared_pairs
        lines.append(f"  shared hosts: {shared}" if shared else "  no DB nodes share a host")
        if slow := self.slow_nodes:
            lines.append(f"  baseline below {self.min_baseline:.0f} MB/s (busy host?): {slow}")
        return "\n".join(lines)


def analyze(outputs: list[str], names: list[str], max_drop: float, min_baseline: float = 0) -> ColocResult:
    """Turn each node's script output (index = node index) into per-pair drops."""
    n = len(names)
    meas: dict[tuple[int, int], int] = {}
    for out in outputs:
        for m in LINE_RE.finditer(out):
            meas[(int(m[1]), int(m[2]))] = int(m[3])
    dd_versions = {int(m[1]): m[2].strip() for out in outputs for m in DD_RE.finditer(out)}
    baselines = {v: statistics.median(x for (vv, _), x in meas.items() if vv == v) for v in {v for v, _ in meas}}
    drops: dict[tuple[int, int], list[float]] = {}
    for (v, k), x in sorted(meas.items()):
        if k and baselines[v]:
            drops.setdefault((v, (k - 1) % n), []).append(1 - x / baselines[v])
    return ColocResult(
        names=names,
        baselines=baselines,
        drops=drops,
        max_drop=max_drop,
        min_baseline=min_baseline,
        dd_versions=dd_versions,
    )


def run_coloc_check(
    nodes: list, max_drop: float, min_baseline: float = 0, slot: int = 30, cycles: int = 2
) -> ColocResult:
    """Run the check on all nodes at once (about (len(nodes) * cycles + 1) * slot seconds)."""
    names = [node.name for node in nodes]
    ParallelObject(objects=nodes, timeout=1800, num_workers=len(nodes)).run(
        lambda node: node.wait_ssh_up(verbose=False)
    )
    t0 = int(nodes[0].remoter.run("date +%s").stdout.strip()) + 20  # node clocks are NTP-synced
    timeout = (len(nodes) * cycles + 1) * slot + 120

    def run_one(index: int) -> str:
        args = f"coloc {index} {len(nodes)} {t0} {slot} {cycles}"
        return nodes[index].remoter.run(f"bash -c {shlex.quote(SCRIPT)} {args}", timeout=timeout).stdout

    results = ParallelObject(objects=list(range(len(nodes))), timeout=timeout + 60, num_workers=len(nodes)).run(run_one)
    outputs = [r.result for r in sorted(results, key=lambda r: r.obj)]
    result = analyze(outputs, names, max_drop, min_baseline)
    LOGGER.info(result.summary())
    return result
