// Streaming 3x3 Sobel edge detector.
//
// Output(y, x) = min(255, |Gx| + |Gy|) for interior pixels, 0 on the one-pixel
// frame border. Two line buffers hold rows y-2 and y-1; a 3x3 register window
// slides along the row. The loop runs (height+1) x (width+1) iterations so the
// last row and column are flushed without a separate drain loop, which keeps
// the output frame the same size as the input frame.
#include "sobel.h"

ap_uint<8> sobel_kernel(const ap_uint<8> w[3][3]) {
#pragma HLS INLINE
    // 11-bit signed is enough: each gradient is within [-1020, 1020].
    ap_int<11> gx = (w[0][2] + 2 * w[1][2] + w[2][2]) - (w[0][0] + 2 * w[1][0] + w[2][0]);
    ap_int<11> gy = (w[2][0] + 2 * w[2][1] + w[2][2]) - (w[0][0] + 2 * w[0][1] + w[0][2]);
    ap_uint<11> ax = (gx < 0) ? ap_uint<11>(-gx) : ap_uint<11>(gx);
    ap_uint<11> ay = (gy < 0) ? ap_uint<11>(-gy) : ap_uint<11>(gy);
    ap_uint<12> sum = ax + ay;
    return (sum > 255) ? ap_uint<8>(255) : ap_uint<8>(sum);
}

void sobel_accel(pixel_stream_t &in, pixel_stream_t &out, dim_t width, dim_t height) {
#pragma HLS INTERFACE axis port = in
#pragma HLS INTERFACE axis port = out
#pragma HLS INTERFACE s_axilite port = width bundle = ctrl
#pragma HLS INTERFACE s_axilite port = height bundle = ctrl
#pragma HLS INTERFACE s_axilite port = return bundle = ctrl

    static ap_uint<8> line0[MAX_WIDTH]; // row y-2
    static ap_uint<8> line1[MAX_WIDTH]; // row y-1
    ap_uint<8> win[3][3];

    // Clamp the runtime size so a bad register write cannot overrun the buffers.
    dim_t w = width, h = height;
    if (w > MAX_WIDTH) w = MAX_WIDTH;
    if (h > MAX_HEIGHT) h = MAX_HEIGHT;
    if (w < MIN_DIM) w = MIN_DIM;
    if (h < MIN_DIM) h = MIN_DIM;

rows:
    for (dim_t y = 0; y <= h; y++) {
#pragma HLS LOOP_TRIPCOUNT min = 4 max = 1081 avg = 481
    cols:
        for (dim_t x = 0; x <= w; x++) {
#pragma HLS LOOP_TRIPCOUNT min = 4 max = 1921 avg = 641
#pragma HLS PIPELINE II = 1
            ap_uint<8> top = 0, mid = 0, cur = 0;
            if (x < w) {
                top = line0[x];
                mid = line1[x];
                if (y < h) cur = in.read().data;
                line0[x] = mid;
                line1[x] = cur;
            }

            for (int r = 0; r < 3; r++) {
                win[r][0] = win[r][1];
                win[r][1] = win[r][2];
            }
            win[0][2] = top;
            win[1][2] = mid;
            win[2][2] = cur;

            // The window is centred on input pixel (y-1, x-1).
            if (y >= 1 && x >= 1) {
                dim_t oy = y - 1, ox = x - 1;
                bool border = (oy == 0) || (ox == 0) || (oy == h - 1) || (ox == w - 1);
                pixel_t p;
                p.data = border ? ap_uint<8>(0) : sobel_kernel(win);
                p.keep = 1;
                p.strb = 1;
                p.user = (oy == 0 && ox == 0);
                p.last = (ox == w - 1);
                p.id = 0;
                p.dest = 0;
                out.write(p);
            }
        }
    }
}
