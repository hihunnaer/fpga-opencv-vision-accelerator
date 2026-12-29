// Gate (c) helper: read frames (frameio.h format), binarize (+optional 3x3 opening), label with the BFS
// oracle, write per frame: uint32 nblobs, then nblobs x 7 int64 {xmin,ymin,w,h,area,sum_x,sum_y}
// in canonical sorted order.
// usage: bfs_gate in.bin out.bin
#include <cstdio>
#include "bfs_oracle.h"
#include "frameio.h"
#include "pixproc.h"

int main(int argc, char** argv) {
    if (argc != 3) { fprintf(stderr, "usage: %s frames.bin out.bin\n", argv[0]); return 2; }
    FILE* fi = fopen(argv[1], "rb");
    FILE* fo = fopen(argv[2], "wb");
    if (!fi || !fo) { perror("open"); return 2; }
    FrameDesc d;
    BfsOracle bfs;
    std::vector<uint8_t> mask, tmp;
    std::vector<Blob> blobs;
    int nf = 0, r;
    while ((r = read_frame(fi, d)) == 1) {
        int N = d.w * d.h;
        mask.resize(N);
        binarize(d.pix.data(), N, d.thresh, d.polarity, d.mask_mode, mask.data());
        if (d.morph_en) morph_open3(mask.data(), d.w, d.h, tmp);
        bfs.label(mask.data(), d.w, d.h, d.min_area, blobs);
        uint32_t n = blobs.size();
        fwrite(&n, 4, 1, fo);
        for (auto& b : blobs) {
            int64_t v[7] = {b.xmin, b.ymin, b.w, b.h, b.area, b.sum_x, b.sum_y};
            fwrite(v, 8, 7, fo);
        }
        nf++;
    }
    fclose(fo);
    if (r < 0) { fprintf(stderr, "format error at frame %d\n", nf); return 1; }
    fprintf(stderr, "bfs_gate: %d frames\n", nf);
    return 0;
}
