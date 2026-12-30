// Clocked AXI drivers and monitors. All checks use the wrapper's external pins.
#include "Vlocalization_top.h"
#include <cstdint>
#include <fstream>
#include <iostream>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>

using Dut = Vlocalization_top;

static void require(bool condition, const std::string &what) {
    if (!condition) throw std::runtime_error(what);
}

static void low(Dut &d)  { d.clk = 0; d.eval(); }
static void high(Dut &d) { d.clk = 1; d.eval(); }

struct Axil {
    Dut &d;
    CData &awaddr, &awvalid, &awready, &wvalid, &wready, &wstrb, &bvalid, &bready, &bresp;
    CData &araddr, &arvalid, &arready, &rvalid, &rready, &rresp;
    IData &wdata, &rdata;

    void init() {
        awvalid = wvalid = arvalid = 0;
        awaddr = araddr = wdata = 0;
        wstrb = 15;
        bready = rready = 1;
    }

    uint32_t transfer(bool write, unsigned addr, uint32_t data) {
        awaddr = araddr = addr;
        wdata = data;
        awvalid = wvalid = write;
        arvalid = !write;
        for (int t = 0; t < 100; ++t) {
            low(d);
            require(!d.m_axis_tvalid && !d.tap_tvalid, "unexpected video or result between frames");
            const bool aw = awready, w = wready, ar = arready;
            const bool done = write ? bvalid : rvalid;
            const auto resp = write ? bresp : rresp;
            const auto result = rdata;
            high(d);
            if (aw) awvalid = 0;
            if (w) wvalid = 0;
            if (ar) arvalid = 0;
            if (done) {
                require(!resp && !awvalid && !wvalid && !arvalid, "invalid AXI-Lite response");
                return result;
            }
        }
        throw std::runtime_error("AXI-Lite timeout at address " + std::to_string(addr));
    }

    void write(unsigned addr, uint32_t data) { transfer(true, addr, data); }
    uint32_t read(unsigned addr) { return transfer(false, addr, 0); }
};

#define AXIL(p) {d, d.p##_awaddr, d.p##_awvalid, d.p##_awready, d.p##_wvalid, d.p##_wready, \
                 d.p##_wstrb, d.p##_bvalid, d.p##_bready, d.p##_bresp, d.p##_araddr, \
                 d.p##_arvalid, d.p##_arready, d.p##_rvalid, d.p##_rready, d.p##_rresp, \
                 d.p##_wdata, d.p##_rdata}

struct Monitor {
    bool held = false;
    uint64_t payload = 0;
    unsigned flags = 0;
    unsigned stalls = 0;

    bool sample(bool valid, bool ready, uint64_t data, unsigned sideband) {
        require(!held || (valid && data == payload && sideband == flags),
                "stream changed under backpressure");
        held = valid && !ready;
        payload = data;
        flags = sideband;
        stalls += held;
        return valid && ready;
    }
};

