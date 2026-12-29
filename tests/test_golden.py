import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from golden import make_vectors, sobel_golden  # noqa: E402

cv2 = pytest.importorskip("cv2")


@pytest.mark.parametrize("name", list(make_vectors()))
def test_interior_matches_opencv(name):
    img = make_vectors()[name]
    gx = cv2.Sobel(img, cv2.CV_16S, 1, 0, ksize=3)
    gy = cv2.Sobel(img, cv2.CV_16S, 0, 1, ksize=3)
    ref = np.minimum(255, np.abs(gx.astype(np.int32)) + np.abs(gy.astype(np.int32))).astype(np.uint8)
    out = sobel_golden(img)
    assert np.array_equal(out[1:-1, 1:-1], ref[1:-1, 1:-1])


@pytest.mark.parametrize("name", list(make_vectors()))
def test_border_is_zero(name):
    out = sobel_golden(make_vectors()[name])
    assert not out[0].any() and not out[-1].any() and not out[:, 0].any() and not out[:, -1].any()


def test_saturates_and_flat_is_zero():
    step = np.zeros((5, 6), np.uint8)
    step[:, 3:] = 255
    assert sobel_golden(step).max() == 255
    assert not sobel_golden(np.full((5, 5), 77, np.uint8)).any()


def test_rejects_bad_input():
    with pytest.raises(ValueError):
        sobel_golden(np.zeros((2, 5), np.uint8))
    with pytest.raises(ValueError):
        sobel_golden(np.zeros((5, 5), np.float32))
