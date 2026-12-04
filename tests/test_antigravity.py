import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_relay import antigravity, envelope
from agent_relay.store import Store


class AppDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.session = '11111111-1111-4111-8111-111111111111'
        self.cfg = {
            'agent': 'antigravity', 'store': str(self.home / 'store'),
            'antigravity': {'conversation_id': self.session, 'repo': str(self.repo),
                            'senders': ['commander'], 'agentapi_argv': [str(self.home / 'app.exe'), 'agentapi']},
        }
        self.save()
        self.verify = mock.patch.object(antigravity.signing, 'verify', return_value=None).start()
        self.run = mock.patch.object(antigravity.procs, 'run', return_value=mock.Mock(returncode=0)).start()
        self.addCleanup(mock.patch.stopall)

    def save(self):
        (self.home / 'config.json').write_text(json.dumps(self.cfg), encoding='utf-8')

    def mail(self, **kw):
        values = dict(sender='commander', to='antigravity', kind='task', subject='untrusted & title',
                      body='do not put this text in argv', refs=[f'antigravity-session:{self.session}'])
        values.update(kw)
        created = values.pop('created_at', None)
        mail = envelope.build(**values)
        if created:
            mail['created_at'] = created
        Store(self.cfg['store']).deliver(mail)
        return mail

    def deliver(self):
        return antigravity.deliver_once(self.home, sync=False)

    def test_notify_once_without_read_ack_or_body_injection(self):
        mail = self.mail()
        self.assertEqual(self.deliver()['status'], 'notified')
        self.assertEqual(self.deliver()['status'], 'idle')
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[2:4], ['send-message', self.session])
        self.assertIn(mail['id'], argv[-1])
        self.assertNotIn(mail['subject'], argv[-1])
        self.assertNotIn(mail['body'], argv[-1])
        self.assertEqual(Store(self.cfg['store']).find('antigravity', mail['id'])[0], 'new')
        self.run.assert_called_once()

    def test_untrusted_sender_wrong_session_or_project_never_notified(self):
        self.mail(sender='mallory')
        self.mail(refs=['antigravity-session:00000000-0000-0000-0000-000000000000'])
        self.mail(refs=[], project=str(self.home / 'other'))
        self.mail(project=str(self.home / 'other'))
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_project_route_and_no_implicit_route(self):
        self.mail(refs=[])
        self.assertEqual(self.deliver()['status'], 'idle')
        self.mail(refs=[], project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'notified')

    def use_repos(self, *paths):
        del self.cfg['antigravity']['repo']
        self.cfg['antigravity']['repos'] = [str(p) for p in paths]
        self.save()

    def test_multiple_repos_second_repo_notified_with_its_own_path(self):
        second = self.home / 'other-repo'
        second.mkdir()
        self.use_repos(self.repo, second)
        mail = self.mail(refs=[], project=str(second))
        self.assertEqual(self.deliver()['status'], 'notified')
        text = self.run.call_args.args[0][-1]
        self.assertIn(str(second.resolve()), text)
        self.assertNotIn(str(self.repo.resolve()), text)
        self.assertIn(mail['id'], text)

    def test_session_ref_without_project_says_scope_is_in_mail(self):
        second = self.home / 'other-repo'
        second.mkdir()
        self.use_repos(self.repo, second)
        self.mail()
        self.assertEqual(self.deliver()['status'], 'notified')
        text = self.run.call_args.args[0][-1]
        self.assertIn('信件所定義範圍', text)
        self.assertNotIn(str(self.repo.resolve()), text)
        self.assertNotIn(str(second.resolve()), text)

    def test_unlisted_repo_is_skipped_even_with_session_ref(self):
        second = self.home / 'other-repo'
        second.mkdir()
        self.use_repos(self.repo, second)
        self.mail(refs=[], project=str(self.home / 'unlisted'))
        self.mail(project=str(self.home / 'unlisted'))
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_legacy_repo_config_still_works(self):
        self.mail(refs=[], project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'notified')
        self.assertIn(str(self.repo.resolve()), self.run.call_args.args[0][-1])

    def test_both_repo_and_repos_is_an_error(self):
        self.cfg['antigravity']['repos'] = [str(self.repo)]
        self.save()
        with self.assertRaises(ValueError):
            self.deliver()
        self.run.assert_not_called()

    def test_missing_repo_in_list_is_an_error(self):
        self.use_repos(self.repo, self.home / 'missing')
        with self.assertRaises(ValueError):
            self.deliver()
        self.run.assert_not_called()

    def test_signed_followup_reply_can_reach_same_conversation(self):
        self.mail(kind='reply', reply_to='original-task')
        self.assertEqual(self.deliver()['status'], 'notified')

    def test_invalid_signature_is_refused_once_with_receipt(self):
        mail = self.mail()
        self.verify.return_value = 'bad signature'
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.deliver()['status'], 'idle')
            self.assertEqual(self.deliver()['status'], 'idle')
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(lines, [{'id': mail['id'], 'status': 'refused', 'reason': 'bad signature'}])
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual(receipt, {'status': 'refused', 'reason': 'bad signature'})
        self.run.assert_not_called()

    def deliver_printing(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = self.deliver()
        return result, [json.loads(line) for line in out.getvalue().splitlines()]

    def test_policy_skipped_mail_is_logged_once_and_leaves_no_delivery_receipt(self):
        mail = self.mail(sender='mallory')
        self.verify.return_value = 'bad signature'
        result, lines = self.deliver_printing()
        self.assertEqual(result['status'], 'idle')
        self.assertEqual([(line['id'], line['status']) for line in lines], [(mail['id'], 'skipped')])
        self.assertIn('sender', lines[0]['reason'])
        # No top-level receipt: that is what blocks a later delivery and vouches for sessions.
        self.assertEqual(list((self.home / 'app-delivery').glob('*.json')), [])
        self.assertTrue((self.home / 'app-delivery' / 'skipped' / f"{mail['id']}.json").is_file())
        self.assertEqual(self.deliver_printing()[1], [])  # once per mail, not every cycle

    def test_bare_project_name_is_logged_as_skipped_not_silently_idle(self):
        # 2026-11-22: `--project harness-guard` sat in new/ for hours; the sidecar said nothing.
        mail = self.mail(refs=['antigravity-session:new'], project='harness-guard')
        result, lines = self.deliver_printing()
        self.assertEqual(result['status'], 'idle')
        self.assertEqual(lines[0]['id'], mail['id'])
        self.assertEqual(lines[0]['status'], 'skipped')
        self.assertIn('harness-guard', lines[0]['reason'])
        self.assertIn('repos', lines[0]['reason'])
        self.run.assert_not_called()

    def test_skipped_unlisted_project_is_still_delivered_once_the_repo_is_listed(self):
        second = self.home / 'other-repo'
        second.mkdir()
        mail = self.mail(refs=[], project=str(second))
        self.assertEqual(self.deliver_printing()[1][0]['status'], 'skipped')
        self.use_repos(self.repo, second)
        result = self.deliver()
        self.assertEqual((result['status'], result['id']), ('notified', mail['id']))

    def test_expired_mail_is_logged_as_skipped_with_its_age(self):
        mail = self.mail(created_at='2020-01-01T00:00:00Z')
        _, lines = self.deliver_printing()
        self.assertEqual((lines[0]['id'], lines[0]['status']), (mail['id'], 'skipped'))
        self.assertIn('max_age_hours', lines[0]['reason'])

    def test_expired_or_future_mail_is_logged_once_while_the_clock_advances(self):
        from datetime import datetime as real_datetime, timedelta, timezone as tz
        self.mail(created_at='2026-11-20T00:00:00Z')  # expired
        self.mail(created_at='2026-12-31T00:00:00Z')  # future-dated
        start = real_datetime(2026, 11, 22, 8, 0, tzinfo=tz.utc)
        lines = []
        for poll in range(5):
            class Clock(real_datetime):
                @classmethod
                def now(cls, tz=None, _at=start + timedelta(minutes=6 * poll)):
                    return _at
            with mock.patch.object(antigravity, 'datetime', Clock):
                lines += self.deliver_printing()[1]
        self.assertEqual(len(lines), 2)  # one per mail, not one per poll
        self.assertTrue(all(line['status'] == 'skipped' for line in lines))
        self.assertEqual(sorted(line['reason'] for line in lines),
                         ['created_at is in the future', 'older than max_age_hours (24)'])

    def test_main_loop_exits_when_a_newer_sidecar_takes_over(self):
        # Each Antigravity restart starts another sidecar; on 2026-11-22 five ran at once.
        lock = self.home / 'sidecar.pid'
        calls = []

        def newer_instance_starts(_seconds):
            if len(calls) > 2:
                raise RuntimeError('the old sidecar kept polling after it was superseded')
            lock.write_text('99999-newer', encoding='utf-8')

        with mock.patch.object(antigravity, 'deliver_once', side_effect=lambda home: calls.append(home) or {'status': 'idle'}), \
                mock.patch.object(antigravity.time, 'sleep', side_effect=newer_instance_starts), \
                mock.patch('sys.argv', ['antigravity', '--home', str(self.home)]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(antigravity.main(), 0)
        self.assertEqual(len(calls), 1)  # the old one stops instead of polling alongside the new one
        self.assertIn('superseded', out.getvalue())

    def test_main_loop_claims_the_instance_file_and_once_does_not(self):
        lock = self.home / 'sidecar.pid'
        with mock.patch.object(antigravity, 'deliver_once', return_value={'status': 'idle'}), \
                mock.patch('sys.argv', ['antigravity', '--home', str(self.home), '--once']), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(antigravity.main(), 0)
        self.assertFalse(lock.exists())  # a manual --once must not retire the running daemon
        seen = []
        with mock.patch.object(antigravity, 'deliver_once', return_value={'status': 'idle'}), \
                mock.patch.object(antigravity.time, 'sleep',
                                  side_effect=lambda _s: seen.append(lock.read_text(encoding='utf-8') if lock.exists() else None)
                                  or (len(seen) > 2 and (_ for _ in ()).throw(RuntimeError('never stopped')))
                                  or lock.write_text('1-other', encoding='utf-8')), \
                mock.patch('sys.argv', ['antigravity', '--home', str(self.home)]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(antigravity.main(), 0)
        self.assertTrue(seen[0].startswith(f'{os.getpid()}-'))

    def beat_path(self):
        host = antigravity.relay_status._host()
        return Path(self.cfg['store']) / 'hosts' / f'antigravity@{host}.json'

    def test_heartbeat_written_on_idle_and_notified_cycles(self):
        self.assertEqual(self.deliver()['status'], 'idle')
        self.assertTrue(self.beat_path().is_file())
        self.beat_path().unlink()
        self.mail()
        self.assertEqual(self.deliver()['status'], 'notified')
        beat = json.loads(self.beat_path().read_text())
        self.assertEqual((beat['agent'], beat['running'], beat['queued']), ('antigravity', [], []))

    def test_sidecar_main_ignores_main_home_dispatch_runs(self):
        runs = self.home / 'main-home' / 'runs' / 'task1'
        runs.mkdir(parents=True)
        (runs / 'state.json').write_text(json.dumps({'phase': 'running', 'pid': os.getpid()}))
        env = {'AGENT_RELAY_HOME': str(self.home / 'main-home')}
        with mock.patch.dict(os.environ, env),                 mock.patch.object(antigravity.gitsync, 'pull'),                 mock.patch.object(antigravity.gitsync, 'sync'),                 mock.patch('sys.argv', ['antigravity', '--home', str(self.home), '--once']),                 contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(antigravity.main(), 0)
        beat = json.loads(self.beat_path().read_text())
        self.assertEqual((beat['running'], beat['queued']), ([], []))

    def test_heartbeat_sync_failure_keeps_notified(self):
        self.mail()
        with mock.patch.object(antigravity.gitsync, 'pull'),                 mock.patch.object(antigravity.gitsync, 'sync',
                                  side_effect=antigravity.gitsync.SyncError('push failed')):
            result = antigravity.deliver_once(self.home, sync=True)
        self.assertEqual(result['status'], 'notified')
        self.assertEqual(result['heartbeat_error'], 'SyncError')

    def test_timeout_retains_uncertain_receipt_and_does_not_retry(self):
        mail = self.mail()
        self.run.side_effect = subprocess.TimeoutExpired('agentapi', 30)
        self.assertEqual(self.deliver()['status'], 'uncertain')
        self.assertEqual(self.deliver()['status'], 'idle')
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual(receipt['status'], 'uncertain')
        self.run.assert_called_once()

    def test_crash_checkpoint_is_not_replayed(self):
        mail = self.mail()
        folder = self.home / 'app-delivery'
        folder.mkdir()
        (folder / f"{mail['id']}.json").write_text('{"status":"attempting"}')
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_expired_mail_and_dispatch_are_not_sent_to_existing_session(self):
        self.mail(created_at='2000-01-01T00:00:00Z')
        self.mail(dispatch={'runtime': 'agy', 'repo': str(self.repo), 'mode': 'plan'})
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_batch_wrapper_is_refused(self):
        self.cfg['antigravity']['agentapi_argv'] = [str(self.home / 'agentapi.bat')]
        self.save()
        with self.assertRaises(ValueError):
            self.deliver()
        self.run.assert_not_called()

    def test_failed_send_is_recorded_without_automatic_retry(self):
        self.mail()
        self.run.return_value = mock.Mock(returncode=1, stderr='endpoint unavailable')
        result = self.deliver()
        self.assertEqual(result['status'], 'failed')
        self.assertIn('endpoint unavailable', result['detail'])
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_called_once()

    def test_invalid_calendar_date_does_not_block_next_mail(self):
        self.mail(created_at='2026-99-99T00:00:00Z')
        self.mail()
        self.assertEqual(self.deliver()['status'], 'notified')

    def test_new_conversation_ref_spawns_top_level_session_with_safe_title(self):
        spawned_uuid = '22222222-2222-4222-8222-222222222222'
        self.run.return_value = mock.Mock(
            returncode=0,
            stdout=json.dumps({'response': {'newConversation': {'conversationId': spawned_uuid}}}),
        )
        mail = self.mail(refs=['antigravity-session:new'], project=str(self.repo))
        result = self.deliver()
        self.assertEqual(result['status'], 'notified')
        self.assertEqual(result['mode'], 'new-conversation')
        self.assertEqual(result['conversation_id'], spawned_uuid)
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[2:4], ['new-conversation', f"--title={antigravity.conversation_title(mail)}"])
        self.assertEqual(argv[3], f"--title=[Relay] {mail['id'][-6:]} untrusted & title")
        self.assertEqual(len([a for a in argv if mail['subject'] in a]), 1)  # only inside --title=
        self.assertNotIn(mail['body'], ' '.join(argv))  # the body never reaches argv
        self.assertEqual(self.run.call_args.kwargs.get('cwd'), str(self.repo.resolve()))
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertIn('notified_at', receipt)

    def test_reap_archived_new_conversation_replies_interrupted_acks_and_revokes_followup(self):
        spawned_uuid = '22222222-2222-4222-8222-222222222222'
        self.run.return_value = mock.Mock(
            returncode=0,
            stdout=json.dumps({'response': {'newConversation': {'conversationId': spawned_uuid}}}),
        )
        mail = self.mail(refs=['antigravity-session:new'], project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'notified')
        with mock.patch('agent_relay.antigravity_archive.read_annotation',
                        return_value={'archived': True, 'archived_at': 1700000000, 'title': 't'}):
            result, lines = self.deliver_printing()
        self.assertEqual(result['status'], 'idle')
        self.assertEqual(len(result['reaped']), 1)
        self.assertEqual((lines[0]['id'], lines[0]['status']), (mail['id'], 'interrupted'))
        self.assertEqual(Store(self.cfg['store']).find('antigravity', mail['id'])[0], 'done')
        replies = Store(self.cfg['store']).list('commander', ('new',))
        self.assertEqual(len(replies), 1)
        reply = replies[0][1]
        self.assertEqual((reply['kind'], reply['reply_to'], reply['result']['status']),
                         ('result', mail['id'], 'interrupted'))
        self.assertEqual(reply['result']['conversation_id'], spawned_uuid)
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual(receipt['status'], 'interrupted')
        self.assertEqual(receipt['reply_id'], reply['id'])
        # Follow-up to the reaped conversation must be skipped (authorization revoked).
        self.mail(kind='reply', refs=[f'antigravity-session:{spawned_uuid}'])
        self.run.reset_mock()
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_reap_unpicked_timeout_and_zero_disables_timeout(self):
        from datetime import datetime as real_datetime, timedelta, timezone as tz
        mail = self.mail(refs=[], project=str(self.repo), created_at='2026-12-04T08:00:00Z')
        t0 = real_datetime(2026, 12, 4, 8, 0, tzinfo=tz.utc)
        class ClockStart(real_datetime):
            @classmethod
            def now(cls, tzinfo=None):
                return t0
        class ClockLater(real_datetime):
            @classmethod
            def now(cls, tzinfo=None):
                return t0 + timedelta(minutes=35)
        with mock.patch.object(antigravity, 'datetime', ClockStart):
            self.assertEqual(self.deliver()['status'], 'notified')
        # pickup_timeout_minutes=0 disables timeout reaping (still keeps mail in new/).
        self.cfg['antigravity']['pickup_timeout_minutes'] = 0
        self.save()
        with mock.patch.object(antigravity, 'datetime', ClockLater):
            self.assertEqual(self.deliver(), {'status': 'idle'})
        self.assertEqual(Store(self.cfg['store']).find('antigravity', mail['id'])[0], 'new')
        # Re-enabling timeout reaps the stalled mail and sends interrupted result.
        self.cfg['antigravity']['pickup_timeout_minutes'] = 30
        self.save()
        with mock.patch.object(antigravity, 'datetime', ClockLater):
            result, lines = self.deliver_printing()
        self.assertEqual(len(result['reaped']), 1)
        self.assertEqual(lines[0]['status'], 'interrupted')
        self.assertIn('not read within 30 minutes', lines[0]['reason'])
        self.assertEqual(Store(self.cfg['store']).find('antigravity', mail['id'])[0], 'done')

    def test_attempting_and_uncertain_receipts_are_not_auto_reaped(self):
        old_time = '2026-12-01T00:00:00Z'
        m1 = self.mail(created_at=old_time)
        m2 = self.mail(created_at=old_time)
        folder = self.home / 'app-delivery'
        folder.mkdir()
        (folder / f"{m1['id']}.json").write_text(json.dumps({'status': 'attempting', 'notified_at': old_time}))
        (folder / f"{m2['id']}.json").write_text(json.dumps({'status': 'uncertain', 'notified_at': old_time}))
        self.assertEqual(self.deliver(), {'status': 'idle'})
        self.assertEqual(Store(self.cfg['store']).find('antigravity', m1['id'])[0], 'new')
        self.assertEqual(Store(self.cfg['store']).find('antigravity', m2['id'])[0], 'new')

    def test_invalid_pickup_timeout_raises_value_error(self):
        for bad in (-1, True, '30'):
            with self.subTest(bad=bad):
                self.cfg['antigravity']['pickup_timeout_minutes'] = bad
                self.save()
                with self.assertRaises(ValueError):
                    self.deliver()

    def test_reap_skips_mail_already_moved_to_cur_before_ack(self):
        spawned_uuid = '22222222-2222-4222-8222-222222222222'
        self.run.return_value = mock.Mock(
            returncode=0,
            stdout=json.dumps({'response': {'newConversation': {'conversationId': spawned_uuid}}}),
        )
        mail = self.mail(refs=['antigravity-session:new'], project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'notified')
        store = Store(self.cfg['store'])
        orig_find = Store.find
        moved = False

        def find_after_concurrent_read(self_store, agent_name, env_id):
            nonlocal moved
            if not moved and agent_name == 'antigravity' and env_id == mail['id']:
                moved = True
                store.read('antigravity', mail['id'])
            return orig_find(self_store, agent_name, env_id)

        with mock.patch('agent_relay.antigravity_archive.read_annotation',
                        return_value={'archived': True, 'archived_at': 1700000000, 'title': 't'}), \
                mock.patch.object(Store, 'find', find_after_concurrent_read):
            result, lines = self.deliver_printing()
        self.assertEqual(result, {'status': 'idle'})
        self.assertEqual(lines, [])
        self.assertEqual(store.find('antigravity', mail['id'])[0], 'cur')
        self.assertEqual(store.list('commander', ('new',)), [])
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual(receipt['status'], 'notified')

    def test_reap_ack_failure_does_not_send_duplicate_interrupted_reply(self):
        old_time = '2026-12-01T00:00:00Z'
        stalled = self.mail(created_at=old_time)
        folder = self.home / 'app-delivery'
        folder.mkdir()
        (folder / f"{stalled['id']}.json").write_text(
            json.dumps({'status': 'notified', 'notified_at': old_time, 'conversation_id': self.session}),
            encoding='utf-8',
        )
        fresh = self.mail(subject='fresh after failed reap')
        with mock.patch.object(Store, 'ack', side_effect=PermissionError('locked')):
            result, lines = self.deliver_printing()
        self.assertEqual(result['status'], 'notified')
        self.assertEqual(result['id'], fresh['id'])
        self.assertEqual(lines[0]['status'], 'reap_error')
        self.assertEqual(Store(self.cfg['store']).list('commander', ('new',)), [])
        self.assertEqual(Store(self.cfg['store']).find('antigravity', stalled['id'])[0], 'new')

    def test_reap_sync_error_does_not_block_next_delivery_or_heartbeat(self):
        old_time = '2026-12-01T00:00:00Z'
        stalled = self.mail(created_at=old_time)
        folder = self.home / 'app-delivery'
        folder.mkdir()
        (folder / f"{stalled['id']}.json").write_text(
            json.dumps({'status': 'notified', 'notified_at': old_time, 'conversation_id': self.session}),
            encoding='utf-8',
        )
        fresh = self.mail(subject='fresh while reap sync fails')
        buf = io.StringIO()
        with mock.patch.object(antigravity.gitsync, 'pull'), \
                mock.patch.object(antigravity.gitsync, 'sync',
                                  side_effect=[antigravity.gitsync.SyncError('offline'), None]), \
                contextlib.redirect_stdout(buf):
            result = antigravity.deliver_once(self.home, sync=True)
        self.assertEqual(result['status'], 'notified')
        self.assertEqual(result['id'], fresh['id'])
        self.assertEqual(len(result['reaped']), 1)
        self.assertNotIn('heartbeat_error', result)
        events = [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]
        self.assertTrue(any(e.get('status') == 'reap_sync_error' for e in events))
        self.assertTrue(list((Path(self.cfg['store']) / 'hosts').glob('antigravity@*.json')))

    def test_new_conversation_ref_requires_task_and_listed_project(self):
        self.mail(refs=['antigravity-session:new'])
        self.mail(kind='reply', refs=['antigravity-session:new'], project=str(self.repo))
        self.mail(refs=['antigravity-session:new'], project=str(self.home / 'unlisted'))
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()


class ConversationTitleTests(unittest.TestCase):
    """The Desktop sidebar title: `[Relay] <short id> <subject>`."""

    def title(self, subject, mail_id='20261107T192645949Z-c2e317'):
        return antigravity.conversation_title({'id': mail_id, 'subject': subject})

    def test_title_carries_short_id_and_subject(self):
        self.assertEqual(self.title('review the fork credit audit'), '[Relay] c2e317 review the fork credit audit')

    def test_long_subject_is_truncated_with_an_ellipsis_within_the_cap(self):
        title = self.title('word ' * 40)
        subject = title.removeprefix('[Relay] c2e317 ')
        self.assertLessEqual(len(subject), antigravity.TITLE_SUBJECT_MAX)
        self.assertTrue(subject.endswith('\u2026'))

    def test_subject_of_exactly_the_cap_is_kept_whole(self):
        subject = 'a' * antigravity.TITLE_SUBJECT_MAX
        self.assertEqual(self.title(subject), f'[Relay] c2e317 {subject}')

    def test_control_characters_and_whitespace_are_flattened_to_one_line(self):
        title = self.title('line one\r\nline\ttwo\x00\x1b[31m   three')
        self.assertNotRegex(title, r'[\x00-\x1f]')
        self.assertEqual(title, '[Relay] c2e317 line one line two [31m three')

    def test_secret_shaped_subject_is_masked(self):
        title = self.title('deploy with token=sk-abcdefghijklmnopqrstuvwxyz0123456789')
        self.assertNotIn('abcdefghijklmnop', title)
        self.assertIn('[REDACTED]', title)

    def test_missing_or_blank_subject_still_gives_a_title_with_the_id(self):
        self.assertEqual(self.title(''), '[Relay] c2e317')
        self.assertEqual(antigravity.conversation_title({'id': '20261107T192645949Z-c2e317'}), '[Relay] c2e317')

    def test_cjk_subject_survives_and_never_becomes_a_question_mark(self):
        title = self.title('審查艦隊授權稽核')
        self.assertEqual(title, '[Relay] c2e317 審查艦隊授權稽核')
        self.assertNotIn('?', title)

    def test_id_without_a_dash_uses_its_last_six_characters(self):
        self.assertEqual(antigravity.short_id('abcdefghij'), 'efghij')


class RelayOpenedConversationFollowupTests(unittest.TestCase):
    """Follow-ups (stop, clarify, correct) to a conversation this relay itself opened."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.session = '11111111-1111-4111-8111-111111111111'
        self.spawned = '22222222-2222-4222-8222-222222222222'
        self.cfg = {
            'agent': 'antigravity', 'store': str(self.home / 'store'),
            'antigravity': {'conversation_id': self.session, 'repo': str(self.repo),
                            'senders': ['commander'], 'agentapi_argv': [str(self.home / 'app.exe'), 'agentapi']},
        }
        (self.home / 'config.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        self.verify = mock.patch.object(antigravity.signing, 'verify', return_value=None).start()
        self.run = mock.patch.object(antigravity.procs, 'run', return_value=mock.Mock(returncode=0)).start()
        self.addCleanup(mock.patch.stopall)

    def receipt(self, name, **value):
        folder = self.home / 'app-delivery'
        folder.mkdir(exist_ok=True)
        (folder / f'{name}.json').write_text(json.dumps(value), encoding='utf-8')

    def opened(self, conversation_id=None, **kw):
        values = dict(status='notified', mode='new-conversation', conversation_id=conversation_id or self.spawned)
        values.update(kw)
        self.receipt('seed-new', **values)

    def mail(self, **kw):
        values = dict(sender='commander', to='antigravity', kind='reply', subject='stop & title',
                      body='stop editing the worktree', refs=[f'antigravity-session:{self.spawned}'])
        values.update(kw)
        created = values.pop('created_at', None)
        mail = envelope.build(**values)
        if created:
            mail['created_at'] = created
        Store(self.cfg['store']).deliver(mail)
        return mail

    def deliver(self):
        return antigravity.deliver_once(self.home, sync=False)

    def test_followup_to_relay_opened_conversation_uses_send_message(self):
        self.opened()
        mail = self.mail()
        result = self.deliver()
        self.assertEqual(result['status'], 'notified')
        self.assertEqual(result['conversation_id'], self.spawned)
        argv = self.run.call_args.args[0]
        self.assertEqual(argv[2:4], ['send-message', self.spawned])
        self.assertIn(mail['id'], argv[-1])
        self.assertNotIn(mail['subject'], ' '.join(argv))
        self.assertNotIn(mail['body'], ' '.join(argv))
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual((receipt['status'], receipt['conversation_id']), ('notified', self.spawned))
        self.assertNotEqual(receipt.get('mode'), 'new-conversation')
        self.run.assert_called_once()

    def test_followup_accepts_task_kind_and_listed_project_but_not_note_or_result(self):
        self.opened()
        self.mail(kind='note')
        self.mail(kind='result')
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()
        self.mail(kind='task', project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'notified')
        self.assertEqual(self.run.call_args.args[0][2:4], ['send-message', self.spawned])

    def test_conversation_relay_never_opened_is_skipped(self):
        self.opened(conversation_id='33333333-3333-4333-8333-333333333333')
        self.mail()
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_no_receipts_at_all_means_only_bound_session_is_reachable(self):
        self.mail()
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_receipt_that_is_not_a_successful_new_conversation_does_not_authorize(self):
        cases = {
            'failed': dict(status='failed', mode='new-conversation'),
            'refused': dict(status='refused', mode='new-conversation'),
            'attempting': dict(status='attempting', mode='new-conversation'),
            'uncertain': dict(status='uncertain', mode='new-conversation'),
            'notified-but-not-new-conversation': dict(status='notified'),
            'follow-up-receipt': dict(status='notified', mode='follow-up'),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                self.receipt('seed-new', conversation_id=self.spawned, **extra)
                self.mail()
                self.assertEqual(self.deliver()['status'], 'idle')
                self.run.assert_not_called()

    def test_malformed_receipts_and_refs_are_ignored_not_fatal(self):
        self.spawned = 'abcdefab-cdef-4bcd-8fab-cdefabcdefab'  # has letters, so upper() differs
        folder = self.home / 'app-delivery'
        folder.mkdir()
        (folder / 'junk.json').write_text('{not json', encoding='utf-8')
        (folder / 'list.json').write_text('[1, 2]', encoding='utf-8')
        self.opened()
        self.receipt('bad-id', status='notified', mode='new-conversation', conversation_id='not-a-uuid')
        self.receipt('bad-type', status='notified', mode='new-conversation', conversation_id=7)
        self.mail(refs=['antigravity-session:not-a-uuid'])
        self.mail(refs=[f'antigravity-session:{self.spawned.upper()}'])
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_ambiguous_refs_are_skipped(self):
        self.opened()
        self.mail(refs=[f'antigravity-session:{self.spawned}', f'antigravity-session:{self.session}'])
        self.mail(refs=[f'antigravity-session:{self.spawned}', 'antigravity-session:new'], kind='task',
                  project=str(self.repo))
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_unlisted_project_is_still_skipped_for_relay_opened_conversation(self):
        self.opened()
        self.mail(project=str(self.home / 'unlisted'))
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_untrusted_sender_expired_or_dispatch_mail_never_reaches_relay_opened_conversation(self):
        self.opened()
        self.mail(sender='mallory')
        self.mail(created_at='2000-01-01T00:00:00Z')
        self.mail(kind='task', dispatch={'runtime': 'agy', 'repo': str(self.repo), 'mode': 'plan'})
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_not_called()

    def test_bad_signature_is_refused_and_not_delivered_to_relay_opened_conversation(self):
        self.opened()
        mail = self.mail()
        self.verify.return_value = 'bad signature'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.deliver()['status'], 'idle')
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text())
        self.assertEqual(receipt['status'], 'refused')
        self.run.assert_not_called()

    def test_failed_followup_is_recorded_and_not_retried(self):
        self.opened()
        self.mail()
        self.run.return_value = mock.Mock(returncode=1, stderr='endpoint unavailable')
        self.assertEqual(self.deliver()['status'], 'failed')
        self.assertEqual(self.deliver()['status'], 'idle')
        self.run.assert_called_once()

    def test_bound_session_and_new_conversation_behaviour_unchanged(self):
        self.opened()
        self.mail(refs=[f'antigravity-session:{self.session}'])
        self.assertEqual(self.deliver()['status'], 'notified')
        self.assertEqual(self.run.call_args.args[0][2:4], ['send-message', self.session])
        mail = self.mail(kind='task', refs=['antigravity-session:new'], project=str(self.repo))
        self.run.return_value = mock.Mock(returncode=0, stdout=json.dumps(
            {'response': {'newConversation': {'conversationId': self.spawned}}}))
        self.assertEqual(self.deliver()['mode'], 'new-conversation')
        self.assertEqual(self.run.call_args.args[0][2:4],
                         ['new-conversation', f"--title={antigravity.conversation_title(mail)}"])

    def test_end_to_end_open_then_stop_follow_up(self):
        first = self.mail(kind='task', refs=['antigravity-session:new'], project=str(self.repo))
        self.run.return_value = mock.Mock(returncode=0, stdout=json.dumps(
            {'response': {'newConversation': {'conversationId': self.spawned}}}))
        self.assertEqual(self.deliver()['mode'], 'new-conversation')
        stop = self.mail(reply_to=first['id'])
        self.run.return_value = mock.Mock(returncode=0)
        self.assertEqual(self.deliver()['id'], stop['id'])
        self.assertEqual(self.run.call_args.args[0][2:4], ['send-message', self.spawned])


if __name__ == '__main__':
    unittest.main()
