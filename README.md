# 台股券商分點動能｜TW Broker Flow Dashboard

將使用者提供的 Colab 主力券商分點買賣超程式改為 GitHub Pages + Actions。歷史 Drive 備份原檔不改；工作資料另存，網頁不需後端或 API token。

## 使用方式

1. Repository → Settings → Pages → Source 選 **GitHub Actions**。
2. 頁面預設顯示今日 winner_rank，若當日尚未產生，顯示最後一個已有排名的日期。「買超股票」與「賣超股票」為兩個分頁標籤，預設買超，一次僅顯示所選方向的完整排行；兩個方向保留各自的頁數，搜尋同時套用至兩個排名。
3. 「期間券商勝率」設定 Date From / Date To（至少兩個日曆日）→ 產生報表 → 下載 `broker_summary_YYYYMMDD_YYYYMMDD.xlsx`。買超 / 賣超兩個工作表，另含資料區間。只用有有效價格的筆數作分母；待驗證另計。
4. 「每日 Winner Rank」可設定 Min winrate（0–100%，預設讀取資料索引的自動更新門檻），按「套用勝率／重算排名」即可依 GitHub 固定名單重算所選日；亦可上傳 broker_summary XLSX 改用本機名單，重算後可下載含門檻的 XLSX。「還原歷史排名」可回到原始排名。固定名單直接讀取公開 repository 的 raw `config/winner.xlsx`（買超/賣超 sheet，券商分點代號、win_rate、n_trades），避免手動同步兩份 XLSX。
   **若要自動排程固定沿用新的名單或最低勝率**，請更新 repo 的 `config/winner.xlsx` 或 `config/settings.json`。網站的調整和上傳僅影響瀏覽器重算，不會修改 GitHub 或歷史排名；缺少當日成交金額的股票占比留白。未設定固定檔時保留歷史排名，每日 trades 與回補仍可運作。
5. 歷史資料與備份可依日期下載原始格式（CSV / XLSX），也可整月下載 ZIP。
6. GitHub Actions `Update TW broker flow`：台灣時間週一至週五 18:30、22:00（UTC 10:30/14:00），18:30 收集當日分點，22:00 優先補抓當日未完成／失敗分點；當日已全部完成則不重抓分點。若有需要，在交易日手動 Run workflow，設定 refresh=true、backfill_only=false 可進行全量複驗（未完成分點優先，若中斷可由後續更新繼續）；沒有今日交易日則不抓分點。backfill_only=true 僅回補價格；max_repair_days 預設 5，限 0–5 個交易日。歷史價格回補僅處理最新 5 個官方交易日（含最新交易日），不以更舊日期補足名額；修改 update.yml 觸發的回補亦受此限制。超過 5 個交易日的舊缺漏保留待驗證，不更改原始備份。Deploy workflow 在資料提交或更新 workflow 完成後部署。

## 資料與格式

- `docs/data/backup/drive_YYYYMM.zip`、`drive_other.zip`：原始 Google Drive 880 個非 Google Docs 格式檔案，保留相對路徑及原始內容；`manifest.json` 記錄每個原檔大小與 SHA-256。未命名的 Google 原生試算表不屬於原始 CSV/XLSX 檔案，未納入。
- `docs/data/monthly/YYYYMM.zip`：每月工作資料，內有每日 `trades_YYYYMMDD.csv`、`winner_rank_YYYYMMDD.xlsx`。單日可由網站下載。舊排名 XLSX 保留原版；不覆寫使用者歷史選股。
- `docs/data/stats/YYYYMM.json.gz`：每交易日、分點、方向的有效筆數 / 命中 / 待驗證計數。網頁以區間合計計算加權勝率，而非平均每日百分比。
- `docs/data/ranks/YYYYMM.json.gz`：每日可顯示的買超、賣超排名，由原始 XLSX 轉換。
- `docs/data/index.json`：日期、有效/未驗證筆數、資料更新時間及分點覆蓋狀態；`calendar.json`：官方交易日；`repair_audit.json`：實際回補進度。

## 計算邏輯

沿用原 Colab 金額門檻（一般分點 10,000 千元；9268 或分點代號末碼 0 為 100,000 千元）。英數券商分點代號大小寫不合併。買超隔日最高價 ≥ 今日收盤 ×1.02，賣超隔日最低價 ≤ 今日收盤 ×0.98。今日沒有次日行情時命中欄留白。現有有效價格不覆寫；修補僅使用 TWSE / TPEX 官方確切下一交易日價格，遇到行情缺少/休市/停牌不以 0 或 False 代替。過去 CSV 中錯誤的 False 由現有有效價格重算。原有空白交易日保留，不把它們當作已確認完整成功的交易日。部分券商來源無法驗證時保留既有資料、記錄覆蓋率，下一次重試。固定名單預設最低勝率 50%，最低有效筆數 0，可在 config/settings.json 修改。

## 本地驗證

```shell
pip install -r requirements.txt
python -m unittest discover -s tests
node --test tests/test_analysis.cjs
python scripts/verify.py --deep
python -m http.server 8000 --directory docs
```

首次匯入命令 `python scripts/history.py /path/to/broker_backtest_out`；已有原始 manifest 時拒絕二次覆寫。最近 5 個交易日的資料回補可能分多次執行；更舊的缺漏不再自動或手動回補，仍保留待驗證狀態並不計入有效勝率。待驗證及網路失敗狀態顯示於網頁，不能保證每筆歷史行情（停牌、下市等）都有價格。原 Colab 繪圖結果已原樣備份，這個版本的互動頁主要集中於 winner_rank 與區間勝率報表。
