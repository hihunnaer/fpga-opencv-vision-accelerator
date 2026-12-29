"""Cycle-independent reference model of rtl/h264_frontend.sv (+ stream helpers).

Stream format (Xilinx UG934, YUV 4:2:2, one pixel per beat):
    tdata[7:0]  = Y
    tdata[15:8] = Cb at even x, Cr at odd x
    tuser       = SOF, set on the first pixel (x=0, y=0) of a frame
    tlast       = EOL, set on the last pixel (x=W-1) of every line

Front-end behaviour modelled (beat by beat, independent of timing):
  * Config valid iff 1 <= W <= max_w, 1 <= H <= max_h (any size, Stretch 3: the frame is
    padded to whole MBs as golden pad_to_mbs, and the SPS crops it back).
    With a bad config every SOF beat raises ERR_CFG and is dropped together with
    all following non-SOF beats (silently).
  * While waiting for SOF after reset or after a correctly terminated frame,
    every non-SOF beat is dropped and raises ERR_DATA (one pulse per beat).
  * ERR_EARLY: tlast on a beat with x != W-1 (beat consumed).
    ERR_MISS : no tlast on the beat with x == W-1 (beat consumed).
    ERR_SOF  : tuser on a beat inside a frame (beat NOT consumed; it starts the
               next frame).
    On these three errors the 4:2:2 frame is completed with Y=Cb=Cr=128 from
    x=0 of the offending line to the last line (so a 4:2:0 chroma line made
    of a valid even line and a filled odd line is (a+128+1)>>1), the frame is
    still produced, and beats are then dropped silently until the next SOF.
  * 4:2:0 chroma = golden chroma422_to_420: (a+b+1)>>1 of 4:2:2 rows 2j, 2j+1.
  * Odd W: the last chroma column has a Cb beat but no Cr beat; its Cr is the previous Cr
    of the line (128 if W == 1).  Frames are returned padded (golden pad_to_mbs);
    .crops holds the displayed (W, H) of every frame.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h264_golden import pad_to_mbs  # noqa: E402

ERR_EARLY = 1 << 0   # early EOL
ERR_MISS = 1 << 1    # missing EOL
ERR_SOF = 1 << 2     # SOF in the middle of a frame
ERR_DATA = 1 << 3    # data beat while waiting for SOF
ERR_CFG = 1 << 4     # bad configuration


def _clip(v):
    return 0 if v < 0 else 255 if v > 255 else v


def rgb_to_ycbcr601_full(R, G, B):
    """Integer BT.601 full-range RGB -> YCbCr (all values 0..255):

        Y  = (  77*R + 150*G +  29*B + 128) >> 8
        Cb = (( -43*R -  85*G + 128*B + 128) >> 8) + 128
        Cr = (( 128*R - 107*G -  21*B + 128) >> 8) + 128

    '>>' is an arithmetic (floor) shift; every result is clipped to 0..255.
    Works on scalars (ints)."""
    y = (77 * R + 150 * G + 29 * B + 128) >> 8
    cb = ((-43 * R - 85 * G + 128 * B + 128) >> 8) + 128
    cr = ((128 * R - 107 * G - 21 * B + 128) >> 8) + 128
    return _clip(y), _clip(cb), _clip(cr)


def ycc444_to_422(C444):
    """Horizontal 2:1 chroma subsampling of one 4:4:4 chroma plane (list of rows):
    out[y][k] = (C[y][2k] + C[y][2k+1] + 1) >> 1."""
    return [[(r[2 * k] + r[2 * k + 1] + 1) >> 1 for k in range(len(r) // 2)]
            for r in C444]


def frame_to_beats(Y, Cb422, Cr422):
    """Build UG934 beats [(tdata, tuser, tlast), ...] for one 4:2:2 frame.
    Y: H rows x W; Cb422/Cr422: H rows x W/2.
    tdata = Y | (C << 8) with C = Cb422[y][x//2] at even x, Cr422[y][x//2] at odd x;
    tuser on (0,0); tlast on x = W-1 of every line."""
    H, W = len(Y), len(Y[0])
    beats = []
    for y in range(H):  # (odd W: Cb422 has ceil(W/2) columns, the last one has no Cr beat)
        for x in range(W):
            c = Cb422[y][x >> 1] if (x & 1) == 0 else Cr422[y][x >> 1]
            beats.append((Y[y][x] | (c << 8), int(x == 0 and y == 0), int(x == W - 1)))
    return beats


def cfg_ok(W, H, max_w=2048, max_h=2048):
    return 0 < W <= max_w and 0 < H <= max_h


class FrontendModel:
    """Beat-level model.  After run(): .frames (list of (Y, Cb420, Cr420, err)),
    .pulses (dict bit -> number of 1-cycle error pulses), .sticky (OR of all
    error bits), .frame_err (number of filled frames), .dropped (beats dropped),
    .accepted (beats consumed)."""

    def __init__(self, W, H, max_w=2048, max_h=2048):
        self.W, self.H = W, H
        self.ok = cfg_ok(W, H, max_w, max_h)
        self.frames = []
        self.crops = []
        self.pulses = {b: 0 for b in (ERR_EARLY, ERR_MISS, ERR_SOF, ERR_DATA, ERR_CFG)}
        self.sticky = 0
        self.frame_err = 0
        self.dropped = 0
        self.accepted = 0
        self.state = 'WAIT'

    def _err(self, bit):
        self.pulses[bit] += 1
        self.sticky |= bit

    def _emit(self, flags):
        Cr = [row[:] for row in self.Cr]
        if self.W % 2:
            for row in Cr:
                row[-1] = row[-2] if self.W > 1 else 128
        Y, U, V, crop = pad_to_mbs([row[:] for row in self.Y], [row[:] for row in self.Cb], Cr)
        self.frames.append((Y, U, V, flags))
        self.crops.append(crop)

    def _fill(self, y0, bit):
        self._err(bit)
        self.frame_err += 1
        W2 = (self.W + 1) // 2
        for y in range(y0, self.H):
            self.Y[y] = [128] * self.W
            self.Cb[y] = [128] * W2
            self.Cr[y] = [128] * W2
        self._emit(bit)
        self.state = 'DROP'

    def run(self, beats):
        W, H = self.W, self.H
        i = 0
        while i < len(beats):
            d, u, l = beats[i]
            d, u, l = int(d), int(u), int(l)
            if self.state in ('WAIT', 'DROP'):
                if not u:
                    if self.state == 'WAIT':
                        self._err(ERR_DATA)
                    self.dropped += 1
                    i += 1
                    continue
                if not self.ok:
                    self._err(ERR_CFG)
                    self.state = 'DROP'
                    self.dropped += 1
                    i += 1
                    continue
                self.Y = [[0] * W for _ in range(H)]
                self.Cb = [[0] * ((W + 1) // 2) for _ in range(H)]
                self.Cr = [[0] * ((W + 1) // 2) for _ in range(H)]
                self.x = self.y = 0
                self.state = 'FRAME'
            elif u:  # SOF inside a frame: not consumed
                self._fill(self.y, ERR_SOF)
                continue
            # pixel beat of the current frame
            i += 1
            self.accepted += 1
            x, y = self.x, self.y
            self.Y[y][x] = d & 0xFF
            (self.Cr if x & 1 else self.Cb)[y][x >> 1] = (d >> 8) & 0xFF
            xlast = x == W - 1
            if l and not xlast:
                self._fill(y, ERR_EARLY)
            elif xlast and not l:
                self._fill(y, ERR_MISS)
            elif xlast:
                self.x = 0
                self.y += 1
                if self.y == H:
                    self._emit(0)
                    self.state = 'WAIT'
            else:
                self.x += 1
        return self.frames


def run_frontend(W, H, beats, max_w=2048, max_h=2048):
    """Convenience wrapper: list of produced frames (Y, Cb420, Cr420, err_flags)."""
    return FrontendModel(W, H, max_w, max_h).run(beats)
