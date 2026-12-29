"""Generate a grayscale Sobel input with traces, plated holes and chip leads."""
from pathlib import Path

import cv2
import numpy as np


def board() -> np.ndarray:
    y, x = np.indices((320, 480))
    image = np.full(x.shape, 82, np.uint8)

    def pad(cx, cy, radius):
        for r, tone in [(radius + 2, 54), (radius, 137), (radius // 2, 47)]:
            cv2.circle(image, (cx, cy), r, tone, -1, cv2.LINE_AA)

    # Fan out from the four sides of the package with 45-degree bends.
    for side, reach in enumerate((240, 160, 240, 160)):
        def xy(u, v, turns=side):
            for _ in range(turns):
                u, v = -v, u
            return 240 + u, 160 + v

        for i in range(-8, 8):
            v = 8 * i + 4
            bend = 87 + (60 - abs(v)) // 2
            if reach == 240:
                offset = v
                end = reach - (14, 36, -2, 20)[(i + side) % 4]
            else:
                offset = v // 2
                end = 147 - 12 * (i % 2)
            points = [xy(75, v), xy(bend, v),
                      xy(bend + abs(offset), v + offset), xy(end, v + offset)]
            cv2.polylines(image, [np.array(points, dtype=np.int32)], False, 109 + 6 * (i % 4), 2, cv2.LINE_AA)
            if end < reach:
                pad(*points[-1], 4)
            cv2.rectangle(image, xy(67, v - 2), xy(84, v + 2), 146, -1)
            cv2.rectangle(image, xy(69, v - 1), xy(79, v + 1), 214, -1)

    for cx in (22, 458):
        for cy in (22, 298):
            pad(cx, cy, 12)
    for cx in (113, 367):
        for cy in (23, 297):
            for dx in (-10, 10):
                cv2.rectangle(image, (cx + dx - 5, cy - 13), (cx + dx + 5, cy + 13), 173, -1)
                cv2.rectangle(image, (cx + dx - 6, cy - 7), (cx + dx + 6, cy + 7), 47, -1)

    # Moulded package, chamfer, pin-one marker and a low-contrast die.
    for size, tone in ((69, 20), (67, 96), (64, 46)):
        outline = np.array([[-size, 10 - size], [10 - size, -size], [size, -size],
                            [size, size], [-size, size]]) + [240, 160]
        cv2.fillConvexPoly(image, outline, tone, cv2.LINE_AA)
    cv2.circle(image, (190, 110), 5, 125, -1, cv2.LINE_AA)
    cv2.rectangle(image, (201, 121), (279, 199), 97, -1)
    cv2.rectangle(image, (204, 124), (276, 196), 57, -1)
    for row in range(4):
        for col in range(4):
            left, top = 207 + 17 * col, 127 + 17 * row
            cv2.rectangle(image, (left, top), (left + 14, top + 14), 73 + 7 * (row + col), -1)

    # A soft lighting gradient exercises nonzero responses in smooth areas.
    lit = (image.astype(np.int16) + (290 - x - y // 2) // 15).astype(np.uint8)
    return cv2.GaussianBlur(lit, (3, 3), 0.6)


if __name__ == "__main__":
    if not cv2.imwrite(str(Path(__file__).with_name("board.png")), board()):
        raise OSError("Could not write board.png")
