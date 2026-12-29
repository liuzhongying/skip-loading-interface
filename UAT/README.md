# Skip Loading • UAT Test Pack V2

本套件以應用程式版本 `a087fee` 作基線。只含合成輸入、空白公司驗收欄及本機驗證紀錄。請下載完整版本，在內部受控副本填寫。不得把已填寫的工作簿、實際資料、匯出、內網網址、日誌或截圖上傳至原始碼庫。

## 先選擇測試方式

- **重跑後端驗證**。在已安裝 requirements.txt 的 Python 3.12 環境，由專案根目錄執行 `python -B UAT/verify_pack.py`。使用全新程序，建立三個臨時 SQLite，停用 Omnibase，固定業務日期，結束後清除。不用啟動服務，不接觸公司 VM。這只執行可重現的後端子集，不會把任何公司測試標為通過。
- **公司人工驗收**。先開 [測試計劃](00_Management/UAT_Test_Plan.xlsx) 的 00_Overview 和 11_Traceability。按依賴操作，使用 [結果表](00_Management/UAT_Test_Result.xlsx) 記錄實際結果，失敗或待決事項連到 [缺陷表](00_Management/UAT_Defect_Log.xlsx)。重測保留原結果，填新日期和證據。先前的三項用戶回報列於 Guide，沒有算入本輪。
- **備份與還原**。使用 [復原清單](06_Recovery/Backup_Restore_Checklist.xlsx)。備份成功只證明快照已產生。用獨立測試路徑復原後，逐表比對內容、審批歷史、查詢狀態。故障、重開機、版本切換及權限演練需獲另外批准。

| Phase | 範圍 | 保留 | 新增 | 總數 |
|---|---|---:|---:|---:|
| 1 | VM 及管理指令 | 8 | 8 | 16 |
| 2 | Skip Loading | 12 | 14 | 26 |
| 3 | DAG、TASKS、MC | 13 | 18 | 31 |
| 4 | Running Status | 12 | 16 | 28 |
| 5 | 多人及權限 | 8 | 4 | 12 |
| 6 | 持久化及復原 | 8 | 10 | 18 |
| 合計 | | 61 | 70 | 131 |

## 公司測試的兩組基線

**不要直接匯入有其他用戶資料的庫。** 請用兩個獨立、無下游接收的空白測試庫。每次啟動都核對實際 DB、Export、香港業務日及後端為 SQLite。MC 匯入會全表替換，History 每次匯入都會追加已批准記錄。未能隔離或缺少備份時先停止。

| 次序 | A 庫，普通案例 | B 庫，邊界案例 |
|---|---|---|
| 1 • DAG Scheduler | DAG_Valid，8 筆 | DAG_Date_Boundary，13 筆 |
| 2 • TASKS | TASKS_Valid，8 筆 | TASKS_Boundary，15 筆 |
| 3 • MC | MC_Valid，9 筆 | MC_Date_Boundary，14 筆 |
| 4 • Skip Loading | History_Valid，1 筆 | History_Leading_Zero，1 筆 |
| 5 • Check Running Status | Input A2:A9，另查 A10 | Input B2:B15 |

1. 前兩步各自在所屬模組提交 Excel。Maker M 與 Checker C 分開。由 C 在各自模組的 Checker Queue 搜尋、逐筆批准，再進下一步。B 組刻意留一筆無 DAG 的任務及一個無任務的號碼。
2. MC、History 各只匯入一次。保存兩組快照。後續異常案例從對應基線另開副本，依賴案例除外。例如 CFG-15 只載入 DAG，不要預載 TASKS。
3. 開啟 [查詢輸入](05_Running_Status/Running_Status_Test_Input.xlsx)，每行一個完整名稱。對照 [預期表](05_Running_Status/Expected_Running_Status.xlsx)。首八筆 1 RUNNING、6 NOT_RUNNING、1 UNKNOWN。A10 是額外查無 MC。輸入表 C2:C501 共 500 筆，再附 D2 為 501 筆。
4. 先核對最終狀態，再核對 run_reason、tasks[].status 或 mc_entries[].reason。990002 及 990007 的 Task 本身可運行。990006 有兩行 MC 是刻意設計。003337 與 3337 須作文字分開。RS-26 的 Excel 是後端函式，現行頁面按鈕是 Download JSON。
5. 01 至 04 的其他工作簿只供指定案例。不要一次過順序匯入整個資料夾。05、06 和 00 不是匯入檔。以 Test Plan 第 10 頁的檔案對照為準。

## 業務日期

A 組適用於 2022 至 2098 年。B 組與 SL-12 以 D = 2026-12-29 為基準。後端程式自動固定 D。人工執行時只在內部副本按下表調整，使用 yyyy-mm-dd 文字，保留其他日期、空白欄和 Run_Num 文字格式。不要改系統時鐘。跨午夜要重建邊界副本。

| 檔案 | 欄位 | 調整 |
|---|---|---|
| DAG_Date_Boundary | start_datetime、end_date | 991006 開始 D−1，VM 維持 2 日。991017 開始 D+1。991018 結束 D |
| MC_Date_Boundary | AA、AB | 991013 為 D+1／D+1，991014 為 D／D+1，991015 為 D−1／D，991016 為 D−1／D−1，991028 為 D+1／D−1 |
| History_Date_Boundary | End_Date | 993001、993002、993003 依次 D−1、D、D+1 |

History 匯入對到期日等於今日的記錄判為 RESUME。已存在的 STOP 在到期當日仍有效。這是現行行為，須由業務確認。SL-10、11 需要測試客戶端重送完全相同的 idempotency_key，按鈕成功後再按會建立新單。

## 驗證範圍與未解項目

- 隔離後端驗證涵蓋 A、B 共 23 筆狀態與原因、配置逐筆批准、修訂與拒絕、MC 錯檔保留、History 重匯、提交去重、500／501 上限、JSON 和後端 Excel。現有 24 個單元測試另行執行。
- 另用合成庫執行原有 backup_db，複製快照到新位置，驗證 integrity_check、六表、摘要及八筆查詢。此項涉及硬連結，不包含在一般驗證程式內。
- 已觀察到同名自批、同秒 JSON 檔名碰撞及留空 Checker 後無法批准。詳見缺陷表。未修改產品。正式身份授權、網絡、同事並發、VM 重啟與換版等仍需獨立驗收。
