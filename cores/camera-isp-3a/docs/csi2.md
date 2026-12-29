# MIPI CSI-2 receiver (v2.0)

`rtl/csi2_rx.sv` turns D-PHY lane words into the ISP's AXI4-Stream RAW input, so the repo now runs
from **the bytes a sensor puts on the wire** to RGB/YCbCr (and, with `rtl/board/`, to DVI).

```
sensor (D-PHY HS bursts, 1/2/4 lanes, any bit phase, lane skew)
   │  lane_data[4×8] + hs_active per lane, one deserializer word per byte_clk
   ▼  ── byte_clk domain ───────────────────────────────────────────────────────────────
 csi2_aligner ×4  find 0xB8 at any of 8 bit phases, then 1 byte/clock (formal: every phase)
 csi2_merge       per-lane skew FIFOs, round-robin merge, 4-byte gearbox, end-of-burst flush
 csi2_packet      header ECC (SEC-DED: correct 1, detect 2), VC/DT filter, WC check,
                  payload + CRC-16, FS/FE (frame number), event counters
 csi2_unpack      RAW8 / RAW10 / RAW12 → 4-pixel groups, SOF on the first, EOL on the last
 csi2_afifo       gray-pointer async FIFO, 512 groups = 2048 px  (formal: two free clocks)
   ▼  ── ISP clk domain ───────────────────────────────────────────────────────────────
 serializer → AXI4-Stream video (TUSER = SOF, TLAST = EOL) → isp_top (v1.7, unchanged)
 CSR (AXI4-Lite): config 2-FF synced (static while enabled), counters gray-coded across
```

Top: `rtl/camera_isp_csi2_top.sv` (receiver + ISP, two AXI4-Lite ports). `SYNC = 1` builds the
single-clock variant (byte_clk = clk, no synchronizers). `lane_ce` is a word strobe for PHYs with
1:4 gearing (tied high otherwise).

## Wire format (checked against independent sources)

