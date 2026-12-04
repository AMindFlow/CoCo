"""Protocol for the pinned DSH headless CLI."""
import json
from pathlib import Path


VERSION = "0.2.2-rc.5"
PROTOCOL_ID = "dsh_headless_" + VERSION
RESOURCE_FAILURES = {"AUTH": "RESOURCE_AUTH", "RATE_LIMIT": "RESOURCE_TRANSIENT"}


def matches(harness, argv):
    return (harness is not None and harness["family"] == "dsh" and harness["version"] == VERSION
            and Path(argv[0]).name == "dsh" and argv[1:4] == ["--profile", "headless", "--json"])


def with_exchange(argv, directory):
    # The pinned headless parser takes directory grants before the task text.
    return [*argv[:4], "--add-dir", str(directory), *argv[4:]]


class Terminal:
    """Read the terminal enum from a complete, single-session DSH stdout stream."""

    def __init__(self):
        self.session_id = None
        self.final = False
        self.valid = True
        self.failure = None

    def observe(self, line):
        if not self.valid:
            return
        try:
            event = json.loads(line) if line.endswith(b"\n") else None
        except (ValueError, RecursionError):
            event = None
        if self.final or not isinstance(event, dict):
            self.valid = False
            return
        kind, session = event.get("type"), event.get("sessionId")
        if self.session_id is None:
            if kind == "session" and isinstance(session, str) and session.strip():
                self.session_id = session
            else:
                self.valid = False
            return
        if kind == "final":
            if session != self.session_id:
                self.valid = False
                return
            self.final = True
            reason = event.get("reason")
            if isinstance(reason, dict) and reason.get("kind") == "error":
                error = reason.get("error")
                code = error.get("code") if isinstance(error, dict) else None
                if isinstance(code, str):
                    self.failure = RESOURCE_FAILURES.get(code)
        elif (kind not in ("status", "text", "thinking", "tool_call", "tool_result")
              or "sessionId" in event and session != self.session_id):
            self.valid = False
