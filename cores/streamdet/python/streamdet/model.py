"""PyTorch QAT model of the streamdet network (docs/contract.md §1/§2).

Fake-quant mirrors the integer pipeline of golden.py:
  * input  x = img_u8 / 255                         (scale 1/255, zp 0)
  * weight w_q = s_w[c] * clamp(rnd(w / s_w[c]), -7, 7),  s_w[c] = max|w[c]| / 7  (per out channel)
  * bias   b_q = g[c] * rnd(b / g[c]),  g[c] = s_in * s_w[c]        (when quant_bias=True)
  * hidden y = s_out * clamp(rnd((conv(x, w_q) + b_q) / s_out), 0, 255)   (ReLU + u8)
  * head   logits: s = 1/LOGIT_SCALE, sizes: s = 1/SIZE_SCALE, centre offsets (v2.2, ch12/13):
           s = 1/OFFSET_SCALE, clamp to int16
  rnd(v) = floor(v + 0.5)  (round-half-up, same as the hardware's (t + 2^(s-1)) >> s)
  All roundings use a straight-through estimator.
Activation scales s_out are EMA-calibrated (running max) while `calibrating`, then frozen.
"""
from __future__ import annotations

import torch
import torch.nn as nn
import torch.nn.functional as F

NUM_CLASSES = 10
LOGIT_SCALE = 256.0   # head logit int16 = round(logit * 256)
SIZE_SCALE = 32.0     # network regresses size/32; int16 = round(size_px)  (== size in input pixels)
OFFSET_SCALE = 8.0    # v2.2 offset head (ch12/13): network regresses (cx - cell centre)/8; int16 = round(offset_px)
HEAD_V1 = NUM_CLASSES + 2   # 12: logits + w + h (packet v1, nano, pre-v2.2 shapes/pcb models)
HEAD_V2 = NUM_CLASSES + 4   # 14: + centre offset dx, dy (packet v2, docs/contract.md §3/§4.4)
WMAX = 7              # int4 symmetric (set to 127 for the int8 fallback)
SPECS = [  # cin, cout, k, pool, kind
    (1, 8, 3, True, "u8"),
    (8, 16, 3, True, "u8"),
    (16, 32, 3, True, "u8"),
    (32, 32, 3, False, "u8"),
    (32, HEAD_V2, 1, False, "s16"),
]
SPECS_V1 = SPECS[:-1] + [(32, HEAD_V1, 1, False, "s16")]   # 12-channel head (models trained before v2.2)
# iCE40 UP5K nano variant (docs/nano.md, golden.NANO_LAYERS): pool = number of 2x2 max pools
NANO_SPECS = [
    (1, 8, 3, 2, "u8"),
    (8, 16, 3, 1, "u8"),
    (16, 16, 3, 0, "u8"),
    (16, 12, 1, 0, "s16"),
]
# PCB defect inspection (stretch 6, docs/pcb.md, golden.PCB_LAYERS): 2 input channels (reference, test)
PCB_SPECS = [(2, 8, 3, True, "u8")] + SPECS[1:]
# nano with the v2.2 offset head (packet v2; docs/nano.md §v2.2): head 16 -> 14
NANO2_SPECS = NANO_SPECS[:-1] + [(16, HEAD_V2, 1, 0, "s16")]
ARCHS = {"default": SPECS, "nano": NANO_SPECS, "nano2": NANO2_SPECS, "pcb": PCB_SPECS}


class _RoundSTE(torch.autograd.Function):
    @staticmethod
    def forward(ctx, x):
        return torch.floor(x + 0.5)

    @staticmethod
    def backward(ctx, g):
        return g


rnd = _RoundSTE.apply


