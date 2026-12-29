// dct_quant.h - see dct_quant.cpp (NOT RUN in Vitis HLS in this project)
#ifndef DCT_QUANT_H
#define DCT_QUANT_H
#include <stdint.h>

void dct_quant(const int16_t in[64], const uint8_t qt[64], int16_t out[64]);

#endif
