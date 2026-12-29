// Front-end reference helpers for the testbench: binarize, 3x3 opening, label-allocation count.
// Written from the spec (docs/spec.md 2.1, 2.2, 3.2), independent of the golden Python model.
#pragma once
#include <cstdint>
#include <vector>

// fg = MASK_MODE ? v[0] : ((v > THRESH) ^ POLARITY)
inline void binarize(const uint8_t* img, int n, int thresh, int polarity, int mask_mode, uint8_t* out) {
    for (int i = 0; i < n; i++)
        out[i] = mask_mode ? (img[i] & 1) : (uint8_t)(((int)img[i] > thresh) ^ (polarity & 1));
}

// 3x3 opening == cv2.morphologyEx(MORPH_OPEN, ones(3,3)): erode (outside=1) then dilate (outside=0).
inline void morph_open3(uint8_t* m, int W, int H, std::vector<uint8_t>& tmp) {
    const int N = W * H;
    tmp.resize(N);
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            uint8_t v = 1;
            for (int dy = -1; dy <= 1 && v; dy++)
                for (int dx = -1; dx <= 1; dx++) {
                    int yy = y + dy, xx = x + dx;
                    if (yy < 0 || yy >= H || xx < 0 || xx >= W) continue;  // outside = 1 (neutral)
                    if (!m[yy * W + xx]) { v = 0; break; }
                }
            tmp[y * W + x] = v;
        }
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            uint8_t v = 0;
            for (int dy = -1; dy <= 1 && !v; dy++)
                for (int dx = -1; dx <= 1; dx++) {
                    int yy = y + dy, xx = x + dx;
                    if (yy < 0 || yy >= H || xx < 0 || xx >= W) continue;  // outside = 0 (neutral)
                    if (tmp[yy * W + xx]) { v = 1; break; }
                }
            m[y * W + x] = v;
        }
}

// Number of label allocations an 8-connected raster-scan labeller performs: foreground pixels whose
// causal neighbours (x-1,y-1),(x,y-1),(x+1,y-1),(x-1,y) are all background. This is the definition of
// labels_used (spec 3.2) before the MAX_LABELS-1 cap; overflow iff this exceeds MAX_LABELS-1.
inline int64_t count_new_labels(const uint8_t* m, int W, int H) {
    int64_t n = 0;
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) {
            if (!m[y * W + x]) continue;
            bool nb = (x > 0 && m[y * W + x - 1]);
            if (y > 0 && !nb) {
                const uint8_t* r = m + (y - 1) * W;
                nb = (x > 0 && r[x - 1]) || r[x] || (x + 1 < W && r[x + 1]);
            }
            if (!nb) n++;
        }
    return n;
}