class QConv(nn.Module):
    def __init__(self, cin, cout, k, kind, wmax=WMAX):
        super().__init__()
        self.conv = nn.Conv2d(cin, cout, k, padding=k // 2, bias=True)
        self.k, self.kind, self.wmax = k, kind, wmax
        self.register_buffer("s_out", torch.tensor(1.0))
        self.register_buffer("calibrated", torch.tensor(False))
        if kind == "s16":
            s = torch.full((cout,), 1.0 / LOGIT_SCALE)
            s[NUM_CLASSES:NUM_CLASSES + 2] = 1.0 / SIZE_SCALE
            s[NUM_CLASSES + 2:] = 1.0 / OFFSET_SCALE
            self.register_buffer("s_head", s)

    def w_scale(self):
        w = self.conv.weight
        return (w.detach().abs().amax(dim=(1, 2, 3)).clamp_min(1e-8) / self.wmax)

    def qweight(self):
        s = self.w_scale()
        w = self.conv.weight / s[:, None, None, None]
        return torch.clamp(rnd(w), -self.wmax, self.wmax) * s[:, None, None, None], s

    def forward(self, x, s_in, mode):
        """mode: 'float' | 'qat' (fake-quant weights/acts) | 'exact' (also quantized bias)."""
        if mode == "float":
            y = self.conv(x)
            if self.kind == "u8":
                y = F.relu(y)
                if self.training and not bool(self.calibrated):
                    self._observe(y)
            return y
        wq, sw = self.qweight()
        b = self.conv.bias
        if mode == "exact":
            g = s_in * sw
            b = rnd(b / g) * g
        y = F.conv2d(x, wq, b, padding=self.k // 2)
        if mode == "exact" and getattr(self, "m_eff", None) is not None:
            # evaluation only: use the exported integer multiplier M0/2^shift instead of
            # s_in*s_w/s_out (removes the 2^-16 multiplier approximation from the comparison)
            m = self.m_eff.to(y.dtype)[None, :, None, None]
            y = rnd((y / g.to(y.dtype)[None, :, None, None]) * m)
            lo, hi = (0, 255) if self.kind == "u8" else (-32768, 32767)
            y = torch.clamp(y, lo, hi)
            s = self.s_out if self.kind == "u8" else self.s_head[None, :, None, None]
            return y * s
        if self.kind == "u8":
            if self.training and not bool(self.calibrated):
                self._observe(F.relu(y))
            s = self.s_out
            return torch.clamp(rnd(y / s), 0, 255) * s
        s = self.s_head[None, :, None, None]
        return torch.clamp(rnd(y / s), -32768, 32767) * s

    @torch.no_grad()
    def _observe(self, y):
        m = y.detach().amax()
        # running max-ish estimate: EMA of the per-batch 99.99% value (cheap: max of a subsample)
        flat = y.detach().flatten()
        if flat.numel() > 200000:
            flat = flat[:: flat.numel() // 200000]
        q = torch.quantile(flat.float(), 0.9999)
        v = torch.maximum(q, 0.5 * m) / 255.0
        if float(self.s_out) == 1.0:
            self.s_out.copy_(v.clamp_min(1e-4))
        else:
            self.s_out.mul_(0.95).add_(0.05 * v.clamp_min(1e-4))


class StreamDet(nn.Module):
    def __init__(self, wmax=WMAX, specs=None):
        super().__init__()
        specs = [tuple(s) for s in (specs or SPECS)]
        self.specs = specs
        self.layers = nn.ModuleList([QConv(ci, co, k, kind, wmax) for ci, co, k, _, kind in specs])
        self.pool = [int(p) for _, _, _, p, _ in specs]
        for l in self.layers[:-1]:
            nn.init.kaiming_normal_(l.conv.weight, nonlinearity="relu")
            nn.init.zeros_(l.conv.bias)
        head = self.layers[-1].conv
        nn.init.normal_(head.weight, std=0.01)
        with torch.no_grad():
            head.bias.zero_()
            head.bias[:NUM_CLASSES] = -2.19
            head.bias[NUM_CLASSES:NUM_CLASSES + 2] = 0.8
            head.bias[NUM_CLASSES + 2:] = 0.0
        self.mode = "float"
        # v2.5a (reports/pcb.md): stop-gradient for the centre-offset channels: in training, ch12/13 of the
        # head are computed from the detached trunk output, so the offset L1 loss trains only the offset
        # rows of the 1x1 head and never the shared trunk. The forward values are identical (inference,
        # export and the integer model are unaffected).
        self.offset_detach = False

    def freeze_scales(self):
        for l in self.layers[:-1]:
            l.calibrated.fill_(True)

    def scales_in(self):
        s = [1.0 / 255.0]
        for l in self.layers[:-1]:
            s.append(l.s_out)
        return s

    def forward(self, img_u8):
        """img_u8: (N,C,H,W) float tensor with integer values 0..255 (C = 1, or 2 for PCB). Returns head (N,12|14,H/8,W/8):
        ch0..9 logits, ch10..11 size/32 (i.e. size_px / SIZE_SCALE), ch12..13 (14-channel head) centre offset/8."""
        x = img_u8 / 255.0
        s_in = self.scales_in()
        last = len(self.layers) - 1
        for i, l in enumerate(self.layers):
            if i == last and self.offset_detach and self.training and l.conv.out_channels > HEAD_V1:
                y = l(x, s_in[i], self.mode)
                yd = l(x.detach(), s_in[i], self.mode)
                x = torch.cat([y[:, :HEAD_V1], yd[:, HEAD_V1:]], 1)
                continue
            x = l(x, s_in[i], self.mode)
            for _ in range(self.pool[i]):
                x = F.max_pool2d(x, 2)
        return x


def head_int_scale(nch: int, dtype=torch.float32) -> torch.Tensor:
    """Per-channel factor float head -> int16 domain (logits * 256, sizes * 32, offsets * 8)."""
    s = torch.full((nch,), LOGIT_SCALE, dtype=dtype)
    s[NUM_CLASSES:NUM_CLASSES + 2] = SIZE_SCALE
    s[NUM_CLASSES + 2:] = OFFSET_SCALE
    return s


def head_to_int(head: torch.Tensor) -> torch.Tensor:
    """Float head (as produced in qat/exact mode) -> int16-domain values like golden.run_network."""
    s = head_int_scale(head.shape[1]).to(head.device)
    return torch.clamp(torch.floor(head * s[None, :, None, None] + 0.5), -32768, 32767)
