"""Exercise the same C++ kernel used by HLS, with byte streams on the host."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
from demo import host_edges, opencv_edges  # noqa: E402
from golden import sobel_golden, write_pgm  # noqa: E402


@pytest.fixture(scope="session")
def binaries(tmp_path_factory):
    if not os.environ.get("CXX") and not any(shutil.which(c) for c in ("g++", "clang++", "cl")):
        pytest.skip("portable C++ tests require a C++17 compiler")
    out = tmp_path_factory.mktemp("host build")
    subprocess.run([sys.executable, ROOT / "scripts/build_host.py", "--out", out], check=True)
    suffix = ".exe" if os.name == "nt" else ""
    return out / ("sobel_host" + suffix), out / ("sobel_tb" + suffix)


def run_testbench(exe, directory):
    return subprocess.run([exe], cwd=directory, text=True, capture_output=True, timeout=60)


def test_checked_in_vectors(binaries):
    result = run_testbench(binaries[1], ROOT / "data")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "vectors=7 total_mismatch=0 -> PASS" in result.stdout


def test_back_to_back_size_changes(binaries, tmp_path):
    # Line buffers are static. Change width, height and contents without resetting the DUT.
    rng = np.random.default_rng(203)
    sizes = [(9, 10), (3, 1920), (1080, 3), (3, 3), (11, 13), (3, 9)]
    names = []
    for i, size in enumerate(sizes):
        frame = rng.integers(0, 256, size, dtype=np.uint8)
        frame[0, 0] = 10  # A pixel the PGM reader must not mistake for header whitespace.
        names.append(f"frame{i}")
        write_pgm(tmp_path / f"frame{i}_in.pgm", frame)
        write_pgm(tmp_path / f"frame{i}_gold.pgm", opencv_edges(frame))
    (tmp_path / "vectors.txt").write_text("\n".join(names) + "\n")
    result = run_testbench(binaries[1], tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"vectors={len(sizes)} total_mismatch=0" in result.stdout


@pytest.mark.parametrize("size", [(3, 3), (11, 19), (1080, 1920)])
def test_three_way_pixel_match(binaries, size):
    frame = np.random.default_rng(123).integers(0, 256, size, dtype=np.uint8)
    output = host_edges(frame, binaries[0])
    np.testing.assert_array_equal(output, sobel_golden(frame))
    np.testing.assert_array_equal(output, opencv_edges(frame))


@pytest.mark.parametrize(("width", "height", "length"), [
    ("3", "3", 8), ("3", "3", 10), ("2", "3", 6), ("1921", "3", 5763),
    ("3", "1081", 3243), ("3x", "3", 9), ("3", "-1", 9),
])
def test_bad_raw_frame_rejected(binaries, width, height, length):
    result = subprocess.run(
        [binaries[0], width, height], input=bytes(length), capture_output=True, timeout=5
    )
    assert result.returncode != 0
    assert result.stderr and not result.stdout


@pytest.mark.parametrize("invalid", [
    b"P5\n3 3\n255\n" + bytes(8),
    b"P5\n999999999999 3\n255\n" + bytes(9),
    b"P5\n2 3\n255\n" + bytes(6),
])
def test_malformed_test_vector(binaries, tmp_path, invalid):
    (tmp_path / "vectors.txt").write_text("bad\n")
    (tmp_path / "bad_in.pgm").write_bytes(invalid)
    (tmp_path / "bad_gold.pgm").write_bytes(invalid)
    result = run_testbench(binaries[1], tmp_path)
    assert result.returncode != 0 and "cannot load vector" in result.stdout


def test_example_image_end_to_end(binaries, tmp_path):
    output = tmp_path / "folder" / "verified.png"
    result = subprocess.run(
        [sys.executable, ROOT / "python/demo.py", ROOT / "examples/board.png",
         output, "--host", binaries[0]],
        text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "NumPy + OpenCV + C++ | 0 pixel mismatches" in result.stdout
    expected = cv2.imread(str(ROOT / "examples/edges.png"), cv2.IMREAD_UNCHANGED)
    actual = cv2.imread(str(output), cv2.IMREAD_UNCHANGED)
    assert actual is not None and expected is not None
    np.testing.assert_array_equal(actual, expected)
