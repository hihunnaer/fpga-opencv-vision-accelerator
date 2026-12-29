// Independent connected-component oracle: explicit-queue BFS flood fill, 8-connectivity.
// Deliberately shares no code or algorithm with the union-find RTL / golden model.
#pragma once
#include <cstdint>
#include <vector>
#include <string>

struct Blob {
    int64_t xmin, ymin, w, h, area, sum_x, sum_y;
    bool operator<(const Blob& o) const {
        if (xmin != o.xmin) return xmin < o.xmin;
        if (ymin != o.ymin) return ymin < o.ymin;
        if (w != o.w) return w < o.w;
        if (h != o.h) return h < o.h;
        if (area != o.area) return area < o.area;
        if (sum_x != o.sum_x) return sum_x < o.sum_x;
        return sum_y < o.sum_y;
    }
    bool operator==(const Blob& o) const {
        return xmin == o.xmin && ymin == o.ymin && w == o.w && h == o.h && area == o.area &&
               sum_x == o.sum_x && sum_y == o.sum_y;
    }
    bool operator!=(const Blob& o) const { return !(*this == o); }
};

std::string blob_str(const Blob& b);

// Sort into the canonical (lexicographic) order used for multiset comparison.
void canonicalize(std::vector<Blob>& v);
// Multiset equality; both vectors are canonicalized in place.
bool multiset_equal(std::vector<Blob>& a, std::vector<Blob>& b);

class BfsOracle {
public:
    // mask: W*H bytes, raster order, nonzero = foreground.
    // out is cleared and filled with all components of area >= min_area, in canonical sorted order.
    // Buffers are reused across calls (no allocation once warmed up to the largest frame).
    void label(const uint8_t* mask, int W, int H, int64_t min_area, std::vector<Blob>& out);

private:
    std::vector<uint8_t> seen_;
    std::vector<int32_t> queue_;
};
