// Self-checking testbench: drives every vector listed in vectors.txt through
// the DUT and compares pixel data and all AXI sidebands against the golden
// frames produced by python/golden.py. Returns non-zero on any mismatch.
#include <cctype>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>

#include "../src/sobel.h"

// Read the simple binary P5 format emitted by golden.py. Integer extraction
// fails on overflow, so malformed dimensions cannot reach the allocation.
static bool read_field(std::istream &f, int &value) {
    if (!std::isspace(f.peek())) return false;
    f >> std::ws;
    return std::isdigit(f.peek()) && (f >> value);
}

static bool read_pgm(const std::string &path, int &w, int &h, std::vector<unsigned char> &px) {
    std::ifstream f(path.c_str(), std::ios::binary);
    int maxval;
    if (f.get() != 'P' || f.get() != '5' ||
        !read_field(f, w) || !read_field(f, h) || !read_field(f, maxval) ||
        w < MIN_DIM || w > MAX_WIDTH || h < MIN_DIM || h > MAX_HEIGHT || maxval != 255)
        return false;
    // Do not skip arbitrary whitespace here: the first pixel can itself be 0x0a.
    const int separator = f.get();
    if (!std::isspace(separator)) return false;
    if (separator == '\r' && f.peek() == '\n') f.get();
    px.resize(static_cast<std::size_t>(w) * h);
    if (!f.read(reinterpret_cast<char *>(px.data()), px.size())) return false;
    return f.peek() == EOF && !f.bad();
}

int main() {
    FILE *list = std::fopen("vectors.txt", "r");
    if (!list) {
        std::printf("ERROR: cannot open vectors.txt\n");
        return 2;
    }
    char name[128];
    long total_mismatch = 0;
    int vectors = 0;
    while (std::fscanf(list, "%127s", name) == 1) {
        int w, h, gw, gh;
        std::vector<unsigned char> src, gold;
        if (!read_pgm(std::string(name) + "_in.pgm", w, h, src) ||
            !read_pgm(std::string(name) + "_gold.pgm", gw, gh, gold) || gw != w || gh != h) {
            std::printf("ERROR: cannot load vector %s\n", name);
            return 2;
        }

        pixel_stream_t in("in"), out("out");
        for (int y = 0; y < h; y++)
            for (int x = 0; x < w; x++) {
                pixel_t p;
                p.data = src[(size_t)y * w + x];
                p.keep = 1;
                p.strb = 1;
                p.user = (y == 0 && x == 0);
                p.last = (x == w - 1);
                p.id = 0;
                p.dest = 0;
                in.write(p);
            }

        sobel_accel(in, out, w, h);

        long data_bad = 0, side_bad = 0, missing = 0;
        for (int y = 0; y < h; y++)
            for (int x = 0; x < w; x++) {
                if (out.empty()) {
                    missing++;
                    continue;
                }
                pixel_t p = out.read();
                if ((unsigned)p.data != gold[(size_t)y * w + x]) data_bad++;
                if ((unsigned)p.user != (y == 0 && x == 0) || (unsigned)p.last != (x == w - 1) ||
                    (unsigned)p.keep != 1 || (unsigned)p.strb != 1 || (unsigned)p.id != 0 ||
                    (unsigned)p.dest != 0)
                    side_bad++;
            }
        long extra = 0;
        while (!out.empty()) {
            out.read();
            extra++;
        }
        long leftover = in.size();
        long bad = data_bad + side_bad + missing + extra + leftover;
        std::printf("%-12s %4dx%-4d data_mismatch=%ld sideband_mismatch=%ld missing=%ld extra=%ld unread_input=%ld -> %s\n",
                    name, w, h, data_bad, side_bad, missing, extra, leftover, bad ? "FAIL" : "PASS");
        total_mismatch += bad;
        vectors++;
    }
    std::fclose(list);
    if (vectors == 0) {
        std::printf("ERROR: no vectors\n");
        return 2;
    }
    std::printf("SUMMARY vectors=%d total_mismatch=%ld -> %s\n", vectors, total_mismatch,
                total_mismatch ? "FAIL" : "PASS");
    return total_mismatch ? 1 : 0;
}
