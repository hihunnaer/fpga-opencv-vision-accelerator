/*
 * test_driver.c -- command interpreter used by tests/test_c_driver.py to cross-check the C
 * driver against the Python driver and OpenCV.  Reads whitespace-separated commands from stdin,
 * writes one result line per command to stdout:
 *
 *   S W H sf minw minh maxw maxh      -> n {sc_bits win_w win_h sw sh step ylimit}*n
 *                                        {i0 c1}*(sw) {i0 c1}*(sh) for each scale (x then y)
 *   G thr eps n {x y w h}*n           -> m {x y w h weight}*m
 *   D nwords {word}*nwords            -> F nframes {cnt {scale x y}*cnt}*nframes   or  E code
 *   E W H sf minN n {scale x y}*n     -> m {x y w h}*m     (table with minSize = maxSize = 0)
 *   Q                                  -> quit
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "haar_driver.h"

#define MAXS 8192

static haar_scale_t tab[MAXS];

static int rd_int(int *v) { return scanf("%d", v) == 1; }

static void die(const char *m)
{
    fprintf(stderr, "test_driver: %s\n", m);
    exit(2);
}

static void cmd_scale(void)
{
    int W, H, minw, minh, maxw, maxh, n, i, k;
    double sf;
    if (scanf("%d %d %lf %d %d %d %d", &W, &H, &sf, &minw, &minh, &maxw, &maxh) != 7)
        die("bad S");
    n = haar_scale_table(W, H, sf, minw, minh, maxw, maxh, 24, 24, tab, MAXS);
    printf("%d", n);
    for (i = 0; i < n; i++) {
        uint32_t b;
        memcpy(&b, &tab[i].sc, 4);
        printf(" %u %d %d %d %d %d %d", b, tab[i].win_w, tab[i].win_h, tab[i].sw, tab[i].sh,
               tab[i].step, tab[i].ylimit);
    }
    for (i = 0; i < n; i++) {
        int axis;
        for (axis = 0; axis < 2; axis++) {
            int src = axis ? H : W, dst = axis ? tab[i].sh : tab[i].sw;
            int *i0 = (int *)malloc((size_t)dst * sizeof(int));
            int *c1 = (int *)malloc((size_t)dst * sizeof(int));
            if (!i0 || !c1)
                die("oom");
            haar_axis_coefs(src, dst, i0, c1);
            for (k = 0; k < dst; k++)
                printf(" %d %d", i0[k], c1[k]);
            free(i0);
            free(c1);
        }
    }
    printf("\n");
}

static void cmd_group(void)
{
    int thr, n, i, m, *wt;
    double eps;
    haar_rect_t *r, *o;
    if (scanf("%d %lf %d", &thr, &eps, &n) != 3)
        die("bad G");
    r = (haar_rect_t *)malloc((size_t)(n + 1) * sizeof(haar_rect_t));
    o = (haar_rect_t *)malloc((size_t)(n + 1) * sizeof(haar_rect_t));
    wt = (int *)malloc((size_t)(n + 1) * sizeof(int));
    if (!r || !o || !wt)
        die("oom");
    for (i = 0; i < n; i++)
        if (scanf("%d %d %d %d", &r[i].x, &r[i].y, &r[i].w, &r[i].h) != 4)
            die("bad G rect");
    m = haar_group_rectangles(r, n, thr, eps, o, wt);
    printf("%d", m);
    for (i = 0; i < m; i++)
        printf(" %d %d %d %d %d", o[i].x, o[i].y, o[i].w, o[i].h, wt[i]);
    printf("\n");
    free(r);
    free(o);
    free(wt);
}

static void cmd_decode(void)
{
    int nw, i, pos = 0, nf = 0, err = 0;
    uint32_t *w;
    haar_raw_t *raw;
    char *buf;
    size_t bl = 0, bc;
    if (!rd_int(&nw))
        die("bad D");
    w = (uint32_t *)malloc((size_t)(nw + 1) * sizeof(uint32_t));
    raw = (haar_raw_t *)malloc((size_t)(nw + 1) * sizeof(haar_raw_t));
    bc = (size_t)nw * 24 + 64;
    buf = (char *)malloc(bc);
    if (!w || !raw || !buf)
        die("oom");
    for (i = 0; i < nw; i++) {
        unsigned long v;
        if (scanf("%lu", &v) != 1)
            die("bad D word");
        w[i] = (uint32_t)v;
    }
    while (pos < nw) {
        int used = 0, k;
        int c = haar_decode_frame(w + pos, nw - pos, raw, nw + 1, &used);
        if (c < 0) {
            err = c;
            break;
        }
        bl += (size_t)sprintf(buf + bl, " %d", c);
        for (k = 0; k < c; k++)
            bl += (size_t)sprintf(buf + bl, " %d %d %d", raw[k].scale, raw[k].x, raw[k].y);
        pos += used;
        nf++;
    }
    if (err)
        printf("E %d\n", err);
    else
        printf("F %d%s\n", nf, bl ? buf : "");
    free(w);
    free(raw);
    free(buf);
}

static void cmd_e2e(void)
{
    int W, H, minN, n, i, m, ns;
    double sf;
    haar_raw_t *raw;
    haar_rect_t *o;
    if (scanf("%d %d %lf %d %d", &W, &H, &sf, &minN, &n) != 5)
        die("bad E");
    ns = haar_scale_table(W, H, sf, 0, 0, 0, 0, 24, 24, tab, MAXS);
    raw = (haar_raw_t *)malloc((size_t)(n + 1) * sizeof(haar_raw_t));
    o = (haar_rect_t *)malloc((size_t)(n + 1) * sizeof(haar_rect_t));
    if (!raw || !o)
        die("oom");
    for (i = 0; i < n; i++) {
        if (scanf("%d %d %d", &raw[i].scale, &raw[i].x, &raw[i].y) != 3)
            die("bad E raw");
        if (raw[i].scale < 0 || raw[i].scale >= ns)
            die("scale index out of range");
    }
    m = haar_detections(tab, raw, n, W, H, minN, o);
    printf("%d", m);
    for (i = 0; i < m; i++)
        printf(" %d %d %d %d", o[i].x, o[i].y, o[i].w, o[i].h);
    printf("\n");
    free(raw);
    free(o);
}

int main(void)
{
    char c[8];
    while (scanf("%7s", c) == 1) {
        if (!strcmp(c, "S"))
            cmd_scale();
        else if (!strcmp(c, "G"))
            cmd_group();
        else if (!strcmp(c, "D"))
            cmd_decode();
        else if (!strcmp(c, "E"))
            cmd_e2e();
        else if (!strcmp(c, "Q"))
            break;
        else
            die("unknown command");
    }
    return 0;
}
