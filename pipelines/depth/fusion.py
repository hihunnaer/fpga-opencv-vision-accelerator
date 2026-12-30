"""Host-side depth fusion for a synchronized pair on a common pinhole grid."""
import numpy as np

NO_DEPTH, STEREO_ONLY, TOF_ONLY, BLEND, CONFLICT = range(5)


def fuse(disparity, words, focal_px, baseline_mm, *, disparities=16, min_conf=16):
    """Return optical-axis depth (mm, zero if unusable) and a per-pixel source code.

    Input dToF ranges start at the left optical center. Both image axes have the
    same focal length and the principal point is at the center of the image.
    """
    if disparity.ndim != 2 or words.shape != disparity.shape:
        raise ValueError("expected co-registered HxW arrays")
    if disparity.dtype != np.uint8 or words.dtype != np.uint32:
        raise TypeError("expected 8-bit disparity and 32-bit primary dToF words")
    if not (np.isfinite([focal_px, baseline_mm]).all() and focal_px > 0 and baseline_mm > 0):
        raise ValueError("expected positive finite calibration")
    if not (1 <= disparities <= 255 and 0 <= min_conf <= 255):
        raise ValueError("invalid disparity count or confidence threshold")

    h, w = words.shape
    y, x = np.indices((h, w))
    r2 = (x - (w - 1) / 2) ** 2 + (y - (h - 1) / 2) ** 2
    fb = focal_px * baseline_mm
    zs = fb / np.maximum(disparity.astype(float), 1)
    stereo = (disparity > 0) & (disparity < disparities) & (zs >= 400) & (zs <= 8000)

    # Reject invalid, secondary-return or reserved-bit words. The dToF engine
    # may output a nonzero range even if its validity bit is clear.
    distance = words & 0xffff
    confidence = (words >> 16) & 255
    zt = distance / np.sqrt(1 + r2 / focal_px**2)
    tof = ((words >> 24) == 0x80) & (confidence >= min_conf) & (zt >= 400) & (zt <= 8000)

    # Accept up to half a disparity step plus a small bin-quantization margin.
    agree = np.abs(fb / np.maximum(zt, 1) - disparity) <= 0.75
    blend = stereo & tof & agree
    status = np.select([blend, stereo & tof, stereo, tof],
                       [BLEND, CONFLICT, STEREO_ONLY, TOF_ONLY], default=NO_DEPTH)
    z = np.select([blend, status == STEREO_ONLY, status == TOF_ONLY],
                  [(zs + 3 * zt) / 4, zs, zt], default=0)
    return np.rint(z).astype(np.uint16), status
