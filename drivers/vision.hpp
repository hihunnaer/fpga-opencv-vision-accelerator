// C++17 host driver. The caller supplies the transport for aligned 32-bit writes.
#pragma once
#include <cstdint>
#include <stdexcept>

namespace vision {
struct Inspection {
    std::uint32_t width, height, threshold, min_area;
    template<class Write>
    void configure(Write write) const {
        if (width < 3 || width > 1024 || height < 3 || height > 1024 ||
            threshold > 255 || min_area < 1 || min_area > (1u << 20))
            throw std::invalid_argument("invalid inspection configuration");
        write(0x14, width);
        write(0x18, height);
        write(0x00, threshold);
        write(0x04, 0u); // positive foreground
        write(0x08, 0u); // threshold the input bytes
        write(0x0c, 0u); // no morphological opening
        write(0x10, min_area);
    }
};

struct Component {
    std::uint32_t x, y, width, height, area, sum_x, sum_y;
    static Component from_words(const std::uint32_t* p) {
        return {p[0] & 65535u, p[0] >> 16, p[1] & 65535u, p[1] >> 16, p[2], p[3], p[4]};
    }
};
} // namespace vision
