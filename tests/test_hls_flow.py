"""Run the Tcl control flow with stub commands. No synthesis happens here."""

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
TCLSH = shutil.which("tclsh")
pytestmark = pytest.mark.skipif(TCLSH is None, reason="tclsh is not installed")


@pytest.fixture
def project(tmp_path):
    for folder in ("scripts", "data", "src", "tb"):
        (tmp_path / folder).mkdir()
    shutil.copy(ROOT / "scripts/run_hls.tcl", tmp_path / "scripts")
    (tmp_path / "data/vectors.txt").write_text("sample\n")
    for suffix in ("in", "gold"):
        (tmp_path / f"data/sample_{suffix}.pgm").write_bytes(b"dummy")
    (tmp_path / "src/sobel.cpp").touch()
    (tmp_path / "tb/sobel_tb.cpp").touch()
    (tmp_path / "driver.tcl").write_text("""
        proc open_project {args} { puts "project" }
        proc add_files {args} {
            set input [lindex $args end]
            if {![file isfile $input]} { error "Unknown file: $input" }
            puts "input [file tail $input]"
        }
        foreach cmd {set_top open_solution set_part create_clock} { proc $cmd {args} {} }
        proc csim_design {} { puts "stage csim" }
        proc csynth_design {} { puts "stage synth" }
        proc cosim_design {} {
            puts "stage cosim"
            if {[file exists stop]} { error "cosim failed" }
        }
        proc export_design {args} {
            puts "stage export"
            array set opt $args
            if {$opt(-format) ne "ip_catalog" || $opt(-rtl) ne "verilog"} {
                error "Expected a Vivado IP"
            }
            if {![file exists skip_package]} {
                file mkdir [file dirname $opt(-output)]
                set f [open $opt(-output) w]
                puts $f dummy
                close $f
            }
        }
        source scripts/run_hls.tcl
    """)
    return tmp_path


def run_flow(project, *args):
    return subprocess.run(
        [TCLSH, "driver.tcl", *args], cwd=project, capture_output=True, text=True, timeout=10
    )


@pytest.mark.parametrize("args,expected", [
    ([], ["csim", "synth"]),
    (["-f", "scripts/run_hls.tcl"], ["csim", "synth"]),
    (["scripts/run_hls.tcl", "csim"], ["csim"]),
    (["csim"], ["csim"]),
    (["synth"], ["csim", "synth"]),
    (["cosim"], ["csim", "synth", "cosim"]),
    (["-f", "scripts/run_hls.tcl", "export"], ["csim", "synth", "cosim", "export"]),
])
def test_hls_stages(project, args, expected):
    result = run_flow(project, *args)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert [line.split()[1] for line in lines if line.startswith("stage ")] == expected
    for name in ("vectors.txt", "sample_in.pgm", "sample_gold.pgm"):
        assert f"input {name}" in lines
    assert (project / "build/sobel_accel.zip").is_file() == ("export" in expected)


@pytest.mark.parametrize("args", [["unknown"], ["csim", "export"]])
def test_unknown_arguments_fail_before_reset(project, args):
    result = run_flow(project, *args)
    assert result.returncode != 0 and "HLS mode" in result.stderr
    assert "project" not in result.stdout


@pytest.mark.parametrize("name", ["vectors.txt", "sample_in.pgm", "sample_gold.pgm"])
def test_missing_data_fails_before_reset(project, name):
    (project / "data" / name).unlink()
    result = run_flow(project, "export")
    assert result.returncode != 0 and name in result.stderr
    assert "project" not in result.stdout


@pytest.mark.parametrize("marker,reason", [("stop", "cosim failed"), ("skip_package", "IP archive")])
def test_failed_build_preserves_previous_export(project, marker, reason):
    build = project / "build"
    build.mkdir()
    (build / marker).touch()
    archive = build / "sobel_accel.zip"
    archive.write_bytes(b"previous")
    result = run_flow(project, "export")
    assert result.returncode != 0 and reason in result.stderr
    assert archive.read_bytes() == b"previous"
