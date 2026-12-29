"""Bit-exact software model of the HLS Sobel accelerator, plus test-vector generation.

Spec: out = min(255, |Gx| + |Gy|) with the standard 3x3 Sobel kernels on interior
pixels; the one-pixel frame border is 0. Run as a script to (re)generate data/.
"""
from pathlib import Path
import numpy as np


def sobel_golden(img: np.ndarray) -> np.ndarray:
    if img.ndim != 2 or img.dtype != np.uint8 or min(img.shape) < 3:
        raise ValueError("expected a 2-D uint8 image of at least 3x3")
    p = img.astype(np.int32)
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    out = np.zeros_like(img)
    out[1:-1, 1:-1] = np.minimum(255, np.abs(gx) + np.abs(gy)).astype(np.uint8)
    return out


def make_vectors() -> dict:
    """Deterministic synthetic frames (height, width); no external images."""
    rng = np.random.default_rng(20261122)
    y, x = np.mgrid[0:48, 0:64]
    shapes = np.zeros((60, 80), np.uint8)
    shapes[10:30, 12:40] = 200
    yy, xx = np.mgrid[0:60, 0:80]
    shapes[(yy - 40) ** 2 + (xx - 55) ** 2 < 144] = 120
    return {
        "gradient": ((x * 3 + y * 2) % 256).astype(np.uint8),
        "checker": ((((y[:32, :32] // 4) + (x[:32, :32] // 4)) % 2) * 255).astype(np.uint8),
        "noise": rng.integers(0, 256, (37, 61), dtype=np.uint8),
        "shapes": shapes,
        "tiny3x3": rng.integers(0, 256, (3, 3), dtype=np.uint8),
        "narrow": rng.integers(0, 256, (17, 3), dtype=np.uint8),
        "extremes": (rng.integers(0, 2, (16, 24)) * 255).astype(np.uint8),
    }


def write_pgm(path: Path, img: np.ndarray) -> None:
    path.write_bytes(b"P5\n%d %d\n255\n" % (img.shape[1], img.shape[0]) + img.tobytes())


def main() -> None:
    data = Path(__file__).resolve().parents[1] / "data"
    data.mkdir(exist_ok=True)
    vectors = make_vectors()
    for name, img in vectors.items():
        write_pgm(data / f"{name}_in.pgm", img)
        write_pgm(data / f"{name}_gold.pgm", sobel_golden(img))
    (data / "vectors.txt").write_text("\n".join(vectors) + "\n", newline="\n")
    print(f"wrote {len(vectors)} vectors to {data}")


if __name__ == "__main__":
    main()
