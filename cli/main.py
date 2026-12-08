"""deliveryctl: JSON command interface to the one local authority."""
import argparse
import asyncio
import errno
import fcntl
import json
import os
from pathlib import Path
from shlex import quote
import socket
import stat
import subprocess
import sys
import time
import uuid

from adapters.wakeup_harnesses import _local_remote
from controller.command_contracts import enrich_input_invalid
from controller.daemon import default_home
from controller.errors import DeliveryError
from controller.home_security import ensure_private_home
from .client import request


COMMAND_HELP = """\
Setup & Ops
  daemon.start, daemon.health, daemon.stop, command.list, command.contract, doctor
  deliveryctl daemon.start
  deliveryctl command.list --payload '{"category":"project"}'
  deliveryctl command.contract --payload '{"command":"project.register"}'

Project & Plan
  project.register, baseline.confirm, plan.commit, run.start, project.status, project.brief
  deliveryctl project.register --payload '{"scope_id":"demo","request_id":"register-demo","expected_absent":true,"repository_id":"local-demo","name":"Demo","target_branch":"main","workspace":"."}'
  deliveryctl project.status --payload '{"scope_id":"demo"}'

Resources & Execution
  resources.bootstrap_local, resources.diagnose, harness.probe, task.dispatch, project.wait
  wave.acquire, lease.release, lease.renew, wave.collect_and_verify, wave.start, wave.status
  deliveryctl resources.bootstrap_local --payload '{"scope_id":"authority","request_id":"bootstrap-local"}'
  deliveryctl resources.diagnose --payload '{"scope_id":"authority","role":"develop"}'

Verification & Release
  verification.local, candidate.evaluate
  deliveryctl command.contract --payload '{"command":"verification.local"}'
  deliveryctl project.brief --payload '{"scope_id":"demo"}'
"""


def _daemon_unavailable(home):
    return DeliveryError(
        "IO_ERROR",
        f"Cannot connect to the daemon endpoint at {home / 'delivery.sock'}. "
        f"Start it with deliveryd --home {quote(str(home))} or "
        f"deliveryctl --home {quote(str(home))} daemon.start.",
    )


def _daemon_lock_held(home):
    lock = Path(home) / "daemon.lock"
    try:
        stream = lock.open("r")
    except FileNotFoundError:
        return False
    with stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(stream, fcntl.LOCK_UN)
        return False


def _validate_stop_payload(payload):
    if not isinstance(payload, dict):
        raise DeliveryError("INPUT_INVALID", "Payload must be an object")
    if payload.keys() - {"scope_id", "cancel_running"}:
        raise DeliveryError("INPUT_INVALID", "Unexpected daemon.stop input")
    if "scope_id" in payload:
        scope = payload["scope_id"]
        if not isinstance(scope, str) or not scope.strip():
            raise DeliveryError("INPUT_INVALID", "Explicit scope_id must be 'authority'")
        if scope != "authority":
            raise DeliveryError("PERMISSION_REQUIRED", "Stopping the daemon requires authority scope")
    if "cancel_running" in payload and type(payload["cancel_running"]) is not bool:
        raise DeliveryError("INPUT_INVALID", "cancel_running must be a boolean")


def _codex_remote():
    if remote := os.environ.get("CODEX_REMOTE", "").strip():
        return remote if _local_remote(remote) else None
    raw_home = os.environ.get("CODEX_HOME", "").strip()
    try:
        if raw_home:
            if "\0" in raw_home:
                return None
            raw_path = Path(raw_home).expanduser()
            if ".." in raw_path.parts:
                return None
            home = raw_path.resolve()
        else:
            home = (Path.home() / ".codex").resolve()
        uid = os.geteuid()
        sock_dir = home / "app-server-control"
        sock = sock_dir / "app-server-control.sock"
        dir_st = os.lstat(sock_dir)
        if not stat.S_ISDIR(dir_st.st_mode) or dir_st.st_uid != uid:
            return None
        sock_lst = os.lstat(sock)
        if sock_lst.st_uid != uid:
            return None
        target_st = os.stat(sock)
        if not stat.S_ISSOCK(target_st.st_mode) or target_st.st_uid != uid:
            return None
        resolved_sock = sock.resolve()
        candidate = f"unix://{resolved_sock}"
        if not _local_remote(candidate):
            return None
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as probe:
            if probe.connect_ex(str(resolved_sock)) not in {0, errno.EPROTOTYPE}:
                return None
        return candidate
    except (OSError, ValueError):
        return None


