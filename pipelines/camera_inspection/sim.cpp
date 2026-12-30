// Clocked AXI drivers and monitors. All checks use the wrapper's external pins.
#include "Vcamera_inspection_top.h"
#include "../../drivers/vision.hpp"
#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>

using Dut = Vcamera_inspection_top;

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
            require(!d.m_axis_tvalid && !d.tap_tvalid && !d.edge_valid, "unexpected video or result outside frame");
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

int main(int argc, char **argv) try {
    require(argc == 5, "usage: Vcamera_inspection_top width height threshold min_area");
    auto num = [&](int i) { return static_cast<unsigned>(std::stoul(argv[i])); };
    const vision::Inspection cfg{num(1), num(2), num(3), num(4)};
    const unsigned width = cfg.width, height = cfg.height;
    Dut d;
    d.width = width;
    d.height = height;
    Axil isp = AXIL(isp);
    Axil ccl = AXIL(ccl);
    isp.init();
    ccl.init();
    d.s_axis_tvalid = d.s_axis_tuser = d.s_axis_tlast = 0;
    d.s_axis_tdata = 0;
    d.m_axis_tready = 1;
    for (int t = 0; t < 40; ++t) {
        d.rst = t < 5;
        low(d);
        high(d);
    }

    require(isp.read(0x00) == 0x49535033 && ccl.read(0x30) == 0x43434c02, "core ID mismatch");
    isp.write(0x0c, width);
    isp.write(0x10, height);
    isp.write(0x14, 12);     // RAW12
    isp.write(0x18, 0);      // RGGB
    isp.write(0x70, 0);      // YCbCr
    isp.write(0x08, 0x2001); // enable and bypass the gamma LUT

    cfg.configure([&](unsigned addr, unsigned data) { ccl.write(addr, data); });

    std::ifstream raw("frame.raw", std::ios::binary);
    const unsigned pixels = width * height;
    std::vector<unsigned> input(pixels);
    for (auto &v : input) {
        int lo = raw.get(), hi = raw.get();
        require(lo >= 0 && hi >= 0 && hi < 16, "missing or invalid RAW12 pixel");
        v = lo | (hi << 8);
    }

    std::ofstream tap("ycc.hex");
    std::ofstream edges("edges.bin", std::ios::binary);
    std::vector<uint32_t> records;
    std::mt19937 rng(417);
    Monitor source, link, sobel, sink;
    unsigned sent = 0, seen = 0, filtered = 0, cycles = 0, gaps = 0;
    bool end = false;
    for (unsigned t = 0; t < 10000000 && !end; ++t) {
        if (sent < pixels && !d.s_axis_tvalid) {
            d.s_axis_tvalid = sent == 0 || rng() % 5 != 0;
            d.s_axis_tdata = input[sent];
            d.s_axis_tuser = sent == 0;
            d.s_axis_tlast = (sent + 1) % width == 0;
            gaps += !d.s_axis_tvalid;
        }
        // Fill the record FIFO once, then apply random output backpressure.
        d.m_axis_tready = t >= 3 * pixels / 4 && rng() % 4 != 0;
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
        require(!d.framing_error, "Sobel framing error");
        if (sobel.sample(d.edge_valid, d.edge_ready, d.edge_data, 2 * d.edge_user + d.edge_last)) {
            require(filtered < pixels && d.edge_user == (filtered == 0) &&
                    d.edge_last == ((filtered + 1) % width == 0), "bad edge SOF or EOL");
            edges.put(static_cast<char>(d.edge_data));
            ++filtered;
        }
        if (sink.sample(d.m_axis_tvalid, d.m_axis_tready, d.m_axis_tdata, d.m_axis_tlast)) {
            records.push_back(d.m_axis_tdata);
            end = d.m_axis_tlast;
        }
        high(d);
        if (accepted) d.s_axis_tvalid = 0;
    }
    require(end && sent == pixels && seen == pixels && filtered == pixels, "incomplete frame");
    require(gaps && source.stalls && link.stalls && sobel.stalls && sink.stalls, "missing stall coverage");
    require(tap.good() && edges.good(), "pixel trace write failed");
    const auto n = records.size();
    require(n >= 2 && n % 5 == 2, "bad component packet length");
    const unsigned count = (n - 2) / 5;
    require(records[n-2] == (0xef000000u | std::min(count, 65535u)), "bad CCL footer");
    require((records.back() & 65535u) == 0, "overflow or abort");
    const auto peak = records.back() >> 16;
    require((isp.read(0x80) & 0x33f) == 0x200 && isp.read(0x84) == 1 && isp.read(0x88) == 1 &&
            isp.read(0x8c) == 0 && isp.read(0x90) == 0, "ISP dropped a frame or reported an error");
    require(ccl.read(0x1c) == count && ccl.read(0x20) == peak && ccl.read(0x28) == 1 &&
            ccl.read(0x2c) == 0, "CCL counter or status error");
    std::ofstream boxes("boxes.csv");
    boxes << "x,y,width,height,area,sum_x,sum_y\n";
    for (unsigned i = 0; i < count; ++i) {
        auto r = vision::Component::from_words(records.data() + 5*i);
        boxes << r.x << ',' << r.y << ',' << r.width << ',' << r.height << ','
              << r.area << ',' << r.sum_x << ',' << r.sum_y << '\n';
    }
    require(boxes.good(), "record trace write failed");
    std::ofstream stats("timing.txt");
    stats << cycles << ' ' << gaps << ' ' << source.stalls << ' ' << link.stalls << ' '
          << sobel.stalls << ' ' << sink.stalls << ' ' << count << ' ' << peak << '\n';
    d.final();
    return 0;
} catch (const std::exception &e) {
    std::cerr << "Camera inspection simulation failed: " << e.what() << '\n';
    return 1;
}
