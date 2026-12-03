import subprocess
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sdcm.tester import ClusterTester
from sdcm.utils.coloc_check import SCRIPT, ColocCheckError, ColocResult, analyze

NAMES = ["db-1", "db-2", "db-3"]


def fake_outputs(shared: set[frozenset], cycles: int = 2, base: int = 14000, hit: float = 0.44) -> list[str]:
    """Script output of 3 nodes: a victim drops by `hit` while an aggressor on the same host runs."""
    n = len(NAMES)
    outputs = ["" for _ in NAMES]
    for k in range(n * cycles + 1):
        aggressor = (k - 1) % n if k else None
        for v in range(n):
            if v == aggressor:
                continue
            same_host = aggressor is not None and frozenset((v, aggressor)) in shared
            mbps = int(base * (1 - hit)) if same_host else base + (k % 3) * 20  # small noise
            outputs[v] += f"COLOC idx={v} slot={k} role=measure mbps={mbps}\n"
    return outputs


def test_analyze_finds_the_pair_on_one_host():
    result = analyze(fake_outputs({frozenset((1, 2))}), NAMES, max_drop=0.15)

    assert result.shared_pairs == [("db-2", "db-3"), ("db-3", "db-2")]
    assert result.drops[(1, 2)] == pytest.approx([0.44, 0.44], abs=0.01)
    assert max(abs(d) for d in result.drops[(0, 1)]) < 0.01
    assert "shared hosts: [('db-2', 'db-3'), ('db-3', 'db-2')]" in result.summary()


def test_analyze_needs_every_cycle_above_the_threshold():
    outputs = fake_outputs({frozenset((1, 2))})
    # second cycle: db-2 doesn't slow down while db-3 loads memory (slot 6 = cycle 2, aggressor 2)
    outputs[1] = outputs[1].replace("slot=6 role=measure mbps=7840", "slot=6 role=measure mbps=14000")
    result = analyze(outputs, NAMES, max_drop=0.15)

    assert result.shared_pairs == [("db-3", "db-2")]


def test_analyze_reports_no_sharing_on_noise_only():
    result = analyze(fake_outputs(set()), NAMES, max_drop=0.15)

    assert result.shared_pairs == []
    assert "no DB nodes share a host" in result.summary()


def test_script_output_parses():
    """The real script on this machine, 1 node, 1 cycle: one baseline slot, one aggressor slot."""
    t0 = int(time.time()) + 1
    out = subprocess.run(
        ["bash", "-c", SCRIPT, "coloc", "0", "1", str(t0), "6", "1"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout

    result = analyze([out], ["local"], max_drop=0.15)
    assert result.baselines[0] > 0


@pytest.mark.parametrize(
    "mode,shared,raises,severity",
    [
        ("report", [("db-2", "db-3")], False, "WARNING"),
        ("abort", [("db-2", "db-3")], True, "ERROR"),
        ("abort", [], False, "NORMAL"),
    ],
)
def test_check_db_coloc_modes(mode, shared, raises, severity):
    result = SimpleNamespace(shared_pairs=shared, summary=lambda: "summary")
    tester = SimpleNamespace(params={"db_coloc_check": mode, "db_coloc_check_max_drop": 0.15})
    with (
        patch("sdcm.tester.run_coloc_check", return_value=result) as run,
        patch("sdcm.tester.InfoEvent") as event,
    ):
        if raises:
            with pytest.raises(ColocCheckError):
                ClusterTester.check_db_coloc(tester, SimpleNamespace(nodes=["n"]))
        else:
            ClusterTester.check_db_coloc(tester, SimpleNamespace(nodes=["n"]))

    run.assert_called_once_with(["n"], max_drop=0.15)
    assert event.call_args.kwargs["severity"].name == severity
    event.return_value.publish.assert_called_once()


def test_coloc_result_without_data_has_no_pairs():
    assert ColocResult(names=NAMES, baselines={}, drops={}, max_drop=0.15).shared_pairs == []
