"""Pillow oracle helpers + JPEG marker parser."""
import io
from PIL import Image


def pillow_jpeg(img, case):
    b = io.BytesIO()
    kw = dict(optimize=False, progressive=False)
    if img.ndim == 3:
        kw['subsampling'] = 2 if case.get('sub') == '420' else 0
    if case.get('q') is not None:
        kw['quality'] = case['q']
    else:
        kw['qtables'] = [case['qt'][0]] if img.ndim == 2 else [case['qt'][0], case['qt'][1]]
    Image.fromarray(img).save(b, 'JPEG', **kw)
    return b.getvalue()


def parse_markers(data):
    """Return list of (marker, length, payload_bytes, offset). Scan is one entry 'SCAN'."""
    out, i = [], 0
    assert data[0:2] == b'\xff\xd8', 'no SOI'
    out.append(('SOI', 0, b'', 0))
    i = 2
    while i < len(data):
        assert data[i] == 0xFF, f'bad marker at {i}'
        m = data[i + 1]
        if m == 0xD9:
            out.append(('EOI', 0, b'', i))
            i += 2
            continue
        L = int.from_bytes(data[i + 2:i + 4], 'big')
        out.append(('%02X' % m, L, data[i + 4:i + 2 + L], i))
        i += 2 + L
        if m == 0xDA:
            j = i
            while not (data[j] == 0xFF and data[j + 1] not in (0x00,) and not (0xD0 <= data[j + 1] <= 0xD7)):
                j += 1
            out.append(('SCAN', j - i, data[i:j], i))
            i = j
    return out


def layout(data):
    """Compact human layout: e.g. ['SOI','E0:16','DB:67:00',...]."""
    res = []
    for m, L, p, _ in parse_markers(data):
        if m in ('SOI', 'EOI', 'SCAN'):
            res.append(m)
        elif m in ('DB', 'C4'):
            res.append(f'{m}:{L}:{p[0]:02x}')
        else:
            res.append(f'{m}:{L}')
    return res


def segment_of(data, offset):
    for m, L, p, off in parse_markers(data):
        end = off + (len(p) if m == 'SCAN' else (2 if m in ('SOI', 'EOI') else L + 2))
        if off <= offset < end:
            return m
    return 'beyond-end'
