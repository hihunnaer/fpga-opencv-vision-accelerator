# 逐模組導讀

建議講解順序：先講「為什麼能做到完全一致」（第 0 節），再沿著資料流走一遍 RTL
（第 1～7 節），最後講驗證（第 8 節）。每節列出檔案、要講的重點，以及相關的設計限制。

---

## 0. 先建立 golden model：`golden/haarexact/`

| 檔案 | 內容 | 重點 |
|---|---|---|
| `cascade.py` | 解析 OpenCV 新格式 XML | 所有數字都能被 float32 精確表示（有 assert）；leaf 和 stage 門檻都是 2^-38 的整數倍，所以能用 48-bit 定點數相加，結果和 double 完全相同 |
| `scales.py` | 尺度表 | factor 的累乘用 double，存進表的 sc 用 float32；步長判斷是 `sc >= 2`（不是 `>`）；條帶列數上限（stripe）會讓 320x240 第 5 個尺度少掉最後一列 |
| `resize.py` | INTER_LINEAR_EXACT 的整數模型 | 每個軸只需要 (i, c1) 兩個數，c1 可能剛好是 256，所以係數要 9 bit |
| `detect.py` | 視窗分類器 | 變異數門檻、`value = float32(v*vnf)`、`<` 比較、stage 0 拒絕會跳過下一個 x |
| `group.py` | groupRectangles | union-find；類別依第一次出現的順序編號；平均用 `float 1/n` 和四捨五入到偶數 |
| `hwmodel.py` | 硬體用的「純整數」寫法 | rsqrt、float 乘法捨入、浮點比較、leaf 轉定點；`tests/test_hwmodel.py` 和 float 參考比對 |

**可以講的故事**：OpenCV 原始碼不在容器裡，所有規則都用「黑箱實驗」確定。最有用的工具是自訂
cascade：一個永遠通過的 stage，加上 48 個 leaf = 2^j 的 stump，從 `levelWeights` 一次讀回 48
個判斷位元。這樣比對了 35.8 億個 stump 判斷，0 mismatch。

---

## 1. 頂層與介面：`rtl/haar_top.sv`

- 輸入是 8-bit 灰階 AXI4-Stream（TUSER[0]=SOF、TLAST=EOL）。輸出是 32-bit 紀錄：
  `[29:24]` 尺度、`[23:12]` y、`[11:0]` x；每張畫面最後一筆是 trailer（`[31]=1`，帶紀錄數），
  TLAST 標在 trailer 上。
- 輸入 FSM：`I_WAIT → I_FILL → I_PROC`。**SOF 時把設定 shadow 進 active 暫存器**，所以處理中的
  畫面不會看到改到一半的設定。尺度表和係數表是雙 bank，bank 選擇位元也在 SOF 生效。
- 錯誤旗標（sticky）：SOF 出現在畫面中間（重新開始）、EOL 太早、EOL 遺漏、SOF 前的資料、設定不合法。
- 這裡也例化 band memory：每個 engine 有 NCOPY 份，port A 給 producer 寫入（不寫時給 engine 讀），
  port B 給 engine 讀。

**常見追問**：為什麼只用一個 frame buffer？→ 因為每個尺度都要從原圖重新縮放，畫面處理時間
（3M 以上 cycle）遠大於輸入時間（7.7 萬 cycle），雙緩衝沒什麼好處，還要多花 38 個 EBR。

## 2. Producer：`rtl/haar_producer.sv`

資料流：讀 frame buffer → 縮放 → 積分列（mod 2^18）寫進 band → box filter 算變異數 →
變異數門檻 → rsqrt → 推進視窗佇列。

- **token pipeline**：每個 token 是一個像素（P）或寫一個 0 的位置（Z，用在第 0 列和第 0 行）。
  所有暫停都發生在發出 token 那一刻，token 發出後絕不暫停，所以後面的 pipeline 不需要 valid/ready。
- 縮放每個像素 2 cycle：第 1 拍讀來源第 iy 列的兩個像素，第 2 拍讀第 iy+1 列。
  frame buffer 兩個 read port 剛好夠用。
- **係數預取**：x 係數在 token 發出的前一拍就讀出來（因為 P token 至少隔一拍才發一次），
  這是為了時序（係數表很深，輸出 mux 很慢）。
- **積分列**：`II[r+1][c+1] = II[r][c+1] + 本列前綴和`，上一列放在 `u_lbii` line memory。
- **box filter**：`u_csq` 存每一行最近 22 列的和與平方和，`u_pdl` 存最近 22 列像素用來減掉。
  水平方向用 22 深的 shift register。
- **最重要的順序規則**（bug #1）：視窗要等到它「最後一個」積分值（第 y+24 列、第 x+24 行）寫進
  band 之後才送出。所以 box 用「更新前」的行和，以及「到 dx-1 為止」的水平和。否則一列的候選
  視窗比佇列還多時會 deadlock。
