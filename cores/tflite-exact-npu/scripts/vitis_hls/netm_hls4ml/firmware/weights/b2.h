//Numpy array shape [8]
//Min -0.192203298211
//Max 0.024338707328
//Number of zeros 0

#ifndef B2_H_
#define B2_H_

#ifndef __SYNTHESIS__
conv2d_bias_t b2[8];
#else
conv2d_bias_t b2[8] = {0.0243387073, -0.0269356743, -0.1922032982, 0.0152327353, -0.0211444106, 0.0029863748, 0.0119180074, -0.0381991304};

#endif

#endif
