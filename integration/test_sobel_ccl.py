"""End-to-end regression using the real C++ and Verilated SystemVerilog models."""

import numpy as np
import pytest

import sobel_ccl as pipeline


@pytest.fixture(scope="module")
def board():
    pipeline.build()
    return pipeline.demo.read_frame(pipeline.BOARD)


@pytest.mark.parametrize("threshold,min_area,count", [
    (127, 10, 114),
    (127, 1, 179),
    (192, 1, 268),
    (255, 1, 0),  # saturated responses must not pass a strict >255 comparison
    (0, 1, 3),
])
def test_board(board, threshold, min_area, count):
    edges, mask, blobs = pipeline.run(board, threshold, min_area)
    assert len(blobs) == count
    np.testing.assert_array_equal(mask != 0, edges > threshold)
    if min_area == 1:
        assert sum(blob[4] for blob in blobs) == np.count_nonzero(mask)


def test_incorrect_centroid_sum_is_rejected(board, monkeypatch):
    real_rtl = pipeline.rtl_blobs

    def corrupt(*args):
        blobs = real_rtl(*args)
        blobs[0] = (*blobs[0][:-1], blobs[0][-1] + 1)
        return blobs

    monkeypatch.setattr(pipeline, "rtl_blobs", corrupt)
    with pytest.raises(ValueError, match="blob 0"):
        pipeline.run(board, 127, 10)


@pytest.mark.parametrize("option,value", [("--threshold", "256"), ("--min-area", "0")])
def test_invalid_arguments(monkeypatch, option, value):
    monkeypatch.setattr("sys.argv", ["sobel_ccl.py", option, value])
    with pytest.raises(SystemExit, match="2"):
        pipeline.main()


def test_previous_output_cannot_be_its_own_input(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "BUILD", tmp_path)
    edges = tmp_path / "edges.png"
    original = pipeline.BOARD.read_bytes()
    edges.write_bytes(original)
    monkeypatch.setattr("sys.argv", ["sobel_ccl.py", str(edges)])
    with pytest.raises(SystemExit, match="2"):
        pipeline.main()
    assert edges.read_bytes() == original


@pytest.mark.parametrize("n", [4095, 4096])
def test_dense_sobel_edges_recycle_labels(board, n):
    img = np.zeros((260, 260), np.uint8)
    img[3:259:4, 3:259:4] = 255
    if n == 4095:
        img[255, 255] = 0
    stats = {}
    _, _, blobs = pipeline.run(img, 127, 1, stats)
    assert len(blobs) == n
    assert 0 < stats["peak_live"] <= (3 * img.shape[1] + 1) // 4


def test_saturated_footer_preserves_32bit_blob_count(board):
    img = np.zeros((512, 512), np.uint8)
    img[::2, ::2] = 255
    actual = pipeline.rtl_blobs(img, 127, 1)
    assert len(actual) == 65536
    assert actual == pipeline.opencv_blobs(img, 1)