- **欄位要跟著 token 走**（bug #2）：尺度編號原本直接用 FSM 的 `sidx`，換尺度時最後一列的視窗
  會被標成下一個尺度。

## 3. rsqrt：`rtl/haar_rsqrt.sv`

- 算 `vnf = (float)(1/sqrt((double)nf))`，但只用整數：
  `t = floor(2^82/nf)`（除數固定的 restoring 除法）→ `r = isqrt(t)` → 取 25 bit → 四捨五入。
- 為什麼對：整數下 `isqrt(floor(a/b)) = floor(sqrt(a/b))`，而且不可能剛好落在中點。所以得到
  「正確捨入」的 nf^-1/2。
- OpenCV 先用 double 再轉 float 有「雙重捨入」：窮舉全部 37.8 億個 nf，只有 5 個值和正確捨入差
  1 ulp，用一個小表修正。其中只有 nf = 1,097,398,452 真的能由 22x22 的 8-bit 視窗產生。
- 每級 2 次迭代、45 級 pipeline，每 cycle 一個結果。每次迭代只用一個減法器（看借位）。

## 4. 視窗佇列（ROB）：`rtl/haar_wq.sv`

四個指標：push `pp`、resolve `rp`、dispatch `dp`、retire `rt`。

- **resolve（依序）**：處理 OpenCV 的跳格規則。若前一筆是 x-step 的鄰居、有被評估、而且在
  stage 0 被拒絕，這一筆就被跳過。
- **dispatch（依序、投機）**：不等 resolve，直接分給閒置 engine。如果之後 resolve 成「跳過」，
  就對那個 engine 發 `kill`；還沒分出去就被 resolve 成跳過的，直接丟掉、不佔 engine。
  dispatch 有一拍暫存器；暫存期間若被判定跳過，就 squash 那個 start。
- **retire（依序）**：通過的視窗寫進輸出 FIFO。所以輸出順序就是單執行緒 OpenCV 的順序，不需要排序。
- 佇列最多放 QD-1 筆（留一個空位），確保 resolve 要看的前一筆不會被新資料蓋掉。
- 統計（各 stage 的離開數、通過數、跳過數、kill 數）在 retire 後一拍才更新（時序考量）。

**常見追問**：投機的代價？→ 每張 320x240 照片約 3 萬個視窗被 kill，但 engine 不用等依序判斷。

## 5. Engine：`rtl/haar_engine.sv`

- ROM 預取 FIFO 深度 2；ROM port 由 `haar_rom_arb` 用固定時槽分給 SHARE 個 engine。
- **issue**：每拍讀 2×NCOPY 個角點。NCOPY=1 時一個矩形要 2 拍（上邊、下邊），NCOPY=2 時 1 拍。
  位址先暫存，下一拍才讀 RAM；producer 會提前一拍告訴 engine 下一拍要寫（`bw_en_next`），
  engine 那一拍就不 issue。
- **pipeline**：資料暫存 → 角點差 → 矩形和 × 權重（-1、2、3 用移位加法）→ 累加得到 v →
  |v| × vnf 尾數 → 正規化位移 → 四捨五入到偶數 → 浮點比較選 leaf → leaf 轉定點 → stage 和 → 判斷。
- stage 和是 48-bit 定點數，判斷是 `sum < 預先轉好的門檻`。
- **跨 stage 投機 issue**：stage 結尾不等判斷，直接 issue 下一個 stage 的 stump；被拒絕時整條
  pipeline flush。

## 6. CSR：`rtl/haar_csr.sv`

- AXI4-Lite，位址表見 `driver/haar_driver.py`。尺度表在 0x1000，係數表在 0x20000（每個 bank 64 KB）。
- 統計暫存器：畫面計數、cycle 數、位置數、通過變異數的視窗數、通過數、engine stall、錯誤、kill 數、
  跳過數，以及 25 個 stage 的離開分布。

## 7. 驅動程式：`driver/haar_driver.py`（C 版在 `driver/c/`）

- 尺度表、係數表、CSR 寫入順序、解碼輸出紀錄、float32 座標換算、groupRectangles、最後才裁切。
- 為什麼不放硬體：這些都要 double，而且每個設定或每張畫面只做一次。

## 8. 驗證怎麼講

1. **外部 oracle**：golden 對 OpenCV（G1）；RTL 的輸出經過驅動程式後，**直接和 OpenCV 比**（G2），
   不只和自己寫的 golden 比。
2. **隨機 back-pressure**：輸入 TVALID 和輸出 TREADY 都隨機；harness 會檢查輸出在 valid 拉起後、
   ready 之前資料不變。
3. **斷言**：佇列溢位、被跳過的視窗被 dispatch、band 還沒寫完就 dispatch。（以前 build 用
   `--noassert` 把斷言關掉了，這是 bug #4，也是「假通過」的例子。）
4. **形式驗證（sby）**：ROM／stage 索引範圍、AXI-Stream 穩定性、佇列守恆。
5. **時序收斂**：每改一次 pipeline 都重跑完全一致的回歸，見 bug #5。
