# Cloudflare Worker 盤中即時報價代理（Fugle API + TWSE 免費備援）

讓 `tw-tdx-app`（GitHub Pages）在盤中（09:00–13:30）透過免費的 Cloudflare Worker 取得即時報價、1 分鐘分時線與逐筆大小單，**金鑰完全只存在 Cloudflare 後台，絕不會寫進前端或 GitHub**。

## 3 步驟部署（免費方案每日 10 萬次請求）

1. **建立 Worker**
   - 登入 [Cloudflare Dashboard](https://dash.cloudflare.com/) → **Workers & Pages** → **Create** → **Create Worker**。
   - 取名（例如 `tw-tdx-fugle-proxy`）後點 **Deploy**，再點 **Edit code**。
   - 把 `cloudflare/fugle-proxy-worker.js` 的內容完整貼上並點 **Deploy**。

2. **設定環境變數（金鑰安全保存）**
   - 進入該 Worker 的 **Settings → Variables and Secrets**。
   - 新增 Secret：
     - 名稱：`FUGLE_API_KEY`
     - 值：貼上你的富果 API Key（選擇 **Encrypt / Secret**）
   - （選填）新增 Variable：
     - 名稱：`ALLOWED_ORIGIN`
     - 值：`https://arthol-ryan.github.io`
   - 若暫不填 `FUGLE_API_KEY`，Worker 仍會自動改用免費的 TWSE MIS API 回傳即時價格。

3. **貼回 App 啟用**
   - 複製 Worker 網址（例如 `https://tw-tdx-fugle-proxy.<你的子網域>.workers.dev`）。
   - 開啟 `tw-tdx-app` → **K線 → 右上角 `⚙️`** → 在最下方「**盤中即時報價連線**」貼上網址並開啟開關。
   - 關閉後或非盤中時段會自動回到 GitHub Pages 盤後資料。

## 端點測試
- `/health`：確認是否已讀取到 `FUGLE_API_KEY`
- `/quote?symbols=2330,3006,5410`：批次查詢自選股即時價與漲跌幅
- `/intraday?symbol=2330`：查詢單檔當日 1 分線與單筆金額分級內外盤
- `/twse?symbols=2330,5410`：強制使用 TWSE MIS 免費即時報價
