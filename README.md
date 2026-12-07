# 司法統計視覺化

用司法院〈司法統計月報〉做給一般民眾看的視覺化網站。

[司法統計視覺化](https://p09323028.github.io/judicial-visualization/)


## 資料來源

數字來自同層的月報資料庫專案 `../stats-db`（原始 Excel、解析與檢查都在那裡）。
這個 repo 只負責把資料庫轉成網站用的 JSON 和網站本身。

## 每月更新

1. 在 `stats-db`：把新月份的資料夾（例如 `11511`）放進 `raw/`，執行
   ```
   python etl/load.py
   python etl/validate.py
   ```
2. 在這裡：
   ```
   python scripts/build_data.py
   git add -A
   git commit -m "更新至 115年11月"
   git push
   ```
   推送到 `main` 後，`.github/workflows/pages.yml` 會自動把 `site/` 部署到 GitHub Pages。

`build_data.py` 的規則：
- 只用「最近一段連續的單月月報」（目前 114年9月起），各格取這段期間內**最新一期**的數字（各期會修正前期數字）
- 排除資料庫 `exclusions` 列出的原表錯誤（例如 115年1月號表22 把 114年1月印成 0）
- 半年報等「1–N 月累計」的機關別資料，用「累計 − 前幾個月單月」推算單月
- 檢查「今年累計新收 = 各月加總」與「各地方法院加總 = 臺灣各地方法院計」

資料庫不在預設位置時：`python scripts/build_data.py --db 路徑/stats.db`

## 結構

| 路徑 | 說明 |
|---|---|
| `scripts/build_data.py` | 月報資料庫（`../stats-db/stats.db`）→ 網站 JSON |
| `site/index.html` | 單頁網站，分 7 個分頁 |
| `site/assets/app.js` | 圖表與文字（ECharts） |
| `site/assets/i18n.js` | 中英文切換：英文版文字與資料標籤對照（網址加 `?lang=en` 直接開英文版） |
| `site/assets/style.css` | 版面與亮色／暗色主題 |
| `site/assets/vendor/echarts.min.js` | ECharts 5.6.0（本機檔，不依賴 CDN） |
| `site/data/` | 腳本產生的資料（`tNN.json`、`meta.json`、`data.js`） |
| `site/data/q/` | 「資料查詢」分頁用的資料：`index.js` 表清單、`tNN.js` 各表 110 年起全部數字（選到才載入） |

## 使用的表

- 總覽／案件與法院：表01、22、23、32、33、38、39、56
- 各級法院：表03、05–14、16、18、20、22、32、38
- 刑事犯罪：表41、42、43、55
- 保護令與卡債：表27、29、30、34、35
- 少年與通訊監察：表46、47、51、52
- 另外有輸出但網站尚未使用：表02、04、15、17、19、21、28、31、36、44、45、48、49、50、53、54

「資料查詢」分頁可查資料庫內全部 57 張表、110 年起的資料：選表、期間類型（單月／年度／今年累計）與期間，
再把期間、類別（法院、罪名等）、指標任選一個放表格的列、一個放欄，第三個維度只取一項；以表格呈現，可下載 CSV。

要新增圖表時，在 `scripts/build_data.py` 的 `TABLES` 加入表號，再到 `app.js` 用 `tbl(表號)` 取資料。
欄位名稱是多層表頭用「/」連起來的中文，例如 `受理件數/新收`，可在 `site/data/tNN.json` 的 `columns` 查到。
