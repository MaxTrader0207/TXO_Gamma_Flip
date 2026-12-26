# TXO Gamma Flip 戰情板

台指選擇權（週三週選、週五週選、月選）造市商 Gamma 曝險與 Gamma Flip 每日自動計算，提供電腦版與手機版兩種頁面。

## 檔案

- `scripts/txo_gex.py`：從期交所下載 TXO 選擇權與 TX 期貨每日行情，Black-76 反推 IV，計算 GEX 曲線、Flip、近 5 日 ATR
- `.github/workflows/update.yml`：交易日台北時間 16:37／17:13／18:07 自動執行並提交資料
- `data/latest.json`：最新一日原始資料；`data/history.json`：每日 Flip／GEX／OHLC／ATR 摘要
- `src/desktop.html`：電腦版原始檔，也是計算引擎（Black-76、GEX、Flip、牆、區塊建議）的唯一來源
- `src/mobile.src.html`：手機版樣板，計算引擎由建置腳本自電腦版複製進去
- `scripts/build_pages.py`：產生 `index.html`（電腦版）、`mobile.html`（手機版）與 `build/` 下給 Claude 頁面發布的檔案
- `scripts/gex_compare.py`：優化版算法（各到期隱含價、全部 Flip、結算後預覽、IV 預期範圍），輸出 `data/compare.json`；只供對照，不改變燈號與結論
- `scripts/compare_bt.py`：檢驗各項做法是否有效，輸出 `backtest/compare.json`
- `src/compare.src.html`：算法比較頁原始檔 → `compare.html`；完整說明見 `docs/ALGO_COMPARE.md`

## 修改流程

1. 只改 `src/desktop.html`（計算或建議邏輯）或 `src/mobile.src.html`（手機版版面）
2. 執行 `python scripts/build_pages.py`
3. 提交 `src/`、`build/`、`index.html`、`mobile.html`，並重新發布兩個 Claude 頁面

## 瀏覽

開啟 GitHub Pages（Settings → Pages → main／根目錄）後：電腦版 `/`、手機版 `/mobile.html`。

手動補資料：Actions → 更新 TXO Gamma Flip 資料 → Run workflow，填入往回抓的天數。

## 盤中即時報價（加權指數）——目前未啟用

> 頁面裡的 `QUOTE_URL` 目前留空，不會向 Worker 取價；現價維持「指數收盤／夜盤推估」。以下是之後要啟用時的做法。

網頁（github.io）在台股盤中（週一至週五 09:00–13:35）會每分鐘向 `worker/quote.js` 部署成的 Cloudflare Worker
（`https://txo-quote.maxwei6699.workers.dev/`）取得加權指數即時價，關鍵價位的現價改用它；抓不到時自動退回收盤／夜盤推估。
Worker 先向 Yahoo Finance 取價，失敗時改用證交所即時資訊。Claude 上的頁面不能連外部網站，所以沒有這個功能。

部署：在 repo 的 Settings → Secrets and variables → Actions 新增 `CLOUDFLARE_API_TOKEN`（權限：Workers Scripts 編輯）與
`CLOUDFLARE_ACCOUNT_ID`，之後 `worker/` 有修改就會由「部署即時報價中繼」自動部署；也可以直接把 `worker/quote.js` 貼到 Cloudflare 後台、命名為 `txo-quote`。
