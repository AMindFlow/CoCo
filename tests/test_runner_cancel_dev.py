import asyncio
import fcntl
import json
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import unittest

from controller.runner import request_cancel, run, write_json


class RunnerCancellationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.folder = self.home / "spool" / "attempt-1"
        self.effect = self.home / "worker-started"

    def plan(self, command=None):
        self.folder.mkdir(parents=True, exist_ok=True)
        if command is None:
            command = [sys.executable, "-c",
                       "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(self.effect)]
        write_json(self.folder / "plan.json", {
            "attempt_id": self.folder.name, "argv": command, "cwd": str(self.home),
            "wall_seconds": 10, "log_limit": 16,
        })

    def terminal(self):
        return json.loads((self.folder / "exit.json").read_text())

    async def test_absent_spool_yields_terminal_before_a_late_wrapper_arrives(self):
        self.assertFalse(self.folder.exists())
        request_cancel(self.folder, confirm_not_started=True)
        self.assertTrue((self.folder / "cancel").is_file())
        terminal = self.terminal()
        self.assertEqual(terminal["attempt_id"], self.folder.name)
        self.assertEqual(terminal["failure_class"], "CANCELLED_BEFORE_START")
        self.assertEqual(terminal["exit_code"], -signal.SIGTERM)
        self.assertIs(terminal["terminal_confirmed"], True)
        await run(self.folder)
        self.plan()
        await run(self.folder)
        request_cancel(self.folder, confirm_not_started=True)
        self.assertFalse((self.folder / "receipt.json").exists())
        self.assertFalse(self.effect.exists())
        self.assertEqual(self.terminal(), terminal)

    async def test_busy_launch_lock_defers_terminal_confirmation(self):
        self.folder.mkdir(parents=True)
        with (self.folder / "launch.lock").open("a") as existing:
            fcntl.flock(existing, fcntl.LOCK_EX)
            request_cancel(self.folder, confirm_not_started=True)
            self.assertTrue((self.folder / "cancel").is_file())
            self.assertFalse((self.folder / "exit.json").exists())
        request_cancel(self.folder, confirm_not_started=True)
        self.assertIs(self.terminal()["terminal_confirmed"], True)

    async def test_lost_wrapper_without_exit_stays_unknown(self):
        self.plan()
        write_json(self.folder / "receipt.json", {"attempt_id": self.folder.name, "wrapper_pid": 123})
        request_cancel(self.folder, confirm_not_started=True)
        self.assertFalse((self.folder / "exit.json").exists())
        await run(self.folder)
        self.assertFalse((self.folder / "exit.json").exists())
        self.assertFalse(self.effect.exists())

    async def test_child_trace_blocks_synthetic_terminal_even_when_registration_is_missing(self):
        self.plan()
        write_json(self.folder / "child.json", {"attempt_id": self.folder.name, "child_pid": 123})
        request_cancel(self.folder, confirm_not_started=True)
        self.assertTrue((self.folder / "cancel").is_file())
        self.assertFalse((self.folder / "exit.json").exists())

    async def test_cancellation_without_controller_proof_stops_delayed_wrapper_without_terminal(self):
        request_cancel(self.folder)
        self.plan()
        await run(self.folder)
        self.assertTrue((self.folder / "cancel").is_file())
        self.assertFalse((self.folder / "exit.json").exists())
        self.assertFalse(self.effect.exists())

    async def test_running_child_gets_real_cancellation_receipt(self):
        self.plan([sys.executable, "-c", "import time; time.sleep(20)"])
        wrapper = asyncio.create_task(run(self.folder))
        try:
            async with asyncio.timeout(5):
                while not (self.folder / "child.json").exists():
                    await asyncio.sleep(0.01)
            request_cancel(self.folder, confirm_not_started=True)
            self.assertFalse((self.folder / "exit.json").exists())
            await asyncio.wait_for(wrapper, timeout=5)
            self.assertEqual(self.terminal()["failure_class"], "CANCELLED")
            self.assertIs(self.terminal()["terminal_confirmed"], True)
        finally:
            if not wrapper.done():
                request_cancel(self.folder)
                await asyncio.wait_for(wrapper, timeout=5)


if __name__ == "__main__":
    unittest.main()
