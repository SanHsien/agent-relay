"""`python -m agent_relay <command>` — the reference mailbox client.

Any agent that can run a shell command can use it: Claude Code, Codex,
Antigravity, Hermes. Add --json to get machine-readable output.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import __version__, advisor, config, doorbell, envelope, gitsync, locks, meet, poller, sent, signing
from . import context as handover
from . import gc as relay_gc
from . import status as relay_status
from . import accept as accepter
from . import dispatch as dispatcher
from .store import Store, StoreError
from . import procs
from . import antigravity_archive, antigravity_send


def _out(args: argparse.Namespace, data, text: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(text)


def _agent(args: argparse.Namespace, cfg: dict, attr: str = "agent") -> str:
    name = getattr(args, attr, None) or cfg.get("agent")
    if not name:
        raise SystemExit("no agent name: pass --agent/--from, set AGENT_RELAY_AGENT, or run init")
    return name


def _sync(args: argparse.Namespace, cfg: dict, message: str) -> None:
    if not getattr(args, "no_sync", False):
        gitsync.sync(Path(cfg["store"]), message)


def cmd_init(args, cfg) -> int:
    home = config.home()
    home.mkdir(parents=True, exist_ok=True)
    store = Path(args.store).expanduser() if args.store else home / "store"
    if args.clone and not store.exists():
        gitsync.clone(args.clone, store, args.branch)
    store.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    current.update({"store": str(store), "agent": args.agent})
    current.setdefault("doorbells", [{"type": "toast"}, {"type": "handoff", "project_roots": []}])
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"config: {path}\nstore:  {store}\nagent:  {args.agent}")
    return 0


def _full_sha(ref: str) -> str:
    """--base takes any ref in the current repo; the envelope always carries the full sha."""
    if len(ref) == 40 and all(c in "0123456789abcdef" for c in ref.lower()):
        return ref.lower()
    import subprocess

    proc = procs.run(["git", "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"--base {ref!r} is not a commit in the current repository; pass a full 40-char sha")
    return proc.stdout.strip()


def _dispatch_spec(args: argparse.Namespace) -> dict | None:
    if not args.run:
        return None
    if not args.repo:
        raise SystemExit("--run needs --repo (receiver-side path or asr:<session>)")
    spec = {"runtime": args.run, "repo": args.repo, "mode": args.mode, "timeout_minutes": args.timeout}
    if args.path:
        spec["paths"] = args.path
    if args.tdd:
        spec["tdd"] = True
    if args.base:
        spec["base"] = _full_sha(args.base)
    if args.model:
        spec["model"] = args.model
    if args.effort:
        spec["effort"] = args.effort
    return spec


def cmd_dispatch(args, cfg) -> int:
    report = dispatcher.dispatch(args.id, _agent(args, cfg), cfg, sync=not args.no_sync, force=args.force,
                                 use_default=args.default)
    text = chr(10).join(f"{k}: {v}" for k, v in report.items())
    _out(args, report, text)
    return 0 if report["status"] == "ok" else 4


def cmd_advise(args, cfg) -> int:
    body = args.body or ""
    if args.body_file:
        body = sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
    allowed = args.allow or (cfg.get("dispatch") or {}).get("runtimes") or None
    decision = advisor.decide(args.subject, body, args.path, args.mode, advisor.snapshot(cfg), allowed)
    if args.card:
        print(advisor.handoff_card(decision, args.subject, body, args.path))
        return 0
    data = decision.as_dict()
    route = f"{decision.runtime}/{decision.model or 'default'}/effort {decision.effort or 'default'}" if decision.runtime else "wait"
    _out(args, data, f"{decision.complexity} → {route}\n" + "\n".join(f"- {r}" for r in decision.reasons))
    return 0 if decision.runtime else 6


def cmd_claim(args, cfg) -> int:
    holder = args.holder or locks.default_holder(_agent(args, cfg))
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    try:
        claim = locks.checkout(Path(cfg["store"]), Path(args.repo or "."), holder, args.path, args.ttl * 60)
    except locks.ClaimConflict as exc:
        _out(args, {"blocked": str(exc), "holders": exc.holders}, f"blocked: {exc}")
        return 5
    _sync(args, cfg, f"relay: checkout {claim['id']} by {holder}")
    _out(args, claim, f"claimed {claim['id']} ({', '.join(claim['paths'])}) until {claim['expires_at']}")
    return 0


def cmd_release(args, cfg) -> int:
    store = Path(cfg["store"])
    for claim in locks.active_claims(store, locks.repo_key(locks.repo_id(Path(args.repo or ".")))):
        if claim["id"] == args.claim_id:
            me = args.holder or locks.default_holder(_agent(args, cfg))
            if claim["holder"] != me and not args.force:
                _out(args, {"error": "not your claim", "holder": claim["holder"]},
                     f"{args.claim_id} belongs to {claim['holder']}; pass --force to release it anyway")
                return 2
            locks.release(store, claim, changed=args.changed or [], released_by=me)
            _sync(args, cfg, f"relay: release {claim['id']}")
            _out(args, {"released": claim["id"]}, f"released {claim['id']}")
            return 0
    _out(args, {"error": "no such active claim"}, f"no active claim {args.claim_id} in this repo")
    return 2


def cmd_claims(args, cfg) -> int:
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    claims = locks.active_claims(Path(cfg["store"]), locks.repo_key(locks.repo_id(Path(args.repo or "."))))
    text = chr(10).join(f"{c['id']}  {c['holder']:>24}  until {c['expires_at']}  {', '.join(c['paths'])}" for c in claims)
    _out(args, claims, text or "(no active claims)")
    return 0


def cmd_context(args, cfg) -> int:
    if args.hook:
        return handover.main_hook()
    text = handover.bundle(Path(args.repo or "."), cfg)
    print(text or "(nothing to hand over)")
    return 0


def _read_body(args) -> str:
    if getattr(args, "body_file", None):
        return sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
    return getattr(args, "body", "") or ""


def _resolve_session(explicit: str | None) -> str | None:
    if explicit is not None:
        return explicit
    raw = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if not raw:
        return None
    session = raw.strip()
    try:  # an environment fallback must never block a send; an explicit flag may
        envelope.check_session(session)
    except envelope.EnvelopeError as exc:
        print(f"warning: ignoring CLAUDE_CODE_SESSION_ID ({exc})", file=sys.stderr)
        return None
    return session


def _sign_outgoing(cfg, env, original=None):
    key = signing.settings(cfg, config.home())[0]
    if key:
        # Never turn untrusted mailbox contents into a fresh signed task.
        if original is not None:
            with tempfile.TemporaryDirectory() as tmp:
                allowed = Path(tmp) / "allowed_signers"
                signing.trust(allowed, original["from"], Path(str(key) + ".pub").read_text(encoding="utf-8"))
                error = signing.verify(original, allowed)
                if error:
                    raise StoreError(f"cannot verify original message: {error}")
        env = signing.sign(env, key)
    elif env.get("dispatch"):
        print("warning: no signing key (run `relay keygen`); receivers that require signatures will refuse this task",
              file=sys.stderr)
    return env


def _deliver_envelope(
    args,
    cfg: dict,
    *,
    sender: str,
    to: str,
    subject: str,
    body: str,
    kind: str,
    priority: str = "normal",
    reply_to: str | None = None,
    thread: str | None = None,
    project: str | None = None,
    refs: list[str] | None = None,
    dispatch: dict | None = None,
    question: dict | None = None,
    session: str | None = None,
    model: str | None = None,
    override_verdict: dict | None = None,
    override_reason: str | None = None,
    pull_first: bool = True,
) -> tuple[int, dict, Path]:
    store = Store(cfg["store"])
    if pull_first and not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    if reply_to and not thread:
        # A reply joins the original's thread, so a reply to a reply keeps the chain.
        hit = store.find(sender, reply_to)
        if hit is not None:
            thread = envelope.loads(hit[1].read_text(encoding="utf-8")).get("thread")
    env = envelope.build(
        sender=sender,
        to=to,
        subject=subject,
        body=body,
        kind=kind,
        priority=priority,
        reply_to=reply_to,
        thread=thread,
        project=project,
        refs=refs,
        dispatch=dispatch,
        question=question,
        sender_session=session,
        model=model,
    )
    env = _sign_outgoing(cfg, env)
    path = store.deliver(env)
    if override_verdict and override_verdict.get("override"):
        _record_override(env, override_reason)
    return 0, env, path


def _send_allowlist(args, cfg, kind):
    """Shared send/ask guard; None means reject without writing mail."""
    reason = (args.allow_unlisted_project or "").strip() if args.allow_unlisted_project is not None else None
    if reason is not None and len(reason) < antigravity_send.MIN_REASON:
        print(f"error: --allow-unlisted-project needs a reason of at least {antigravity_send.MIN_REASON} characters",
              file=sys.stderr)
        return None
    verdict = {"status": "ok", "errors": [], "warnings": []}
    if args.to == "antigravity":
        verdict = antigravity_send.check(cfg, kind, args.project, args.ref, reason)
        for warning in verdict["warnings"]:
            print(warning, file=sys.stderr)
        if verdict["status"] == "reject":
            for error in verdict["errors"]:
                print(f"error: {error}", file=sys.stderr)
            return None
    elif reason is not None:
        print("warning: --allow-unlisted-project only applies to --to antigravity; ignored", file=sys.stderr)
    return verdict, reason


def cmd_send(args, cfg) -> int:
    body = _read_body(args)
    if args.model is not None and not dispatcher.MODEL_RE.fullmatch(args.model):
        raise SystemExit(f"--model {args.model!r} is not a valid model id (1-64 chars: letters, digits, . _ : / -)")
    sender = _agent(args, cfg, "sender")
    checked = _send_allowlist(args, cfg, args.kind)
    if checked is None:
        return 10
    verdict, reason = checked
    _, env, path = _deliver_envelope(
        args,
        cfg,
        sender=sender,
        to=args.to,
        subject=args.subject,
        body=body,
        kind=args.kind,
        priority=args.priority,
        reply_to=args.reply_to,
        thread=args.thread,
        project=args.project,
        refs=args.ref,
        dispatch=_dispatch_spec(args),
        session=_resolve_session(args.from_session),
        model=args.model,
        override_verdict=verdict,
        override_reason=reason,
    )
    try:
        _sync(args, cfg, f"relay: {env['from']} -> {env['to']} {env['id']}")
    except gitsync.SyncError as exc:
        # Already committed locally; the next sync pushes it. Re-sending would duplicate it.
        _out(args, {"id": env["id"], "path": str(path), "queued": True, "error": str(exc)},
             f"queued {env['id']} locally, not pushed yet ({exc}); run `sync` later, do not re-send")
        return 3
    _out(args, {"id": env["id"], "path": str(path)}, f"sent {env['id']} -> {env['to']}")
    return 0


def cmd_sent(args, cfg) -> int:
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    sender = _agent(args, cfg)
    rows = sent.overview(cfg["store"], sender, args.days, args.all)
    questions = sum(env["kind"] == "question" for _, env in Store(cfg["store"]).list(sender))
    _out(args, {"questions_for_me": questions, "letters": rows}, sent.text(rows, questions, args.days))
    return 0


def _send_member(args, cfg, meeting: dict, member: dict, body: str, label: str) -> str:
    _, env, _ = _deliver_envelope(
        args, cfg, sender=meeting["from"], to=meeting["to"], kind="task", body=body,
        subject=f"會議 {meeting['id'][-6:]} {label}（{member['name']}）：{meeting['subject']}"[:200],
        thread=meeting["id"], refs=[f"meeting:{meeting['id']}"], dispatch=meet.spec_for(meeting, member),
        session=_resolve_session(None), model=member.get("model"), pull_first=False)
    return env["id"]


def _send_round(args, cfg, meeting: dict, letters: list[tuple[dict, str]]) -> int:
    """Send one plan-mode task per member; `meet next` finishes a round that was cut short."""
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    if not meeting.get("pending"):
        meet.start_round(meeting, letters)
    number = len(meeting["rounds"])
    for member, body in letters:
        meet.mark_sent(meeting, member, _send_member(args, cfg, meeting, member, body, f"第 {number} 輪"))
    data = {"id": meeting["id"], "round": number, "letters": meeting["rounds"][-1]}
    text = f"meeting {meeting['id']} round {number}: sent to {', '.join(meeting['rounds'][-1])}"
    return _push_sent(args, cfg, data, text, f"relay: meeting {meeting['id']} round {number}")


def _push_sent(args, cfg, data: dict, text: str, message: str) -> int:
    try:
        _sync(args, cfg, message)
    except gitsync.SyncError as exc:
        _out(args, {**data, "queued": True, "error": str(exc)},
             f"{text}\nqueued locally, not pushed yet ({exc}); run `sync` later, do not re-send")
        return 3
    _out(args, data, text)
    return 0


def cmd_meet(args, cfg) -> int:
    if args.action == "open":
        if not (args.subject and args.members and args.repo):
            raise SystemExit("meet open needs --subject, --with and --repo")
        members = meet.parse_members(args.members)
        meet.assign_roles(members, args.role or [])
        meeting = meet.new(args.subject, _read_body(args), members, args.repo,
                           args.to, args.timeout, _agent(args, cfg, "sender"), args.style or "balanced")
        return _send_round(args, cfg, meeting, meet.plan_round(meeting, cfg))
    if args.action == "list":
        rows = [{k: m.get(k) for k in ("id", "subject", "status", "decision")} | {"rounds": len(m["rounds"])}
                for m in meet.load_all()]
        _out(args, rows, "\n".join(f"{r['id']}  {r['status']}  {r['rounds']} 輪  {r['subject']}" for r in rows) or "（沒有會議）")
        return 0
    if not args.id:
        raise SystemExit(f"meet {args.action} needs a meeting id")
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    meeting = meet.load(args.id)
    if args.action == "show":
        rounds = [meet.answers(meeting, cfg, n) for n in range(len(meeting["rounds"]))]
        extra = {"answers": rounds, "stances": [meet.tally(r) for r in rounds[1:]],
                 "summaries": [{**entry, **answer} for entry, answer in meet.summaries(meeting, cfg)]}
        _out(args, {**meeting, **extra}, meet.minutes(meeting, cfg))
        return 0
    if args.action == "next":
        if meeting["status"] == "open" and meet.unsent(meeting):
            if args.style:
                raise SystemExit("the current round is only partly sent: finish it with `meet next`, without --style")
            return _send_round(args, cfg, meeting, meet.unsent(meeting))
        meeting["style"] = args.style or meeting.get("style", "balanced")
        return _send_round(args, cfg, meeting, meet.plan_round(meeting, cfg, args.skip_missing))
    if args.action == "summary":
        entry, member, body = meet.start_summary(meeting, cfg, args.by, args.skip_missing)
        entry["mail"] = _send_member(args, cfg, meeting, member, body, "整理稿")
        meet.save(meeting)
        return _push_sent(args, cfg, {"id": meeting["id"], "summary": entry},
                          f"meeting {meeting['id']}: {member['name']} is writing the summary; read it with `meet show`",
                          f"relay: meeting {meeting['id']} summary")
    path = meet.close(meeting, cfg, args.decision or "", args.skip_missing)
    data, text = {"id": meeting["id"], "status": "closed", "minutes": str(path)}, f"closed {meeting['id']}; minutes: {path}"
    try:
        _sync(args, cfg, f"relay: meeting {meeting['id']} closed")
    except gitsync.SyncError as exc:
        _out(args, {**data, "queued": True, "error": str(exc)}, f"{text}\nnot pushed yet ({exc}); run `sync` later")
        return 3
    _out(args, data, text)
    return 0


def cmd_ask(args, cfg) -> int:
    checked = _send_allowlist(args, cfg, "question")
    if checked is None:
        return 10
    verdict, reason = checked
    sender = _agent(args, cfg, "sender")
    question: dict = {}
    if args.option:
        question["options"] = list(args.option)
    if args.recommend:
        question["recommend"] = args.recommend
    if args.deadline:
        question["deadline"] = args.deadline
    _, env, path = _deliver_envelope(
        args,
        cfg,
        sender=sender,
        to=args.to,
        subject=args.subject,
        body=_read_body(args),
        kind="question",
        priority=args.priority,
        reply_to=args.reply_to,
        thread=args.thread,
        project=args.project,
        refs=args.ref,
        question=question or None,
        session=_resolve_session(args.from_session),
        override_verdict=verdict,
        override_reason=reason,
    )
    try:
        _sync(args, cfg, f"relay: {env['from']} asks {env['to']} {env['id']}")
    except gitsync.SyncError as exc:
        _out(args, {"id": env["id"], "path": str(path), "queued": True, "error": str(exc)},
             f"queued {env['id']} locally, not pushed yet ({exc}); run `sync` later, do not re-send")
        return 3
    _out(args, {"id": env["id"], "path": str(path)}, f"asked {env['id']} -> {env['to']}")
    return 0


def cmd_answer(args, cfg) -> int:
    choice = args.choice
    note = args.note or ""
    if "\n" in note or "\r" in note:
        raise envelope.EnvelopeError("--note must be a single-line string")
    note = note.strip()
    if not choice and not note:
        raise envelope.EnvelopeError("answer needs --choice and/or --note")
    if len(set(args.id)) != len(args.id):
        raise envelope.EnvelopeError("duplicate question ids")
    agent = args.agent or cfg.get("agent")
    if not agent:
        raise envelope.EnvelopeError("answer needs --agent or a configured agent")
    store = Store(cfg["store"])
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    session = _resolve_session(None)
    replies = []
    # Read without moving mail. Validate the entire batch before any delivery/ack.
    for env_id in args.id:
        hit = store.find(agent, env_id)
        if hit is None:
            raise StoreError(f"no message {env_id} in mailbox {agent}")
        state, path = hit
        orig = envelope.loads(path.read_text(encoding="utf-8"))
        if orig["id"] != env_id or orig["to"] != agent:
            raise StoreError(f"message {env_id} does not match its mailbox or filename")
        if orig["kind"] != "question":
            raise envelope.EnvelopeError(f"{env_id} is not a question")
        if state == "done":
            raise StoreError(f"question {env_id} is already closed")
        codes = {opt.partition("=")[0] for opt in (orig.get("question") or {}).get("options", [])}
        if choice is not None and choice not in codes:
            raise envelope.EnvelopeError(f"choice must match an option code of {env_id}")
        lines = []
        if choice:
            lines.append(f"選擇：{choice}")
        if note:
            lines.append(f"補充：{note}")
        reply = dict(sender=agent, to=orig["from"], subject=f"Re: {orig['subject']}",
                     body="\n".join(lines), kind="reply", reply_to=orig["id"],
                     thread=orig.get("thread") or orig["id"], project=orig.get("project"))
        envelope.build(**reply, sender_session=session)
        replies.append(reply)
    results = []
    for reply in replies:
        _, env, path = _deliver_envelope(args, cfg, **reply, session=session, pull_first=False)
        acked_path = store.ack(agent, reply["reply_to"])
        results.append({"id": env["id"], "acked": reply["reply_to"], "path": str(path),
                        "ack_path": str(acked_path)})
    data = results[0] if len(results) == 1 else {"answers": results}
    try:
        _sync(args, cfg, f"relay: {agent} answered " + ", ".join(args.id))
    except gitsync.SyncError as exc:
        data.update(queued=True, error=str(exc))
        _out(args, data, f"queued answers locally, not pushed yet ({exc}); run `sync` later, do not re-send")
        return 3
    text = "\n".join(f"answered {r['acked']} ({r['id']}); acked {r['acked']}" for r in results)
    _out(args, data, text)
    return 0


def _record_override(env: dict, reason: str | None) -> None:
    """Audit line for a send that bypassed the Antigravity allow-list (never fails the send)."""
    line = {"id": env["id"], "to": env["to"], "project": env.get("project"), "reason": reason,
            "at": env["created_at"]}
    try:
        with (config.home() / "send-overrides.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(line, ensure_ascii=False) + chr(10))
    except OSError as exc:
        print(f"warning: could not record the override ({type(exc).__name__})", file=sys.stderr)


def cmd_archive(args, cfg) -> int:
    gemini = Path(args.gemini_dir).expanduser() if args.gemini_dir else antigravity_archive.gemini_dir()
    log = Path(args.sidecar_log).expanduser() if args.sidecar_log else antigravity_archive.sidecar_log(gemini)
    try:
        conversation = args.conversation or antigravity_archive.resolve_mail(args.mail, log)
        if args.conversation and not args.allow_foreign and not antigravity_archive.relay_opened(conversation, log):
            raise antigravity_archive.ArchiveError(
                f"{conversation} is not a conversation this relay opened (not in {log}); "
                f"pass --allow-foreign to archive it anyway")
        report = antigravity_archive.archive(conversation, gemini=gemini)
    except antigravity_archive.ArchiveError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 11
    after = report["after"]
    _out(args, report, f"archived {conversation} (HTTP {report['http']}, annotation shows archived:true"
                       f"{', timestamp refreshed' if report['timestamp_refreshed'] else ''}) title={after.get('title')!r}")
    return 0


def cmd_accept(args, cfg) -> int:
    try:
        report = accepter.accept(cfg, _agent(args, cfg), args.id, Path(args.repo), args.into, sync=not args.no_sync,
                                 push=args.push)
    except subprocess.SubprocessError as exc:  # git timed out before anything was changed
        raise SystemExit(f"error: {type(exc).__name__}: {exc}") from exc
    lines = [f"{k}: {v}" for k, v in report.items() if k not in ("verify", "notes")]
    if report.get("verify"):
        lines.append(f"verify: {report['verify']['command']} -> exit {report['verify']['exit']} "
                     f"(sha256 {report['verify']['sha256']})")
    lines += [f"note: {n}" for n in report.get("notes", [])]
    _out(args, report, chr(10).join(lines))
    return 0 if report["status"] == "accepted" else 7


def cmd_keygen(args, cfg) -> int:
    agent = _agent(args, cfg)
    key = Path(args.key).expanduser().resolve() if args.key else signing.default_key(config.home(), agent)
    public = signing.keygen(key, agent)
    if args.key:  # a non-default location has to be in the config to be used
        path = config.home() / "config.json"
        current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        current.setdefault("signing", {})["key"] = str(key)
        path.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _out(args, {"key": str(key), "public": public},
         f"key: {key}\npublic key (give it to each receiver: relay trust {agent} <this line>):\n{public}")
    return 0


def cmd_trust(args, cfg) -> int:
    source = args.public_key
    text = sys.stdin.read() if source == "-" else (
        Path(source).read_text(encoding="utf-8") if Path(source).is_file() else source)
    allowed = signing.settings(cfg, config.home())[1]
    signing.trust(allowed, args.agent, text.strip())
    _out(args, {"agent": args.agent, "allowed_signers": str(allowed)},
         f"{args.agent} may now sign envelopes for this machine ({allowed})")
    return 0


def cmd_inbox(args, cfg) -> int:
    agent = _agent(args, cfg)
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    states = ("new", "cur", "done") if args.all else ("new", "cur")
    items = Store(cfg["store"]).list(agent, states)
    want_kind = "question" if getattr(args, "questions", False) else getattr(args, "kind", None)
    if want_kind:
        items = [(s, e) for s, e in items if e["kind"] == want_kind]
    rows = [{"state": s, "id": e["id"], "from": e["from"], "kind": e["kind"], "subject": e["subject"]} for s, e in items]
    text = "\n".join(f"{r['state']:4}  {r['id']}  {r['from']:>12}  {r['kind']:8}  {r['subject']}" for r in rows)
    _out(args, rows, text or f"(mailbox {agent} is empty)")
    return 0


def cmd_read(args, cfg) -> int:
    agent = _agent(args, cfg)
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    env = Store(cfg["store"]).read(agent, args.id)
    _sync(args, cfg, f"relay: {agent} read {args.id}")
    q = env.get("question")
    q_block = ""
    if isinstance(q, dict):
        q_lines = []
        if q.get("options"):
            q_lines.append("options: " + " | ".join(q["options"]))
        if q.get("recommend"):
            q_lines.append(f"recommend: {q['recommend']}")
        if q.get("deadline"):
            q_lines.append(f"deadline: {q['deadline']}")
        if q_lines:
            q_block = "\n" + "\n".join(q_lines) + "\n"
    text = (
        f"id:      {env['id']}\nfrom:    {env['from']} ({env.get('host', '?')})\nto:      {env['to']}\n"
        f"kind:    {env['kind']}  priority: {env.get('priority', 'normal')}\nthread:  {env.get('thread')}\n"
        f"subject: {env['subject']}\n{q_block}\n{env['body']}"
    )
    _out(args, env, text)
    return 0


def cmd_ack(args, cfg) -> int:
    agent = _agent(args, cfg)
    if not args.no_sync:
        gitsync.pull(Path(cfg["store"]))
    path = Store(cfg["store"]).ack(agent, args.id)
    _sync(args, cfg, f"relay: {agent} ack {args.id}")
    _out(args, {"id": args.id, "path": str(path)}, f"acked {args.id}")
    return 0


def _outgoing(store, sender, mail_id):
    boxes = store.root / "mailboxes"
    matches = []
    for box in boxes.iterdir() if boxes.is_dir() else ():
        if box.is_dir() and envelope.safe_name(box.name):
            hit = store.find(box.name, mail_id)
            if hit:
                matches.append((box.name, *hit))
    if not matches:
        raise StoreError(f"message {mail_id} not found")
    if len(matches) != 1:
        raise StoreError(f"ambiguous message {mail_id}")
    agent, state, path = matches[0]
    if state == "done":
        raise StoreError(f"message {mail_id} already closed")
    env = envelope.loads(path.read_text(encoding="utf-8"))
    if (env["from"], env["to"], env["id"]) != (sender, agent, mail_id):
        raise StoreError(f"not outgoing mail from {sender}: {mail_id}")
    return env, path


def _replacement(args, cfg, old):
    args.to = old["to"] if args.to is None else args.to
    args.project = old.get("project")
    args.ref = [*old.get("refs", []), f"resend-of:{old['id']}"]
    if _send_allowlist(args, cfg, old["kind"]) is None:
        return None
    model = old.get("model") if args.model is None else args.model
    if model is not None and not dispatcher.MODEL_RE.fullmatch(model):
        raise StoreError(f"invalid model id: {model!r}")
    dispatch = old.get("dispatch")
    if dispatch and args.model is not None:
        dispatch = {**dispatch, "model": model}
    env = envelope.build(
        sender=old["from"], to=args.to, kind=old["kind"], subject=old["subject"],
        body=old["body"], project=args.project, refs=args.ref, model=model,
        priority=old.get("priority", "normal"), thread=old.get("thread"),
        reply_to=old.get("reply_to"), dispatch=dispatch, question=old.get("question"),
        result=old.get("result"),
    )
    return _sign_outgoing(cfg, env, old)


def cmd_cancel(args, cfg) -> int:
    store = Store(cfg["store"])
    if not args.no_sync:
        gitsync.pull(store.root)
    old, source = _outgoing(store, _agent(args, cfg), args.id)
    record = {"id": args.id, "reason": args.reason}
    new = None
    if args.cmd == "resend":
        new = _replacement(args, cfg, old)
        if new is None:
            return 10
        record.update(replacement=new["id"], reason=f"已由 {new['id']} 重寄")

    if old["to"] == "antigravity" and antigravity_send.NEW_SESSION_REF in old.get("refs", []):
        log = antigravity_archive.sidecar_log(antigravity_archive.gemini_dir())
        conversation = antigravity_archive.resolve_mail(args.id, log, optional=True)
        if conversation:
            antigravity_archive.archive(conversation)
            record["conversation"] = conversation

    # Move the exact open file. A competing ack must not count as our cancellation.
    done = store.box(old["to"], "done") / source.name
    audit = store.root / "audit" / "cancellations" / source.name
    done.parent.mkdir(parents=True, exist_ok=True)
    audit.parent.mkdir(parents=True, exist_ok=True)
    source.rename(done)
    try:
        with tempfile.TemporaryDirectory(dir=audit.parent, prefix=".tmp-") as tmp:
            pending = Path(tmp) / ".tmp-record"
            pending.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            pending.rename(audit)
        if new:
            try:
                store.deliver(new)
            except Exception:
                audit.unlink()
                raise
    except Exception:
        done.rename(source)
        raise
    message = f"cancelled {args.id}"
    if new:
        message += f", resent {new['id']} -> {new['to']}"
    try:
        _sync(args, cfg, f"relay: {message}")
    except gitsync.SyncError as exc:
        _out(args, {**record, "queued": True, "error": str(exc)}, f"{message} locally, run sync ({exc})")
        return 3
    _out(args, record, message)
    return 0


def cmd_sync(args, cfg) -> int:
    committed = gitsync.sync(Path(cfg["store"]))
    print("synced (committed local changes)" if committed else "synced")
    return 0


def watch_once(agent: str, cfg: dict, sync: bool = True, now: float | None = None) -> list[dict]:
    """Ring for every message in new/ that this machine has not rung yet.

    A message counts as rung once every bell has succeeded, been skipped, or used up
    its retries (SPEC 4); until then only its failed bells ring again, after a backoff.
    """
    now = time.time() if now is None else now
    if sync:
        gitsync.pull(Path(cfg["store"]))
    # Unreadable state raises StateError: treating it as empty would re-ring (and re-dispatch) everything.
    rung = doorbell.load_rung(agent, strict=True)
    stored = doorbell.load_retry(agent, strict=True)
    reaped = dispatcher.reap_interrupted(agent, cfg, rung=rung)
    for env_id in reaped:
        doorbell._log(f"dispatch {env_id} interrupted: answered with status interrupted")
    if reaped and sync:  # push the replies now rather than on the next send
        gitsync.sync(Path(cfg["store"]), f"relay: {agent} reaped {len(reaped)} interrupted dispatch")
    fresh = [env for state, env in Store(cfg["store"]).list(agent, ("new",)) if env["id"] not in rung]
    bells = cfg["doorbells"]
    names = [doorbell.bell_name(i, bell) for i, bell in enumerate(bells)]
    # Mail that left new/ (acked, or rung by a run cut short) needs no retry: forget it.
    pending = {env["id"]: stored[env["id"]] for env in fresh if env["id"] in stored}
    for env_id in [k for k, v in pending.items() if not doorbell.valid_retry_entry(v)]:
        # A broken entry cannot say which bells already rang: settle it rather than ring them all again.
        doorbell._log(f"ring {env_id} retry state malformed; recorded as rung without ringing")
        pending.pop(env_id)
        rung.append(env_id)
        doorbell.save_rung(agent, rung)
    fresh = [env for env in fresh if env["id"] not in rung]
    if pending != stored:
        doorbell.save_retry(agent, pending)
    due: dict[str, set[str]] = {}
    for env in fresh:
        if env["id"] not in pending:
            due[env["id"]] = set(names)
            continue
        waiting = {n: s for n, s in pending[env["id"]].items() if n in names}
        ready = {n for n, s in waiting.items() if float(s.get("next_at", 0)) <= now}
        if ready or not waiting:  # nothing left to wait for (bells reconfigured): settle it now
            due[env["id"]] = ready
    work = [env for env in fresh if env["id"] in due]
    # Several mails in one tick: human-facing bells ring once with a summary (SPEC 4).
    batched = doorbell.ring_batched(work, bells, agent, due) if len(work) > 1 else {}
    report = []
    for env in work:
        retrying = env["id"] in pending
        done = {name: result for (env_id, name), result in batched.items() if env_id == env["id"]}
        rest = due[env["id"]] - set(done)
        if not done and not retrying:
            rang = doorbell.ring(env, bells)
        else:
            rang = doorbell.ring(env, bells, only=rest) if rest else {}
        rang.update(done)
        entry = {"id": env["id"], "subject": env["subject"], "bells": {name: rang[name] for name in names if name in rang}}
        if not retrying:  # automatic handling happens once per mail, not once per ring attempt
            auto = automate(env, agent, cfg)
            if auto:
                entry["auto"] = auto
                doorbell._log(f"auto {env['id']} -> {auto}")
        previous = pending.get(env["id"], {})
        still, gave_up = doorbell.settle(env["id"], entry["bells"], bells, previous, now)
        # Bells not due this tick keep waiting with their old state.
        still.update({n: s for n, s in previous.items() if n in names and n not in due[env["id"]]})
        if gave_up:
            entry["gave_up"] = gave_up
        report.append(entry)
        if still:
            entry["retry"] = sorted(still)
            pending[env["id"]] = still
        else:
            pending.pop(env["id"], None)
            rung.append(env["id"])
            doorbell.save_rung(agent, rung)  # per message: a run cut short does not re-ring the rest
        if still or retrying:
            doorbell.save_retry(agent, pending)
    if relay_status.heartbeat(cfg, agent) and sync:
        gitsync.sync(Path(cfg["store"]), f"relay: {agent} heartbeat")
    return report


def cmd_status(args, cfg) -> int:
    if not args.no_sync:
        try:
            gitsync.pull(Path(cfg["store"]))
        except gitsync.SyncError as exc:
            print(f"warning: store pull failed, showing the local copy: {exc}", file=sys.stderr)
    data = relay_status.overview(cfg, args.stale_minutes, undelivered_minutes=args.undelivered_minutes,
                                 unpicked_minutes=args.unpicked_minutes)
    _out(args, data, relay_status.render(data))
    return 8 if any(h["stale"] for h in data["hosts"]) or data["overdue"] or data["undelivered"] or data["unpicked"] else 0


def cmd_gc(args, cfg) -> int:
    agent = _agent(args, cfg)
    actions = relay_gc.plan(cfg, agent, args.older_than, args.repo, force=args.force)
    if args.apply:
        relay_gc.apply(actions)
        if any(a["kind"] == "done-mail" and a.get("done") for a in actions):
            _sync(args, cfg, f"relay: {agent} gc {sum(a['kind'] == 'done-mail' for a in actions)} done messages")
    _out(args, actions, relay_gc.render(actions, args.apply))
    return 9 if any(a.get("error") for a in actions) else 0


def accept_repo(env: dict, cfg: dict) -> Path | None:
    """The commander's clone for a dispatch reply: the original task's repo folder name under accept.repo_roots."""
    hit = Store(cfg["store"]).find(env["from"], env.get("reply_to", ""))
    if hit is None:
        return None
    try:
        task = envelope.loads(hit[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    repo = (task.get("dispatch") or {}).get("repo") or task.get("project")
    if not repo:
        return None
    name = Path(str(repo).replace("\\", "/")).name
    for root in (cfg.get("accept") or {}).get("repo_roots") or []:
        candidate = Path(root) / name
        if (candidate / ".git").exists():
            return candidate
    return None


def automate(env: dict, agent: str, cfg: dict) -> str | None:
    """What this machine does on its own with a new message, beyond ringing (SPEC 18)."""
    if env["kind"] == "note" and env.get("reply_to") and env["subject"].startswith(("accepted:", "rejected:")) \
            and cfg.get("auto_ack_notes", True):
        Store(cfg["store"]).ack(agent, env["id"])  # pure information: the accept already happened
        return "acked accept note"
    settings = cfg.get("accept") or {}
    result = env.get("result") or {}
    if env["kind"] == "result" and settings.get("auto") and result.get("status") == "ok" and result.get("pushed"):
        repo = accept_repo(env, cfg)
        if repo is None:
            return "auto-accept skipped: no clone of the task's repo under accept.repo_roots"
        args = ["accept", env["id"], "--repo", str(repo), "--agent", agent] + (["--push"] if settings.get("push") else [])
        return "auto-accept " + dispatcher.launch(args, f"accept {env['id'][-6:]}", settings.get("window", False))
    return None


def cmd_setup_local(args, cfg) -> int:
    from . import setup as relay_setup

    try:
        steps = relay_setup.setup_local(config.home(), Path(args.worker_home).expanduser(), args.worker_agent,
                                        args.repo_root or None, args.runtime or None, args.every, args.auto,
                                        install_tasks=not args.no_tasks, senders=args.sender or None)
    except (RuntimeError, signing.SigningError) as exc:
        raise SystemExit(f"error: {exc}") from exc
    _out(args, steps, chr(10).join(steps))
    return 0


def cmd_watch(args, cfg) -> int:
    agent = _agent(args, cfg)
    while True:
        try:
            report = watch_once(agent, cfg, sync=not args.no_sync)
        except (gitsync.SyncError, OSError, doorbell.StateError) as exc:
            doorbell._log(f"watch {agent} failed: {exc}")
            if args.once:
                print(f"watch failed: {exc}", file=sys.stderr)
                return 1
            report = []
        if report or args.once:
            _out(args, report, "\n".join(
                f"rang {r['id']} {r['subject']} {r['bells']}"
                + (f" retry later: {', '.join(r['retry'])}" if r.get("retry") else "")
                + (f" GAVE UP: {', '.join(r['gave_up'])}" if r.get("gave_up") else "")
                for r in report) or "no new mail")
            if any(r.get("gave_up") for r in report):
                print("doorbell gave up after its retries; see relay.log", file=sys.stderr)
        if args.once:
            return 0
        time.sleep(args.interval)


def cmd_poller(args, cfg) -> int:
    agent = _agent(args, cfg)
    if args.action == "install":
        print(f"registered scheduled task {poller.install(agent, args.every, config.home())} (every {args.every} min)")
    else:
        print("removed" if poller.uninstall(agent) else "no such task")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent-relay", description="File + git mailbox for AI agents")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="write ~/.agent-relay/config.json")
    s.add_argument("--agent", required=True)
    s.add_argument("--store")
    s.add_argument("--clone", help="git URL of the store repository")
    s.add_argument("--branch", default="mailbox")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("send", help="deliver an envelope")
    s.add_argument("--to", required=True)
    s.add_argument("--from", dest="sender")
    s.add_argument("--subject", required=True)
    s.add_argument("--body", default="")
    s.add_argument("--body-file", help="path, or - for stdin")
    s.add_argument("--kind", default="note", choices=envelope.KINDS)
    s.add_argument("--priority", default="normal", choices=envelope.PRIORITIES)
    s.add_argument("--reply-to")
    s.add_argument("--thread", help="defaults to the original message's thread when replying")
    s.add_argument("--project", help="receiver-side project folder (enables the handoff doorbell)")
    s.add_argument("--ref", action="append", help="related path or URL; repeatable")
    s.add_argument("--from-session", metavar="ID",
                   help="id of the sending session, recorded as envelope field sender_session "
                        "(default: $CLAUDE_CODE_SESSION_ID); 1-128 printable ASCII characters, no secrets")
    s.add_argument("--allow-unlisted-project", metavar="REASON",
                   help="--to antigravity only: send although --project is not an exact antigravity.repos entry "
                        "(the sidecar will still skip it); needs a reason, recorded in send-overrides.jsonl")
    g = s.add_argument_group("dispatch (kind=task only): run this task in a fresh agent session")
    g.add_argument("--run", choices=(*dispatcher.RUNTIMES, "auto"),
                   help="runtime the receiver should start; auto = receiver picks by complexity and its quotas")
    g.add_argument("--repo", help="receiver-side git repo, or asr:<session>")
    g.add_argument("--mode", default="build", choices=dispatcher.MODES)
    g.add_argument("--model", help="requested model id: goes into the dispatch spec, and into the letter itself (envelope field model; --to antigravity: the sidecar starts a new conversation on it)")
    g.add_argument("--effort", choices=dispatcher.EFFORTS, help="thinking effort, passed to the runtime")
    g.add_argument("--timeout", type=int, default=dispatcher.DEFAULT_TIMEOUT_MIN, help="minutes")
    g.add_argument("--path", action="append", help="file pattern the worker may change (checked out); repeatable")
    g.add_argument("--tdd", action="store_true", help="require a test that fails before the change (red) and passes after")
    g.add_argument("--base", help="commit sha the worker starts from (receiver fetches origin if needed)")
    s.set_defaults(func=cmd_send)

    s = sub.add_parser("ask", help="ask a structured decision question (kind=question)")
    s.add_argument("--to", default="commander")
    s.add_argument("--from", dest="sender")
    s.add_argument("--subject", required=True)
    s.add_argument("--body", default="")
    s.add_argument("--body-file", help="path, or - for stdin")
    s.add_argument("--option", action="append", help="choice option, e.g. 'A=keep'; repeatable")
    s.add_argument("--recommend", help="recommended option code (exact match)")
    s.add_argument("--deadline", help="decision deadline (single line)")
    s.add_argument("--priority", default="normal", choices=envelope.PRIORITIES)
    s.add_argument("--reply-to")
    s.add_argument("--thread")
    s.add_argument("--project")
    s.add_argument("--ref", action="append")
    s.add_argument("--from-session", metavar="ID",
                   help="id of the asking session (default: $CLAUDE_CODE_SESSION_ID)")
    s.add_argument("--allow-unlisted-project", metavar="REASON", help=argparse.SUPPRESS)
    s.set_defaults(func=cmd_ask)

    s = sub.add_parser("answer", help="reply to a decision question and ack it")
    s.add_argument("id", nargs="+", help="one or more question message ids")
    s.add_argument("--choice", help="chosen option")
    s.add_argument("--note", help="additional note")
    s.add_argument("--agent")
    s.set_defaults(func=cmd_answer)

    s = sub.add_parser("archive", help="archive an Antigravity conversation the relay opened (SPEC section 20)")
    target = s.add_mutually_exclusive_group(required=True)
    target.add_argument("--conversation", help="conversation UUID")
    target.add_argument("--mail", help="full mail id, or a suffix of it of at least 6 characters (c2e317, Z-c2e317); the conversation comes from sidecar.log")
    s.add_argument("--allow-foreign", action="store_true",
                   help="with --conversation: also archive a conversation the sidecar log does not list")
    s.add_argument("--gemini-dir", help="Antigravity data folder (default ~/.gemini/antigravity)")
    s.add_argument("--sidecar-log", help="sidecar.log path (default <gemini-dir>/sidecar_data/agent-relay/logs/sidecar.log)")
    s.set_defaults(func=cmd_archive)

    s = sub.add_parser("advise", help="pick runtime/model for a task from its complexity and local quotas")
    s.add_argument("--subject", required=True)
    s.add_argument("--body", default="")
    s.add_argument("--body-file")
    s.add_argument("--path", action="append")
    s.add_argument("--mode", default="build", choices=dispatcher.MODES)
    s.add_argument("--allow", action="append", help="runtimes that may be picked (default: dispatch.runtimes)")
    s.add_argument("--card", action="store_true", help="print the hand-over card instead")
    s.set_defaults(func=cmd_advise)

    s = sub.add_parser("claim", help="check out file patterns of a repo before changing them")
    s.add_argument("--repo")
    s.add_argument("--path", action="append", required=True)
    s.add_argument("--holder", help="who holds it (default: AGENT_RELAY_HOLDER or manual:<agent>)")
    s.add_argument("--ttl", type=int, default=60, help="minutes")
    s.add_argument("--agent")
    s.set_defaults(func=cmd_claim)

    s = sub.add_parser("release", help="check a claim back in")
    s.add_argument("claim_id")
    s.add_argument("--repo")
    s.add_argument("--changed", action="append", help="file actually changed; repeatable")
    s.add_argument("--holder", help="who you are (default: AGENT_RELAY_HOLDER or manual:<agent>@<host>)")
    s.add_argument("--agent")
    s.add_argument("--force", action="store_true", help="release someone else's claim")
    s.set_defaults(func=cmd_release)

    s = sub.add_parser("claims", help="list active claims of a repo")
    s.add_argument("--repo")
    s.set_defaults(func=cmd_claims)

    s = sub.add_parser("context", help="print a repo's hand-over bundle (or act as a SessionStart hook)")
    s.add_argument("--repo", help="repository folder (default: current folder)")
    s.add_argument("--hook", action="store_true", help="read a Claude Code SessionStart payload on stdin")
    s.set_defaults(func=cmd_context)

    s = sub.add_parser("dispatch", help="run a dispatch task in a worktree and reply with the result")
    s.add_argument("id")
    s.add_argument("--agent")
    s.add_argument("--store", help="store folder override")
    s.add_argument("--force", action="store_true", help="run a task that is already done")
    s.add_argument("--default", action="store_true", help="a plain task: use this machine's dispatch.default")
    s.set_defaults(func=cmd_dispatch)

    for name, func, helptext in (("read", cmd_read, "show a message and mark it read"), ("ack", cmd_ack, "mark done")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("id")
        s.add_argument("--agent")
        s.set_defaults(func=func)

    for name, helptext in (("cancel", "close outgoing mail and archive its Antigravity conversation"),
                           ("resend", "replace open outgoing mail and archive its old conversation")):
        s = sub.add_parser(name, help=helptext, description=helptext)
        s.add_argument("id", metavar="mail-id", help="full original message ID")
        s.set_defaults(func=cmd_cancel, reason="", allow_unlisted_project=None)
        if name == "cancel":
            s.add_argument("--reason", help="reason saved in the shared cancellation record")
        else:
            s.add_argument("--model", metavar="ID", help="override the original model")
            s.add_argument("--to", metavar="AGENT", help="override the original recipient")

    s = sub.add_parser("accept", help="fetch a worker's pushed branch, verify it here and merge (SPEC section 14)")
    s.add_argument("id", help="the dispatch reply (kind=result) in your mailbox")
    s.add_argument("--repo", required=True, help="your clone of the repo to merge into")
    s.add_argument("--into", help="the branch to merge into (must be checked out; default: the current one)")
    s.add_argument("--push", action="store_true", help="push the branch to origin after a successful merge")
    s.add_argument("--agent")
    s.set_defaults(func=cmd_accept)

    s = sub.add_parser("keygen", help="create this mailbox's envelope signing key (SPEC section 13)")
    s.add_argument("--agent")
    s.add_argument("--key", help="where to write it (default ~/.agent-relay/keys/<agent>_ed25519)")
    s.set_defaults(func=cmd_keygen)

    s = sub.add_parser("trust", help="allow a public key to sign as a mailbox on this machine")
    s.add_argument("agent", help="the mailbox this key may speak for")
    s.add_argument("public_key", help="a .pub file, the key line itself, or - for stdin")
    s.set_defaults(func=cmd_trust)

    s = sub.add_parser("status", help="open mail per mailbox, receiver heartbeats, runs on this machine")
    s.add_argument("--stale-minutes", type=float, default=relay_status.DEFAULT_STALE_MIN,
                   help="a heartbeat older than this counts as a stopped receiver")
    s.add_argument("--undelivered-minutes", type=float, default=relay_status.DEFAULT_UNDELIVERED_MIN,
                   help="antigravity mail in new/ this old without a notified receipt counts as undelivered")
    s.add_argument("--unpicked-minutes", type=float, default=relay_status.DEFAULT_UNPICKED_MIN,
                   help="antigravity mail still in new/ this long after notification counts as unpicked (0 disables timeout)")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("gc", help="remove finished dispatch worktrees, branches, run records and old done mail")
    s.add_argument("--older-than", type=float, default=relay_gc.DEFAULT_DAYS, help="days since the run replied")
    s.add_argument("--repo", action="append", default=[], help="also look in this repo (repo_roots are scanned)")
    s.add_argument("--agent")
    s.add_argument("--apply", action="store_true", help="really delete (default: dry run)")
    s.add_argument("--force", action="store_true",
                   help="also remove dirty worktrees and unmerged branches of work never accepted")
    s.set_defaults(func=cmd_gc)

    s = sub.add_parser("setup-local", help="create or repair this machine's commander + worker setup (idempotent)")
    s.add_argument("--worker-home", default=str(Path.home() / ".agent-relay-worker"))
    s.add_argument("--worker-agent", default="claude-code")
    s.add_argument("--repo-root", action="append", help="repos the worker may work in (default C:/GitHub)")
    s.add_argument("--runtime", action="append", help="worker runtimes (default claude, codex, hermes)")
    s.add_argument("--every", type=int, default=5, help="watch interval in minutes")
    s.add_argument("--auto", action="store_true",
                   help="also turn on dispatch.default and accept.auto (no human in the loop, SPEC 18)")
    s.add_argument("--no-tasks", action="store_true", help="do not (re)register the scheduled tasks")
    s.add_argument("--sender", action="append",
                   help="extra mailbox allowed to send dispatch tasks (e.g. hermes): key made in the commander "
                        "home if missing, trusted by the worker, added to dispatch.senders; repeatable")
    s.set_defaults(func=cmd_setup_local)

    s = sub.add_parser("sent", help="letters I sent that are still unread, unanswered or open (SPEC 22)")
    s.add_argument("--agent")
    s.add_argument("--days", type=int, default=14)
    s.add_argument("--all", action="store_true", help="include settled letters")
    s.set_defaults(func=cmd_sent)

    s = sub.add_parser("meet", help="several agents answer one question, review each other, one decision (SPEC 21)")
    s.add_argument("action", choices=("open", "show", "next", "summary", "close", "list"))
    s.add_argument("id", nargs="?", help="meeting id (show, next, summary, close)")
    s.add_argument("--from", dest="sender")
    s.add_argument("--subject")
    topic = s.add_mutually_exclusive_group()
    topic.add_argument("--body")
    topic.add_argument("--body-file", help="path, or - for stdin")
    s.add_argument("--with", dest="members", help=f"two or more of {','.join(meet.RUNTIMES)}; runtime=model pins a model, runtime@effort or runtime=model@effort the thinking effort ({', '.join(dispatcher.EFFORTS)})")
    s.add_argument("--role", action="append", metavar="MEMBER:ROLE", help="open: the viewpoint of one member; repeatable")
    s.add_argument("--style", choices=tuple(meet.STYLES), help="open/next: how members review each other (default balanced)")
    s.add_argument("--by", help="summary: the member that writes it (default: the first with a usable answer)")
    s.add_argument("--repo", help="receiver-side repo the members may read")
    s.add_argument("--to", default="claude-code", help="mailbox of the worker that runs the members")
    s.add_argument("--timeout", type=int, default=dispatcher.DEFAULT_TIMEOUT_MIN, help="minutes per member")
    s.add_argument("--skip-missing", action="store_true", help="next/summary/close: go on without members that have not answered")
    s.add_argument("--decision", help="close: the decision, required")
    s.set_defaults(func=cmd_meet)

    s = sub.add_parser("inbox", help="list open messages")
    s.add_argument("--agent")
    s.add_argument("--all", action="store_true", help="include done")
    filters = s.add_mutually_exclusive_group()
    filters.add_argument("--kind", choices=envelope.KINDS, help="filter by message kind")
    filters.add_argument("--questions", action="store_true", help="shortcut for --kind question")
    s.set_defaults(func=cmd_inbox)

    s = sub.add_parser("sync", help="commit, pull and push the store")
    s.set_defaults(func=cmd_sync)

    s = sub.add_parser("watch", help="ring doorbells for new mail")
    s.add_argument("--agent")
    s.add_argument("--once", action="store_true")
    s.add_argument("--interval", type=int, default=60, help="seconds between checks")
    s.set_defaults(func=cmd_watch)

    s = sub.add_parser("poller", help="Windows scheduled task running watch --once")
    s.add_argument("action", choices=("install", "uninstall"))
    s.add_argument("--agent")
    s.add_argument("--every", type=int, default=5, help="minutes")
    s.set_defaults(func=cmd_poller)

    for s in sub.choices.values():
        s.add_argument("--json", action="store_true")
        s.add_argument("--no-sync", action="store_true", help="skip git pull/push")
        # Several relay homes can live on one machine (a commander and a worker); a scheduled task
        # or a new terminal tab does not inherit AGENT_RELAY_HOME, so it is passed explicitly.
        s.add_argument("--home", help="relay home folder (default: AGENT_RELAY_HOME or ~/.agent-relay)")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    if args.cmd == "context" and args.hook:
        return handover.main_hook()  # before config.load: a hook must never fail
    for attr, var in (("home", "AGENT_RELAY_HOME"), ("store", "AGENT_RELAY_STORE")):
        if getattr(args, attr, None):
            os.environ[var] = getattr(args, attr)
    cfg = config.load()
    try:
        return args.func(args, cfg)
    except (StoreError, envelope.EnvelopeError, gitsync.SyncError, dispatcher.DispatchError,
            antigravity_archive.ArchiveError, signing.SigningError, relay_gc.GcError, accepter.AcceptError, meet.MeetError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
