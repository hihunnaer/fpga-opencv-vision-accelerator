/*
 * haar_driver.c -- optional C reference of the haar-exact host driver.  See haar_driver.h.
 * Mirrors golden/haarexact/{scales,resize,group}.py and driver/haar_driver.py one to one.
 * Compile with: -std=c11 -O2 -ffp-contract=off  (link -lm).
 */
#include "haar_driver.h"

#include <math.h>
#include <stdlib.h>

#if defined(__FLT_EVAL_METHOD__) && __FLT_EVAL_METHOD__ != 0
#error "haar_driver.c needs FLT_EVAL_METHOD == 0 (float arithmetic evaluated in float)"
#endif

int haar_cvround(double v) { return (int)nearbyint(v); }
int haar_cvroundf(float v) { return (int)nearbyintf(v); }

/* Python's a // b for b > 0 */
static int py_floordiv(int a, int b)
{
    int q = a / b;
    if ((a % b != 0) && (a < 0))
        q -= 1;
    return q;
}

int haar_scale_table(int W, int H, double scale_factor, int min_w, int min_h, int max_w, int max_h,
                     int win_w, int win_h, haar_scale_t *out, int cap)
{
    float *allf = NULL, *scs = NULL;
    int nall = 0, capall = 0, nsc = 0, i, ret = -1;
    double factor = 1.0;
    int nstripes = -1;

    if (max_w == 0 || max_h == 0) {
        max_w = W;
        max_h = H;
    }
    /* all scale factors: double accumulation, float32 storage */
    for (;;) {
        if (haar_cvround((double)win_w * factor) > W || haar_cvround((double)win_h * factor) > H)
            break;
        if (nall == capall) {
            int nc = capall ? 2 * capall : 64;
            float *p = (float *)realloc(allf, (size_t)nc * sizeof(float));
            if (!p)
                goto done;
            allf = p;
            capall = nc;
        }
        allf[nall++] = (float)factor;
        factor *= scale_factor;
    }
    scs = (float *)malloc((size_t)(nall > 0 ? nall : 1) * sizeof(float));
    if (!scs)
        goto done;
    for (i = 0; i < nall; i++) {
        float sc = allf[i];
        int ww = haar_cvroundf((float)win_w * sc);
        int wh = haar_cvroundf((float)win_h * sc);
        if (ww > max_w || wh > max_h)
            break;
        if (ww < min_w || wh < min_h)
            continue;
        scs[nsc++] = sc;
    }
    if (nsc == 0 && nall > 0) {        /* fallback: the scale closest to minSize */
        long long bd = -1;
        float best = allf[0];
        for (i = 0; i < nall; i++) {
            float sc = allf[i];
            long long dw = haar_cvroundf((float)win_w * sc) - min_w;
            long long dh = haar_cvroundf((float)win_h * sc) - min_h;
            long long d = dw * dw + dh * dh;
            if (bd < 0 || d < bd) {
                bd = d;
                best = sc;
            }
        }
        scs[nsc++] = best;
    }
    if (nsc > cap)
        goto done;
    for (i = 0; i < nsc; i++) {
        float sc = scs[i];
        haar_scale_t *s = &out[i];
        int szh;
        s->sc = sc;
        s->sw = haar_cvroundf((float)W / sc);
        s->sh = haar_cvroundf((float)H / sc);
        s->step = (sc >= 2.0f) ? 1 : 2;
        if (nstripes < 0) {
            int szw0 = s->sw - win_w + 1;
            nstripes = -py_floordiv(-szw0, 32);
            if (nstripes < 1)
                nstripes = 1;
        }
        szh = s->sh - win_h + 1;
        if (szh <= 0 || s->sw - win_w + 1 <= 0) {
            s->ylimit = 0;
        } else {
            int stripe = (szh / s->step + nstripes - 1) / nstripes;
            if (stripe < 1)
                stripe = 1;
            stripe *= s->step;
            s->ylimit = nstripes * stripe < szh ? nstripes * stripe : szh;
        }
        s->win_w = haar_cvroundf((float)win_w * sc);
        s->win_h = haar_cvroundf((float)win_h * sc);
    }
    ret = nsc;
done:
    free(allf);
    free(scs);
    return ret;
}

