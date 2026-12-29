"""Check the report gate with synthetic nextpnr logs, without routing a design."""
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "pnr_gate", Path(__file__).resolve().parents[2] / "syn" / "pnr_gate.py"
)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def test_all_designs_and_seeds_required():
    passed = {"complete": True, "passed": True}
    results = {name: {"seeds": {str(s): passed for s in (1, 2, 3)}} for name in gate.GATED}
    assert not list(gate.gate_errors(results))
    del results["F4"]["seeds"]["2"]
    assert list(gate.gate_errors(results)) == ["F4 seed 2 is missing or incomplete"]
    assert len(list(gate.gate_errors({}))) == 12


@pytest.mark.parametrize("last,done,passed", [
    ("51.00 MHz (PASS at 50.00 MHz)", True, True),
    ("51.00 MHz (PASS at 50.00 MHz)", False, False),
    ("49.00 MHz (FAIL at 50.00 MHz)", True, False),
    ("51.00 MHz (PASS at 45.00 MHz)", True, False),
])
def test_post_route_result_wins(tmp_path, last, done, passed):
    log = tmp_path / "pnr_s1.log"
    prefix = "Info: Max frequency for clock 'clk': "
    log.write_text(prefix + "58.00 MHz (PASS at 50.00 MHz)\n" + prefix + last + "\n"
                   + ("Info: Program finished normally.\n" if done else ""))
    assert gate.parse_log(log)["passed"] is passed
