// Binary frame file format shared by harness, bfs_gate and vlio.py (all little-endian uint32):
//   per frame: header[9] = {MAGIC_FRM, w, h, thresh, polarity, mask_mode, morph_en, min_area, flags}
//              followed by w*h uint8 pixels (raster order), padded with zeros to a multiple of 4 bytes.
//   flags[7:0]  = malformed-injection type (INJ_*), flags[31:8] = injection argument (position).
#pragma once
#include <cstdint>
#include <cstdio>
#include <vector>

enum : uint32_t { MAGIC_FRM = 0x314D5246u /* "FRM1" */, MAGIC_RES = 0x31534552u /* "RES1" */ };
enum InjType : int { INJ_NONE = 0, INJ_EARLY_EOL = 1, INJ_LATE_EOL = 2, INJ_MID_SOF = 3, INJ_STRAY = 4 };

struct FrameDesc {
    uint32_t w = 0, h = 0, thresh = 127, polarity = 0, mask_mode = 0, morph_en = 0, min_area = 0, flags = 0;
    std::vector<uint8_t> pix;
    int inj_type() const { return flags & 0xFF; }
    uint32_t inj_arg() const { return flags >> 8; }
};

// returns 1 on success, 0 on clean EOF, -1 on format error
inline int read_frame(FILE* f, FrameDesc& d) {
    uint32_t hdr[9];
    size_t n = fread(hdr, 4, 9, f);
    if (n == 0) return 0;
    if (n != 9 || hdr[0] != MAGIC_FRM) return -1;
    d.w = hdr[1]; d.h = hdr[2]; d.thresh = hdr[3]; d.polarity = hdr[4]; d.mask_mode = hdr[5];
    d.morph_en = hdr[6]; d.min_area = hdr[7]; d.flags = hdr[8];
    size_t np = (size_t)d.w * d.h, padded = (np + 3) & ~(size_t)3;
    d.pix.resize(padded);
    if (padded && fread(d.pix.data(), 1, padded, f) != padded) return -1;
    d.pix.resize(np);
    return 1;
}
