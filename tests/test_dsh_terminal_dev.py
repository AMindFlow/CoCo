"""Bounded stdout fixtures for the pinned DSH terminal protocol."""
import asyncio
import json

import pytest

from controller.dsh_headless import Terminal as DshTerminal, matches as observes_dsh_headless
from controller.runner import drain


SESSION = {"type": "session", "sessionId": "session-fixture"}
FINAL = {"type": "final", "sessionId": "session-fixture", "text": "",
         "reason": {"kind": "error", "error": {"code": "AUTH", "message": "canary-credential"}}}


@pytest.mark.parametrize(("events", "expected"), [
    ([SESSION, FINAL], "RESOURCE_AUTH"),
    ([SESSION, {**FINAL, "reason": {"kind": "error", "error": {"code": "RATE_LIMIT"}}}], "RESOURCE_TRANSIENT"),
    ([SESSION, {**FINAL, "sessionId": "another-session"}], None),
    ([SESSION, {"type": "tool_result", "error": {"code": "AUTH"}}, {"type": "text", "text": "429 AUTH"}], None),
    ([SESSION, {**FINAL, "reason": {"kind": "error", "error": {"code": "OTHER"}}}], None),
    ([SESSION], None),
    ([SESSION, FINAL, {"type": "text", "text": "after terminal"}], None),
])
def test_terminal_classification_reads_stdout_independent_of_log_limit(tmp_path, events, expected):
    path = tmp_path / "stdout.log"
    terminal = DshTerminal()

    async def capture():
        stream = asyncio.StreamReader()
        for event in events:
            stream.feed_data(json.dumps(event).encode() + b"\n")
        stream.feed_eof()
        await drain(stream, path, limit=48, sensitive=(b"canary-credential",), terminal=terminal)

    asyncio.run(capture())
    assert (terminal.failure if terminal.valid else None) == expected
    data = path.read_bytes()
    assert len(data) <= 48
    assert b"canary-credential" not in data


def test_harness_observation_must_match_the_supported_dsh_invocation():
    argv = ["/opt/bin/dsh", "--profile", "headless", "--json", "work"]
    observed = {"family": "dsh", "version": "0.2.2-rc.5"}
    assert observes_dsh_headless(observed, argv)
    assert not observes_dsh_headless({**observed, "version": "0.2.2-rc.4"}, argv)
    assert not observes_dsh_headless({**observed, "family": "codex"}, argv)
    assert not observes_dsh_headless(observed, ["/opt/bin/codex", *argv[1:]])
