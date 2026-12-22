import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from agent_relay import antigravity_archive as archive, cli, envelope, signing
from agent_relay.store import Store


class CancelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = Store(self.home / "store")
        env = patch.dict(os.environ, AGENT_RELAY_HOME=tmp.name, AGENT_RELAY_STORE=str(self.store.root),
                         AGENT_RELAY_AGENT="commander", ANTIGRAVITY_GEMINI_DIR=tmp.name,
                         AGENT_RELAY_ANTIGRAVITY_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        (self.home / "config.json").write_text(json.dumps({"antigravity": {"repos": [tmp.name]}}))
        self.old = envelope.build(sender="commander", to="antigravity", project=tmp.name,
                                  kind="task", subject="測試", body="a\nb", model="test-1",
                                  refs=["antigravity-session:new", "ref"])
        self.id = self.old["id"]
        self.store.deliver(self.old)
        self.log = archive.sidecar_log()
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.cid = "12345678-1234-4123-8123-123456789abc"
        self.log.write_text(json.dumps(dict(id=self.id, mode="new-conversation",
                                            status="notified", conversation_id=self.cid)))
        fake = patch.object(archive, "archive")
        self.archive = fake.start()
        self.addCleanup(fake.stop)

    def invoke(self, cmd, *options, mail=None, error=None):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            rc = cli.main([cmd, mail or self.id, *options, "--no-sync", "--json"])
        if error:
            self.assertNotEqual(rc, 0)
            self.assertIn(error, err.getvalue())
        else:
            self.assertEqual(rc, 0, err.getvalue())
            return json.loads(out.getvalue())

    def record(self):
        return json.loads((self.store.root / "audit" / "cancellations" / (self.id + ".json")).read_text("utf-8"))

    def test_cancel(self):
        self.invoke("cancel", "--reason", "換人")
        self.assertEqual(self.store.list("antigravity"), [])
        self.assertEqual(self.store.list("antigravity", ("done",)), [("done", self.old)])
        self.assertEqual(self.record()["reason"], "換人")
        for cmd in ("cancel", "resend"):
            self.invoke(cmd, error="already closed")
        self.archive.assert_called_once_with(self.cid)

    def test_resend(self):
        self.store.read("antigravity", self.id)
        reply = self.invoke("resend")
        self.archive.assert_called_once_with(self.cid)
        [(state, new)] = self.store.list("antigravity")
        self.assertEqual(state, "new")
        self.assertNotEqual(self.id, new["id"])
        for field in ("to", "kind", "project", "subject", "body", "model"):
            self.assertEqual(new[field], self.old[field])
        self.assertEqual(new["refs"], self.old["refs"] + ["resend-of:" + self.id])
        self.assertEqual(self.store.find("antigravity", self.id)[0], "done")
        self.assertEqual(self.record(), reply)
        self.assertEqual(reply["replacement"], new["id"])
        self.assertEqual(reply["reason"], f"已由 {new['id']} 重寄")

    def test_override_before_pickup(self):
        self.log.unlink()
        self.invoke("resend", "--to", "codex", "--model", "other")
        self.assertEqual(self.store.list("codex")[0][1]["model"], "other")
        self.archive.assert_not_called()

    def test_missing(self):
        for cmd in ("cancel", "resend"):
            self.invoke(cmd, mail="missing", error="not found")
        self.archive.assert_not_called()

    def test_failure_keeps_original(self):
        self.invoke("resend", "--model", "bad model", error="invalid model")
        self.archive.assert_not_called()
        self.archive.side_effect = archive.ArchiveError("offline")
        self.invoke("resend", error="offline")
        self.assertEqual(self.store.list("antigravity"), [("new", self.old)])

    def test_delivery_failure(self):
        with patch.object(Store, "deliver", side_effect=OSError("disk full")):
            self.invoke("resend", error="disk full")
        self.assertEqual(self.store.list("antigravity"), [("new", self.old)])
        self.assertFalse(list(self.store.root.glob("audit/cancellations/*.json")))

    def test_unsigned_mail_cannot_gain_signature(self):
        key = signing.default_key(self.home, "commander")
        key.parent.mkdir()
        key.touch()
        Path(str(key) + ".pub").write_text("ssh-ed25519 placeholder")
        self.invoke("resend", error="cannot verify original message")
        self.archive.assert_not_called()
        self.assertEqual(self.store.list("antigravity"), [("new", self.old)])