static void frame(Dut &d, unsigned id, unsigned width, unsigned height,
                  std::istream &raw, std::mt19937 &rng, std::ofstream &stats) {
    const unsigned pixels = width * height;
    std::vector<unsigned> input(pixels);
    for (auto &v : input) {
        int lo = raw.get(), hi = raw.get();
        require(lo >= 0 && hi >= 0 && hi < 16, "missing or invalid RAW12 pixel");
        v = lo | (hi << 8);
    }

    std::ofstream tap("ycc" + std::to_string(id) + ".hex");
    std::ofstream output("features" + std::to_string(id) + ".hex");
    Monitor source, link, sink;
    unsigned sent = 0, seen = 0, cycles = 0, gaps = 0;
    for (unsigned t = 0; t < 2000000; ++t) {
        if (sent < pixels && !d.s_axis_tvalid) {
            d.s_axis_tvalid = sent == 0 || rng() % 5 != 0;
            d.s_axis_tdata = input[sent];
            d.s_axis_tuser = sent == 0;
            d.s_axis_tlast = (sent + 1) % width == 0;
            gaps += !d.s_axis_tvalid;
        }
        d.m_axis_tready = rng() % 4 != 0;
        low(d);
        const bool accepted = source.sample(d.s_axis_tvalid, d.s_axis_tready,
            d.s_axis_tdata, 2 * d.s_axis_tuser + d.s_axis_tlast);
        sent += accepted;
        cycles += sent > 0;
        if (link.sample(d.tap_tvalid, d.tap_tready, d.tap_tdata, 2 * d.tap_tuser + d.tap_tlast)) {
            require(seen < pixels && d.tap_tuser == (seen == 0) &&
                    d.tap_tlast == ((seen + 1) % width == 0), "bad ISP SOF or EOL");
            tap << std::hex << d.tap_tdata << '\n';
            ++seen;
        }
        const bool result = sink.sample(d.m_axis_tvalid, d.m_axis_tready,
                                        d.m_axis_tdata, d.m_axis_tlast);
        if (result) output << std::hex << d.m_axis_tdata << '\n';
        const bool end = result && d.m_axis_tlast;
        high(d);
        if (accepted) d.s_axis_tvalid = 0;
        require(d.fbe_irq == end, "feature interrupt and result TLAST disagree");
        if (end) {
            require(sent == pixels && seen == pixels && !link.held, "incorrect pixel count");
            require(gaps && source.stalls && link.stalls && sink.stalls, "missing stall coverage");
            stats << cycles << ' ' << gaps << ' ' << source.stalls << ' '
                  << link.stalls << ' ' << sink.stalls << '\n';
            return;
        }
    }
    throw std::runtime_error("result timeout after " + std::to_string(seen) + " ISP pixels");
}

int main(int argc, char **argv) try {
    require(argc == 4, "usage: Vlocalization_top width height threshold");
    const unsigned w = std::stoul(argv[1]), h = std::stoul(argv[2]), threshold = std::stoul(argv[3]);
    require(w >= 7 && w <= 1280 && h >= 7 && h <= 1024 && threshold <= 255, "bad settings");
    Dut d;
    Axil isp = AXIL(isp);
    Axil fbe = AXIL(fbe);
    isp.init();
    fbe.init();
    d.s_axis_tvalid = d.s_axis_tuser = d.s_axis_tlast = 0;
    d.s_axis_tdata = 0;
    d.m_axis_tready = 1;
    for (int t = 0; t < 40; ++t) {
        d.rst = t < 5;
        low(d);
        high(d);
    }

    require(isp.read(0x00) == 0x49535033 && fbe.read(0x80) == 0x46424533, "core ID mismatch");
    isp.write(0x0c, w);
    isp.write(0x10, h);
    isp.write(0x14, 12);     // RAW12
    isp.write(0x18, 0);      // RGGB
    isp.write(0x70, 0);      // YCbCr
    isp.write(0x08, 0x2001); // enable and bypass the gamma LUT

    fbe.write(0x04, 3);      // non-maximum suppression and descriptors
    fbe.write(0x08, threshold);
    fbe.write(0x0c, w);
    fbe.write(0x10, h);
    fbe.write(0x14, (1 << 21) - 1);
    fbe.write(0x18, 1024);
    fbe.write(0x84, 2);      // Hamming cross-check

    std::ifstream raw("frames.raw", std::ios::binary);
    std::ofstream stats("timing.txt");
    std::mt19937 rng(417);
    for (unsigned i = 0; i < 2; ++i) {
        frame(d, i, w, h, raw, rng, stats);
        const auto status = isp.read(0x80);
        require((status & 0x33f) == 0x200, "unexpected ISP status " + std::to_string(status));
        isp.write(0x80, 0x200);  // acknowledge statistics before the next SOF
        require(isp.read(0x84) == i + 1 && isp.read(0x88) == i + 1 &&
                isp.read(0x8c) == 0 && isp.read(0x90) == 0, "ISP counts or errors");
        require(fbe.read(0x1c) == 0 && fbe.read(0x20) == i + 1 &&
                fbe.read(0x34) == 0 && fbe.read(0x98) == i + 1, "feature counts, drops or errors");
    }
    d.final();
    return 0;
} catch (const std::exception &e) {
    std::cerr << "Localization simulation failed: " << e.what() << '\n';
    return 1;
}
