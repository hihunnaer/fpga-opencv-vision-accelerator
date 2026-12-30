"""Draw overlays from verified pixel coordinates, keeping the two frames separate."""
import cv2
import numpy as np


def draw_preview(path, images, corners, marker, start, end, translation):
    scale = 3
    h, w = (scale * n for n in images[0].shape)
    gap, margin, top = 20, 24, 68
    tiles = (margin, margin + w + gap)
    canvas = np.full((top + h + 66, 2 * (margin + w) + gap, 3), (33, 23, 16), np.uint8)
    white, mint, amber = (245, 244, 239), (195, 243, 62), (70, 194, 255)

    def text(x, y, value, ink=white, size=0.72):
        cv2.putText(canvas, value, (x, y), cv2.FONT_HERSHEY_SIMPLEX, size, ink, 2, cv2.LINE_AA)

    def pos(xy, frame):
        return xy * scale + (tiles[frame] + scale // 2, top + scale // 2)

    for i, x in enumerate(tiles):
        label = "01   Reference   /   ISP luma" if i == 0 else "02   Shifted   /   Matched motion"
        text(x, 43, label)
        gray = cv2.resize(images[i], (w, h), interpolation=cv2.INTER_NEAREST)
        canvas[top:top+h, x:x+w] = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        polygon = pos(corners[i], i).astype(np.int32)
        cv2.polylines(canvas, [polygon], True, amber, 3, cv2.LINE_AA)
        for point in polygon:
            cv2.circle(canvas, point, 5, amber, -1, cv2.LINE_AA)

    # Select one observed inlier per cell to show structure without hiding the scene.
    used = set()
    for a, b in zip(start, end):
        cell = tuple(a // 16)
        if cell in used or (66 <= a[0] < 126 and 34 <= a[1] < 94):
            continue
        used.add(cell)
        cv2.circle(canvas, pos(a, 0), 4, mint, -1, cv2.LINE_AA)
        for color, thickness in [((35, 28, 16), 4), (mint, 2)]:
            cv2.arrowedLine(canvas, pos(a, 1), pos(b, 1), color, thickness, cv2.LINE_AA, tipLength=0.35)
    text(margin, top+h+42, f"ArUco   #{marker}    /    host", amber)
    dx, dy = map(int, translation)
    text(tiles[1], top+h+42, f"{len(start)} exact matches    /    {dx:+d}, {dy:+d} px", mint)
    if not cv2.imwrite(str(path), canvas):
        raise OSError(f"cannot write {path}")
