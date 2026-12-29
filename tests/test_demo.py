"""CLI image handling and fail-closed verification."""
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
import demo  # noqa: E402


def invoke(monkeypatch, source, output, *args):
    monkeypatch.setattr(sys, "argv", ["demo.py", str(source), str(output), *args])
    demo.main()


def test_color_image_and_overwrite_guards(monkeypatch, tmp_path):
    img = np.zeros((17, 29, 3), np.uint8)
    img[5:11, 7:19, 1] = 59
    source, output = tmp_path / "電路板.png", tmp_path / "edges.pgm"
    source.write_bytes(cv2.imencode(".png", img)[1].tobytes())
    original = source.read_bytes()
    invoke(monkeypatch, source, output)
    expected = demo.sobel_golden(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
    np.testing.assert_array_equal(demo.read_frame(output), expected)
    with pytest.raises(SystemExit, match="2"):
        invoke(monkeypatch, source, output)
    invoke(monkeypatch, source, output, "--force")
    with pytest.raises(SystemExit, match="2"):
        invoke(monkeypatch, source, source, "--force")
    assert source.read_bytes() == original


@pytest.mark.parametrize("image", [
    np.zeros((2, 3), np.uint8), np.zeros((1081, 3), np.uint8),
    np.zeros((3, 1921), np.uint8), np.zeros((3, 3), np.uint16), None,
])
def test_invalid_frame(monkeypatch, tmp_path, image):
    source, output = tmp_path / "in.png", tmp_path / "out.png"
    source.write_bytes(b"broken" if image is None else cv2.imencode(".png", image)[1].tobytes())
    with pytest.raises(SystemExit, match="2"):
        invoke(monkeypatch, source, output)
    assert not output.exists()


def test_mismatch_keeps_previous_output(monkeypatch, tmp_path, capsys):
    def corrupt(frame, host):
        edges = demo.sobel_golden(frame)
        edges[2, 3] ^= 1
        return edges

    output = tmp_path / "edges.png"
    output.write_bytes(b"old result")
    monkeypatch.setattr(demo, "host_edges", corrupt)
    with pytest.raises(SystemExit, match="2"):
        invoke(monkeypatch, ROOT / "examples/board.png", output, "--force", "--host", "bad")
    assert "first at (3, 2)" in capsys.readouterr().err
    assert output.read_bytes() == b"old result"
