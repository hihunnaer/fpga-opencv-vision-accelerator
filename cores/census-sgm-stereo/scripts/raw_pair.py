"""Make an UNRECTIFIED camera pair out of a rectified one, with exactly known ground truth.

For every raw pixel the forward camera model (cv2.undistortPoints with the same K, D, R, P that
initUndistortRectifyMap uses) gives its position in the rectified image, which is then sampled there
(bicubic). Pixels that look outside the rectified image have no data; they get reflected texture.
The ground-truth disparity lives in the rectified left frame and does not change.
"""
import cv2
import numpy as np


def rect_position(cam, w, h):
    """(h, w, 2) float64: rectified-image position seen by each raw pixel."""
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
    pts = np.stack([xs.ravel(), ys.ravel()], axis=-1)[:, None, :]
    # tight criteria: the default 5 iterations leave a visible inverse error
    crit = (cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 100, 1e-12)
    out = cv2.undistortPointsIter(pts, cam["K"], cam["D"], cam["R"], cam["P"], crit) \
        if hasattr(cv2, "undistortPointsIter") else \
        cv2.undistortPoints(pts, cam["K"], cam["D"], R=cam["R"], P=cam["P"], criteria=crit)
    return out.reshape(h, w, 2)


def distort(img, cam):
    h, w = img.shape
    m = rect_position(cam, w, h).astype(np.float32)
    return cv2.remap(img, m[..., 0], m[..., 1], cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT_101)


def raw_position(cam, pts):
    """Rectified points (n, 2) -> raw image positions (n, 2), i.e. the OpenCV rectification map."""
    K, D, R, P = cam["K"], cam["D"], cam["R"], cam["P"]
    ray = np.concatenate([(pts - P[[0, 1], [2, 2]]) / P[[0, 1], [0, 1]], np.ones((len(pts), 1))], axis=1)
    cam_ray = ray @ R                      # inverse rotation: R^T * ray
    out, _ = cv2.projectPoints(cam_ray[:, None, :], np.zeros(3), np.zeros(3), K, D)
    return out.reshape(-1, 2)
