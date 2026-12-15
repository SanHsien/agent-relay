"""A letter's requested model: carried in the letter, passed to a NEW conversation only,
and recorded in the delivery receipt (the receipt is the source of truth, not Antigravity)."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent_relay import antigravity, cli, envelope
from agent_relay.store import Store

SESSION = '11111111-1111-4111-8111-111111111111'


class SendCarriesModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = root / 'store'
        env = {k: v for k, v in os.environ.items() if k != 'CLAUDE_CODE_SESSION_ID'}
        env.update(AGENT_RELAY_HOME=str(root / 'home'), AGENT_RELAY_STORE=str(self.store),
                   AGENT_RELAY_AGENT='commander')
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def send(self, *extra):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return cli.main(['send', '--to', 'antigravity', '--subject', 's', '--body', 'b',
                             '--no-sync', '--json', *extra])

    def stored(self):
        return Store(str(self.store)).list('antigravity')

    def test_model_flag_reaches_the_letter_without_a_dispatch_spec(self):
        self.assertEqual(self.send('--model', 'gemini-4-carbon-high'), 0)
        ((_, mail),) = self.stored()
        self.assertEqual(mail['model'], 'gemini-4-carbon-high')
        self.assertNotIn('dispatch', mail)

    def test_no_model_flag_means_no_field(self):
        self.assertEqual(self.send(), 0)
        ((_, mail),) = self.stored()
        self.assertNotIn('model', mail)

    def test_malformed_model_is_refused_and_writes_nothing(self):
        with self.assertRaises(SystemExit):
            self.send('--model', 'bad model;rm')
        self.assertEqual(self.stored(), [])

    def test_envelope_rejects_wrong_typed_or_empty_model(self):
        env = envelope.build(sender='commander', to='antigravity', subject='s', body='b')
        for bad in ('', ' ', 7, ['pro'], 'a\nb'):
            env['model'] = bad
            with self.assertRaises(envelope.EnvelopeError, msg=repr(bad)):
                envelope.validate(env)


class SidecarModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.cfg = {
            'agent': 'antigravity', 'store': str(self.home / 'store'),
            'antigravity': {'conversation_id': SESSION, 'repo': str(self.repo),
                            'senders': ['commander'], 'agentapi_argv': [str(self.home / 'app.exe'), 'agentapi']},
        }
        (self.home / 'config.json').write_text(json.dumps(self.cfg), encoding='utf-8')
        mock.patch.object(antigravity.signing, 'verify', return_value=None).start()
        self.run = mock.patch.object(antigravity.procs, 'run', return_value=mock.Mock(returncode=0)).start()
        self.addCleanup(mock.patch.stopall)

    def deliver_mail(self, model, new=True):
        refs = ['antigravity-session:new'] if new else [f'antigravity-session:{SESSION}']
        mail = envelope.build(sender='commander', to='antigravity', kind='task', subject='t', body='b',
                              refs=refs, project=str(self.repo))
        if model is not None:
            mail['model'] = model  # set directly: the sidecar must cope with a hand-edited letter too
        Store(self.cfg['store']).deliver(mail)
        result = antigravity.deliver_once(self.home, sync=False)
        receipt = json.loads((self.home / 'app-delivery' / f"{mail['id']}.json").read_text(encoding='utf-8'))
        return result, receipt, self.run.call_args.args[0]

    def test_new_conversation_with_valid_model_passes_it_and_records_it(self):
        result, receipt, argv = self.deliver_mail('gemini-4-carbon-high')
        self.assertEqual(result['status'], 'notified')
        self.assertIn('--model=gemini-4-carbon-high', argv)
        self.assertEqual(argv[2], 'new-conversation')
        self.assertEqual(receipt['model'], 'gemini-4-carbon-high')
        self.assertIs(receipt['model_applied'], True)

    def test_new_conversation_without_model_passes_none_and_records_null(self):
        _, receipt, argv = self.deliver_mail(None)
        self.assertFalse([a for a in argv if a.startswith('--model')])
        self.assertIsNone(receipt['model'])
        self.assertNotIn('model_applied', receipt)

    def test_invalid_model_is_not_passed_and_is_visible_in_the_receipt(self):
        for bad in ('bad model', '--evil', 'x' * 80, 'a;b'):
            with self.subTest(bad=bad):
                self.run.reset_mock()
                result, receipt, argv = self.deliver_mail(bad)
                self.assertEqual(result['status'], 'notified')  # delivery is not failed by a bad model
                self.assertFalse([a for a in argv if a.startswith('--model')], argv)
                self.assertIs(receipt['model_applied'], False)
                self.assertIn('validation', receipt['model_note'])
                self.assertIsNotNone(receipt['model'])

    def test_existing_conversation_never_gets_a_model_arg(self):
        _, receipt, argv = self.deliver_mail('gemini-4-carbon-high', new=False)
        self.assertEqual(argv[2:4], ['send-message', SESSION])
        self.assertFalse([a for a in argv if a.startswith('--model')])
        self.assertEqual(receipt['model'], 'gemini-4-carbon-high')
        self.assertIs(receipt['model_applied'], False)
        self.assertIn('new conversation', receipt['model_note'])


if __name__ == '__main__':
    unittest.main()
