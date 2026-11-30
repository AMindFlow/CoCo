"""Durable POSIX wrapper. Never owns or writes the Controller database."""
import asyncio
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import sys
import time


def _sync_dir(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_json(path, value, *, sync_directory=False):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        json.dump(value, file, ensure_ascii=False, separators=(",", ":"))
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
    if sync_directory:
        _sync_dir(path.parent)


@contextmanager
def _launch_lock(folder):
    with (folder / "launch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _sync_spool(folder):
    # Cancellation can create both the attempt directory and its spool parent.
    for directory in (folder, folder.parent, folder.parent.parent):
        _sync_dir(directory)


def request_cancel(folder, *, confirm_not_started=False):
    """Persist cancellation and record an unstarted exit only with launch exclusion."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = folder / "cancel"
    try:
        with marker.open("xb") as file:
            os.fsync(file.fileno())
    except FileExistsError:
        pass
    else:
        _sync_spool(folder)

    if not confirm_not_started:
        return
    with _launch_lock(folder) as acquired:
        if not acquired:
            return
        # Any registration or execution trace makes a synthetic exit unsafe.
        if any((folder / name).exists() for name in (
            "receipt.json", "child.json", "child.tmp", "heartbeat.json",
            "stdout.log", "stderr.log", "result.json", "exit.json",
        )):
            return
        # A prior daemon may have stopped after creating the marker.
        with marker.open("rb") as file:
            os.fsync(file.fileno())
        _sync_spool(folder)
        write_json(folder / "exit.json", {
            "attempt_id": folder.name, "exit_code": -signal.SIGTERM,
            "failure_class": "CANCELLED_BEFORE_START", "terminal_confirmed": True,
            "finished_at": time.time(),
        }, sync_directory=True)


async def drain(stream, path, limit):
    written = 0
    with path.open("wb") as log:
        while chunk := await stream.read(65536):
            take = chunk[:max(0, limit - written)]
            log.write(take)
            written += len(take)


async def run(folder):
    with _launch_lock(folder) as acquired:
        if acquired:
            await _run_locked(folder)


async def _run_locked(folder):
    # A durable receipt means this ticket has already been used, including when
    # the prior wrapper died between registration and creation of the child.
    if any((folder / name).exists() for name in ("receipt.json", "cancel", "exit.json")):
        return
    plan = json.loads((folder / "plan.json").read_text())
    argv = plan["argv"]
    if plan.get("context_ref"):
        try:
            raw_context = (folder / "context.json").read_bytes()
            if sha256(raw_context).hexdigest() != plan["context_ref"]:
                raise ValueError("Task context differs from the approved launch plan")
            if marker := plan.get("context_placeholder"):
                argv = [raw_context.decode("utf-8") if arg == marker else arg for arg in argv]
        except (OSError, ValueError) as exc:
            write_json(folder / "exit.json", {"exit_code": 1, "failure_class": "CONTEXT_INPUT_INVALID",
                "error": str(exc), "terminal_confirmed": True}, sync_directory=True)
            return
    write_json(folder / "receipt.json", {"attempt_id": plan["attempt_id"], "wrapper_pid": os.getpid(),
                                         "registered_at": time.time()}, sync_directory=True)
    env = {**os.environ, "COCO_RESULT_PATH": str(folder / "result.json"), "COCO_CONTEXT_PATH": str(folder / "context.json")}
    try:
        process = await asyncio.create_subprocess_exec(*argv, cwd=plan["cwd"], env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
    except OSError as exc:
        write_json(folder / "exit.json", {"exit_code": 127, "failure_class": "START_NOT_CREATED",
                                           "error": str(exc), "terminal_confirmed": True}, sync_directory=True)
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
                                     "finished_at": time.time(), **outcome}, sync_directory=True)


def main():
    asyncio.run(run(Path(sys.argv[1]).resolve()))


if __name__ == "__main__":
    main()
