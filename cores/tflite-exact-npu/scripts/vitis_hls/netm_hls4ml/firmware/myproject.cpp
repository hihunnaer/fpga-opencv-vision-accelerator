#include <iostream>

#include "myproject.h"
#include "parameters.h"


void myproject(
    hls::stream<input_t> &input_layer,
    hls::stream<result_t> &layer12_out
) {

    // hls-fpga-machine-learning insert IO
    #pragma HLS INTERFACE axis port=input_layer,layer12_out 
    #pragma HLS DATAFLOW

    // hls-fpga-machine-learning insert load weights
#ifndef __SYNTHESIS__
    static bool loaded_weights = false;
    if (!loaded_weights) {
        nnet::load_weights_from_txt<conv2d_weight_t, 72>(w2, "w2.txt");
        nnet::load_weights_from_txt<conv2d_bias_t, 8>(b2, "b2.txt");
        nnet::load_weights_from_txt<conv2d_1_weight_t, 1152>(w5, "w5.txt");
        nnet::load_weights_from_txt<conv2d_1_bias_t, 16>(b5, "b5.txt");
        nnet::load_weights_from_txt<conv2d_2_weight_t, 4608>(w8, "w8.txt");
        nnet::load_weights_from_txt<conv2d_2_bias_t, 32>(b8, "b8.txt");
        nnet::load_weights_from_txt<dense_weight_t, 2880>(w12, "w12.txt");
        nnet::load_weights_from_txt<dense_bias_t, 10>(b12, "b12.txt");
        loaded_weights = true;    }
#endif
    // ****************************************
    // NETWORK INSTANTIATION
    // ****************************************

    // hls-fpga-machine-learning insert layers

    hls::stream<layer13_t> layer13_out("layer13_out");
    #pragma HLS STREAM variable=layer13_out depth=900

    hls::stream<conv2d_result_t> layer2_out("layer2_out");
    #pragma HLS STREAM variable=layer2_out depth=784

    hls::stream<layer3_t> layer3_out("layer3_out");
    #pragma HLS STREAM variable=layer3_out depth=784

    hls::stream<layer4_t> layer4_out("layer4_out");
    #pragma HLS STREAM variable=layer4_out depth=196

    hls::stream<layer14_t> layer14_out("layer14_out");
    #pragma HLS STREAM variable=layer14_out depth=256

    hls::stream<conv2d_1_result_t> layer5_out("layer5_out");
    #pragma HLS STREAM variable=layer5_out depth=196

    hls::stream<layer6_t> layer6_out("layer6_out");
    #pragma HLS STREAM variable=layer6_out depth=196

    hls::stream<layer7_t> layer7_out("layer7_out");
    #pragma HLS STREAM variable=layer7_out depth=49

    hls::stream<layer15_t> layer15_out("layer15_out");
    #pragma HLS STREAM variable=layer15_out depth=81

    hls::stream<conv2d_2_result_t> layer8_out("layer8_out");
    #pragma HLS STREAM variable=layer8_out depth=49

    hls::stream<layer9_t> layer9_out("layer9_out");
    #pragma HLS STREAM variable=layer9_out depth=49

    hls::stream<layer10_t> layer10_out("layer10_out");
    #pragma HLS STREAM variable=layer10_out depth=9

    auto& layer11_out = layer10_out;
    nnet::zeropad2d_cl<input_t, layer13_t, config13>(input_layer, layer13_out); // zp2d_conv2d

    nnet::conv_2d_cl<layer13_t, conv2d_result_t, config2>(layer13_out, layer2_out, w2, b2); // conv2d

    nnet::relu<conv2d_result_t, layer3_t, relu_config3>(layer2_out, layer3_out); // conv2d_relu

    nnet::pooling2d_cl<layer3_t, layer4_t, config4>(layer3_out, layer4_out); // max_pooling2d

    nnet::zeropad2d_cl<layer4_t, layer14_t, config14>(layer4_out, layer14_out); // zp2d_conv2d_1

    nnet::conv_2d_cl<layer14_t, conv2d_1_result_t, config5>(layer14_out, layer5_out, w5, b5); // conv2d_1

    nnet::relu<conv2d_1_result_t, layer6_t, relu_config6>(layer5_out, layer6_out); // conv2d_1_relu

    nnet::pooling2d_cl<layer6_t, layer7_t, config7>(layer6_out, layer7_out); // max_pooling2d_1

    nnet::zeropad2d_cl<layer7_t, layer15_t, config15>(layer7_out, layer15_out); // zp2d_conv2d_2

    nnet::conv_2d_cl<layer15_t, conv2d_2_result_t, config8>(layer15_out, layer8_out, w8, b8); // conv2d_2

    nnet::relu<conv2d_2_result_t, layer9_t, relu_config9>(layer8_out, layer9_out); // conv2d_2_relu

    nnet::pooling2d_cl<layer9_t, layer10_t, config10>(layer9_out, layer10_out); // max_pooling2d_2

    nnet::dense<layer10_t, result_t, config12>(layer11_out, layer12_out, w12, b12); // dense

}

