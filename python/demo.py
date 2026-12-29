"""Process one image and verify every output pixel before saving the edge map."""

import argparse
from pathlib import Path
import subprocess

import cv2
import numpy as np

from golden import sobel_golden


def read_frame(path: Path) -> np.ndarray:
    # imdecode also works with non-ASCII Windows paths via Python's file API.
    encoded = np.frombuffer(path.read_bytes(), dtype=np.uint8)
    img = cv2.imdecode(encoded, cv2.IMREAD_UNCHANGED) if encoded.size else None
    if img is None or img.dtype != np.uint8:
        raise ValueError("expected a decodable 8-bit image")
    h, w = img.shape[:2]
    if not (3 <= w <= 1920 and 3 <= h <= 1080):
        raise ValueError(f"{w}x{h} is outside the hardware limits (3..1920 by 3..1080)")
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img


def opencv_edges(img: np.ndarray) -> np.ndarray:
    gx = cv2.Sobel(img, cv2.CV_16S, 1, 0, ksize=3)
    gy = cv2.Sobel(img, cv2.CV_16S, 0, 1, ksize=3)
    edges = np.minimum(255, np.abs(gx) + np.abs(gy)).astype(np.uint8)
    edges[[0, -1], :] = 0
    edges[:, [0, -1]] = 0
    return edges


def host_edges(img: np.ndarray, host: Path) -> np.ndarray:
    h, w = img.shape
    result = subprocess.run(
        [str(host.resolve()), str(w), str(h)], input=img.tobytes(), capture_output=True, timeout=60
    )
    if result.returncode:
        raise ValueError(f"host exited with {result.returncode}: {result.stderr.decode(errors='replace').strip()}")
    if len(result.stdout) != img.size:
        raise ValueError(f"host returned {len(result.stdout)} bytes for {img.size} pixels")
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(img.shape)


def verify(actual: np.ndarray, expected: np.ndarray, name: str) -> None:
    different = actual != expected
    count = np.count_nonzero(different)
    if count:
        y, x = np.unravel_index(different.argmax(), different.shape)
        raise ValueError(
            f"{name}: {count} mismatches, first at ({x}, {y}): "
            f"{actual[y, x]} vs NumPy {expected[y, x]}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="8-bit gray or color image")
    parser.add_argument("output", type=Path, help="lossless .png or .pgm edge map")
    parser.add_argument("--host", type=Path, help="also run the portable C++ sobel_host executable")
    parser.add_argument("--force", action="store_true", help="replace a previous output")
    args = parser.parse_args()
    ext = args.output.suffix.lower()
    if ext not in {".png", ".pgm"}:
        parser.error("output must have a .png or .pgm extension")
    try:
        if args.output.exists():
            if args.input.samefile(args.output):
                parser.error("input and output must be different files")
            if not args.force:
                parser.error("output exists, choose a new path or use --force")
        img = read_frame(args.input)
        reference = sobel_golden(img)
        verify(opencv_edges(img), reference, "OpenCV")
        engines = "NumPy + OpenCV"
        edges = reference
        if args.host:
            edges = host_edges(img, args.host)
            verify(edges, reference, "C++")
            engines += " + C++"
        ok, encoded = cv2.imencode(ext, edges)
        if not ok:
            raise ValueError("failed to encode output")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("wb" if args.force else "xb") as stream:
            stream.write(encoded)
    except (OSError, ValueError, cv2.error, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))
    print(f"{img.shape[1]}x{img.shape[0]} | {engines} | 0 pixel mismatches | {args.output}")


if __name__ == "__main__":
    main()
