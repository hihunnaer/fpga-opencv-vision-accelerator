"""Portable platform checks. Simulations run separately via make benchmark."""
import json
import os
import re
from pathlib import Path

import pytest

import sdk
from common.namespace import PREFIX, rewrite, stage
from sdk import WORKLOADS, run
from benchmarks.report import project


def test_namespaces(tmp_path):
    owners = {}
    for name in PREFIX:
        stage(name, tmp_path)
        for file in sorted((tmp_path / name).rglob("*.*v")):
            for module in re.findall(r"^\s*module\s+(\w+)", file.read_text(), re.M):
                # Each generated StreamDet variant defines the same entry point.
                if module == "streamdet_top" and name == "streamdet" and module in owners:
                    assert owners[module].is_relative_to(tmp_path / "streamdet/generated")
                    assert file.is_relative_to(tmp_path / "streamdet/generated")
                    continue
                assert module not in owners, (module, file, owners.get(module))
                owners[module] = file
    assert {"isp_frame_guard", "jpeg_frame_guard", "ccl_sdp_ram", "stereo_sdp_ram"} <= owners.keys()
    assert (tmp_path / "jpeg-exact/gen/hdr_rom.svh").is_file()


def test_replace_exact_identifiers():
    assert rewrite('axil_regs #() reg0(); // axil_regs', 'ccl') == 'ccl_axil_regs #() reg0(); // axil_regs'
    keep = 'axil_regs_rc u(); /* axil_regs */ $display("axil_regs");'
    assert rewrite(keep, 'foo') == keep


@pytest.mark.parametrize("name, options", [
    ("inspection", dict(pair=["a", "b"])), ("depth", dict(image="a")),
    ("detection", dict(pair="ab")), ("detection", dict(pair=1)),
    ("detection", dict(pair=["a", None])), ("inspection", dict(min_area=0)),
    ("inspection", dict(threshold=256)), ("inspection", dict(threshold=False)),
    ("inspection", dict(threshold=1.5)), ("inspection", dict(min_area=True)),
    ("inspection", dict(min_area=1.0)), ("other", {}),
])
def test_sdk_rejects_ambiguous_inputs(name, options, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("SDK launched a build for invalid input")

    monkeypatch.setattr(sdk.subprocess, "run", unexpected)
    with pytest.raises(ValueError):
        run(name, **options)


def test_sdk_metrics_require_complete_object(tmp_path, monkeypatch):
    monkeypatch.setattr(sdk, "ROOT", tmp_path)
    path = tmp_path / "build/depth/metrics.json"
    path.parent.mkdir(parents=True)
    valid = dict(width=128, height=96, frames=12, cycles=247235)
    for bad in (None, [], {}, dict(valid, frames=True), dict(valid, cycles=0),
                dict(valid, width=1.5), dict(valid, height=-1)):
        path.write_text(json.dumps(bad))
        with pytest.raises(ValueError):
            sdk.metrics("depth")
    path.write_text(json.dumps(valid))
    assert sdk.metrics("depth") == valid


def test_sdk_passes_interpreter_path_to_bash(tmp_path, monkeypatch):
    # Calling a venv interpreter directly does not put it on the parent PATH.
    binary_dir = tmp_path / "virtual environment/bin"
    monkeypatch.setattr(sdk.sys, "executable", str(binary_dir / "python"))
    monkeypatch.setenv("PATH", "other-tools")
    monkeypatch.setattr(sdk, "metrics", lambda name: {"done": name})
    calls = []

    def record(command, *, cwd, check, env):
        assert cwd == sdk.ROOT and check
        assert env["PATH"].split(os.pathsep) == [str(binary_dir), "other-tools"]
        calls.append(command)

    monkeypatch.setattr(sdk.subprocess, "run", record)
    assert run("depth") == {"done": "depth"}
    assert calls == [["bash", "pipelines/depth/test.sh"]]
    assert os.environ["PATH"] == "other-tools"


def test_clock_units_and_frame_count():
    record = dict(width=200, height=100, cycles=100000, frames=2)
    assert project(record, 50) == dict(clocks_per_pixel=2.5, pixels=40000,
                                        projected_ms_per_frame=1, projected_frames_per_s=1000)
    for bad in [0, float('nan'), float('inf'), -1]:
        with pytest.raises(ValueError):
            project(record, bad)


@pytest.mark.parametrize("name", WORKLOADS)
def test_pipeline_entrypoint(name):
    entry = 'run.py' if name == 'detection' else 'test.sh'
    assert (Path(__file__).resolve().parents[1] / "pipelines" / name / entry).is_file()
