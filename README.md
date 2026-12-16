# 台股通達信 × 全球贏家雲端版（方案 A：GitHub Actions + GitHub Pages）

完全免費、免開電腦，手機加入主畫面即可像原生 APP 一樣看盤與選股。

## 資料來源與自動化機制
- **全市場日 K ＋ 還原權息線**：首次以 `yfinance` 建置上市以來全部歷史日 K，建庫後每日收盤由 **TWSE 證交所 `STOCK_DAY_ALL` ＋ TPEx 櫃買中心行情 API** 一次增量更新全市場 1,800+ 檔普通股。
- **三大法人＆集保大戶／散戶**：每日抓取 **TWSE T86 / TPEx 三大法人買賣超** 與 **集保結算所（TDCC）15 級距持股分佈**。
- **估值、月營收與重大訊息新聞**：每日自動同步 **BWIBBU_ALL / TPEx 估值**、**公開資訊觀測站月營收（MoM/YoY）** 與 **重大訊息公告**。
- **5/15/20/60/120 分線**：針對 `config.yaml` 中 `intraday_watchlist` 抓取近 60 天真實 5 分 K 並由前端即時重採樣。

## 手機端部署步驟
1. 建立一個 **Public** GitHub Repository，上傳本資料夾所有檔案（確保 `.github/workflows/daily_update.yml` 位於根目錄）。
2. `Settings` → `Actions` → `General` → **Workflow permissions** 選 `Read and write permissions` 並儲存。
3. `Settings` → `Pages` → Source 選 `Deploy from a branch`，Branch 選 `main`、資料夾選 `/docs` 並儲存。
4. `Actions` → `台股全市場真實數據自動同步（方案A）` → `Run workflow` 執行建庫（每次 300 檔，約跑 6 次即可建完全市場；之後每個交易日 14:50 自動更新）。
