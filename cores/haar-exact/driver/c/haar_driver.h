/*
 * haar_driver.h -- optional C reference of the haar-exact host driver (driver/haar_driver.py).
 *
 * Everything that needs host floating point so that the accelerator output is identical to
 * cv2.CascadeClassifier::detectMultiScale (OpenCV 4.14):
 *   - scale table      (double factor accumulation, float32 scale, cvRound = round half to even)
 *   - INTER_LINEAR_EXACT per-axis coefficient tables
 *   - output record decode ([31]=trailer, [29:24] scale, [23:12] y, [11:0] x; trailer [23:0]=count)
 *   - float32 mapping to rectangles, groupRectangles (eps, union-find partition), clipping
 *
 * Build requirements: IEEE-754 binary32/64 with FLT_EVAL_METHOD == 0 (x86-64 SSE, AArch64,
 * ARMv7 VFP), default round-to-nearest-even mode, and no FMA contraction
 * (compile with -ffp-contract=off).  Cross-checked by tests/test_c_driver.py.
 */
#ifndef HAAR_DRIVER_H
#define HAAR_DRIVER_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    float sc;        /* float32 scale factor */
    int win_w;       /* window size in the original image */
    int win_h;
    int sw;          /* scaled image size */
    int sh;
    int step;        /* 1 or 2 */
    int ylimit;      /* rows y >= ylimit are not scanned */
} haar_scale_t;

typedef struct { int x, y, w, h; } haar_rect_t;
typedef struct { int scale, x, y; } haar_raw_t;

/* cvRound: round half to even (current rounding mode must be FE_TONEAREST). */
int haar_cvround(double v);
int haar_cvroundf(float v);

/* Scale table exactly as detectMultiScale builds it.  max_w/max_h == 0 means "image size".
 * Returns the number of scales written (<= cap), or -1 if cap is too small. */
int haar_scale_table(int W, int H, double scale_factor, int min_w, int min_h, int max_w, int max_h,
                     int win_w, int win_h, haar_scale_t *out, int cap);

/* INTER_LINEAR_EXACT coefficients for one axis (source length n, destination length m):
 * destination d reads src[i0[d]] and src[min(i0[d]+1, n-1)] with weights 256-c1[d], c1[d]. */
void haar_axis_coefs(int n, int m, int *i0, int *c1);

/* Decode one frame starting at words[0].  On success returns the number of window records
 * (written to out, at most cap) and sets *consumed to the number of words used including the
 * trailer.  Errors: -1 no trailer, -2 trailer count mismatch, -3 out too small. */
int haar_decode_frame(const uint32_t *words, int nwords, haar_raw_t *out, int cap, int *consumed);

/* (scale, x, y) -> unclipped rectangle in the original image (float32 mapping). */
haar_rect_t haar_map_rect(const haar_scale_t *table, haar_raw_t r);

/* cv::groupRectangles(rects, group_threshold, eps).  out/weights must hold n entries;
 * returns the number of output rectangles (weights may be NULL).  Work memory: malloc;
 * returns -1 on allocation failure. */
int haar_group_rectangles(const haar_rect_t *rects, int n, int group_threshold, double eps,
                          haar_rect_t *out, int *weights);

/* Clip to the image, dropping empty rectangles (in place); returns the new count. */
int haar_clip_rects(haar_rect_t *rects, int n, int W, int H);

/* Full post-processing: map raw windows, group (min_neighbors, eps 0.2), clip.
 * out must hold n_raw entries.  Returns the number of detections or -1. */
int haar_detections(const haar_scale_t *table, const haar_raw_t *raw, int n_raw, int W, int H,
                    int min_neighbors, haar_rect_t *out);

#ifdef __cplusplus
}
#endif
#endif /* HAAR_DRIVER_H */
