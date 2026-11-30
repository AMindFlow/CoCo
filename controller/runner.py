"""Durable POSIX wrapper. Never owns or writes the Controller database."""
import asyncio
import fcntl
import json
import os
from pathlib import Path
import signal
import sys
import time


def write_json(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        json.dump(value, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


async def drain(stream, path, limit):
    written = 0
    with path.open("wb") as log:
        while chunk := await stream.read(65536):
            take = chunk[:max(0, limit - written)]
            log.write(take)
            written += len(take)


async def run(folder):
    lock = (folder / "launch.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    # A durable receipt means this ticket has already been used, including when
    # the prior wrapper died between registration and creation of the child.
    if (folder / "receipt.json").exists():
        return
    plan = json.loads((folder / "plan.json").read_text())
    if (folder / "cancel").exists():
        write_json(folder / "exit.json", {"exit_code": -15, "failure_class": "CANCELLED_BEFORE_START", "terminal_confirmed": True})
        return
    write_json(folder / "receipt.json", {"attempt_id": plan["attempt_id"], "wrapper_pid": os.getpid(), "registered_at": time.time()})
    env = {**os.environ, "COCO_RESULT_PATH": str(folder / "result.json"), "COCO_CONTEXT_PATH": str(folder / "context.json")}
    try:
        process = await asyncio.create_subprocess_exec(*plan["argv"], cwd=plan["cwd"], env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        write_json(folder / "exit.json", {"exit_code": 127, "failure_class": "START_NOT_CREATED", "error": str(exc), "terminal_confirmed": True})
        return
    write_json(folder / "child.json", {"attempt_id": plan["attempt_id"], "child_pid": process.pid, "started_at": time.time()})
    outcome = {}
    async def supervise():
        deadline = time.monotonic() + plan["wall_seconds"]
        while process.returncode is None:
            write_json(folder / "heartbeat.json", {"at": time.time(), "child_pid": process.pid})
            cancelled = (folder / "cancel").exists()
            timed_out = time.monotonic() >= deadline
            if cancelled or timed_out:
                outcome["failure_class"] = "CANCELLED" if cancelled else "EXECUTION_TIMEOUT"
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(process.wait(), timeout=2)
                except TimeoutError:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()
                return
            await asyncio.sleep(0.2)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    await asyncio.gather(drain(process.stdout, folder / "stdout.log", plan["log_limit"]),
                         drain(process.stderr, folder / "stderr.log", plan["log_limit"]), process.wait(), supervise())
    # Descendants must not outlive an exited parent and keep a second writer alive.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    group_ended = False
    for _ in range(100):
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            group_ended = True
            break
        await asyncio.sleep(0.02)
    write_json(folder / "exit.json", {"exit_code": process.returncode, "terminal_confirmed": group_ended,
                                     "finished_at": time.time(), **outcome})


def main():
    asyncio.run(run(Path(sys.argv[1]).resolve()))


if __name__ == "__main__":
    main()
