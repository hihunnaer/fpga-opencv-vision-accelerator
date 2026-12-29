#include "bfs_oracle.h"
#include <algorithm>
#include <cstdio>

std::string blob_str(const Blob& b) {
    char buf[200];
    snprintf(buf, sizeof buf, "(x=%lld y=%lld w=%lld h=%lld area=%lld sx=%lld sy=%lld)",
             (long long)b.xmin, (long long)b.ymin, (long long)b.w, (long long)b.h, (long long)b.area,
             (long long)b.sum_x, (long long)b.sum_y);
    return buf;
}

void canonicalize(std::vector<Blob>& v) { std::sort(v.begin(), v.end()); }

bool multiset_equal(std::vector<Blob>& a, std::vector<Blob>& b) {
    if (a.size() != b.size()) return false;
    canonicalize(a);
    canonicalize(b);
    for (size_t i = 0; i < a.size(); i++)
        if (a[i] != b[i]) return false;
    return true;
}

void BfsOracle::label(const uint8_t* mask, int W, int H, int64_t min_area, std::vector<Blob>& out) {
    out.clear();
    const int N = W * H;
    if (N <= 0) return;
    if ((int)seen_.size() < N) seen_.resize(N);
    if ((int)queue_.size() < N) queue_.resize(N);
    std::fill(seen_.begin(), seen_.begin() + N, 0);
    int32_t* q = queue_.data();
    for (int s = 0; s < N; s++) {
        if (!mask[s] || seen_[s]) continue;
        // flood fill from seed s
        int head = 0, tail = 0;
        q[tail++] = s;
        seen_[s] = 1;
        int64_t area = 0, sx = 0, sy = 0;
        int xmin = W, xmax = -1, ymin = H, ymax = -1;
        while (head < tail) {
            int p = q[head++];
            int y = p / W, x = p - y * W;
            area++;
            sx += x;
            sy += y;
            if (x < xmin) xmin = x;
            if (x > xmax) xmax = x;
            if (y < ymin) ymin = y;
            if (y > ymax) ymax = y;
            int y0 = y > 0 ? y - 1 : 0, y1 = y < H - 1 ? y + 1 : H - 1;
            int x0 = x > 0 ? x - 1 : 0, x1 = x < W - 1 ? x + 1 : W - 1;
            for (int yy = y0; yy <= y1; yy++) {
                int row = yy * W;
                for (int xx = x0; xx <= x1; xx++) {
                    int n = row + xx;
                    if (mask[n] && !seen_[n]) {
                        seen_[n] = 1;
                        q[tail++] = n;
                    }
                }
            }
        }
        if (area >= min_area)
            out.push_back(Blob{xmin, ymin, (int64_t)(xmax - xmin + 1), (int64_t)(ymax - ymin + 1), area, sx, sy});
    }
    canonicalize(out);
}
