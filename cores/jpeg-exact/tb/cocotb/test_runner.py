"""pytest entry point for the jpeg-exact cocotb unit tests (Icarus).

  . .venv/bin/activate
  pytest -q tb/cocotb/test_runner.py              # all 7 tests (add -n 4 with pytest-xdist)
  pytest -q tb/cocotb/test_runner.py -k dct

Each item builds and runs one cocotb test module via cocotb_test.simulator.run
(see run_all.run_one).  tb/cocotb/run_all.py runs the same set in parallel and
also writes reports/unit_tests.json.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_all  # noqa: E402


@pytest.mark.parametrize('name', list(run_all.TESTS))
def test_unit(name):
    r = run_all.run_one(name)
    assert r['passed'], (f"{name}: {r['mismatches']} mismatches / {r['compared']} {r['unit']}; "
                         f"error={r['error']}; first={r.get('first_errors', [])[:3]}")
