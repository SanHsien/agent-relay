English | [繁體中文](cross-desktop-dispatch.md)

# Cross-Desktop Dispatch and Orchestration Runbook

This runbook defines cross-host and cross-desktop multi-agent task dispatch patterns designed for **zero manual intervention** while avoiding headless wrapping and policy violations.

> **Current Policy Note (updated 2026-12-21)**: Antigravity terms §6 permit headless CLI use and calling it as a subagent, so `--run agy` (a read-only `agy --print … --mode plan --sandbox` worker) is re-enabled. Work that changes files still goes to the Desktop app (`python -m agent_relay send --to antigravity --kind task --subject <subject> --project <repo> --ref antigravity-session:new`). OAuth-token reuse and model proxies stay prohibited.

---

## 1. Core Philosophy: Task-Level Handoff

Safe cross-desktop collaboration operates at the **task level**, not as token-by-token remote wrapping:
* **Anti-pattern**: An external agent spawns headless CLI subprocesses on every turn, creating non-TTY pipes and triggering wrapping heuristics.
* **Recommended pattern**: The planner agent produces a complete specification and dispatches a single task packet so the receiver executes autonomously inside its own Desktop session.

---

## 2. Automated Dispatch Patterns

### Pattern A: Asynchronous Repo Mailbox (Recommended)

Best suited for cross-machine or cross-network setups without direct socket access.

```text
[Planner: opencodex / Codex]
          │
          ▼ python -m agent_relay send --to antigravity --kind task --ref antigravity-session:new
[Git Relay Store (mailbox)] ──(git push / pull)──> [Local Antigravity Sidecar]
                                                               │
                                                               ▼
                                                   [Top-Level Desktop Session]
```

1. **Sender (Planner)**:
   * Sends a signed `--kind task` envelope via `agent-relay` containing full context and Definition of Done (DoD).
2. **Receiver (Worker)**:
   * Local sidecar or scheduled poller picks up the mail and opens a top-level session in Antigravity Desktop.
   * Replies with `kind=result` (test output and commit SHA) and runs `ack`.
   * **Safety properties**: Process trees are completely isolated with full Git auditability.

### Pattern B: Command-Driven Local Dispatch (Top-Level Session)

Used when a local or LAN sidecar needs to launch an Antigravity Desktop conversation directly:

```powershell
& "$env:LOCALAPPDATA\Programs\Antigravity\resources\bin\language_server.exe" agentapi new-conversation --title="[派工] <Title>" "<Full Task Prompt>"
```

* **Key requirements**:
  * Must create a `nestingDepth: 0` top-level conversation visible in the Antigravity Desktop sidebar.
  * Invoke directly in PowerShell rather than through `cmd.exe` so newlines are preserved.
* **Safety properties**: Initiated by the official Desktop client rather than an invisible headless wrapper.

### Pattern C: Visual Control (Computer Use)

When the planner agent supports vision-based UI automation (such as Claude Computer Use or Operator), it locates the Antigravity Desktop input box via screenshots and sends native mouse/keyboard input.

* **Safety properties**: Emits OS-level `SendInput` events with real UI focus and human-like interaction cadence, remaining resilient to internal RPC changes.

---

## 3. Dispatch Checklist (DoD)

* Dispatch granularity is a self-contained task rather than a per-step pipeline.
* Antigravity dispatches route through the Desktop app (`--ref antigravity-session:new` or `agentapi new-conversation`), never the disabled `agy` worker.
* External planner reasoning uses compliant API keys (such as Google AI Pro monthly credits) instead of wrapping personal desktop seats.