| item | definition | independent check |
|---|---|---|
| header | DI = {VC[1:0], DT[5:0]}, WC (16 bit, LSB first), ECC[5:0] over the 24 bits, ECC[7:6] = 0 | P0..P5 identical, bit for bit, to `vhdl_rx/mipi-csi-rx/csi_rx_hdr_ecc.vhd` of [gatecat/CSI2Rx](https://github.com/gatecat/CSI2Rx) (formerly daveshah1/CSI2Rx) @ `582f870d31404f58fffa557459b4c0dbd9b85937` |
| ECC | Hamming SEC-DED: 24 distinct columns of weight 3 or 5, minimum distance 4 | proven for every header in `formal/csi2_ecc.sby`; exhaustive on 100,000 random headers × all 30 + 435 error patterns in simulation |
| CRC-16 | x^16+x^12+x^5+1, LSB first (0x8408), seed 0xFFFF, no final XOR (= CRC-16/MCRF4XX, check 0x6F91), LSB byte first | both CSI-2 specification examples (0x00F0, 0xE569) in the Python model and the RTL |
| RAW10 | 4 px in 5 B: B0..B3 = P1..P4[9:2], B4 = {P4[1:0], P3[1:0], P2[1:0], P1[1:0]} | Linux V4L2 `pixfmt-srggb10p.rst` ("the 5th byte contains the 2 least significants bits of each pixel, in the same order") |
| RAW12 | 2 px in 3 B: B0 = P1[11:4], B1 = P2[11:4], B2 = {P2[3:0], P1[3:0]} | Linux V4L2 `pixfmt-srggb12p.rst` |
| YUV422 8-bit (DT 0x1E, v2.2) | 2 px in 4 B, sent U0 Y0 V0 Y1 (U = Cb, V = Cr, chroma shared by the pair) | Linux V4L2 `V4L2_PIX_FMT_UYVY` (kernel.org pixfmt-uyvy: start+0 Cb00, +1 Y'00, +2 Cr00, +3 Y'01); Efinix CSI-2 TX core guide UG-CORE-MIPI-CSI2-TX v3.4, table 32 (YUV422 8 bit: "Y4 V3 Y3 U3 Y2 V1 Y1 U1", MSB to LSB = transmitted U1 Y1 V1 Y2); DT value from Linux `include/media/mipi-csi2.h` (`MIPI_CSI2_DT_YUV422_8B 0x1e`) |
| D-PHY HS burst | HS-zero, sync 0xB8 (sent LSB first), data, HS-trail | model: `golden/csi2.py` |

The gatecat repository has no packet-CRC code, so the CRC rests on the two specification examples
plus the formal equivalence of the parallel CRC with the bit-serial definition.

## Design rules (assumptions the receiver makes)

* One packet per HS burst (SoT … EoT), which is how CSI-2 v1.x sensors send: TI application note SDAA236 (DS90UB960-Q1): "Between long and short packets, and between different long packets, the CSI-2 transmitter must enter low-power state (LPS)" (https://www.ti.com.cn/document-viewer/cn/lit/html/SDAA236/GUID-154C61D8-BA7F-4105-9807-F7CF3004853F). (LRTE, CSI-2 v2.0+, is not supported.) Back-to-back packets inside
  one burst are not supported. The packet handler uses the WC, so trailing HS-trail bytes are ignored.
* Lanes leave LP together within the per-lane FIFO depth (16 bytes of skew). A lane that never enters
  HS cannot hang the merger: it flushes when every lane is back in LP.
* **The sensor cannot be stalled.** The line blanking must let the ISP drain each line (see below).
  An overflow drops groups, is counted, and sets a sticky STATUS bit.

## Error behaviour (all verified beat for beat against `golden/csi2.rx_reference`, 1000 seeds)

| condition | receiver action | counter | output |
|---|---|---|---|
| header, 1-bit error (data or ECC bit) | corrected, packet processed normally | `ECC_CORR`, `PACKETS` | pixels exact |
| header, 2-bit error | packet dropped (WC unknown: the rest of the burst is ignored) | `ECC_BAD` | line or FS/FE missing; the ISP's frame_guard handles the short frame |
| payload / CRC bit error | CRC mismatch counted, pixels forwarded (already streamed) | `CRC_ERR` | the corrupted pixel(s) |
| burst truncated (hs drops early) | complete 4-pixel groups forwarded, last one with EOL, CRC not checked | `TRUNCATED` | short line; recovers at the next SoT |
| unknown DT (long, ≠ CSR DT) | skipped | `UNKNOWN_DT` | none |
| WC ≠ expected (from WIDTH, DT) | line dropped | `WC_ERR` | line missing |
| VC ≠ CSR VC | skipped | `VC_SKIP` | none |
| lines per frame ≠ HEIGHT at FE | counted only | `LINE_ERR` | (as received) |
| FIFO full | group dropped | `FIFO_OVF`, `STATUS[0]` sticky | short lines until the backlog drains |
| lane skew > 16 B | byte dropped | `SKEW_OVF`, `STATUS[1]` sticky | corrupted packet (CRC / ECC catch it) |
| embedded data (DT 0x12, v2.1) | never in the pixel stream, not a line; CRC checked; first one after each FS captured into the CSR window | `EMB_LINES` (+ `CRC_ERR` / `TRUNCATED`) | none (`EMB_INFO` flags CRC / truncation) |

No case can hang the receiver: every run of the error campaign and the CDC runs has a watchdog,
and the clean frame after the errors leaves the ISP bit-exact (1000/1000).

## CSR map (`c_axil_*`, byte addresses)

| addr | name | access | description |
|---|---|---|---|
| 0x00 | ID | RO | 0x43534932 "CSI2" |
| 0x04 | CTRL | RW | [0] enable, [5:4] lanes (0 = 1, 1 = 2, 2 = 4), [8] VCX mode (v2.6, default 0, **wire format UNVERIFIED**, see "VCX") |
| 0x08 | VC | RW | [1:0] accepted virtual channel; [3:0] in VCX mode ([3:2] are ignored and read 0 otherwise) |
| 0x0C | DT | RW | [5:0] 0x2A RAW8, 0x2B RAW10, 0x2C RAW12, 0x1E YUV422 8-bit (v2.2) |
| 0x10 | WIDTH | RW | [12:0] pixels per line (expected WC follows) |
| 0x14 | HEIGHT | RW | [12:0] lines per frame (FE check) |
| 0x18 | STATUS | RW1C | [0] FIFO overflow (sticky), [1] lane skew overflow (sticky) |
| 0x1C | FRAME_NUM | RO | [15:0] frame number of the last FS |
| 0x20…0x4C | counters | RO | 16-bit: PACKETS, ECC_CORR, ECC_BAD, CRC_ERR, UNKNOWN_DT, WC_ERR, TRUNCATED, FRAMES, VC_SKIP, FIFO_OVF, LINE_ERR, SKEW_OVF |
| 0x50 | EMB_LINES | RO | 16-bit counter: embedded-data packets (DT 0x12) accepted (v2.1) |
| 0x54 | EMB_INFO | RO | captured embedded-data packet: [15:0] WC, [16] CRC ok, [17] truncated, [18] valid (a capture happened since reset) |
| 0x60…0x7C | EMB_DATA0…7 | RO | its first 32 payload bytes, byte k in EMB_DATA[k/4] bits [8(k%4)+7 : 8(k%4)], zero padded |

Config registers may change only while CTRL.enable = 0 (they cross to byte_clk as static values).

## Embedded data (DT 0x12, v2.1)

![embedded data captured into the CSR](img/csi2_embedded.png)

Sensors send register dumps / statistics as "embedded data" lines after FS, before the first pixel
line. The receiver accepts them on the configured VC with **any WC** (the length is sensor-specific),
checks their CRC, and never forwards them to the ISP. The first one after each FS is captured: 32
payload bytes, its WC, CRC-ok and truncated flags. The capture (byte_clk) crosses to the CSR clock as a
block with a toggle handshake: the bank is written only between that packet's header and its outcome,
and the next capture needs a new FS, so it is stable for a frame after the toggle. The CSR therefore
always shows one consistent packet, never a mix of two.

Because the WC is not checked against the configuration, a corrupted WC that points past the end of the
packet makes the receiver read the D-PHY HS-trail as payload / CRC. The TX model records the trail
bytes per lane (`build_stream(trail_out=...)`), and `bursts_from_packets` delivers them the way the merger
does, so the reference predicts that case exactly (it showed up as 2 of the first 60 error seeds).

## YUV422 8-bit (DT 0x1E, v2.2)

![YUV422 through the RTL receiver](img/csi2_yuv.png)

The packet handler and unpacker treat YUV422 as bytes (RAW8 path, expected WC = 2 × WIDTH). The ISP-side
serializer turns each 4-byte group U0 Y0 V0 Y1 into two beats `{C, Y}`: `{U0, Y0}`, `{V0, Y1}`.
`camera_isp_csi2_top` sends them **past the Bayer ISP** to `m_axis` as `{8'h00, C, Y}`. That is the ISP's
own YCbCr 4:2:2 output format (CSC_MODE 2, UG934: [7:0] Y, [15:8] Cb / Cr alternating, starting with
Cb), so a consumer sees one format whether the sensor sent RAW or YUV. WIDTH must be even. A truncated
line keeps whole pixel pairs. Switch DT only while the receiver is disabled and the ISP idle.

| wire byte | meaning | output beat |
|---|---|---|
| 4k + 0 | U (Cb) of pixels 2k, 2k+1 | beat 2k, bits [15:8] |
| 4k + 1 | Y of pixel 2k | beat 2k, bits [7:0] |
| 4k + 2 | V (Cr) of pixels 2k, 2k+1 | beat 2k+1, bits [15:8] |
| 4k + 3 | Y of pixel 2k+1 | beat 2k+1, bits [7:0] |

## VCX: 4-bit virtual channel (v2.6) — wire format UNVERIFIED

> **Not verified against the CSI-2 specification or a real sensor.** The ECC columns of the two VCX bits
> are inferred. Off by default (`CTRL[8] = 0`); the
> default mode is unchanged. Before using it with a real sensor, check the D24 / D25 rows of the
> specification's ECC table.

With `CTRL[8] = 1` the header is 26 bits: VC[3:2] travel in bits [7:6] of the ECC byte (D25:D24), the
6-bit ECC covers all 26 bits, and the filter compares the full 4-bit VC.

| part | basis |
|---|---|
| VCX sits in ECC byte bits [7:6]; the ECC then covers 26 bits | Lattice FPGA-IPUG-02081 (CSI-2/DSI D-PHY Rx IP); a TI E2E thread quoting CSI-2 v2.1 |
| the two new columns are 0x3D and 0x3E | **inferred.** If the 26-bit code keeps the D0-D23 columns of v1.x and is still SEC-DED, these are the only two six-bit columns of any weight that fit (checked by `golden/csi2.py`, `vcx_columns_forced_by_sec_ded`). The premise itself is an assumption about the specification |
| D24 = 0x3D, D25 = 0x3E rather than the reverse | **guess.** It continues D20..D23 = 0x1F, 0x2F, 0x37, 0x3B (the zero moves down one bit each time) |

**If the order is wrong,** the two assignments give the same ECC for VCX 0 and 3 and differ by 0x03 for VCX 1
and 2. So VC 0-3 and 12-15 work, and every error-free packet on VC 4-11 is uncorrectable: dropped and
counted in `ECC_BAD`. That is the symptom to look for. (With one additional bit error such a header is always
accepted as "corrected", and the result is usually wrong.) The fix is to swap `x24` / `x25` in
`csi2_ecc_syn` and 0x3D / 0x3E in `csi2_ecc_cor`.

**A cost of the 26-bit code,** whichever order is right: it uses all 32 odd syndromes, so every 3-bit header
error is miscorrected. The 24-bit mode still rejects those that land on the two unused syndromes.

What *is* verified, i.e. the RTL does what this section says:
* `formal/csi2_ecc_vcx.sby`: SEC-DED over all 32 header bits for every header and VCX; a VCX = 0 header
  equals the v1.x header; the behaviour with a swapped sender, as described above.
* `formal/csi2_ecc.sby`: in the default mode the ECC logic ignores ECC byte bits [7:6], and the syndromes
  0x3D / 0x3E stay uncorrectable, as before v2.6. For the whole receiver this is tested, not proven: every
  default-mode simulation run puts random values in those two bits.
* Gate `csi2_vcx`: 15 end-to-end runs with two interleaved streams on different 4-bit VCs (10 of them differ
  only in VCX: by 4, 8 or 12), 1000 error seeds, and a sender with the swapped columns. The gate also
  builds two broken receivers and requires both to fail: one whose filter ignores VCX (fails those
  10 runs) and one that uses the 26-bit ECC in the default mode (fails 60 of 60 error seeds).

All of this uses the repository's own transmitter model, which contains the same inference. It cannot show
that the inference is right.

## Buffering without back-pressure

Per line the ISP (1 px/clk) falls behind by `d = W − T_line / T_isp` pixels; the FIFO (2048 px) must
hold the backlog that accumulates over a frame. Measured (`reports/gates/csi2_fifo.json`, RAW10,
4 lanes, byte clock 100 MHz, ISP 74.25 MHz, ISP always ready, 12 lines):

* 640 px lines: backlog predicted 1,741 px → **no overflow**; 2,891 px → overflow (260 groups dropped);
* 1920 px lines: line period = ISP time (backlog 3 px) → no overflow; backlog 2,641 px → overflow.

The model separates all 13 decisive cases. Rule for firmware / sensor setup: line period ≥ W / f_ISP
(plus the ISP's back-pressure slow-down), frame blanking ≥ the ISP's pipeline drain (≈ 6 W + 800
ISP clocks at 1 px/clk).

## Verification summary

| gate | what | result |
|---|---|---|
| `csi2_units` | CRC (8/16/32 bit/clock) vs bit-serial on 300,000 random packets 1..4096 B; ECC on 100,000 headers × 465 error patterns | 0 mismatches |
| `csi2_formal` | ECC SEC-DED for every header; parallel CRC == serial for all inputs (NB 1/2/4); aligner locks at every bit phase and delivers the exact stream; async FIFO with two free clocks (gray pointers, no overflow / underflow, synchronized pointers never ahead); VCX mode SEC-DED as built (v2.6; D24 / D25 columns inferred, wire format UNVERIFIED); 10 mutants | 8/8 proofs, 10/10 mutants killed |
| `csi2_vcx` (v2.6) | VCX mode as built, **wire format UNVERIFIED**: 15 e2e runs with two interleaved 4-bit VCs, 1000 error seeds, a sender with the opposite column assignment, 2 receiver mutants | 15/15, 1000/1000; opposite assignment: VCX 0 / 3 received, VCX 1 / 2 all in `ECC_BAD`; 2/2 mutants killed |
| `csi2_e2e` | real + synthetic RAW → TX model → RTL RX → ISP == RAW → ISP; 1/2/4 lanes, RAW8/10/12 + YUV422, all bit phases, 5 clock setups, ISP back-pressure | 77/77 runs, bit-exact (incl. a 1920×1080 real 12-bit frame on 4 lanes) |
| `csi2_errors` | 1000 seeds of injected header / payload / truncation / DT / WC / VC errors, 0..2 embedded-data lines per frame (v2.1) | 1000/1000, 0 hangs; 2,997 embedded lines, 313 errors in them |
| `csi2_cdc` | random byte_clk / ISP clk periods (ratio 0.38..3.15) | 60/60 |
| `csi2_fifo` | blanking sweep vs the backlog model | model and measurement agree |
| `csi2_pnr` | ECP5 two clocks, no `--timing-allow-fail` | byte_clk ≥ 100 MHz on 3/3 seeds (`reports/csi2_ppa.md`) |
| `csi2_coverage` (v2.5) | Verilator line coverage of `rtl/csi2_*.sv` + the top over the e2e runs, 1000 error seeds, a FIFO-overflow run and 119 VCX-mode runs (1197 in total), target ≥ 95 % | **98.71 %** (305/309), first measurement 94.50 %; `reports/coverage/csi2_line_coverage.txt` |

**Line coverage (v2.5).** The first measurement found three areas the campaigns had never touched: the
`lane_ce` word strobe (needed by a 1:4 PHY), read-back of the configuration registers / unmapped
addresses, and the STATUS write-1-to-clear. Tests for each were added; all passed on the existing RTL.
Every run now reads back CTRL / VC / DT / WIDTH / HEIGHT and an unmapped address, and tests the
write-1-to-clear. Nine e2e runs drive `lane_ce` low every other clock or at random, with random data
and a held `hs` in the gaps.

![CSI-2 receiver line coverage](img/csi2_coverage.png)

The 4 remaining points:
* `csi2_packet.sv` 227 and 238, the "burst ends right after the header" arms (embedded data and pixel
  line), are **unreachable with this merger.** The merger puts end-of-burst on the last word, and a
  flush appends only bytes from lanes before the first empty lane: at most 3 bytes with 4 lanes, 1
  with 2 lanes after a full round, none with 1 lane. So it never completes a 4-byte first word. A
  header-only burst therefore arrives as the header word plus an empty end-of-burst word, which the
  payload state's truncation path handles; that path is covered. The two arms stay as defensive code.
* `csi2_rx.sv` 369, the serializer's prefetch refill while it also takes the prefetched group, needs two
  back-to-back single-beat groups. The unpacker produces a single-beat group only as the partial last
  group of a RAW8 line (or a 1-pixel YUV remainder), so it is not reached in practice.
* `csi2_unpack.sv` 45: one arm of the 12-slot byte-insertion condition (unrolled loop). It was not
  attributed further.

## ECP5 D-PHY front end (`rtl/board/dphy_rx_ecp5.sv`) — P&R exercise, NOT tested on hardware

ECLKSYNCB → ECLK, CLKDIVF /2 → SCLK, IDDRX2F per lane (1:4), two SCLK words → one byte word with a
strobe. Yosys 0.33 has no IDDRX4B (1:8) model, so the receiver's byte domain would run at SCLK with
`lane_ce`. It synthesizes, but nextpnr-ecp5 0.6 aborts while packing it (`std::out_of_range`), so
there is no PHY timing result. Real D-PHY also needs LP receivers on the same balls (a resistor
network as in Xilinx XAPP894 for 7-series parts).

## How it compares

| | this repo | gatecat/CSI2Rx (formerly daveshah1) | AMD MIPI CSI-2 RX Subsystem (PG232) | Lattice CSI-2/DSI D-PHY Receiver IP |
|---|---|---|---|---|
| target | ECP5 (open tools) + simulation | Xilinx FPGAs (its D-PHY front end and clocking use Xilinx primitives) | AMD 7-series / UltraScale(+) / Versal | Lattice Nexus / CrossLink-NX / Avant (Radiant); a Diamond-flow user guide exists |
| licence | MIT | MIT | provided at no additional cost with Vivado (PG232 v5.4) | Lattice's pages disagree: "no additional cost with Radiant" vs. purchase SKUs for some families with a time-limited evaluation |
| lanes / rate | 1/2/4; byte_clk 114.2–116.8 MHz post-route in v2.6 (914 Mbps/lane at 1:8) | 4K30 claimed by the project | 1–4 lanes; 80–3200 Mb/s in v5.1, later "device dependent" | 1–4 lanes; up to 6 Gb/s soft / 10 Gb/s hard D-PHY (product page) |
| verification shown | bit-exact vs a reference model under 1000 error seeds, formal ECC / CRC / aligner / CDC proofs | used on hardware | vendor-validated, hardware validation section | vendor IP |
| hardware tested | **no** | yes (per the project) | yes | yes |

Sources: [gatecat/CSI2Rx](https://github.com/gatecat/CSI2Rx);
[PG232 features](https://docs.amd.com/r/5.1-English/pg232-mipi-csi2-rx/Features),
[PG232 licensing](https://docs.amd.com/r/5.4-English/pg232-mipi-csi2-rx/Licensing-and-Ordering);
[Lattice CSI-2/DSI D-PHY Receiver](https://www.latticesemi.com/products/designsoftwareandip/intellectualproperty/ipcore/ipcores04/csi2dsidphyreceiver),
[Radiant IP documentation](https://radiantip.latticesemi.com/IP_Repository/extract/latticesemi.com_dphy_rx_2.2.0/doc/introduction.html)
(read 2026-12-05).
