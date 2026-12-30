#include "Vinspection_top.h"
#include "verilated.h"
#include "../../drivers/vision.hpp"
#include <algorithm>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <random>
#include <vector>

using U = std::uint32_t;
static void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

int main(int argc, char **argv) try {
    if (argc != 7) return 2;
    Verilated::commandArgs(argc, argv);
    Vinspection_top t;
    const auto number = [&](int i) { return static_cast<U>(std::stoul(argv[i])); };
    const vision::Inspection cfg{number(1), number(2), number(3), number(4)};
    const U w = cfg.width, h = cfg.height, n = w*h;
    const bool fault = number(5) != 0;
    const std::string dir = argv[6];
    std::uint64_t ticks = 0;
    auto low = [&]() { t.clk=0; t.eval(); };
    auto high = [&]() { t.clk=1; t.eval(); check(++ticks < 30000000, "timeout"); };
    t.width=w; t.height=h;
    t.rst=1; t.s_axis_tvalid=0; t.m_axis_tready=0;
    t.s_axil_arvalid=0; t.s_axil_rready=1;
    t.s_axil_awvalid=0; t.s_axil_wvalid=0; t.s_axil_bready=1;
    for (int k=0; k<4; ++k) { low(); high(); }
    t.rst=0;
    cfg.configure([&](U addr, U data) {
        t.s_axil_awaddr=addr; t.s_axil_wdata=data; t.s_axil_wstrb=15;
        t.s_axil_awvalid=1; t.s_axil_wvalid=1;
        for (;;) {
            low();
            const bool a = t.s_axil_awvalid && t.s_axil_awready;
            const bool b = t.s_axil_wvalid && t.s_axil_wready;
            const bool done = t.s_axil_bvalid;
            if (done) check(!t.s_axil_bresp, "AXI write failed");
            high();
            if (a) t.s_axil_awvalid=0;
            if (b) t.s_axil_wvalid=0;
            if (done) break;
        }
    });
    std::ifstream f(dir+"/input.bin",std::ios::binary);
    std::vector<char> img(n);
    check(bool(f.read(img.data(),n)), "input truncated");
    std::ofstream edges(dir+"/edges.bin",std::ios::binary);
    std::ofstream boxes(dir+"/boxes.csv");
    std::mt19937 rnd(435);
    std::vector<U> records;
    const auto start = ticks;
    U i=0, j=0, stalls=0;
    bool blocked=false, finished=false;
    std::uint64_t held=0;
    while (!finished) {
        if (!t.s_axis_tvalid && i<n && rnd()%7) {
            t.s_axis_tvalid=1; t.s_axis_tdata=static_cast<unsigned char>(img[i]);
            t.s_axis_tuser=(i==0);
            t.s_axis_tlast=(i%w==w-1) || (fault && i==1);
        }
        t.m_axis_tready=rnd()%3 != 0;
        low();
        const bool accepted = t.s_axis_tvalid && t.s_axis_tready;
        if (t.framing_error) {
            check(fault && !t.s_axis_tready, "unexpected framing fault");
            std::cout << "{\"framing_error\":true}\n";
            return 0;
        }
        if (t.tap_valid && t.tap_ready) {
            check(j<n && t.tap_user==(j==0) && t.tap_last==(j%w==w-1), "bad edge markers");
            edges.put(static_cast<char>(t.tap_data));
            ++j;
        }
        if (t.tap_valid && !t.tap_ready) ++stalls;
        const auto word = (std::uint64_t(t.m_axis_tlast)<<32) | t.m_axis_tdata;
        if (blocked) check(t.m_axis_tvalid && held==word,"output changed while stalled");
        held=word; blocked=t.m_axis_tvalid && !t.m_axis_tready;
        if (t.m_axis_tvalid && t.m_axis_tready) {
            records.push_back(t.m_axis_tdata);
            finished=t.m_axis_tlast;
        }
        high();
        if (accepted) { ++i; t.s_axis_tvalid=0; }
    }
    check(!fault && i==n && j==n, "incomplete frame");
    const auto size=records.size();
    check(size>=2 && size%5==2, "bad result length");
    const U count=(size-2)/5;
    check(records[size-2]==(0xef000000u | std::min(count,65535u)), "bad frame footer");
    check((records.back() & 65535u)==0,"overflow or abort");
    for (U k=0; k<count; ++k) {
        const auto r=vision::Component::from_words(records.data()+5*k);
        boxes << r.x << ',' << r.y << ',' << r.width << ',' << r.height << ','
              << r.area << ',' << r.sum_x << ',' << r.sum_y << '\n';
    }
    check(edges.good() && boxes.good(), "output write failed");
    std::cout << "{\"cycles\":" << ticks-start << ",\"blobs\":" << count
              << ",\"stalls\":" << stalls << ",\"peak_live\":" << (records.back()>>16) << "}\n";
    t.final();
    return 0;
} catch(const std::exception& err) {
    std::cerr << err.what() << '\n';
    return 1;
}
