[English](README.en.md) | 繁體中文

# agent-relay

[![CI](https://github.com/SanHsien/agent-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/SanHsien/agent-relay/actions/workflows/ci.yml)

讓 Claude Code、Codex、Antigravity、Hermes 互相寄信、派工、回報的**協定規格與參考 CLI**。Windows 11 原生、只用 Python 標準函式庫；跨機器靠 git push/pull，不需要公網 IP，也不需要額外的 API key。

本 repo 也是「多 Agent 派工與驗收閉環流水線」的**總目錄**：協定放這裡，各目標 repo 只加薄薄一層轉接，並在 README 連回這裡。任務來源與驗收標準在 [ai-inbox](https://github.com/SanHsien/ai-inbox) 的〈多 Agent 派工與驗收閉環流水線〉。

- 協定規格：[SPEC.md](SPEC.md)
- 給 Agent 的操作說明：[AGENTS.md](AGENTS.md)
- 跨 Desktop 派工與防封號實戰：[docs/runbooks/cross-desktop-dispatch.md](docs/runbooks/cross-desktop-dispatch.md)
- Antigravity App 既有會話收信：[sidecar 安裝、簽章與驗收](docs/antigravity-app-mailbox.md)（不同於 `--run agy` 新開唯讀 CLI 工人；2026-12-21 依 Antigravity 條款第 6 條「headless CLI／當子代理呼叫」允許，重新啟用 `agy` 工人）
- Nostr NIP-01 對接評估（欄位映射、簽章差異、結論）：[docs/nostr-nip01-evaluation.md](docs/nostr-nip01-evaluation.md)

## 快速開始

```powershell
git clone https://github.com/SanHsien/agent-relay.git
cd agent-relay

# 每台機器做一次：指定信箱名，clone store 的 mailbox 分支
python -m agent_relay init --agent claude-code --clone https://github.com/<you>/<store-repo>.git --branch mailbox

# 寄信、看信箱、讀信、結案
python -m agent_relay send --to hermes --kind task --subject "跑一次測試" --body-file task.md
python -m agent_relay inbox
python -m agent_relay read <id>
python -m agent_relay ack <id>
python -m agent_relay cancel <mail-id> --reason "改由別人處理"
python -m agent_relay resend <mail-id> --model example-model --to codex

# 每 5 分鐘自動收信並按門鈴（Windows 排程工作）
python -m agent_relay poller install --every 5
```

寄件者用完整 ID 取消或重寄自己在 new/、cur/ 的信。先封存本機紀錄中對應的 Antigravity 新對話，再將原信移入 done/，不改簽章。找不到信、已結案或封存失敗時回傳非零。重寄保留原內容，追加 refs 項目 `resend-of:<id>`，可改收件者與模型。取消紀錄存於 `audit/cancellations/<id>.json`，含 reason，重寄時另含 replacement，理由為「已由 <新 id> 重寄」。 若本機有簽章金鑰，重寄前須用配對公鑰驗過原信。

新 session 自動接手（不用貼上下文）：

```powershell
python -m agent_relay context --repo C:\GitHub\my-repo     # 看交接包
# Claude Code SessionStart hook：見 SPEC.md 第 8 節
```

每個指令加 `--json` 輸出機器可讀格式；加 `--no-sync` 只動本機、不碰 git。所有指令都接受 `--home <資料夾>`，可指定使用哪一個 relay home。

### 非同步決策問答

流程與欄位見 SPEC 第 1 節。收件端需先升級：舊版會略過 question 信。

```powershell
python -m agent_relay ask --to commander --subject "保留相容層？" --option "A=保留" --option "B=移除" --recommend A --deadline 2026-11-15
python -m agent_relay inbox --questions
python -m agent_relay read <id>
python -m agent_relay answer <id1> <id2> --choice A --note "下個月再移除"
```

`recommend` 與 `--choice` 精確比對選項代號，非整段 `A=保留`。同一批套用共同答案；每題不同答案請分次執行。任一題驗證失敗整批不寄、不結案（結束碼 2）；已結案不能再答。只補充可用 `--note`，沒有選項的問題只接受 note。`inbox --questions` 不可搭配 `--kind`。回信內文使用 `選擇：<代號>`／`補充：<內容>`；單題 JSON 保持物件，多題為 `{"answers": [...]}`。

### 一台電腦：指揮者＋本機工人

同一台電腦可以同時當指揮者和收件端。兩邊各用一個 home、共用同一份 store，各自有一個排程，並互相信任對方的簽章金鑰。一行指令建好，之後也能用它復原（SPEC §19）：

```powershell
python -m pip install -e C:\GitHub\agent-relay            # 任何資料夾都能執行 python -m agent_relay
python -m agent_relay setup-local --auto                   # 指揮者＋本機工人＋兩個排程；可重複執行
```

工人的政策在 `$HOME\.agent-relay-worker\config.json` 的 `dispatch` 段落（SPEC §7、§11、§13、§14、§15、§18）：允許的 runtime 與 `repo_roots`、`senders: ["commander"]`、`verify: {"command": "auto"}`、`push_branch`、`max_concurrent`、`daily_limit`、一般 task 用的 `default`。

日常派工與驗收（在指揮者端）：

```powershell
# 派工：起點是 origin/main（在該 repo 資料夾裡執行，--base 才解析得到；或直接給 40 位 sha），要求 TDD，限定可改的檔案
python -m agent_relay send --to claude-code --kind task --run codex --repo C:\GitHub\<repo> `
  --base origin/main --tdd --path src/ --path tests/ --subject "..." --body-file task.md
python -m agent_relay status                                   # 信箱、心跳、執行中的派工
python -m agent_relay accept <回信 id> --repo C:\GitHub\<repo>  # 在本機重跑驗證，通過才合併
```

第一張真實工單的完整紀錄見 [docs/evidence/2026-10-21-real-e2e.md](docs/evidence/2026-10-21-real-e2e.md)。

## 運作方式

```text
指揮者 ──send──▶ store/mailboxes/<worker>/new/ ──git push──▶ GitHub（私人 store repo，mailbox 分支）
                                                                  │
                                    Worker 機器排程 watch --once ◀─┘ git pull
                                       ├─ 門鈴：Windows 通知 / Telegram / dropoff 交接卡
                                       └─ Worker read → 施工 → send --kind result → ack
```

## 功能地圖

| 功能 | 指令／設定 | SPEC | 實測紀錄 | ai-inbox 任務 |
| --- | --- | --- | --- | --- |
| 寄信、收信、跨機器同步 | `send`／`inbox`／`read`／`ack`／`sync` | 1–3 | [Phase 1](docs/evidence/2026-10-20-phase1.md) | T-20261019-01 |
| 門鈴（通知、Telegram、交接卡）、排程輪詢 | `watch`、`poller install` | 4–5 | [Phase 1](docs/evidence/2026-10-20-phase1.md) | T-20261019-02 |
| 信件自動開新 Session 施工（worktree） | `send --run claude\|codex\|agy\|hermes`、`dispatch` | 7 | [Phase 2](docs/evidence/2026-10-20-phase2.md) | T-20261018-15、T-20261017-31 |
| 新 Session 自動接手（交接包） | `context`、`hooks/session_start.py` | 8 | [T-08](docs/evidence/2026-10-20-t08-handover.md) | T-20261019-08 |
| 簽出鎖、範圍檢查、打卡紀錄 | `--path`、`claim`／`claims`／`release` | 9 | [T-07](docs/evidence/2026-10-20-t07-checkout.md) | T-20261019-07 |
| 額度感知分派、斷線續跑 | `--run auto`、`advise` | 10 | [T-16](docs/evidence/2026-10-20-t16-advisor.md) | T-20261018-16 |
| 驗收閘門（TDD、禁止空殼、真實 log） | `--tdd`、`dispatch.verify` | 11 | [T-18](docs/evidence/2026-10-20-t18-gates.md) | T-20261018-18 |
| 回流升級除錯 | `dispatch.escalation` | 12 | [基準報告](docs/reports/2026-10-20-space-bunny-benchmark.md) | T-20261017-32 |
| Hermes 工人（寫入限於 worktree、回信附用量） | `send --run hermes` | 7 | [T-03](docs/evidence/2026-10-21-t03-hermes.md) | T-20261021-03 |
| 寄件者驗證（信件 SSH 簽章、senders 預設拒絕） | `keygen`、`trust`、`dispatch.require_signature` | 13 | [T-07 簽章](docs/evidence/2026-10-21-t07-signing.md) | T-20261021-07 |
| 指定施工起點、結構化回信 | `send --base`、回信 `result` 欄位 | 7 | [T-08](docs/evidence/2026-10-21-t08-base-result.md) | T-20261021-08 |
| 結果分支回傳、指揮者驗收合併 | `dispatch.push_branch`、`accept` | 14 | [T-05](docs/evidence/2026-10-21-t05-accept.md) | T-20261021-05 |
| Codex 工人（workspace-write 釘住 worktree） | `send --run codex` | 7 | [T-04](docs/evidence/2026-10-21-t04-codex.md) | T-20261021-04 |
| 並發／每日上限、防重跑 | `dispatch.max_concurrent`、`daily_limit` | 15 | [T-09](docs/evidence/2026-10-21-t09-limits.md) | T-20261021-09 |
| 總覽與收件端心跳 | `status`、`hosts/` | 16 | [T-10](docs/evidence/2026-10-21-t10-status.md) | T-20261021-10 |
| 清理 worktree／分支／run 紀錄 | `gc` | 17 | [T-11](docs/evidence/2026-10-21-t11-gc.md) | T-20261021-11 |
| 不經人工的收信處理（預設工人、自動驗收、通知自動結案） | `dispatch.default`、`accept.auto` | 18 | — | — |
| 本機一鍵建立與復原 | `setup-local` | 19 | [真實端到端](docs/evidence/2026-10-21-real-e2e.md) | — |
| 非同步結構化決策問答 | `ask`／`inbox --questions`／`answer` | 1 | — | T-20261114-05 |
| 多個 agent 開會：各自作答、互審、寫下決議；可逐一指定模型與思考強度，何時該開會見規格 | `meet open`／`show`／`next`／`summary`／`close` | 21 | — | — |
| 寄出未結總覽：誰還沒讀、還沒回 | `sent` | 22 | — | — |

Windows 相容性調研（herdr、magpie、opencodex、cortex）：[報告](docs/reports/2026-10-20-windows-session-control.md)。

## 生態系總目錄

流水線分三個階段，每階段復用下列現有 repo。「轉接層」欄是各 repo 要加的那一層；完成後在 ai-inbox 對應任務附證據。

### Phase 1：訊息通道

| Repo | 角色 | 轉接層 | 任務 |
| --- | --- | --- | --- |
| [agentdeck](https://github.com/SanHsien/agentdeck) | Windows 系統匣、排程輪詢（2026-12-26 停止維護） | 托盤每輪檢查信箱並跳通知；排程做法被本 repo 沿用 | T-20261019-01 |
| [Private Repo: 個人記憶庫] | 信件存放處（`mailbox` 分支） | 只放信件，不改主分支 | T-20261019-01 |
| [agent-session-restore](https://github.com/SanHsien/agent-session-restore) | 會話登記與喚醒 | 信件寫 `--project asr:<會話名>`，門鈴從它的會話登記檔查出專案路徑再放交接卡 | T-20261019-02 |
| [line-desktop-mcp](https://github.com/SanHsien/line-desktop-mcp) | LINE 桌面版橋接 | 手機門鈴候選。它每次傳送都要人確認，不適合自動門鈴，所以手機門鈴目前走 Telegram（`command` 門鈴） | T-20261019-02 |

### Phase 2：派工契約

| Repo | 角色 | 任務 |
| --- | --- | --- |
| [agent-cortex](https://github.com/SanHsien/agent-cortex) | Windows 原生控制平面、開新 Session | T-20261018-15 |
| [opencodex](https://github.com/SanHsien/opencodex) | 通用供應商代理 | T-20261018-15 |
| [claude-code-projects-workflow](https://github.com/SanHsien/claude-code-projects-workflow) | Worktree 派工前範圍檢查與衝突預測 | T-20261018-15、T-20261019-07 |
| [agent-advisor](https://github.com/SanHsien/agent-advisor) | 派工路由與合約 | T-20261017-31、T-20261018-16 |
| [agy-staff](https://github.com/SanHsien/agy-staff) | Antigravity CLI 當執行端 Worker | T-20261017-31 |
| [claude-obsidian](https://github.com/SanHsien/claude-obsidian) | Obsidian 交接單同步 | T-20261019-08 |
| [cc-session-reader](https://github.com/SanHsien/cc-session-reader) | 會話精簡讀取 | T-20261019-08 |
| [Private Repo: 個人指揮中心] | 指揮中心 | T-20261019-08 |
| [codebase-memory-mcp](https://github.com/SanHsien/codebase-memory-mcp) | 程式碼知識圖譜 | T-20261019-07 |
| [Private Repo: 環境審計工具] | 環境審計 | T-20261019-07 |
| [codex-reset-checker](https://github.com/SanHsien/codex-reset-checker) | 額度與重置時間查詢 | T-20261018-16 |
| [codex-auto-retry](https://github.com/SanHsien/codex-auto-retry) | 限流斷線原地續跑（2026-12-26 停止維護） | T-20261018-16 |
| [Antigravity-Manager](https://github.com/SanHsien/Antigravity-Manager) | Antigravity 帳號切換 | T-20261018-16 |

### Phase 3：驗收閉環

| Repo | 角色 | 任務 |
| --- | --- | --- |
| [harness-guard](https://github.com/SanHsien/harness-guard) | 阻擋 hook（無證據的完成宣稱、紅燈提交） | T-20261018-18、T-20261019-07 |
| [ai-quality-gates](https://github.com/SanHsien/ai-quality-gates) | 可執行規格、覆蓋率與 mutation 關卡 | T-20261018-18 |
| [agent-governance-toolkit](https://github.com/SanHsien/agent-governance-toolkit) | 執行期政策與沙箱審計 | T-20261018-18 |
| [SkillSpector](https://github.com/SanHsien/SkillSpector) | 技能供應鏈掃描 | T-20261018-18 |
| [agent-advisor](https://github.com/SanHsien/agent-advisor) | 獨立審查員軌道、報錯回流再派工 | T-20261017-32 |

agent-governance-toolkit（AGT）由環境變數 `AGENT_GOVERNANCE_PATH` 或預設路徑 `C:/GitHub/agent-governance-toolkit` 載入。收件端 `dispatch.verify` 要求治理檢查（`governance`、`no_credentials`、`blocked_paths`、`max_files`、`scan_subprocesses`、`strict`）但 AGT 載入失敗時，閘門回 `unverified`、不放行；沒有 AGT 的環境要明寫 `"governance_fallback": "builtin"` 才會降級成內建簡化檢查（報告標「降級」，危險指令掃描標「未執行」）。詳見 [SPEC.md](SPEC.md) 第 11 節。

`[Private Repo: …]` 是私人 repo 的公開別名，真實名稱不寫在任何公開檔案裡。

## 測試

```powershell
python -m unittest discover -s tests -v
```

## 參考與致謝

`meet` 與 `sent` 的觀念來自以下分享；只參考做法，沒有複製程式碼。逐項對照見[參考紀錄](docs/reports/2026-12-24-ai-office-and-cairn-references.md)。

- **Kai Lee（iaKai Studio）**〈[我幫 AI 蓋了一間辦公室，讓他們自己開會](https://www.iakaistudio.com/ai-office)〉：會議、結論必填、決議由人拍板，以及誰還沒讀的總覽。
- **Chichieh Huang（[Cairn.ink](https://github.com/Cairn-ink/cairn-memory)）**：讓不同的 AI 互相審查到有共識，以及漏信的實測經驗。
- **[agentdeck](https://github.com/SanHsien/agentdeck) 的 AI 圓桌**（衍生自 [aqua5230/usage](https://github.com/aqua5230/usage)，AGPL-3.0）：互審先表態再計票、成員角色、討論方式、結案前整理稿。只採用觀念，程式與提示文字都重新撰寫。
- **[OpenAB](https://github.com/openabdev/openab-sb)（openabdev）**：各家 agent 喚醒做法的整理，用來核對本 repo 的設計。
- **[claude-research-guard](https://github.com/eliseorobles/claude-research-guard)（eliseorobles，MIT）**：「結束碼 0 也要檢查輸出有沒有壞掉或陷入重複」的觀念。該套件沒通過本機安全掃描，沒有安裝或執行；判斷條件與程式自行撰寫。
- **[gsd-core](https://github.com/open-gsd/gsd-core)（open-gsd，MIT）** 的 discuss-phase「assumptions」模式：先讀程式、列出假設與證據，再決定要不要討論。用於開會時機的建議；沒有安裝，也沒有複製程式碼。
- **[Codync](https://github.com/leepokai/Codync)（leepokai，Apache-2.0）**：換工人接手時交代前一位做到哪裡的觀念，程式自行撰寫。

## 授權

MIT

### 關於 AI 訓練的立場

本專案採 MIT 授權，任何人都可以依授權使用。以下是作者的期望，不是授權條件。

AI 公司用公開的知識訓練模型，就應該讓公眾公平使用成果。我不認同一邊拿公開作品訓練，一邊限制大眾做正當研究，或只把最強的模型開放給少數特定對象。希望這樣做的公司不要用本專案訓練模型，或先改變做法。

理念參考 [MITNC 1.1](https://github.com/the-shop/mitnc)，本專案並未採用該授權。

---

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/SanHsien) [![台灣贊助（綠界 ECPay）](https://img.shields.io/badge/%E5%8F%B0%E7%81%A3%E8%B4%8A%E5%8A%A9-%E7%B6%A0%E7%95%8C%20ECPay-2EA44F?style=for-the-badge)](https://p.ecpay.com.tw/C93537C)
