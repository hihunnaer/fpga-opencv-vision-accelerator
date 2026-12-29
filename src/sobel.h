// Streaming 3x3 Sobel edge detector for Vitis HLS.
#ifndef SOBEL_H
#define SOBEL_H

#ifdef SOBEL_HOST
#include "../host/compat.h"
#else
#include <ap_axi_sdata.h>
#include <ap_int.h>
#include <hls_stream.h>

// 8-bit grayscale pixel on AXI4-Stream. TUSER = start of frame, TLAST = end of line.
typedef ap_axiu<8, 1, 1, 1> pixel_t;
typedef hls::stream<pixel_t> pixel_stream_t;
#endif

// Compile-time maxima: they size the line buffers and the loop counters.
#define MAX_WIDTH 1920
#define MAX_HEIGHT 1080
#define MIN_DIM 3

typedef ap_uint<12> dim_t;

// Pure combinational kernel, shared by the DUT and the testbench self-check.
ap_uint<8> sobel_kernel(const ap_uint<8> w[3][3]);

void sobel_accel(pixel_stream_t &in, pixel_stream_t &out, dim_t width, dim_t height);

#endif
