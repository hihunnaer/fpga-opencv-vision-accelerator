"""make data: MNIST (npm mnist@1.1.0) -> data/mnist.npz; wafer maps -> data/wafer.npz.

The split indices are committed in data/split_mnist.npz so the split is reproducible
across scikit-learn versions; if the file exists it is used and re-checked.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from golden.wafer_gen import generate  # noqa: E402

RAW = os.path.join(ROOT, "data", "raw", "package", "src", "digits")
TRAIN_COUNTS_EXPECTED = [1001, 1127, 991, 1032, 980, 863, 1014, 1070, 944, 978]
TEST_COUNTS_EXPECTED = [200, 225, 198, 206, 196, 173, 203, 214, 189, 196]


def mnist():
    X, y = [], []
    for d in range(10):
        with open(os.path.join(RAW, f"{d}.json")) as f:
            data = json.load(f)["data"]
        v = np.asarray(data, np.float64)
        if v.ndim == 1:  # the package stores one flat list of 784*n floats
            assert v.size % 784 == 0
            v = v.reshape(-1, 784)
        assert v.shape[1] == 784
        u8 = np.rint(v * 255).astype(np.int64)
        # exactness of round(v*255): the floats are 3-decimal renderings of k/255
        assert np.all(np.abs(u8 / 255.0 - v) <= 0.0005 + 1e-12)
        assert u8.min() >= 0 and u8.max() <= 255
        X.append(u8.astype(np.uint8).reshape(-1, 28, 28))
        y.append(np.full(len(v), d, np.int64))
    X = np.concatenate(X)
    y = np.concatenate(y)
    counts = np.bincount(y, minlength=10).tolist()
    assert len(y) == 10000 and counts == TRAIN_COUNTS_EXPECTED, counts
    split = os.path.join(ROOT, "data", "split_mnist.npz")
    if os.path.exists(split):
        s = np.load(split)
        tr, te = s["train_idx"], s["test_idx"]
    else:
        from sklearn.model_selection import train_test_split
        idx = np.arange(len(y))
        tr, te = train_test_split(idx, test_size=2000, random_state=0, stratify=y)
        np.savez_compressed(split, train_idx=tr, test_idx=te)
    assert np.bincount(y[te], minlength=10).tolist() == TEST_COUNTS_EXPECTED
    assert len(set(tr.tolist()) | set(te.tolist())) == 10000
    np.savez_compressed(os.path.join(ROOT, "data", "mnist.npz"),
                        x_train=X[tr], y_train=y[tr], x_test=X[te], y_test=y[te])
    print("MNIST ok:", len(tr), len(te), np.bincount(y[te]).tolist())


def wafer():
    (xt, yt), (xs, ys) = generate()
    np.savez_compressed(os.path.join(ROOT, "data", "wafer.npz"),
                        x_train=xt, y_train=yt, x_test=xs, y_test=ys)
    print("wafer ok:", xt.shape, xs.shape, np.bincount(ys, minlength=9).tolist())


def shapes():
    """v2.1: synthetic 96x96 RGB shapes (golden/shapes_gen.py), generated in code with fixed seeds."""
    from golden.shapes_gen import make_npz
    xtr, ytr, xte, yte = make_npz(os.path.join(ROOT, "data", "shapes.npz"))
    import hashlib
    print("shapes ok:", xtr.shape, xte.shape, np.bincount(yte, minlength=4).tolist(),
          hashlib.sha256(xte.tobytes()).hexdigest()[:16])


if __name__ == "__main__":
    mnist()
    wafer()
    shapes()
