# dToF 光子深度引擎 v1.4

本版包含光子直方圖、深度與信心值估算、可選用的 Coates 校正及多通道陣列模式。以下數據取自 [v1.4 封存報告](reports/summary.json)。

- [基本版模擬](reports/bitexact.md)共 552 次，814,863 筆深度資料與 NumPy 整數模型完全相符。
- [陣列模式](reports/bitexact_flash.md)共 612 次，665,832 筆深度資料與 2,578,080 筆直方圖資料均無差異。
- [ECP5 佈局繞線](reports/ppa_ecp5.md)三次達 90.9、94.5 與 96.7 MHz，皆超過 75 MHz，皆未達 100 MHz。[iCE40 UP5K](reports/ppa_up5k.md)達 29.3 MHz，通過 24 MHz 目標。

直方圖守恆的無界證明使用 16 個區間。完整 1,024 區間的結果來自模擬。測試採用合成光子資料，尚未驗證實體感測器或 FPGA 板。
