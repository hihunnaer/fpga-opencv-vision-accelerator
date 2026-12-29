"""v2.1 G3: randomly generated MobileNetV2 variants (width, depth, expansion, stride pattern, input size, head).

variant_cfg(seed) draws, with numpy's default_rng(seed): width multiplier in {0.25, 0.5, 0.75}, input size in
{48, 64, 80} (odd feature maps appear after stride-2 stages, so SAME padding of 1 on both sides is exercised),
expansion t in {2, 3, 4, 6} per stage, repeats n in [1, n_keras] per stage, a random subset of stride-2 stages,
stem stride 1 or 2 and a head width in {128, 256, 512}. Trained for one short epoch (accuracy is not the point;
bit-exactness and automatic compilation are). `python models/train_mbv2.py variant SEED OUT` writes the .tflite.
"""
import numpy as np

STAGES = [(1, 16, 1), (6, 24, 2), (6, 32, 3), (6, 64, 4), (6, 96, 3), (6, 160, 3), (6, 320, 1)]


def variant_cfg(seed):
    rng = np.random.default_rng(1000 + seed)
    alpha = float(rng.choice([0.25, 0.5, 0.75]))
    hw = int(rng.choice([48, 64, 80]))
    n_stages = int(rng.integers(5, 8))
    s2 = sorted(rng.choice(np.arange(1, n_stages), size=min(3, n_stages - 1), replace=False).tolist())
    blocks = []
    for i, (t, c, n) in enumerate(STAGES[:n_stages]):
        tt = 1 if i == 0 else int(rng.choice([2, 3, 4, 6]))
        nn = int(rng.integers(1, n + 1))
        blocks.append((tt, c, nn, 2 if i in s2 else 1))
    return dict(alpha=alpha, hw=hw, blocks=blocks, last=int(rng.choice([128, 256, 512])), first=32, classes=4,
                epochs=1, seed=seed, stem_stride=int(rng.choice([1, 2])), n_train=800, lr=1e-3)


if __name__ == "__main__":
    for s in (1, 2):
        print(s, variant_cfg(s))
