"""Envelope v1: the one JSON shape every agent reads and writes.

See SPEC.md for the field contract. This module only builds, validates and
serialises envelopes; it knows nothing about where they are stored.
"""

from __future__ import annotations

import json
import re
import secrets
import socket
import unicodedata
from datetime import datetime, timezone

SCHEMA = "agent-relay/envelope@1"

KINDS = ("task", "reply", "note", "result", "question")
PRIORITIES = ("high", "normal", "low")

# Mailbox names and ids become directory and file names, so keep them safe on
# Windows too: no trailing dot (Windows strips it, so "codex." aliases "codex"),
# no reserved device names. Always use fullmatch: "$" would accept a trailing newline.
AGENT_RE = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9_-])?")
ID_RE = re.compile(r"[0-9A-Za-z](?:[0-9A-Za-z._-]{0,126}[0-9A-Za-z_-])?")
CREATED_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")
SESSION_RE = re.compile(r"[!-~]{1,128}")  # printable ASCII, no spaces, no newlines
WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")


def safe_name(value: object, pattern: re.Pattern[str] = AGENT_RE) -> bool:
    text = str(value)
    return bool(pattern.fullmatch(text)) and not WINDOWS_RESERVED.fullmatch(text)

REQUIRED = ("schema", "id", "from", "to", "created_at", "kind", "subject", "body")


class EnvelopeError(ValueError):
    pass


def new_id(now: datetime | None = None) -> str:
    """Sortable id: UTC timestamp to the millisecond plus 6 random hex chars."""
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond // 1000:03d}Z-" + secrets.token_hex(3)


def build(
    *,
    sender: str,
    to: str,
    subject: str,
    body: str,
    kind: str = "note",
    priority: str = "normal",
    reply_to: str | None = None,
    thread: str | None = None,
    project: str | None = None,
    refs: list[str] | None = None,
    dispatch: dict | None = None,
    result: dict | None = None,
    question: dict | None = None,
    sender_session: str | None = None,
    model: str | None = None,
) -> dict:
    now = datetime.now(timezone.utc)
    env_id = new_id(now)
    env = {
        "schema": SCHEMA,
        "id": env_id,
        "from": sender,
        "to": to,
        "created_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "host": socket.gethostname(),
        "kind": kind,
        "priority": priority,
        "subject": subject,
        "body": body,
        "thread": thread or reply_to or env_id,
    }
    if reply_to:
        env["reply_to"] = reply_to
    if project:
        env["project"] = project
    if refs:
        env["refs"] = list(refs)
    if sender_session is not None:  # "" is a value, not "absent": validate() refuses it
        env["sender_session"] = sender_session
    if model is not None:  # "" is a value, not "absent": validate() refuses it
        env["model"] = model
    if dispatch:
        env["dispatch"] = dispatch
    if result:
        env["result"] = result
    if question is not None:
        env["question"] = question
    validate(env)
    return env


def _validate_question(q: object) -> None:
    if not isinstance(q, dict):
        raise EnvelopeError("question must be a JSON object")
    if set(q) - {"options", "recommend", "deadline"}:
        raise EnvelopeError("unknown question fields")
    codes = set()
    if "options" in q:
        opts = q["options"]
        if not isinstance(opts, list) or len(opts) < 2:
            raise EnvelopeError("question.options must contain at least two options")
        for opt in opts:
            if not isinstance(opt, str) or not opt.strip() or any(ch in opt for ch in (chr(10), chr(13))):
                raise EnvelopeError("each option in question.options must be a non-empty single-line string")
            code, sep, description = opt.partition("=")
            if not sep or not code or any(ch.isspace() for ch in code) or not description.strip():
                raise EnvelopeError("each option must be code=description with a nonblank code and description")
            if any(unicodedata.category(ch) == "Cf" for ch in code):
                raise EnvelopeError("question option codes must not contain Unicode format characters")
            if code in codes:
                raise EnvelopeError("question option codes must be unique")
            codes.add(code)
    for key in ("recommend", "deadline"):
        if key in q:
            val = q[key]
            if not isinstance(val, str) or not val.strip() or any(ch in val for ch in (chr(10), chr(13))):
                raise EnvelopeError(f"question.{key} must be a non-empty single-line string")
    if "recommend" in q and q["recommend"] not in codes:
        raise EnvelopeError("question.recommend must match an option code exactly")


