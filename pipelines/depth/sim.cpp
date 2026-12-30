// Drive the two AXI-Lite banks and the raw pixel input. Neither intermediate
// stream is driven by the testbench. Observations go back to check.py as JSONL.
#include "Vdepth_boxes.h"
#include <cstdint>
#include <iostream>
#include <random>
#include <stdexcept>
#include <vector>

using Words = std::vector<uint32_t>;

static void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

static void print_words(const Words& words) {
    std::cout << "[";
    for (size_t i = 0; i < words.size(); ++i)
        std::cout << (i ? "," : "") << words[i];
    std::cout << "]";
}

struct Monitor {
    bool held = false;
    uint64_t data = 0;
    int stalls = 0;

    void sample(bool valid, bool ready, uint64_t payload) {
        check(!held || (valid && data == payload), "AXIS payload or valid changed under stall");
        held = valid && !ready;
        data = payload;
        stalls += held;
    }
};

class Bench {
    Vdepth_boxes d;
    enum Bank { ST, CC };

    void tick() {
        d.eval();
        d.clk = 1;
        d.eval();
        d.clk = 0;
        d.eval();
    }

    // Issue a single full-word transaction at a time. Both cores accept
    // simultaneous AW/W when idle and present the response on the next cycle.
    void write(Bank bank, int addr, uint32_t data) {
        d.st_awaddr = addr;
        d.cc_awaddr = addr & 255;
        d.st_wdata = d.cc_wdata = data;
        d.st_awvalid = d.st_wvalid = bank == ST;
        d.cc_awvalid = d.cc_wvalid = bank == CC;
        d.eval();
        check(bank == ST ? d.st_awready && d.st_wready : d.cc_awready && d.cc_wready,
              "AXI-Lite write not accepted");
        tick();
        d.st_awvalid = d.st_wvalid = d.cc_awvalid = d.cc_wvalid = 0;
        check(bank == ST ? d.st_bvalid && !d.st_bresp : d.cc_bvalid && !d.cc_bresp,
              "AXI-Lite write response");
        tick();
    }

    uint32_t read(Bank bank, int addr) {
        d.st_araddr = addr;
        d.cc_araddr = addr & 255;
        d.st_arvalid = bank == ST;
        d.cc_arvalid = bank == CC;
        d.eval();
        check(bank == ST ? d.st_arready : d.cc_arready, "AXI-Lite read not accepted");
        tick();
        d.st_arvalid = d.cc_arvalid = 0;
        check(bank == ST ? d.st_rvalid && !d.st_rresp : d.cc_rvalid && !d.cc_rresp,
              "AXI-Lite read response");
        uint32_t data = bank == ST ? d.st_rdata : d.cc_rdata;
        tick();
        return data;
    }

    void config(int w, int h, int dy, int min_area) {
        for (int base : {0, 0x100}) {
            write(ST, base + 0x0c, w);
            write(ST, base + 0x10, h);
        }
        write(ST, 0x20, 1);    // 3x3 median
        write(ST, 0x24, 1);    // invalidate x < D
        write(ST, 0x114, 0);   // no source rows above the destination row
        const int nodes = (((w - 1) >> 4) + 2) * (((h - 1) >> 4) + 2);
        for (int cam : {0, 1}) {
            write(ST, 0x11c, cam << 15);
            for (int i = 0; i < nodes; ++i)
                write(ST, 0x120, cam ? uint32_t(dy * 32) << 16 : 0);
        }
        write(CC, 0x08, 1);    // mask on bit 0
        write(CC, 0x10, min_area);
        write(CC, 0x14, w);
        write(CC, 0x18, h);
    }

public:
    Bench() {
        d.clk = 0;
        d.st_wstrb = d.cc_wstrb = 15;
        d.st_bready = d.cc_bready = d.st_rready = d.cc_rready = 1;
        d.st_awvalid = d.st_wvalid = d.st_arvalid = 0;
        d.cc_awvalid = d.cc_wvalid = d.cc_arvalid = 0;
        d.s_axis_tvalid = d.m_axis_tready = 0;
        d.rst = 1;
        for (int i = 0; i < 4; ++i) tick();
        d.rst = 0;
        tick();
        check(read(ST, 0x1c) == 16 && read(CC, 0x30) == 0x43434c02, "unexpected core configuration");
    }