void haar_axis_coefs(int n, int m, int *i0, int *c1)
{
    double inv = (double)m / (double)n;
    double scale = 1.0 / inv;
    int d;
    for (d = 0; d < m; d++) {
        double f = scale * ((double)d + 0.5) - 0.5;
        double fl = floor(f);
        int i = (int)fl;
        int c = (int)nearbyint((f - fl) * 256.0);
        if (i < 0 || n <= 1) {
            i = 0;
            c = 0;
        } else if (i >= n - 1) {
            i = n - 1;
            c = 0;
        }
        i0[d] = i;
        c1[d] = c;
    }
}

int haar_decode_frame(const uint32_t *words, int nwords, haar_raw_t *out, int cap, int *consumed)
{
    int k, n = 0;
    for (k = 0; k < nwords; k++) {
        uint32_t w = words[k];
        if (w >> 31) {
            if ((int)(w & 0xffffffu) != n)
                return -2;
            *consumed = k + 1;
            return n;
        }
        if (n >= cap)
            return -3;
        out[n].scale = (int)((w >> 24) & 0x3f);
        out[n].y = (int)((w >> 12) & 0xfff);
        out[n].x = (int)(w & 0xfff);
        n++;
    }
    return -1;
}

haar_rect_t haar_map_rect(const haar_scale_t *table, haar_raw_t r)
{
    const haar_scale_t *s = &table[r.scale];
    haar_rect_t o;
    o.x = haar_cvroundf((float)r.x * s->sc);
    o.y = haar_cvroundf((float)r.y * s->sc);
    o.w = s->win_w;
    o.h = s->win_h;
    return o;
}

static int imin(int a, int b) { return a < b ? a : b; }

static int similar(const haar_rect_t *a, const haar_rect_t *b, double eps)
{
    double delta = eps * (double)(imin(a->w, b->w) + imin(a->h, b->h)) * 0.5;
    return fabs((double)(a->x - b->x)) <= delta && fabs((double)(a->y - b->y)) <= delta &&
           fabs((double)(a->x + a->w - b->x - b->w)) <= delta &&
           fabs((double)(a->y + a->h - b->y - b->h)) <= delta;
}

static int uf_find(int *parent, int i)
{
    while (parent[i] != i) {
        parent[i] = parent[parent[i]];
        i = parent[i];
    }
    return i;
}

