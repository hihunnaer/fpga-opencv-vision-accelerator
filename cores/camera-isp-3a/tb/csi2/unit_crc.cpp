// G1: rtl/csi2_crc.sv (NB bytes per call) vs the bit-serial CRC-16 definition.
//   argv: <n_packets> <seed> <dump_file> <n_dump>
// Random packets, length 1..4096 (all lengths, including non-multiples of NB), fed
// NB bytes at a time (last chunk partial); every packet's CRC must equal the serial
// model.  The first n_dump packets are dumped (len, bytes, crc) for the Python
// cross-check against golden/csi2.py crc16_bitwise; the two CSI-2 specification
// examples are checked too.
#include <verilated.h>
#include "Vcsi2_crc.h"
#include <cstdio>
#include <cstdint>
#include <cstdlib>
#include <vector>
#include <random>

#ifndef NB
#define NB 4
#endif

static uint16_t crc_serial(const std::vector<uint8_t>& d) {
    uint16_t c = 0xFFFF;
    for (uint8_t b : d)
        for (int i = 0; i < 8; i++) {
            int x = ((b >> i) & 1) ^ (c & 1);
            c >>= 1;
            if (x) c ^= 0x8408;
        }
    return c;
}

static uint16_t crc_rtl(Vcsi2_crc* t, const std::vector<uint8_t>& d) {
    uint16_t c = 0xFFFF;
    for (size_t i = 0; i < d.size(); i += NB) {
        size_t n = std::min((size_t)NB, d.size() - i);
        uint64_t w = 0;
        for (size_t k = 0; k < n; k++) w |= (uint64_t)d[i + k] << (8 * k);
        t->c = c; t->d = w; t->n = n;
        t->eval();
        c = t->q;
    }
    return c;
}

int main(int argc, char** argv) {
    long np = atol(argv[1]);
    std::mt19937_64 rng(atol(argv[2]));
    FILE* fd = fopen(argv[3], "wb");
    long ndump = atol(argv[4]);
    VerilatedContext ctx;
    Vcsi2_crc* t = new Vcsi2_crc(&ctx);
    long bad = 0, bytes = 0, nonmult = 0;
    // specification examples
    std::vector<uint8_t> e1 = {0xFF,0x00,0x00,0x02,0xB9,0xDC,0xF3,0x72,0xBB,0xD4,0xB8,0x5A,0xC8,0x75,0xC2,0x7C,0x81,0xF8,0x05,0xDF,0xFF,0x00,0x00,0x01};
    std::vector<uint8_t> e2 = {0xFF,0x00,0x00,0x00,0x1E,0xF0,0x1E,0xC7,0x4F,0x82,0x78,0xC5,0x82,0xE0,0x8C,0x70,0xD2,0x3C,0x78,0xE9,0xFF,0x00,0x00,0x01};
    int spec_ok = (crc_rtl(t, e1) == 0x00F0) && (crc_rtl(t, e2) == 0xE569) && crc_serial(e1) == 0x00F0 && crc_serial(e2) == 0xE569;
    std::vector<uint8_t> d;
    for (long p = 0; p < np; p++) {
        size_t len = 1 + rng() % 4096;
        d.resize(len);
        for (auto& b : d) b = rng() & 0xFF;
        uint16_t a = crc_rtl(t, d), s = crc_serial(d);
        if (a != s) { if (bad < 5) fprintf(stderr, "packet %ld len %zu: rtl %04x serial %04x\n", p, len, a, s); bad++; }
        bytes += len;
        nonmult += (len % NB) != 0;
        if (p < ndump) { uint32_t l = len; fwrite(&l, 4, 1, fd); fwrite(d.data(), 1, len, fd); fwrite(&s, 2, 1, fd); }
    }
    fclose(fd);
    printf("RESULT nb=%d packets=%ld bytes=%ld nonmultiple=%ld mismatches=%ld spec_examples=%d\n", NB, np, bytes, nonmult, bad, spec_ok);
    delete t;
    return 0;
}