def check_session(value: object) -> None:
    """sender_session is an identifier of the dispatching session, never a credential."""
    if not isinstance(value, str) or not SESSION_RE.fullmatch(value):
        raise EnvelopeError("sender_session must be 1-128 printable ASCII characters without spaces or newlines")
    from .context import redact  # late import: context imports store, which imports this module

    if redact(value) != value:
        raise EnvelopeError("sender_session looks like a secret; it is an identifier, never a credential")


def validate(env: dict) -> None:
    if not isinstance(env, dict):
        raise EnvelopeError("envelope must be a JSON object")
    missing = [k for k in REQUIRED if k not in env]
    if missing:
        raise EnvelopeError(f"missing fields: {', '.join(missing)}")
    if env["schema"] != SCHEMA:
        raise EnvelopeError(f"unsupported schema: {env['schema']!r}")
    for key in ("from", "to"):
        if not isinstance(env[key], str) or not safe_name(env[key]):
            raise EnvelopeError(f"bad agent name in {key!r}: {env[key]!r}")
    for key in ("id", "thread", "reply_to"):  # (id is required above, so it is always checked)
        if key in env and (not isinstance(env[key], str) or not safe_name(env[key], ID_RE)):
            raise EnvelopeError(f"{key} must be a plain file name: {env[key]!r}")
    if not CREATED_RE.fullmatch(str(env["created_at"])):
        raise EnvelopeError(f"created_at is not ISO 8601: {env['created_at']!r}")
    if env["kind"] not in KINDS:
        raise EnvelopeError(f"kind must be one of {KINDS}")
    if env.get("priority", "normal") not in PRIORITIES:
        raise EnvelopeError(f"priority must be one of {PRIORITIES}")
    if not str(env["subject"]).strip():
        raise EnvelopeError("subject is empty")
    for key in ("subject", "host", "project"):
        if key in env and any(ch in str(env[key]) for ch in (chr(10), chr(13))):
            raise EnvelopeError(f"{key} must be one line")
    if "sender_session" in env:
        check_session(env["sender_session"])
    if "model" in env and (not isinstance(env["model"], str) or not env["model"].strip()
                           or any(ch in env["model"] for ch in (chr(10), chr(13)))):
        # Only the shape here; the sidecar applies the dispatch MODEL_RE and records a refusal in its receipt.
        raise EnvelopeError("model must be a non-empty one-line string")
    refs = env.get("refs", [])
    if not (isinstance(refs, list) and all(isinstance(r, str) for r in refs)):
        raise EnvelopeError("refs must be a list of strings")
    if "result" in env:
        if env["kind"] != "result" or not isinstance(env["result"], dict):
            raise EnvelopeError("only kind=result may carry a result object")
        if not isinstance(env["result"].get("status"), str):
            raise EnvelopeError("result.status is required")
    if "dispatch" in env:
        if env["kind"] != "task":
            raise EnvelopeError("only kind=task may carry a dispatch section")
        from .dispatch import validate_spec  # late import: dispatch imports this module

        validate_spec(env["dispatch"])
    if "question" in env:
        if env["kind"] != "question":
            raise EnvelopeError("only kind=question may carry a question object")
        _validate_question(env["question"])


def dumps(env: dict) -> str:
    return json.dumps(env, ensure_ascii=False, indent=2) + "\n"


def loads(text: str) -> dict:
    env = json.loads(text)
    validate(env)
    return env
