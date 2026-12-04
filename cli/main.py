"""deliveryctl: JSON command interface to the one local authority."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from controller.daemon import default_home
from controller.errors import DeliveryError
from controller.home_security import ensure_private_home
from .client import request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=default_home())
    parser.add_argument("--json", action="store_true", help="JSON output (also the default)")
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
        else:
            raw = Path(args.payload[1:]).read_text() if args.payload.startswith("@") else args.payload
            payload = json.loads(raw)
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
                result = asyncio.run(request(command, payload, home=args.home))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (DeliveryError, OSError, ValueError) as exc:
        fields = getattr(exc, "details", {})
        error = {"code": getattr(exc, "code", "IO_ERROR"), "message": str(exc), **fields}
        print(json.dumps({"error": error}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
