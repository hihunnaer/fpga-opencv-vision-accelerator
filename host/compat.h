#pragma once

// Host-only subset for this Sobel kernel. Arithmetic uses native integer
// promotions. This does not simulate arbitrary-width expressions or AXI timing.
#ifdef __SYNTHESIS__
#error "Build synthesis without SOBEL_HOST"
#endif

#include <cstddef>
#include <cstdint>
#include <queue>
#include <stdexcept>

// Mask on assignment. Zero-initialize the window, including the first shifts
// before the kernel has received all three columns.
template <int Bits>
class ap_uint {
    static_assert(Bits > 0 && Bits <= 12, "unsupported Sobel width");
    std::uint16_t value;

public:
    constexpr ap_uint(int v = 0) : value(v & ((1 << Bits) - 1)) {}
    constexpr operator int() const { return value; }
    ap_uint operator++(int) {
        ap_uint previous = *this;
        *this = value + 1;
        return previous;
    }
};

// Both signed gradients are bounded by [-1020, 1020].
template <int Bits>
using ap_int = std::int16_t;

struct pixel_t {
    std::uint8_t data = 0, keep = 0, strb = 0;
    std::uint8_t user = 0, last = 0, id = 0, dest = 0;
};

class pixel_stream_t {
    std::queue<pixel_t> fifo;

public:
    explicit pixel_stream_t(const char * = nullptr) {}
    bool empty() const { return fifo.empty(); }
    std::size_t size() const { return fifo.size(); }
    void write(const pixel_t &p) { fifo.push(p); }
    pixel_t read() {
        if (empty()) throw std::underflow_error("read from an empty pixel stream");
        pixel_t p = fifo.front();
        fifo.pop();
        return p;
    }
};
