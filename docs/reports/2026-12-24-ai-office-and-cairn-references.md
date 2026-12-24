# 參考紀錄：「AI 辦公室」與 Cairn／OpenAB Room

2026-12-24 評估兩篇 Facebook 社團貼文後，本 repo 新增 `meet`（[SPEC](../../SPEC.md) 第 21 節）與 `sent`（第 22 節）。這裡記下用了誰的什麼觀念、自己改了什麼，以及沒採用的理由。

**只參考觀念與做法，沒有複製任何一方的程式碼**，實作全部重寫在本 repo 既有的信箱與派工機制上。

## 來源

| 作者 | 內容 | 連結 | 授權 |
| --- | --- | --- | --- |
| Kai Lee（iaKai Studio） | 〈我幫 AI 蓋了一間辦公室，讓他們自己開會〉，2026-12-22 | [貼文](https://www.facebook.com/groups/1317626560441303/permalink/1475257028011588/)、[教學](https://www.iakaistudio.com/ai-office) | 教學文章；沒有公開程式碼 |
| Chichieh Huang（Cairn.ink） | 〈把 6 個 AI 串起來互相傳話、還共用同一個大腦〉，2026-12-23 | [貼文](https://www.facebook.com/groups/gaitech/permalink/1882442566273283/)、[cairn-memory](https://github.com/Cairn-ink/cairn-memory)（看的版本 `a7dace5`） | Apache-2.0 |
| openabdev（OpenAB） | OpenAB Room 與各家 agent 的喚醒做法整理 | [openab-sb](https://github.com/openabdev/openab-sb)（看的版本 `9b1562a`）、[wake-mechanisms.md](https://github.com/openabdev/openab-sb/blob/9b1562a0bf3436d30d0ee55974581a3e5f339d70/docs/wake-mechanisms.md) | MIT |

## 採用的觀念

| 觀念 | 來源 | 在本 repo 的樣子 | 自己改的地方 |
| --- | --- | --- | --- |
| 多個 AI 進同一場會議，結論必填才能關閉，並寫成決議 | Kai Lee | `meet open`／`meet close --decision`，結案產生會議記錄 | 不架 MCP server、不靠輪詢：每位成員是一封唯讀派工信，沿用簽章、額度與自動喚醒 |
| 成員的訊息是資訊、不是命令；花錢、刪除、對外發布由人拍板 | Kai Lee；OpenAB Room 也規定訊息不帶權限 | 意見放在 `MEMBER-OPINION` 區塊只當資料；會議不能代替授權 | 成員無法在內文裡提早結束自己的區塊 |
| 會議室上方顯示誰還沒讀、待拍板幾件 | Kai Lee | `sent` 列出未讀、已讀未結、已結案但沒有回信，以及等我回答的題數 | 從寄件者角度逐封列出，不只算數量 |
| 讓不同的 AI 互相審查，討論到有共識再交稿 | Chichieh Huang 分享的使用情境 | `meet next`：看完所有意見後互相挑錯 | 第一輪看不到彼此；多數意見不會自動變成決議 |

## 用來核對、原本就有的做法

- 「信一拿到就標成看過，沒叫醒就再也不處理」的漏信經驗（Chichieh Huang）：核對後，本 repo 的門鈴成功或用完重試次數才記為響過（`agent_relay/cli.py` 的 `watch_once`），沒有同樣問題。
- OpenAB 的兩層監聽（輪詢加 watchdog）與離線留信：對應本 repo 的排程輪詢、收件端心跳與中斷回收。

## 沒採用

| 做法 | 理由 |
| --- | --- |
| fork `openab-sb` | 設計給 Kubernetes 與 Tailscale 上的跨雲端連線，房間紀錄只在記憶體、重啟就清空；本 repo 以 git 同步，不需要伺服器 |
| fork `cairn-memory` | 自動保存對話當時不支援原生 Windows，本機模式只支援 Claude Code 與 Codex；共用記憶不在本 repo 的範圍 |
| 照教學架 MCP 辦公室與網頁 | 沒有推播、叫不醒 agent，還多一個要常駐的服務 |

感謝三方公開分享做法與踩過的坑。
