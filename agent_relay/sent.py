"""What I sent and what became of it: unread, read, answered (SPEC section 22). Read-only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import envelope
from .store import STATES, Store

SEEN = {"new": "unread", "cur": "read", "done": "closed"}
ANSWERS = ("result", "reply")
EXPECTS_ANSWER = ("task", "question")


def _cancelled(store: Store) -> set[str]:
    folder = store.root / "audit" / "cancellations"
    return {path.stem for path in folder.glob("*.json")} if folder.is_dir() else set()


def _older(env: dict, cutoff: datetime) -> bool:
    try:
        created = datetime.strptime(env["id"][:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return False  # an id of another shape cannot prove its age: show it
    return created < cutoff


def overview(root: str | Path, sender: str, days: int = 14, everything: bool = False) -> list[dict]:
    """My letters of the last `days` days, oldest first; without `everything` only the unsettled ones.

    A task or question is settled once it has an answer or was cancelled; closing it without an answer
    does not settle it. Notes and replies are settled when the receiver closes them.
    """
    store = Store(root)
    boxes = store.root / "mailboxes"
    answered: dict[str, dict] = {}
    for _, env in store.list(sender, STATES):
        if env["kind"] in ANSWERS and env.get("reply_to"):
            answered[env["reply_to"]] = env  # oldest first, so the latest answer wins
    cancelled = _cancelled(store)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    rows = []
    for box in sorted(boxes.iterdir()) if boxes.is_dir() else ():
        if not box.is_dir() or not envelope.safe_name(box.name):
            continue
        for state, env in store.list(box.name, STATES):
            if env["from"] != sender or _older(env, cutoff):
                continue
            reply = answered.get(env["id"])
            if reply is not None and reply["from"] != env["to"]:
                reply = None  # only the receiver can answer its own letter
            if env["id"] in cancelled:
                settled = True
            elif env["kind"] in EXPECTS_ANSWER:
                settled = reply is not None
            else:
                settled = state == "done"
            if settled and not everything:
                continue
            rows.append({"id": env["id"], "to": env["to"], "kind": env["kind"], "subject": env["subject"],
                         "seen": SEEN[state], "settled": settled, "cancelled": env["id"] in cancelled,
                         "answer": reply["id"] if reply else None,
                         "answer_status": ((reply.get("result") or {}).get("status") or reply["kind"]) if reply else None})
    rows.sort(key=lambda row: row["id"])
    return rows


def text(rows: list[dict], questions: int, days: int) -> str:
    label = {"unread": "未讀", "read": "已讀未結", "closed": "已結案但沒有回信"}
    lines = [f"等我回答的問題：{questions} 件"]
    for row in rows:
        state = "已取消" if row["cancelled"] else f"已回覆（{row['answer_status']}）" if row["answer"] else (
            "已結案" if row["settled"] else label[row["seen"]])
        lines.append(f"{row['id']}  -> {row['to']}  [{row['kind']}] {state}  {row['subject']}")
    if not rows:
        lines.append(f"（最近 {days} 天寄出的信都已了結）")
    return "\n".join(lines)
