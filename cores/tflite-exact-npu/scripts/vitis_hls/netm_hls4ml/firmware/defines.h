#ifndef DEFINES_H_
#define DEFINES_H_

#include "ap_fixed.h"
#include "ap_int.h"
#include "nnet_utils/nnet_types.h"
#include <array>
#include <cstddef>
#include <cstdio>
#include <tuple>
#include <tuple>


// hls-fpga-machine-learning insert numbers

// hls-fpga-machine-learning insert layer-precision
typedef nnet::array<ap_fixed<16,6>, 1*1> input_t;
typedef nnet::array<ap_fixed<16,6>, 1*1> layer13_t;
typedef ap_fixed<16,6> model_default_t;
typedef nnet::array<ap_fixed<37,17>, 8*1> conv2d_result_t;
typedef ap_fixed<16,6> conv2d_weight_t;
typedef ap_fixed<16,6> conv2d_bias_t;
typedef nnet::array<ap_fixed<16,6>, 8*1> layer3_t;
typedef ap_fixed<18,8> conv2d_relu_table_t;
typedef nnet::array<ap_fixed<16,6>, 8*1> layer4_t;
typedef nnet::array<ap_fixed<16,6>, 8*1> layer14_t;
typedef nnet::array<ap_fixed<40,20>, 16*1> conv2d_1_result_t;
typedef ap_fixed<16,6> conv2d_1_weight_t;
typedef ap_fixed<16,6> conv2d_1_bias_t;
typedef nnet::array<ap_fixed<16,6>, 16*1> layer6_t;
typedef ap_fixed<18,8> conv2d_1_relu_table_t;
typedef nnet::array<ap_fixed<16,6>, 16*1> layer7_t;
typedef nnet::array<ap_fixed<16,6>, 16*1> layer15_t;
typedef nnet::array<ap_fixed<41,21>, 32*1> conv2d_2_result_t;
typedef ap_fixed<16,6> conv2d_2_weight_t;
typedef ap_fixed<16,6> conv2d_2_bias_t;
typedef nnet::array<ap_fixed<16,6>, 32*1> layer9_t;
typedef ap_fixed<18,8> conv2d_2_relu_table_t;
typedef nnet::array<ap_fixed<16,6>, 32*1> layer10_t;
typedef nnet::array<ap_fixed<42,22>, 10*1> result_t;
typedef ap_fixed<16,6> dense_weight_t;
typedef ap_fixed<16,6> dense_bias_t;
typedef ap_uint<1> layer12_index;

// hls-fpga-machine-learning insert emulator-defines


#endif