    void frame(unsigned id, int w, int h, int dy, int min_area, int profile, const Words& pair) {
        config(w, h, dy, min_area);
        Words pixels, records;
        Monitor disp, sink;
        size_t sent = 0;
        int cycles = 0, input_stalls = 0, gaps = 0;
        int blocked = profile ? 8192 : 0;
        std::mt19937 rng(700 + id);
        bool last = false;
        while (!last) {
            check(++cycles < 1000000, "simulation timeout");
            if (!d.s_axis_tvalid && sent < pair.size()) {
                // Once valid rises it stays asserted until handshake.
                if (sent == 0 || profile != 2 || rng() % 4 != 0) {
                    d.s_axis_tvalid = 1;
                    d.s_axis_tdata = pair[sent];
                    d.s_axis_tuser = sent == 0;
                    d.s_axis_tlast = sent % w == size_t(w - 1);
                } else ++gaps;
            }
            // The first output word must wait 8192 clocks, more than enough
            // to fill the four-word FIFO during a five-word component record.
            d.m_axis_tready = !blocked && (profile == 0 || rng() % 3 == 0);
            d.eval();
            const bool take = d.s_axis_tvalid && d.s_axis_tready;
            input_stalls += d.s_axis_tvalid && !d.s_axis_tready;
            const uint32_t packed = d.tap_disp | (d.tap_mask << 8);
            disp.sample(d.tap_valid, d.tap_ready, packed | (d.tap_sof << 9) | (d.tap_eol << 10));
            if (d.tap_valid && d.tap_ready) {
                check(d.tap_sof == pixels.empty(), "bad disparity SOF");
                check(d.tap_eol == (pixels.size() % w == size_t(w - 1)), "bad disparity EOL");
                pixels.push_back(packed);
            }
            sink.sample(d.m_axis_tvalid, d.m_axis_tready,
                        (uint64_t(d.m_axis_tlast) << 32) | d.m_axis_tdata);
            if (d.m_axis_tvalid && blocked) --blocked;
            if (d.m_axis_tvalid && d.m_axis_tready) {
                records.push_back(d.m_axis_tdata);
                last = d.m_axis_tlast;
            }
            tick();
            if (take) {
                ++sent;
                d.s_axis_tvalid = 0;
            }
        }
        check(sent == pair.size() && pixels.size() == sent, "incorrect pixel count");
        d.m_axis_tready = 1;
        for (int i = 0; i < 4; ++i) {
            check(!d.m_axis_tvalid && !d.tap_valid, "unexpected output after footer");
            tick();
        }
        check(!read(ST, 0x08) && !read(ST, 0x108) && !read(CC, 0x2c), "nonzero status");
        check(read(ST, 0x28) == id + 1 && read(ST, 0x124) == id + 1 && read(CC, 0x28) == id + 1,
              "frame counters disagree");
        check(records.size() == 5 * read(CC, 0x1c) + 2, "bad record count");
        std::cout << "{\"cycles\":" << cycles << ",\"input_stalls\":" << input_stalls
                  << ",\"input_gaps\":" << gaps << ",\"disparity_stalls\":" << disp.stalls
                  << ",\"output_stalls\":" << sink.stalls << ",\"tap\":";
        print_words(pixels);
        std::cout << ",\"records\":";
        print_words(records);
        std::cout << "}\n";
    }
};

int main(int argc, char** argv) try {
    Verilated::commandArgs(argc, argv);
    Bench bench;
    int w, h, dy, area, profile;
    unsigned id = 0;
    while (std::cin >> w >> h >> dy >> area >> profile) {
        check(w >= 16 && w <= 1024 && h >= 1 && h <= 1024, "invalid dimensions");
        Words pair(w * h);
        for (auto& word : pair)
            check(bool(std::cin >> word) && word <= 0xffff, "invalid input pair");
        bench.frame(id++, w, h, dy, area, profile, pair);
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << "depth_boxes: " << e.what() << '\n';
    return 1;
}
