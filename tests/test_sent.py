"""Tests for `relay sent`: which of my letters are still unread, unanswered or open (SPEC section 22)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from agent_relay import cli, envelope, sent
from agent_relay.store import Store


class SentTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = Store(self.home / "store")

    def send(self, to: str = "codex", kind: str = "task", sender: str = "commander", **extra) -> str:
        env = envelope.build(sender=sender, to=to, subject="s", body="b", kind=kind, **extra)
        self.store.deliver(env)
        return env["id"]

    def rows(self, **options) -> dict[str, dict]:
        return {row["id"]: row for row in sent.overview(self.store.root, "commander", **options)}

    def test_task_goes_from_unread_to_read_to_answered(self) -> None:
        task = self.send()
        self.send(sender="hermes")  # somebody else's letter
        self.assertEqual({k: v["seen"] for k, v in self.rows().items()}, {task: "unread"})
        self.store.read("codex", task)
        self.assertEqual(self.rows()[task]["seen"], "read")
        self.send(to="commander", sender="codex", kind="result", reply_to=task, result={"status": "failed"})
        self.assertEqual(self.rows(), {})
        self.assertEqual(self.rows(everything=True)[task]["answer_status"], "failed")

    def test_closed_without_an_answer_stays_visible_but_a_note_does_not(self) -> None:
        task, note = self.send(), self.send(kind="note")
        for env_id in (task, note):
            self.store.ack("codex", env_id)
        self.assertEqual({k: v["seen"] for k, v in self.rows().items()}, {task: "closed"})

    def test_only_the_receiver_can_answer(self) -> None:
        task = self.send()
        self.send(to="commander", sender="hermes", kind="result", reply_to=task, result={"status": "ok"})
        self.assertIn(task, self.rows())
        self.send(to="commander", sender="codex", kind="result", reply_to=task, result={"status": "ok"})
        self.send(to="commander", sender="hermes", kind="reply", reply_to=task)
        self.assertNotIn(task, self.rows())  # a later letter from someone else does not hide the real answer

    def test_cancelled_and_old_letters_are_left_out(self) -> None:
        cancelled = self.send()
        folder = self.store.root / "audit" / "cancellations"
        folder.mkdir(parents=True)
        (folder / f"{cancelled}.json").write_text("{}", encoding="utf-8")
        with patch.object(envelope, "new_id", return_value=envelope.new_id(datetime.now(timezone.utc) - timedelta(days=20))):
            old = self.send()
        self.assertEqual(self.rows(), {})
        self.assertEqual(list(self.rows(days=30)), [old])

    def test_command_reports_letters_and_questions_for_me(self) -> None:
        task = self.send()
        self.send(to="commander", sender="codex", kind="question")
        self.store.ack("commander", self.send(to="commander", sender="codex", kind="question"))  # answered: not counted
        (self.home / "config.json").write_text(json.dumps({"agent": "commander", "store": str(self.store.root)}), encoding="utf-8")
        env = {"AGENT_RELAY_HOME": str(self.home), "AGENT_RELAY_STORE": "", "AGENT_RELAY_AGENT": ""}
        outputs = []
        for flags in (["--json"], []):
            out = io.StringIO()
            with patch.dict("os.environ", env), redirect_stdout(out):
                self.assertEqual(cli.main(["sent", "--no-sync", *flags]), 0)
            outputs.append(out.getvalue())
        data = json.loads(outputs[0])
        self.assertEqual((data["questions_for_me"], [r["id"] for r in data["letters"]]), (1, [task]))
        self.assertIn("未讀", outputs[1])


if __name__ == "__main__":
    unittest.main()
