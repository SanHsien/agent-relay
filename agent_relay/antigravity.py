"""Antigravity App sidecar: notify one explicitly configured existing conversation,
open a new top-level Desktop conversation when mail carries `antigravity-session:new`, and
send follow-ups to conversations this sidecar itself opened (`antigravity-session:<uuid>`).

Uses the App's agentapi, not agy CLI's separate conversation store. Only message
IDs and fixed relay commands enter the notification; the mail body is never argv. The subject
reaches argv only as the value of the single `--title=` argument (see conversation_title).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import envelope, gitsync, procs, signing
from . import status as relay_status
from .context import redact
from .dispatch import MODEL_RE
from .store import Store, StoreError

DEFAULT_PICKUP_TIMEOUT_MIN = 30


def _iso_now(now: float | None = None) -> str:
    ts = datetime.now(timezone.utc).timestamp() if now is None else now
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _parse_ts(value: object) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def _pickup_timeout_minutes(settings: dict) -> float:
    raw = settings.get('pickup_timeout_minutes', DEFAULT_PICKUP_TIMEOUT_MIN)
    if raw is None:
        return DEFAULT_PICKUP_TIMEOUT_MIN
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
        raise ValueError('pickup_timeout_minutes must be a non-negative number')
    return float(raw)


def _write(path: Path, value: dict) -> None:
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def deliver_once(home: Path, *, sync: bool = True) -> dict:
    """One cycle, then a receiver heartbeat (SPEC section 16). A heartbeat failure never
    turns a delivered notification into an error; it is recorded as heartbeat_error."""
    result = _deliver(home, sync=sync)
    cfg = json.loads((home / 'config.json').read_text(encoding='utf-8'))
    try:
        if relay_status.heartbeat(cfg, 'antigravity') and sync:
            gitsync.sync(Path(cfg['store']), "relay: antigravity heartbeat")
    except (gitsync.SyncError, OSError) as exc:
        result['heartbeat_error'] = type(exc).__name__
    return result


def _repos(settings: dict) -> set[Path]:
    """Resolved set of repos the bound conversation accepts; legacy `repo` is one element."""
    if 'repos' in settings and 'repo' in settings:
        raise ValueError('configure either repos or repo, not both')
    raw = settings['repos'] if 'repos' in settings else [settings['repo']] if 'repo' in settings else None
    if (not isinstance(raw, list) or not raw
            or not all(isinstance(item, str) and item for item in raw)):
        raise ValueError('requires a non-empty repos list (or legacy repo string)')
    repos = {Path(item).resolve() for item in raw}
    if not all(path.is_dir() for path in repos):
        raise ValueError('requires every configured repo to be an existing directory')
    return repos


TITLE_SUBJECT_MAX = 48


def short_id(mail_id: str) -> str:
    """The last six characters of a mail id (the random suffix), enough to tell mails apart."""
    return str(mail_id).rsplit('-', 1)[-1][-6:]


def conversation_title(mail: dict) -> str:
    """`[Relay] <short id> <subject>` for the Desktop sidebar. The subject is one line from a
    signed, allow-listed sender; it still gets secret-shaped strings masked, control characters
    dropped, whitespace collapsed and a length cap. It only ever travels as the value of the
    single `--title=` argument, never as a separate argv element and never to a shell."""
    subject = redact(str(mail.get('subject') or ''))
    subject = ''.join(' ' if unicodedata.category(ch).startswith('C') else ch for ch in subject)
    subject = ' '.join(subject.split())
    if len(subject) > TITLE_SUBJECT_MAX:
        subject = subject[:TITLE_SUBJECT_MAX - 1].rstrip() + '…'
    return f"[Relay] {short_id(mail['id'])} {subject}".rstrip()


def _canonical_uuid(value: object) -> str | None:
    """Lowercase hyphenated form of a UUID string, or None for anything else (including
    other spellings of a valid UUID: a ref must name the conversation exactly)."""
    try:
        canonical = str(uuid.UUID(value))  # type: ignore[arg-type]
    except (ValueError, TypeError, AttributeError):
        return None
    return canonical if canonical == value else None


def _opened_sessions(state_dir: Path) -> set[str]:
    """Conversations this sidecar opened itself: local receipts of a successful
    `new-conversation` delivery. Nothing else (failed, refused, uncertain, a bare
    notification, a follow-up, or a hand-written file without that shape) vouches for a UUID."""
    opened: set[str] = set()
    for path in state_dir.glob('*.json'):
        try:
            receipt = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if (isinstance(receipt, dict) and receipt.get('mode') == 'new-conversation'
                and receipt.get('status') == 'notified'):
            conversation = _canonical_uuid(receipt.get('conversation_id'))
            if conversation:
                opened.add(conversation)
    return opened


def _route(mail: dict, settings: dict, session: str, senders: list, repos: set[Path],
           opened: set[str]) -> tuple[str | None, str, Path | None, bool]:
    """Policy for one new mail: (skip reason or None, target session, project, new conversation)."""
    if mail['kind'] not in ('task', 'reply'):
        return f"kind {mail['kind']!r} is not task or reply", session, None, False
    if mail['from'] not in senders:
        return f"sender {mail['from']!r} is not in antigravity.senders", session, None, False
    # A signed explicit session ref, or a signed project, must match local policy.
    refs = mail.get('refs', [])
    session_refs = [ref for ref in refs if ref.startswith('antigravity-session:')]
    new_conv = session_refs == ['antigravity-session:new']
    target_session = session
    if new_conv:
        target_session = 'new'
    elif session_refs:
        # Exactly one explicit ref: the bound conversation, or one this sidecar opened.
        named = _canonical_uuid(session_refs[0].removeprefix('antigravity-session:'))
        if len(session_refs) != 1 or named is None or (named != session and named not in opened):
            return ("session ref is not exactly one bound or relay-opened conversation: "
                    + ", ".join(session_refs)), session, None, False
        target_session = named
    elif not mail.get('project'):
        return "no antigravity-session ref and no project", session, None, False
    if new_conv and (mail['kind'] != 'task' or not mail.get('project')):
        return "antigravity-session:new needs kind task and a project", session, None, False
    project = Path(mail['project']).resolve() if mail.get('project') else None
    if project is not None and project not in repos:
        hint = '' if Path(mail['project']).is_absolute() else ' (not an absolute path)'
        return (f"project {mail['project']!r}{hint} is not in antigravity.repos",
                target_session, None, new_conv)
    if mail.get('dispatch'):
        return "dispatch mail uses the fresh-worker protocol", target_session, None, new_conv
    try:
        created = datetime.fromisoformat(mail['created_at'].replace('Z', '+00:00'))
        age = (datetime.now(timezone.utc) - created).total_seconds()
    except (ValueError, TypeError):
        return f"created_at {mail.get('created_at')!r} is not a valid time", target_session, None, new_conv
    max_age = float(settings.get('max_age_hours', 24))
    # Reasons are the dedupe key of _note_skip: no value that changes from poll to poll here.
    if age < 0:
        return "created_at is in the future", target_session, None, new_conv
    if age > max_age * 3600:
        return f"older than max_age_hours ({max_age:g})", target_session, None, new_conv
    return None, target_session, project, new_conv


def _note_skip(state_dir: Path, mail: dict, reason: str) -> None:
    """Report a policy skip once per mail and reason. The note lives in skipped/, never next to
    the delivery receipts: a receipt blocks delivery and can vouch for a session, a note must not
    (adding the repo to antigravity.repos later still delivers the mail)."""
    folder = state_dir / 'skipped'
    path = folder / f"{mail['id']}.json"
    try:
        if json.loads(path.read_text(encoding='utf-8')).get('reason') == reason:
            return
    except (OSError, ValueError, AttributeError):
        pass
    record = {'id': mail['id'], 'status': 'skipped', 'reason': reason}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _write(path, record)
    except OSError:
        pass  # still print: losing the note must not hide the skip
    print(json.dumps(record, ensure_ascii=False), flush=True)


def _reap_unpicked(home: Path, cfg: dict, settings: dict, store: Store, state_dir: Path,
                   *, sync: bool) -> list[dict]:
    """Answer `interrupted` for notified mails still sitting in new/ when their conversation
    was archived without reading, or when pickup_timeout_minutes has elapsed."""
    now = datetime.now(timezone.utc).timestamp()
    timeout_min = _pickup_timeout_minutes(settings)
    key, _ = signing.settings(cfg, home)
    agent = cfg['agent']
    reaped: list[dict] = []
    for _state, mail in store.list(agent, ('new',)):
        receipt_path = state_dir / f"{mail['id']}.json"
        try:
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(receipt, dict) or receipt.get('status') != 'notified' or receipt.get('reaped_at'):
            continue
        conv_id = _canonical_uuid(receipt.get('conversation_id'))
        reason: str | None = None
        if receipt.get('mode') == 'new-conversation' and conv_id:
            from . import antigravity_archive  # local: antigravity_archive imports _canonical_uuid from here
            if antigravity_archive.read_annotation(conv_id).get('archived') is True:
                reason = f"conversation {conv_id} archived without reading mail"
        if reason is None and timeout_min > 0:
            since = _parse_ts(receipt.get('notified_at')) or _parse_ts(mail.get('created_at'))
            if since is not None and (now - since) >= timeout_min * 60:
                target = conv_id or receipt.get('conversation_id') or 'bound'
                reason = (f"not read within {timeout_min:g} minutes "
                          f"(conversation {target} may be stalled on sandbox/approval)")
        if reason is None:
            continue
        result_meta = {'status': 'interrupted', 'reason': reason}
        if conv_id:
            result_meta['conversation_id'] = conv_id
        body = (
            f"status: interrupted\n"
            f"原因: {reason}\n"
            "原信仍留在 mailboxes/antigravity/new/（會話未執行 agent_relay read），"
            "已由 Antigravity sidecar 自動回收並結案原信，可改派或重寄。\n"
        )
        try:
            reply = envelope.build(
                sender=agent,
                to=mail['from'],
                subject=f"interrupted: {mail['subject']}"[:200],
                body=redact(body),
                kind='result',
                priority='high',
                reply_to=mail['id'],
                thread=mail.get('thread') or mail['id'],
                project=mail.get('project'),
                result=result_meta,
            )
            if key:
                try:
                    reply = signing.sign(reply, key)
                except signing.SigningError:
                    pass  # a reaper reply must still go out; the sender sees it unsigned
            hit = store.find(agent, mail['id'])
            if hit is None or hit[0] != 'new':
                continue  # conversation already ran `read` (cur/) or `ack` (done/)
            # Ack before delivering the reply so a transient lock/rename failure never emits duplicate replies.
            store.ack(agent, mail['id'])
            store.deliver(reply)
            receipt.update(
                status='interrupted',
                reaped_at=_iso_now(now),
                reaped_reason=reason,
                reply_id=reply['id'],
            )
            _write(receipt_path, receipt)
        except (OSError, StoreError, envelope.EnvelopeError) as exc:
            print(json.dumps({'id': mail['id'], 'status': 'reap_error', 'error': type(exc).__name__},
                             ensure_ascii=False), flush=True)
            continue
        event = {
            'id': mail['id'],
            'status': 'interrupted',
            'reason': reason,
            'conversation_id': receipt.get('conversation_id'),
            'reply_id': reply['id'],
        }
        print(json.dumps(event, ensure_ascii=False), flush=True)
        reaped.append(event)
    if reaped and sync:
        try:
            gitsync.sync(Path(cfg['store']), f"relay: antigravity reaped {len(reaped)} unpicked")
        except gitsync.SyncError as exc:
            print(json.dumps({'status': 'reap_sync_error', 'error': type(exc).__name__},
                             ensure_ascii=False), flush=True)
    return reaped


def _deliver(home: Path, *, sync: bool) -> dict:
    """At most one notification per cycle; attempted sends are never auto-retried."""
    cfg = json.loads((home / 'config.json').read_text(encoding='utf-8'))
    settings = cfg['antigravity']
    session = str(uuid.UUID(settings['conversation_id']))
    repos = _repos(settings)
    agent = cfg['agent']
    if agent != 'antigravity':
        raise ValueError('requires antigravity mailbox')
    senders = settings.get('senders') or []
    argv = settings['agentapi_argv']
    if (not isinstance(argv, list) or not argv or
            not Path(argv[0]).is_absolute() or Path(argv[0]).suffix.lower() in ('.bat', '.cmd')):
        raise ValueError('agentapi_argv requires an absolute native executable; no batch wrappers')
    if sync:
        gitsync.pull(Path(cfg['store']))
    state_dir = home / 'app-delivery'
    state_dir.mkdir(parents=True, exist_ok=True)
    _, allowed = signing.settings(cfg, home)
    store = Store(cfg['store'])
    reaped = _reap_unpicked(home, cfg, settings, store, state_dir, sync=sync)
    opened = _opened_sessions(state_dir)
    for state, mail in store.list(agent):
        if state != 'new' or (state_dir / f"{mail['id']}.json").exists():
            continue  # a receipt already settled this mail (notified, failed, refused, ...)
        skip, target_session, project, new_conv = _route(mail, settings, session, senders, repos, opened)
        if skip:
            _note_skip(state_dir, mail, skip)
            continue
        reason = signing.verify(mail, allowed)
        if reason:
            # Keep a receipt so a refused mail is reported once, not on every cycle.
            try:
                with (state_dir / f"{mail['id']}.json").open('x', encoding='utf-8') as out:
                    json.dump({'status': 'refused', 'reason': reason}, out)
            except FileExistsError:
                continue
            print(json.dumps({'id': mail['id'], 'status': 'refused', 'reason': reason}), flush=True)
            continue
        receipt = state_dir / f"{mail['id']}.json"
        try:
            with receipt.open('x', encoding='utf-8') as out:
                json.dump({'status': 'attempting', 'conversation_id': target_session}, out)
        except FileExistsError:
            continue
        # Fixed text only. Full signed mail stays in the mailbox until the agent reads it.
        scope = f"{project} 的任務" if project is not None else "信件所定義範圍的任務"
        notification = (
            f"agent-relay 有一封已驗證寄件者的工作訊息，ID {mail['id']}。"
            f"本機已授權將{scope}交給這個會話；先完成目前安全步驟，再收信。"
            f"執行 python -m agent_relay read {mail['id']} --agent antigravity "
            f'--home "{home}" --json。依信件範圍與驗收條件處理，保留目前模型、權限與 hooks。'
            f"回信使用同一 --home，--from antigravity --to {mail['from']} --kind result "
            f"--reply-to {mail['id']}，附上實際驗證證據；最後 ack 原信。"
            "若與目前工作衝突或無法執行，回報阻擋，不另開工人。"
        )
        result = {'id': mail['id'], 'conversation_id': target_session}
        if new_conv:
            result['mode'] = 'new-conversation'
        elif target_session != session:
            result['mode'] = 'follow-up'  # never 'new-conversation': it must not vouch for anything
        # The receipt, not Antigravity's self-report, is the record of which model was requested.
        requested = mail.get('model')
        result['model'] = redact(str(requested))[:64] if requested is not None else None
        model_arg: list[str] = []
        if requested is not None:
            if not new_conv:
                result['model_applied'] = False
                result['model_note'] = 'not passed: only a new conversation takes a model'
            elif isinstance(requested, str) and MODEL_RE.fullmatch(requested):
                model_arg = [f"--model={requested}"]
                result['model_applied'] = True
            else:
                result['model_applied'] = False
                result['model_note'] = 'not passed: model id failed validation'
        cmd = (
            [*argv, 'new-conversation', f"--title={conversation_title(mail)}", *model_arg, notification]
            if new_conv else
            [*argv, 'send-message', target_session, notification]
        )
        try:
            run_kwargs: dict = dict(capture_output=True, text=True, encoding='utf-8', errors='replace',
                                    timeout=30, check=False)
            if project is not None:
                run_kwargs['cwd'] = str(project)
            proc = procs.run(cmd, **run_kwargs)
            result.update(status='notified' if proc.returncode == 0 else 'failed', exit=proc.returncode)
            if new_conv and proc.returncode == 0 and isinstance(getattr(proc, 'stdout', None), str) and proc.stdout:
                try:
                    payload = json.loads(proc.stdout)
                    spawned = payload.get('response', {}).get('newConversation', {}).get('conversationId')
                    if isinstance(spawned, str) and spawned:
                        result['conversation_id'] = spawned
                except (ValueError, TypeError, AttributeError):
                    pass
            if proc.returncode:
                result['detail'] = redact(str(proc.stderr or proc.stdout or 'agentapi failed'))[:1000]
        except (OSError, subprocess.TimeoutExpired) as exc:
            # Delivery may already have happened. Retain receipt; do not duplicate work.
            result.update(status='uncertain', error=type(exc).__name__)
        result['notified_at'] = _iso_now()
        _write(receipt, result)
        if reaped:
            result['reaped'] = reaped
        return result
    return {'status': 'idle', 'reaped': reaped} if reaped else {'status': 'idle'}


INSTANCE_FILE = 'sidecar.pid'


def _claim_instance(home: Path) -> str:
    """Newest sidecar wins. Antigravity starts a fresh sidecar on every App restart without
    always stopping the old one (five ran at once on 2026-11-22); each loop checks this file
    and an older instance whose token was replaced exits instead of polling alongside."""
    token = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
    path = home / INSTANCE_FILE
    tmp = path.with_name(f".tmp-{INSTANCE_FILE}-{token}")
    tmp.write_text(token, encoding='utf-8')
    os.replace(tmp, path)
    return token


def _instance_owner(home: Path, token: str) -> str | None:
    """The token in the instance file; None when it is gone. A transient read error (Windows
    sharing violation while another instance replaces it) answers our own token: check next round."""
    try:
        return (home / INSTANCE_FILE).read_text(encoding='utf-8').strip() or None
    except FileNotFoundError:
        return None
    except OSError:
        return token


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--interval', type=int, default=300)
    args = parser.parse_args()
    if args.interval < 30:
        parser.error('--interval must be at least 30 seconds')
    # The heartbeat lists dispatch runs found under config.home(); this sidecar has its own
    # home (no runs/), so point it there instead of reporting the main receiver's runs.
    os.environ['AGENT_RELAY_HOME'] = str(args.home.resolve())
    home = args.home.resolve()
    token = None if args.once else _claim_instance(home)
    while True:
        if token is not None:
            owner = _instance_owner(home, token)
            if owner is None:
                token = _claim_instance(home)  # the file vanished: take it back, do not stop delivering
            elif owner != token:
                print(json.dumps({'status': 'superseded', 'by': owner.split('-')[0]}), flush=True)
                return 0  # exit 0: restart_policy on-failure must not bring the old instance back
        try:
            result = deliver_once(home)
        except (OSError, ValueError, KeyError, gitsync.SyncError, signing.SigningError) as exc:
            result = {'status': 'error', 'error': type(exc).__name__}
        if result['status'] != 'idle' or args.once:
            print(json.dumps(result, ensure_ascii=False), flush=True)
        if args.once:
            return 0 if result['status'] in ('idle', 'notified') else 1
        time.sleep(args.interval)


if __name__ == '__main__':
    sys.exit(main())
