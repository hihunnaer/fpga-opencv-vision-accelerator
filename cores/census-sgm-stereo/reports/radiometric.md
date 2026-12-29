# Radiometric robustness (right camera distorted only)

RTL source: `build/rtl_out`. Same mask as `quality.md` (finite GT & x >= 64, invalid counted bad). The distortion is applied to the **gray** right image as a uint8 array (arithmetic in int64/float64, NumPy round-half-even, clipped to [0, 255]):

- offset: `clip(g + 40)`
- gain: `round(g * 0.6)`
- gamma: `round(255 * (g/255) ** 0.5)`
- vignette: `round(g * (1 - 0.45 * r^2 / rmax^2))`, r measured from (W/2, H/2), rmax = distance to the farthest pixel (gain 1.0 at the centre, 0.55 in the corners)

RTL rows for distorted conditions are the `motorcycle_<kind>` Verilator outputs (no median). Under distortion the 'RTL + 3x3 median' row is the golden model (no RTL scenario exists for distorted + median); 3-path rows are always golden.

## bad-2 %

| Method | none | offset | gain | gamma | vignette |
|---|---:|---:|---:|---:|---:|
| RTL census-SGM 4-path | 10.30 | 10.86 | 10.62 | 10.48 | 10.53 |
| RTL + 3x3 median | 9.61 | 10.08 | 9.78 | 9.69 | 9.73 |
| 3-path variant (golden) | 11.78 | 12.39 | 12.20 | 12.01 | 12.05 |
| 3-path + median (golden) | 10.94 | 11.49 | 11.17 | 11.07 | 11.09 |
| Census 5x5 WTA (golden cost) | 45.82 | 46.46 | 47.57 | 46.86 | 47.23 |
| OpenCV StereoBM (15) | 20.34 | 20.65 | 21.54 | 20.99 | 20.61 |
| OpenCV StereoSGBM (5, 200, 800) | 10.49 | 27.39 | 17.47 | 39.21 | 14.46 |
| SGBM invalid % | 3.45 | 12.17 | 6.68 | 18.95 | 5.23 |
| RTL disparity unchanged vs undistorted RTL, % of x >= 64 | 100.00 | 98.21 | 88.55 | 93.43 | 92.37 |


Census compares only the *order* of intensities inside the 5x5 window, so any monotonic per-pixel transfer that keeps local order (offset, gain, gamma, smooth vignetting) leaves most census codes unchanged; only rounding/clipping ties flip bits. SGBM's Birchfield-Tomasi absolute-difference cost sees the full intensity change.
