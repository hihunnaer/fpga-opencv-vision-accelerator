"""FFmpeg (PyAV) decode oracle."""
import av
import numpy as np


def ffmpeg_decode(stream_bytes):
    """Decode an Annex-B H.264 byte stream; returns list of (Y,U,V) uint8 arrays."""
    cc = av.CodecContext.create('h264', 'r')
    # strict mode: any syntax/semantic deviation FFmpeg can detect becomes a decode error
    cc.options = {'err_detect': 'crccheck+bitstream+buffer+explode+careful+compliant+aggressive'}
    frames = []
    for pkt in cc.parse(stream_bytes):
        frames += cc.decode(pkt)
    for pkt in cc.parse(None):          # flush the parser (else last frame lost)
        frames += cc.decode(pkt)
    frames += cc.decode(None)
    out = []
    for f in frames:
        assert f.format.name == 'yuv420p', f.format.name
        planes = []
        for p in f.planes:      # each plane with its own stride (any size, incl. cropped 2x2)
            a = np.frombuffer(bytes(p), np.uint8).reshape(p.height, p.line_size)[:, :p.width]
            planes.append(a.copy())
        out.append(tuple(planes))
    return out


def first_mismatch(rec, dec):
    """returns None or a description with MB coordinates of the first mismatch."""
    for name, a, b, s in (('Y', rec[0], dec[0], 16), ('U', rec[1], dec[1], 8), ('V', rec[2], dec[2], 8)):
        a = np.asarray(a, dtype=np.int32); b = np.asarray(b, dtype=np.int32)
        if a.shape != b.shape:
            return f'{name}: shape {a.shape} vs {b.shape}'
        d = np.argwhere(a != b)
        if len(d):
            y, x = d[0]
            return f'{name}: {len(d)} px differ, first at (x={x},y={y}) MB({x//s},{y//s}) golden={a[y,x]} ffmpeg={b[y,x]}'
    return None