def _resolve_wakeup_callback(callback):
    harness = callback.get("harness")
    session_auto = callback.get("session_id") == "auto"
    variable = ("ANTIGRAVITY_CONVERSATION_ID" if harness == "agy" else
                "CODEX_THREAD_ID" if harness == "codex" else None)
    fields = ("session_id", "conversation_id") if harness == "agy" else ("session_id",)
    for field in fields:
        if callback.get(field) == "auto":
            session_id = os.environ.get(variable, "").strip() if variable else ""
            if not session_id:
                raise DeliveryError("INPUT_INVALID", "No calling session ID is available for this wakeup harness",
                                    details={"field_path": f"/callback/{field}"})
            callback[field] = session_id
    if harness == "codex":
        remote_auto = callback.get("remote") == "auto"
        if remote_auto or (session_auto and "remote" not in callback):
            if remote := _codex_remote():
                callback["remote"] = remote
            elif remote_auto:
                raise DeliveryError("INPUT_INVALID", "No Codex control endpoint is available",
                                    details={"field_path": "/callback/remote"})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     epilog=COMMAND_HELP)
    parser.add_argument("--home", type=Path, default=default_home())
    parser.add_argument("--json", action="store_true", help="JSON output (also the default)")
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Emit single-line compact JSON (and default compact=true for project.brief)",
    )
    parser.add_argument("command", help="domain.action or domain action")
    parser.add_argument("action", nargs="?")
    parser.add_argument("--payload", default="{}", help="JSON object; use @path for a UTF-8 JSON file")
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--to", type=int, default=1)
    migration = parser.add_mutually_exclusive_group()
    migration.add_argument("--dry-run", action="store_true")
    migration.add_argument("--apply", action="store_true")
    parser.add_argument("--expected-source-digest")
    parser.add_argument("--request-id")
    args = parser.parse_args()
    command = args.command + ("." + args.action.replace("-", "_") if args.action else "")
    payload = {}
    try:
        if command == "daemon.start":
            ensure_private_home(args.home)
            try:
                result = asyncio.run(request("daemon.health", {"scope_id": "authority"}, home=args.home))
            except (FileNotFoundError, ConnectionRefusedError):
                argv = [sys.executable, "-m", "controller.daemon", "--home", str(args.home)]
                if args.resources:
                    argv.extend(["--resources", str(args.resources)])
                with (args.home / "daemon.log").open("ab") as log:
                    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
                for _ in range(100):
                    if process.poll() is not None:
                        raise DeliveryError("DAEMON_START_FAILED", "See daemon.log")
                    try:
                        result = asyncio.run(request("daemon.health", {"scope_id": "authority"}, home=args.home))
                        break
                    except (FileNotFoundError, ConnectionRefusedError):
                        time.sleep(0.05)
                else:
                    raise DeliveryError("DAEMON_START_UNKNOWN", "Daemon readiness unknown; inspect daemon.log before retrying")
        elif command == "daemon.stop":
            raw = Path(args.payload[1:]).read_text() if args.payload.startswith("@") else args.payload
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise DeliveryError("INPUT_INVALID", "Payload must be an object")
            sock = args.home / "delivery.sock"
            if not sock.exists() and not _daemon_lock_held(args.home):
                _validate_stop_payload(payload)
                result = {"stopped": True, "already_stopped": True}
            elif not sock.exists():
                raise _daemon_unavailable(args.home)
            else:
                try:
                    result = asyncio.run(request("daemon.stop", payload, home=args.home))
                except (FileNotFoundError, ConnectionRefusedError):
                    if _daemon_lock_held(args.home):
                        raise _daemon_unavailable(args.home) from None
                    _validate_stop_payload(payload)
                    result = {"stopped": True, "already_stopped": True}
                else:
                    if result.get("already_stopped") is False:
                        deadline = time.monotonic() + 5.0
                        while time.monotonic() < deadline:
                            if not sock.exists() and not _daemon_lock_held(args.home):
                                break
                            time.sleep(0.025)
                        else:
                            raise DeliveryError(
                                "DAEMON_STOP_TIMEOUT",
                                "Daemon did not release socket and lock within 5 seconds",
                            )
        else:
            raw = Path(args.payload[1:]).read_text() if args.payload.startswith("@") else args.payload
            payload = json.loads(raw)
            if args.compact and command == "project.brief" and isinstance(payload, dict) and "compact" not in payload:
                payload["compact"] = True
            if isinstance(payload, dict) and command in {"wave.start", "wave.advance"}:
                callback = payload.get("callback")
                if isinstance(callback, dict):
                    _resolve_wakeup_callback(callback)
            if command == "doctor" and isinstance(payload, dict):
                payload.setdefault("scope_id", "authority")
                if args.request_id:
                    payload.setdefault("request_id", args.request_id)
            if command.startswith("resources."):
                payload.setdefault("scope_id", "authority")
                if args.source:
                    payload["source"] = str(args.source)
                if command == "resources.migrate":
                    if not (args.dry_run or args.apply):
                        raise DeliveryError("INPUT_INVALID", "Migration requires --dry-run or --apply")
                    command = "resources.migrate_plan" if args.dry_run else command
                    payload["to"] = args.to
                    if args.apply:
                        if not args.expected_source_digest:
                            raise DeliveryError("INPUT_INVALID", "Migration apply requires --expected-source-digest")
                        payload.update(expected_source_digest=args.expected_source_digest, request_id=args.request_id or str(uuid.uuid4()))
            if command == "database.inspect_schema":
                from controller.storage import inspect_database
                if payload not in ({}, {"scope_id": "authority"}):
                    raise DeliveryError("INPUT_INVALID", "The database inspection uses the local authority database")
                result = inspect_database(args.home)
            else:
                if not (args.home / "delivery.sock").exists():
                    raise _daemon_unavailable(args.home)
                try:
                    result = asyncio.run(request(command, payload, home=args.home))
                except (FileNotFoundError, ConnectionRefusedError):
                    raise _daemon_unavailable(args.home) from None
        if args.compact:
            print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (DeliveryError, OSError, ValueError) as exc:
        if isinstance(exc, DeliveryError) and exc.code == "INPUT_INVALID":
            enrich_input_invalid(exc, command, payload if isinstance(payload, dict) else {})
        fields = getattr(exc, "details", {})
        error = {"code": getattr(exc, "code", "IO_ERROR"), "message": str(exc), **fields}
        print(json.dumps({"error": error}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
