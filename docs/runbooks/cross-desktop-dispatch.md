[English](cross-desktop-dispatch.en.md) | 繁體中文

# 跨 Desktop 派工與調度實戰 Runbook

本手冊規範跨主機、跨虛擬桌面（Desktop）之間的多 Agent 派工協調機制，重點在於實現**「無人手動干預、跨端自動派工」**，並徹底杜絕無頭包裹（Wrapping）造成的風控問題。

> **現行政策註記（2026-12-21 更新）**：Antigravity 條款第 6 條允許以官方 CLI headless 模式、當子代理呼叫，`--run agy`（`agy --print … --mode plan --sandbox` 唯讀工人）已重新啟用。要改檔的工作仍派給 Desktop App（`python -m agent_relay send --to antigravity --kind task --subject <subject> --project <repo> --ref antigravity-session:new`）。OAuth token 轉送與模型代理仍禁止。

---

## 一、 調度核心哲學：任務級交接（Task-level Handoff）

跨端協同的正確形態是**任務級派工**，而非 Token 級即時抽取：
* **錯誤架構**：外部 Agent 每一輪對話都在背景以子行程即時呼叫無頭 CLI，導致管道無 TTY、被判定為 Wrapping 違規。
* **正確架構**：外部 Agent 完成高階規劃後，以「單一任務封包」派工給本機端 Antigravity；由 Antigravity Desktop 建立獨立頂層會話自主完成調研、編碼與驗證。

---

## 二、 自動化派工模式

### 模式 A：非同步 Repo 寫信佇列（最推薦、最穩健）

適用於跨實體主機、不同網段、或不依賴即時 Socket 連線的場景。

```text
[調度端：opencodex / Codex]
          │
          ▼ python -m agent_relay send --to antigravity --kind task --ref antigravity-session:new
[Git Relay Store (mailbox)] ──(git push / pull)──> [本機 Antigravity Sidecar]
                                                               │
                                                               ▼
                                                   [Desktop 左側欄頂層會話]
```

1. **發信端（調度 Agent）**：
   * 透過 `agent-relay` 寄出簽章過的 `--kind task` 任務封包（含完整上下文與驗收標準 DoD）。
2. **收信端（執行 Agent）**：
   * 本機 sidecar 或輪詢排程收到信件後，在 Antigravity Desktop 開啟頂層會話執行任務。
   * 完工後回傳 `kind=result` 並附上測試輸出與 commit SHA，最後 `ack`。
   * **安全特徵**：兩端進程完全隔離，零網路穿透風險，具備完整 Git 歷史紀錄。

### 模式 B：指令型控制電腦（原生頂層會話）

適用於本機或內網 sidecar 需要直接喚起 Antigravity Desktop 的場景：

```powershell
& "$env:LOCALAPPDATA\Programs\Antigravity\resources\bin\language_server.exe" agentapi new-conversation --title="[派工] <任務名稱>" "<完整任務Prompt>"
```

* **關鍵要求**：
  * 必須建立 `nestingDepth: 0` 的頂層會話，確保在 Antigravity Desktop 左側欄清楚可見。
  * 直接在 PowerShell 執行，避免經由 `cmd.exe` 截斷換行。
* **安全特徵**：對後端而言完全由官方 Desktop 客戶端發起，消耗正常的桌面額度，不屬隱蔽無頭 Wrapping。

### 模式 C：視覺型控制電腦（Computer Use，物理級模擬真人）

當調度端 Agent 具備視覺能力時（如 Claude Computer Use / Operator），可透過截圖辨識 Antigravity Desktop 輸入框，模擬滑鼠點擊與鍵盤輸入。

* **安全特徵**：發出作業系統層級的原生 `SendInput` 事件，具備真實 UI 焦點與互動節奏，行為與人類操作同構，對底層 API 變動免疫。

---

## 三、 派工檢核清單（DoD）

* 派工粒度為獨立完整任務，非即時步驟管線。
* 派工給 Antigravity 一律經由 Desktop App（`--ref antigravity-session:new` 或 `agentapi new-conversation`），不使用已停用的 `agy` worker。
* 涉及外部模型推理時，已配置合規的 API Key（例如 Google AI Pro 每月抵免額），未將個人桌面席位包裝為無頭 API。
