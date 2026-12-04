# Review Notes (Latest)

## 2026-12-04 — Antigravity unpicked reaper & status 覆核（針對 commit `2e6f889`）

覆核對象：Antigravity session `5c65d013-646a-41d5-9747-459266ada072` 的修復（commit `2e6f889`，`feat(antigravity): reap unpicked notified mails and surface them in status`）與兩封逾期信結案（`20261203T162418539Z-5ef4b0`、`20261203T162426069Z-3381bd`）。

### 發現與修復狀態

1. **TOCTOU：`_reap_unpicked` 未在 `ack` 前複查原信是否仍在 `new/`**（`agent_relay/antigravity.py`）
   - 風險：若在 `store.list(agent, ('new',))` 與 `store.ack()` 之間會話剛好執行 `read` 將原信移至 `cur/`，reaper 會誤將進行中工單 `ack` 至 `done/` 並回報假的 `interrupted`。
   - 狀態：**已修復（commit `95e2743`，2026-12-04）** — `ack` 前透過 `store.find(agent, mail['id'])` 確認仍為 `'new'`，否則跳過；補回歸測試 `test_reap_skips_mail_already_moved_to_cur_before_ack`。

2. **順序與容錯：`_reap_unpicked` 先 `deliver(reply)` 再 `ack()`，且單封例外或 `gitsync.sync` 失敗會中斷整輪派信與心跳**（`agent_relay/antigravity.py`）
   - 風險：Windows 鎖檔導致 `ack()` 失敗時會先寄出孤立的 `interrupted` 回信並在下輪重寄；`gitsync.sync` 暫時失敗時會中斷本輪後續新信派送與 `deliver_once` 心跳。
   - 狀態：**已修復（commit `95e2743`，2026-12-04）** — 改為先 `store.ack()` 再 `store.deliver(reply)`，單封包在 `try/except (OSError, StoreError, envelope.EnvelopeError)` 輸出 `reap_error` 不中斷迴圈；`gitsync.sync` 捕獲 `SyncError` 輸出 `reap_sync_error` 不阻斷派信與心跳；同輪有回收且又派新信時於回傳補帶 `reaped`。補回歸測試 `test_reap_ack_failure_does_not_send_duplicate_interrupted_reply`、`test_reap_sync_error_does_not_block_next_delivery_or_heartbeat`。
