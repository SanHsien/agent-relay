# Review Notes (Latest)

## 2026-12-25 — 額度查詢失敗時仍會派給 Codex

來源：維護者轉來的外部建議，對照程式後確認屬實。

1. **已設定保留額度（`codex_limits`），但查詢工具不存在、逾時、失敗或輸出無效時，`auto` 與直接指定 `codex` 都會照派**（`advisor.py`、`dispatch.py`）。**已修復（2026-12-25，本節同一個 commit）** — 視為「額度未知」並暫緩；沒設保留額度的機器維持原行為。狀態分成「可用、已達上限、額度未知」。

## 2026-12-24 — `meet`／`sent` 獨立審查（針對 commit `28a5095`）

審查者：Claude、Antigravity、Hermes，以 `meet` 開會（`20261224T130801974Z-2014dc`）各自唯讀審查；指揮者逐項對照程式後才修。

1. **同一封信有多封回信時只採最舊一封**（`meet.py`；Claude、Antigravity）：重跑成功的答案被忽略，未簽章的早期回信能擋掉有效回信。**已修復（commit `e296d9a`，2026-12-24）** — 採最新一封通過驗章的。
2. **唯讀工人的回報超過 4,000 字時，開頭的結論被無聲切掉**（`dispatch.py` `final_text`；Claude）。**已修復（commit `e296d9a`，2026-12-24）** — plan 模式保留 20,000 字，截斷時標明略去幾字。
3. **一輪寄到一半失敗，沒寄到的成員無聲消失**（`cli.py` `_send_round`；Claude）。**已修復（commit `e296d9a`，2026-12-24）** — 寄信前先記下整輪，`meet next` 補寄。
4. **第三者較新的回信蓋掉收件人本人的回信**（`sent.py`；Antigravity）。**已修復（commit `e296d9a`，2026-12-24）** — 以信件與寄件者一起比對。
5. **空白回報被當成有效意見**（`meet.py`；Antigravity）。**已修復（commit `e296d9a`，2026-12-24）**。
6. **`meet close` 在 push 失敗時先印成功、再以錯誤結束**（`cli.py`；Antigravity）。**已修復（commit `e296d9a`，2026-12-24）** — 回報 `queued`、結束碼 3。
7. 「`sent` 的待回答題數會計入已結案問題」（Hermes）：**不成立** — `Store.list` 預設只列 `new`、`cur`；已補測試固定此行為。

## 2026-12-04 — Antigravity unpicked reaper & status 覆核（針對 commit `2e6f889`）

覆核對象：Antigravity session `5c65d013-646a-41d5-9747-459266ada072` 的修復（commit `2e6f889`，`feat(antigravity): reap unpicked notified mails and surface them in status`）與兩封逾期信結案（`20261203T162418539Z-5ef4b0`、`20261203T162426069Z-3381bd`）。

### 發現與修復狀態

1. **TOCTOU：`_reap_unpicked` 未在 `ack` 前複查原信是否仍在 `new/`**（`agent_relay/antigravity.py`）
   - 風險：若在 `store.list(agent, ('new',))` 與 `store.ack()` 之間會話剛好執行 `read` 將原信移至 `cur/`，reaper 會誤將進行中工單 `ack` 至 `done/` 並回報假的 `interrupted`。
   - 狀態：**已修復（commit `95e2743`，2026-12-04）** — `ack` 前透過 `store.find(agent, mail['id'])` 確認仍為 `'new'`，否則跳過；補回歸測試 `test_reap_skips_mail_already_moved_to_cur_before_ack`。

2. **順序與容錯：`_reap_unpicked` 先 `deliver(reply)` 再 `ack()`，且單封例外或 `gitsync.sync` 失敗會中斷整輪派信與心跳**（`agent_relay/antigravity.py`）
   - 風險：Windows 鎖檔導致 `ack()` 失敗時會先寄出孤立的 `interrupted` 回信並在下輪重寄；`gitsync.sync` 暫時失敗時會中斷本輪後續新信派送與 `deliver_once` 心跳。
   - 狀態：**已修復（commit `95e2743`，2026-12-04）** — 改為先 `store.ack()` 再 `store.deliver(reply)`，單封包在 `try/except (OSError, StoreError, envelope.EnvelopeError)` 輸出 `reap_error` 不中斷迴圈；`gitsync.sync` 捕獲 `SyncError` 輸出 `reap_sync_error` 不阻斷派信與心跳；同輪有回收且又派新信時於回傳補帶 `reaped`。補回歸測試 `test_reap_ack_failure_does_not_send_duplicate_interrupted_reply`、`test_reap_sync_error_does_not_block_next_delivery_or_heartbeat`。