int haar_group_rectangles(const haar_rect_t *rects, int n, int group_threshold, double eps,
                          haar_rect_t *out, int *weights)
{
    int *parent = NULL, *label = NULL, *remap = NULL, *cnt = NULL;
    long long *sums = NULL;
    haar_rect_t *avg = NULL;
    int i, j, ncls = 0, nout = -1;

    if (group_threshold <= 0 || n == 0) {
        for (i = 0; i < n; i++) {
            out[i] = rects[i];
            if (weights)
                weights[i] = 1;
        }
        return n;
    }
    parent = (int *)malloc((size_t)n * sizeof(int));
    label = (int *)malloc((size_t)n * sizeof(int));
    remap = (int *)malloc((size_t)n * sizeof(int));
    cnt = (int *)calloc((size_t)n, sizeof(int));
    sums = (long long *)calloc((size_t)n * 4, sizeof(long long));
    avg = (haar_rect_t *)malloc((size_t)n * sizeof(haar_rect_t));
    if (!parent || !label || !remap || !cnt || !sums || !avg)
        goto done;
    /* partition: union-find, the smaller root wins; classes numbered by first appearance */
    for (i = 0; i < n; i++) {
        parent[i] = i;
        remap[i] = -1;
    }
    for (i = 0; i < n; i++)
        for (j = i + 1; j < n; j++)
            if (similar(&rects[i], &rects[j], eps)) {
                int ri = uf_find(parent, i), rj = uf_find(parent, j);
                if (ri != rj) {
                    if (ri < rj)
                        parent[rj] = ri;
                    else
                        parent[ri] = rj;
                }
            }
    for (i = 0; i < n; i++) {
        int r = uf_find(parent, i);
        if (remap[r] < 0)
            remap[r] = ncls++;
        label[i] = remap[r];
    }
    for (i = 0; i < n; i++) {
        long long *s = &sums[4 * label[i]];
        s[0] += rects[i].x;
        s[1] += rects[i].y;
        s[2] += rects[i].w;
        s[3] += rects[i].h;
        cnt[label[i]]++;
    }
    for (i = 0; i < ncls; i++) {
        float s = 1.f / (float)cnt[i];
        avg[i].x = haar_cvroundf((float)sums[4 * i + 0] * s);
        avg[i].y = haar_cvroundf((float)sums[4 * i + 1] * s);
        avg[i].w = haar_cvroundf((float)sums[4 * i + 2] * s);
        avg[i].h = haar_cvroundf((float)sums[4 * i + 3] * s);
    }
    nout = 0;
    for (i = 0; i < ncls; i++) {
        haar_rect_t r1 = avg[i];
        int n1 = cnt[i], keep = 1;
        if (n1 <= group_threshold)
            continue;
        for (j = 0; j < ncls; j++) {
            int n2 = cnt[j], dx, dy;
            haar_rect_t r2;
            if (j == i || n2 <= group_threshold)
                continue;
            r2 = avg[j];
            dx = haar_cvround((double)r2.w * eps);
            dy = haar_cvround((double)r2.h * eps);
            if (r1.x >= r2.x - dx && r1.y >= r2.y - dy && r1.x + r1.w <= r2.x + r2.w + dx &&
                r1.y + r1.h <= r2.y + r2.h + dy && (n2 > (n1 > 3 ? n1 : 3) || n1 < 3)) {
                keep = 0;
                break;
            }
        }
        if (keep) {
            out[nout] = r1;
            if (weights)
                weights[nout] = n1;
            nout++;
        }
    }
done:
    free(parent);
    free(label);
    free(remap);
    free(cnt);
    free(sums);
    free(avg);
    return nout;
}

int haar_clip_rects(haar_rect_t *rects, int n, int W, int H)
{
    int i, k = 0;
    for (i = 0; i < n; i++) {
        int x0 = rects[i].x > 0 ? rects[i].x : 0;
        int y0 = rects[i].y > 0 ? rects[i].y : 0;
        int x1 = rects[i].x + rects[i].w < W ? rects[i].x + rects[i].w : W;
        int y1 = rects[i].y + rects[i].h < H ? rects[i].y + rects[i].h : H;
        if (x1 > x0 && y1 > y0) {
            rects[k].x = x0;
            rects[k].y = y0;
            rects[k].w = x1 - x0;
            rects[k].h = y1 - y0;
            k++;
        }
    }
    return k;
}

int haar_detections(const haar_scale_t *table, const haar_raw_t *raw, int n_raw, int W, int H,
                    int min_neighbors, haar_rect_t *out)
{
    haar_rect_t *tmp;
    int i, n;
    if (n_raw == 0)
        return 0;
    tmp = (haar_rect_t *)malloc((size_t)n_raw * sizeof(haar_rect_t));
    if (!tmp)
        return -1;
    for (i = 0; i < n_raw; i++)
        tmp[i] = haar_map_rect(table, raw[i]);
    n = haar_group_rectangles(tmp, n_raw, min_neighbors, 0.2, out, NULL);
    free(tmp);
    if (n < 0)
        return -1;
    return haar_clip_rects(out, n, W, H);
}
