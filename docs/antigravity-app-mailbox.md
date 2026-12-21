[English](antigravity-app-mailbox.en.md) | 繁體中文

# Antigravity App：既有會話自動收信

這是 **Antigravity App 的既有會話** 接法。它用官方 sidecar 與 `agentapi send-message`，不把 App 的會話 ID 交給 `agy --conversation`：CLI 與 App 使用不同的資料目錄，CLI 可能回 `trajectory not found`。

```text
commander send -> 私人 store / antigravity / new
                                      |
App sidecar（每 5 分鐘 pull）<----------+
    |
    +-> 檢查寄件者、簽章、期限、目的會話／專案
    +-> agentapi send-message -> 指定既有 App 會話
                                 read -> 施工／回報阻擋
                                 result -> commander
                                 ack -> done
```

## 官方依據與適用邊界

- [Sidecars](https://antigravity.google/docs/sidecars)：App 管理背景程式生命週期，並提供 `agentapi send-message <conversation_id> <prompt>`。sidecar 定義在 `~/.gemini/config/sidecars/<id>/sidecar.json`，由 `~/.gemini/config/config.json` 的 `sidecars.<id>.enabled` 啟用。
- [Hooks](https://antigravity.google/docs/hooks)：現行 App／CLI／IDE 支援 `SessionStart` 與 `PreInvocation`，使用 `conversationId`、`workspacePaths` 與 `injectSteps`，不是 Claude 的 `cwd`／`hookSpecificOutput`。不要直接套用 Claude hook，也不要把所有 hooks 改成另一種格式。
- 本接法不需要增加或修改 hooks。原有 guard、停用設定及工人權限維持原值。
- App 必須開著，sidecar 才會執行。這不是關機後也能喚醒 App 的 Windows 服務。
- `relay send --run agy` 是另一條路：開**新**的 CLI 工人，仍依 SPEC §7 使用 `plan + sandbox`。不適用本頁的既有會話收信。
- 若已經在 Antigravity App 會話內執行，且希望在 **Antigravity Desktop 左側對話列表直接建立一個使用者看得見的頂層新對話**（`nestingDepth: 0`）派工，則不走 `invoke_subagent`（那只會建立 `nestingDepth: 1` 的子面板對話），也不走 `agentapi.bat`（避免 `cmd.exe` 截斷換行），而是直接呼叫原生 `<App 的 language_server.exe> agentapi new-conversation [--model=<flash_lite|flash|pro>] --title="<標題>" "<prompt>"`（如需 Flash 派工指定 `--model=flash` 即映射至 `gemini-3.8-flash-tiered`，勿帶 `-high` 後綴），由回傳 JSON 取得 `conversationId` 附上 `[<標題>](conversation://<id>)` 連結，並讓新對話完工後以 `send_message` 工具回報主對話。
- 既有會話沿用自己的工作目錄，不自動建立獨立 worktree。多個 Agent 共用 checkout 時，可能有人把別人的未提交檔案一起提交；需要並行施工時，先為收件會話建立專用 worktree，並將 `repos` 綁定到該目錄。通知與簽章不能代替檔案範圍隔離。

## 1. 建立獨立收件端 home

以下以 `C:\GitHub\agent-relay` 安裝路徑為例；所有 JSON 路徑請換成實機路徑。不要把私人 store URL 或私鑰寫進公開文件。

建立 `~/.agent-relay-antigravity/config.json`；`store` 指向本機既有 mailbox clone：

```json
{
  "agent": "antigravity",
  "store": "C:/path/to/local/mailbox-store",
  "antigravity": {
    "conversation_id": "00000000-0000-0000-0000-000000000000",
    "repos": ["C:/GitHub/target-repo", "C:/GitHub/other-repo"],
    "senders": ["commander"],
    "max_age_hours": 24,
    "agentapi_argv": ["C:/path/to/native/agentapi.exe"]
  }
}
```

`conversation_id` 由收件端明確指定，不讓信件任意選會話（唯一例外是 sidecar 自己用 `antigravity-session:new` 開出的對話，見第 3 節）。`repos` 是非空清單，每個路徑都必須是既有目錄，同一個會話接受清單內任一 repo 的工單；信件的 `--project` 必須在清單內，通知文字會寫該信自己的 project 路徑（只有 session ref、沒有 project 的信，則寫範圍以信件所定義為準）。舊設定的單一字串 `repo` 仍可用，等同只有一個元素的 `repos`；`repos` 與 `repo` 同時出現會報錯。多個 repo 共用同一會話時，上方的檔案範圍隔離提醒照樣適用。寄件者空清單就不通知。金鑰與信任設定沿用 SPEC §13：

```powershell
python -m agent_relay keygen --home "$HOME/.agent-relay-antigravity"
python -m agent_relay trust commander C:/path/to/commander_ed25519.pub --home "$HOME/.agent-relay-antigravity"
python -m agent_relay trust antigravity "$HOME/.agent-relay-antigravity/keys/antigravity_ed25519.pub"
```

`trust` 第二個參數接受公鑰檔案路徑。確認指揮者與收件端互相信任；不要放寬成免簽章。

Windows 的 `agentapi` 可能是 `.bat` 包裝。本機若包裝內容是 `<App 的 language_server.exe> agentapi %*`，把 `agentapi_argv` 設成 `["完整 language_server.exe 路徑", "agentapi"]`，直接執行原生程式。**先讀實機包裝確認，不猜路徑**；不把信件文字交給 cmd.exe。

## 2. 註冊 sidecar

先執行 `python -m pip install -e C:\GitHub\agent-relay`。建立 `~/.gemini/config/sidecars/agent-relay/sidecar.json`：

```json
{
  "display_name": "Agent Relay mailbox",
  "description": "Receive signed relay tasks for an explicitly bound App conversation",
  "command": "C:/path/to/python.exe",
  "args": ["-u", "-m", "agent_relay.antigravity", "--home", "C:/path/to/.agent-relay-antigravity", "--interval", "300"],
  "restart_policy": "on-failure"
}
```

在 `~/.gemini/config/config.json` **合併**以下欄位，保留現有設定與其他 sidecars；修改前先備份：

```json
{"sidecars": {"agent-relay": {"enabled": true}}}
```

App 提供 sidecar 的 `ANTIGRAVITY_LS_ADDRESS` 與 `agentapi` 環境。一般 shell 直接執行可能回 `ANTIGRAVITY_LS_ADDRESS is not set`，不表示會話不存在；不要自行猜端點或複製驗證 token。若 App 未熱載入，於沒有其他工作的時候重開 App，再看 sidecar logs，不能只憑設定檔存在宣稱接通。

不用另裝 Windows 收信排程：sidecar 已負責每五分鐘同步與通知，避免同信箱兩套排程重複輪詢。

## 3. 寄一張工單

```powershell
python -m agent_relay send --to antigravity --kind task --project C:/GitHub/target-repo --subject "單項試驗" --body-file task.md
```

也可用 `--ref antigravity-session:<UUID>` 指定已在收件端綁定的會話，或 sidecar 自己開出的對話（見下方「對 relay 開出的對話送後續訊息」）；若同時有 `--project`，專案也必須相符。不加 `--run`。`send --to antigravity` 會先讀收件端的 `antigravity.repos`：`--project` 與清單項目不**完全相同**（子目錄也不算）就以退出碼 10 拒絕並指出最接近的項目，不寫信；讀不到清單時大聲警告後照寄。收件端 home 用環境變數 `AGENT_RELAY_ANTIGRAVITY_HOME` 或寄件端 config 的 `antigravity_home` 指定（預設 `~/.agent-relay-antigravity`）。確實要寄時加 `--allow-unlisted-project "<理由>"`。既有信件已有正確 session ref 時直接沿用，不重寄、不修改簽過的信封。
若外部 Agent（如 Claude Code、Codex、Hermes）希望在 **Antigravity Desktop 左側對話列表自動開一個全新的頂層可視對話**（`nestingDepth: 0`）來執行該工單，可帶 `--ref antigravity-session:new --project C:/GitHub/target-repo`（必須為 `kind=task` 且 `--project` 在 `repos` 白名單內）：sidecar 會呼叫 `agentapi new-conversation --title="[Relay] <信件ID末六碼> <主旨>"` 建立頂層新會話，並將回傳的新 `conversationId` 記錄於 `app-delivery/<信件ID>.json`。

同一工單的修正意見可用 `--kind reply --reply-to <原信 ID>`，同樣加上 session ref 或 project（對 `new` 開出的對話要帶那個對話的 UUID，見下一段）；沿用相同的簽章、寄件者與目的會話檢查。這是後續訊息，不是重開一張相同工單。`note`／`result` 不會喚醒這個收件端。

### 對 relay 開出的對話送後續訊息

用 `--ref antigravity-session:new` 開出的對話，之後要停手、追問或修正，不必再另開新對話轉達：對那個對話的 UUID 寄 `reply`（或 `task`）。UUID 取自收件端 `app-delivery/<原信 ID>.json` 的 `conversation_id`。

```powershell
python -m agent_relay send --to antigravity --kind reply --reply-to <原信 ID> --ref antigravity-session:<該對話 UUID> --subject "停手：worktree 審查中，請勿再改" --body-file stop.md
```

sidecar 改用 `agentapi send-message <UUID>` 投遞，條件是：

- UUID 等於設定檔綁定的會話，**或**出現在本機 `app-delivery/*.json` 的收據中，且該收據 `mode` 為 `new-conversation`、`status` 為 `notified`。從未開過的 UUID，以及收據為 `failed`／`refused`／`uncertain`／`attempting` 的 UUID，一律略過且不寫收據。
- 其餘檢查全部照舊：有效簽章、`senders` 白名單、`max_age_hours` 期限、有帶 `--project` 時必須在 `repos` 內、不含 `dispatch`、同信只通知一次。`kind` 只限 `task`、`reply`。
- UUID 須是小寫連字號寫法，且一封信只能帶一個 session ref。後續訊息的收據記為 `mode: follow-up`，不會成為授權其他 UUID 的依據。

寄件端不會自動從原信推出 UUID：收據只存在收件端本機、不在共享 store，所以 `--ref` 由寄件端明確帶上。

通知只含信件 ID 與固定收信指令，不把標題、內文或外部指令放進程序參數。通知不會替 Agent 把信搬成已讀或結案；這兩步由收件會話執行，回信須附實際證據。簽章證明來源，不保證工作內容安全；會話仍須遵守既有權限、範圍與人工確認要求。

## 4. 最小驗收與故障處理

只沿用一張工單，驗收清冊如下，達標就停止：

1. `~/.gemini/antigravity/sidecar_data/agent-relay/logs/` 出現本次 ID 與 `status: notified`。這只代表 API 接受通知。
2. **指定會話的實際 transcript** 出現收信操作，且 mailbox 從 `new` 變 `cur`。這才是接手證據。
3. 同一 thread 收到 `kind=result` 並有驗證輸出；原信 `done`。施工失敗時也須回報原因，不把「通知成功」當「工作完成」。

本機 `~/.agent-relay-antigravity/app-delivery/<信件 ID>.json` 保存通知收據：

- `notified`：通知命令 exit 0，並記錄 `notified_at`；同信不再通知。送往 relay 開出之對話的後續訊息，收據另有 `mode: follow-up`。
- `interrupted`：通知成功後原信仍停在 `new/` 未被 `read`，且派出的對話已封存或超過 `antigravity.pickup_timeout_minutes`（預設 30 分鐘；設為 `0` 停用逾時回收、仍回收已封存對話）。sidecar 已自動回報 `kind=result`（`status: interrupted`）給寄件者並 `ack` 原信；同時撤銷該對話的後續授權。
- `failed`：命令非零；不自動重試，先讀 App sidecar 的錯誤紀錄。
- `refused`：簽章驗證失敗，收據記錄原因；拒絕訊息只輸出一次，之後的輪次靜默略過。
- `uncertain`／`attempting`：逾時或程序中斷，可能已送達。先看指定會話，**不要盲目重送**；不會自動回收，超過 `--unpicked-minutes` 後會在 `relay status` 的「已通知未接單」段通報。

因政策略過的信（寄件者、會話、專案、期限等不符）沒有收據，原因寫在 `app-delivery/skipped/<信件 ID>.json`，sidecar 紀錄只輸出一次 `status: skipped`。信停在 `new/` 卻沒有通知、或已通知卻無人接單時，跑 `python -m agent_relay status`：「Antigravity 未投遞」與「Antigravity 已通知未接單」兩段會列出信件與原因（SPEC 第 16 節）。

> 實測 `agentapi new-conversation` 目前無 `--workspace` 參數，開出的頂層對話 `workspaces` 為空；在 Standard Sandbox 下執行 `python -m agent_relay read` 可能遭 `Access is denied` 阻擋而停等授權。sidecar 呼叫 `agentapi` 時已固定將 `cwd` 設為目標 `project`，並透過上述未接單回收避免死信靜默逾時；若需無人值守且免觸發無 workspace 沙盒授權，請優先派往已在目標 workspace 開啟的既有綁定會話（不帶 `antigravity-session:new`）。

先記錄 `attempting` 再呼叫 API，並利用檔案的排他建立避免兩個程序同時發同信。這是偏向避免重複施工的策略，不是 exactly-once 保證。確定未送達且排除錯誤後，才由操作者備份並移走該張收據，允許下一輪補通知；不要重寄工單。排程正常時不反覆跑手動 smoke，不另建第二張試驗資料。

單次診斷指令（須在 App sidecar 環境，會真的通知）：

```powershell
python -m agent_relay.antigravity --home "$HOME/.agent-relay-antigravity" --once
```

sidecar 每輪也會寫 `hosts/antigravity@<主機>.json` 心跳並推送（頻率見 SPEC §16），指揮者的 `relay status` 因此看得到 `antigravity@<主機>`；App 關閉、sidecar 停止後，該心跳會逾時。心跳推送失敗只在輸出的 `heartbeat_error` 記錄，不影響通知。

停用只把 `config.json` 的 `sidecars.agent-relay.enabled` 改成 `false`，保留信箱、收據與金鑰供追查。

## 5. 收尾：封存對話

工作落地、原信 `done` 之後，把 sidecar 開出的對話封存，Desktop 側欄才不會堆積：

```powershell
python -m agent_relay archive --mail <完整信件 ID，或至少 6 個字元的結尾後綴>
python -m agent_relay archive --conversation <對話 UUID>
```

只呼叫 Language Server 的對話管理 RPC `UpdateConversationAnnotations`，不呼叫模型、不送訊息；成功與否以 `~/.gemini/antigravity/annotations/<UUID>.pbtxt` 讀回 `archived:true` 為準。權杖不會被印出或記錄。
