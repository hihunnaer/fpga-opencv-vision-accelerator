"""Encode the accepted ISP RGB24 capture in software and verify the decode."""
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cores/h264-intra-rtl/golden"))
import frontend_model
import h264_golden

QP = 28
STREAM = "isp.h264"


def encode_rgb(rgb, index):
    # The SPS can crop 4:2:0 only in steps of two. Replicate any odd edge
    # before pairing columns, so every final pair has both Cb and Cr.
    h, w, _ = rgb.shape
    even = np.pad(rgb, ((0, h % 2), (0, w % 2), (0, 0)), mode="edge")
    ycc = [[frontend_model.rgb_to_ycbcr601_full(*pixel) for pixel in row]
           for row in even.tolist()]
    y, cb, cr = np.asarray(ycc).transpose(2, 0, 1).tolist()
    y, cb, cr, crop = h264_golden.pad_to_mbs(
        y, frontend_model.ycc444_to_422(cb), frontend_model.ycc444_to_422(cr))
    result = h264_golden.encode_frame(
        y, cb, cr, QP, idr_pic_id=index % 2, deblock=True, i4=True, crop=crop)
    # Only the displayed area survives the SPS crop. Compare deblocked planes.
    width, height = crop
    recon = b"".join(np.asarray(plane, dtype=np.uint8)[:height // scale, :width // scale].tobytes()
                     for plane, scale in ((result.Y, 1), (result.Cb, 2), (result.Cr, 2)))
    return result.bytes, recon


def verify(frames):
    count, h, w, _ = frames.shape
    width, height = w + w % 2, h + h % 2
    packets, recon = zip(*(encode_rgb(rgb, i) for i, rgb in enumerate(frames)))
    Path(STREAM).write_bytes(b"".join(packets))
    expected = b"".join(recon)
    Path("isp.recon.yuv").write_bytes(expected)

    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-threads", "1", "-show_frames", "-show_entries",
        "frame=key_frame,pict_type,width,height,pix_fmt", "-of", "json", STREAM]))
    expected_frame = dict(key_frame=1, pict_type="I", width=width, height=height, pix_fmt="yuv420p")
    if len(info["frames"]) != count or any(
            not expected_frame.items() <= frame.items() for frame in info["frames"]):
        raise ValueError(f"unexpected H.264 picture format or count: {info}")
    decoded = subprocess.check_output([
        "ffmpeg", "-v", "error", "-xerror", "-nostdin", "-threads", "1",
        "-err_detect", "crccheck+bitstream+buffer+explode+careful+compliant+aggressive",
        "-i", STREAM, "-threads", "1", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"])
    if decoded != expected:
        raise ValueError("FFmpeg decode differs from the H.264 encoder's reconstruction")
    return dict(encoder="python-reference", width=width, height=height, frames=count,
                qp=QP, bytes=sum(map(len, packets)), yuv_samples=len(decoded), mismatches=0)
