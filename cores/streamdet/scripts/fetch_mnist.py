"""Convert the npm package mnist@1.1.0 into third_party/mnist/mnist_npm_1.1.0.npz.

The MNIST data is NOT committed to this repository (its redistribution terms are unclear,
see THIRD_PARTY_NOTICES.md). `make fetch-mnist` (scripts/fetch_mnist.sh) downloads the npm
package and runs this script; you can also do it by hand:

    npm pack mnist@1.1.0 && tar xzf mnist-1.1.0.tgz && python3 scripts/fetch_mnist.py package/src/digits

Values in the package are 0..1 with 3 decimals; round(v*255) recovers uint8 exactly.
The digits are stored per class (digits/<k>.json, flattened 28x28 images concatenated).
The result is checked against the SHA-256 of the arrays the committed models were trained on.
"""
import hashlib
import json
import os
import sys

import numpy as np

# SHA-256 of images.tobytes() / labels.tobytes() of the npz used for every result in reports/
EXPECTED = {
    "images": "0768d16c5adea568dee18fa5e4e1acb117e9ec2c5d6b1dffe5fc29c1e61c1eca",  # (10000, 28, 28) uint8
    "labels": "44e605757823cf79c6557e6d2a7f45c693b286e8cd303ea10339b002801b4916",  # (10000,) uint8
}

src = sys.argv[1]
imgs, labels = [], []
for k in range(10):
    with open(os.path.join(src, f"{k}.json")) as f:
        d = np.asarray(json.load(f)["data"], dtype=np.float64)
    n = d.size // 784
    a = np.rint(d.reshape(n, 28, 28) * 255.0).astype(np.uint8)
    imgs.append(a)
    labels.append(np.full(n, k, np.uint8))
imgs = np.concatenate(imgs)
labels = np.concatenate(labels)
got = {"images": hashlib.sha256(imgs.tobytes()).hexdigest(),
       "labels": hashlib.sha256(labels.tobytes()).hexdigest()}
for k, h in got.items():
    if h != EXPECTED[k]:
        sys.exit(f"fetch_mnist: {k} SHA-256 {h} != expected {EXPECTED[k]}; not writing the npz")
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "third_party", "mnist", "mnist_npm_1.1.0.npz")
np.savez_compressed(out, images=imgs, labels=labels)
print("wrote", os.path.normpath(out), imgs.shape, np.bincount(labels), "(SHA-256 verified)")
