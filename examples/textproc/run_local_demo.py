"""Run a scratch Tier 1 textproc delivery with scripted outputs or Codex."""

import argparse
import asyncio
from importlib.util import find_spec
from itertools import count
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp

from controller.core import Caller, Controller
from controller.errors import DeliveryError
from controller.workspaces import prepare_workspace


SCOPE = "textproc"
SUITE = '''from textproc import normalize_whitespace


def test_empty():
    assert normalize_whitespace("") == ""


def test_mixed_whitespace():
    assert normalize_whitespace(" a\\t b\\n c ") == "a b c"


def test_unicode_whitespace():
    assert normalize_whitespace("你好\\u00a0世界") == "你好 世界"
'''
IMPLEMENTATION = '''def normalize_whitespace(text: str) -> str:
    return " ".join(text.split())
'''


def git_argv(workspace, *args):
    return ["git", "-C", str(workspace), "-c", "user.name=CoCo Textproc Demo",
            "-c", "user.email=textproc@example.invalid", "-c", "commit.gpgsign=false",
            "-c", f"core.hooksPath={os.devnull}", *args]


def git_env():
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")} | {
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
    }


def git(workspace, *args):
    return subprocess.run(git_argv(workspace, *args), env=git_env(), check=True,
                          capture_output=True, text=True, timeout=10).stdout.strip()


def task(task_id, role, kind, goal, owned_paths, **fields):
    return {"task_id": task_id, "role": role, "kind": kind, "goal": goal, "owned_paths": owned_paths,
            "dependencies": [], "deliver_to": "local", **fields}


def reserve(call, task_id, invocation):
    record = call("task.get", task_id=task_id)
    candidates = call("resources.candidates", role=record["role"], task_id=task_id, config_groups=["demo"])
    option, *_ = candidates["candidates"]
    fields = {"task_id": task_id, "expected_revision": record["task_revision"]}
    chain = call("subagent.plan_chain", write=True, **fields, config_groups=["demo"],
                 ordered_option_ids=[option["option_id"]], selection_reason="Run the selected demo worker.")
    return call("subagent.reserve", write=True, **fields, chain_id=chain["chain_id"], invocation=invocation,
                requested_model=option["entry"]["model"], requested_effort=option["entry"]["effort"])


def launch_fields(attempt):
    return {"attempt_id": attempt["attempt_id"], "expected_revision": attempt["revision"],
            "ticket": attempt["ticket"], "plan_digest": attempt["plan_digest"]}


def scripted_output(call, task_id, path, content, extra_outputs=()):
    attempt = reserve(call, task_id, {"mode": "native", "tool": "local_demo", "arguments": {},
                                      "harness_family": "textproc-demo"})
    started = call("subagent.begin", write=True, **launch_fields(attempt))
    record = call("task.get", task_id=task_id)
    workspace = Path(record["workspace"])
    destination = workspace / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    git(workspace, "add", "--", path)
    argv = git_argv(workspace, "commit", "-m", f"Produce scripted {task_id} output")
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=git_env()) as process:
        call("subagent.bind", write=True, attempt_id=started["attempt_id"], expected_revision=started["revision"],
             handle=f"pid:{process.pid}")
        _, stderr = process.communicate(timeout=10)
        if process.returncode:
            raise RuntimeError(stderr.decode("utf-8", errors="replace"))
    commit = git(workspace, "rev-parse", "HEAD")
    call("task.submit_result", write=True, attempt_id=attempt["attempt_id"], expected_revision=record["task_revision"],
         execution_ended=True, exit_code=0, manifest={
             "schema_version": 1, "project_id": SCOPE, "task_id": task_id, "task_revision": record["task_revision"],
             "task_brief_digest": record["brief_digest"], "attempt_id": attempt["attempt_id"],
             "authority_epoch": attempt["epoch"], "outcome": "OUTPUT_READY",
             "outputs": [{"kind": "git_commit", "ref": commit}, *extra_outputs],
         })
    return commit, attempt["attempt_id"]


async def live_verify(home, resources, call, test_commit, next_request):
    from cli.client import request

    log = home / "daemon.log"
    with log.open("wb") as output:
        daemon = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "controller.daemon", "--home", str(home), "--resources", str(resources),
            stdout=output, stderr=output,
        )
    token = None
    try:
        async with asyncio.timeout(10):
            while not (home / "delivery.sock").exists():
                if daemon.returncode is not None:
                    raise RuntimeError(f"deliveryd exited. See {log}")
                await asyncio.sleep(0.1)
        bindings = json.loads((home / "connections.json").read_text(encoding="utf-8"))
        token = next(key for key, binding in bindings.items() if binding["role"] == "operator")
        # Reserve through the Controller so the built-in adapter selects its argv.
        attempt = reserve(call, "impl", {"mode": "cli", "adapter": "codex_exec"})

        async def send(command, **fields):
            return await request(command, {"scope_id": SCOPE, "request_id": next_request(), **fields},
                                 home=home, token=token)

        await send("subagent.start", **launch_fields(attempt))
        async with asyncio.timeout(310):
            while True:
                status = await send("subagent.status", attempt_id=attempt["attempt_id"])
                if status["state"] in {"SUCCEEDED", "FAILED", "CANCELLED", "LOST", "SUSPECT", "WAITING_INPUT"}:
                    if status["state"] != "SUCCEEDED" or status.get("terminal_confirmed") is not True:
                        raise RuntimeError(f"Codex attempt {attempt['attempt_id']} ended at {status['state']}. See {log}")
                    break
                await asyncio.sleep(0.5)
        develop = call("task.get", task_id="impl")
        result = await send("verification.local", test_task_id="test", develop_task_id="impl",
                            expected_test_commit=test_commit, expected_develop_commit=develop["verified_git_commits"][-1],
                            wall_seconds=30)
        return result["result"]
    finally:
        if daemon.returncode is None:
            try:
                if token is not None:
                    await asyncio.wait_for(request("daemon.stop", {"cancel_running": True}, home=home, token=token), 5)
                    await asyncio.wait_for(daemon.wait(), 5)
            finally:
                if daemon.returncode is None:
                    daemon.terminate()
                    await daemon.wait()


def run(args):
    root = Path(mkdtemp(prefix="coco-textproc-")).resolve()
    print(f"Demo workspace and evidence: {root}", file=sys.stderr, flush=True)
    workspace, home = root / "repo", root / "state"
    workspace.mkdir()
    kit = Path(__file__).resolve().parent
    shutil.copy(kit / "pyproject.toml", workspace)
    shutil.copytree(kit / "textproc", workspace / "textproc", ignore=shutil.ignore_patterns("__pycache__"))
    git(workspace, "init", "--initial-branch=main")
    git(workspace, "add", "pyproject.toml", "textproc/__init__.py")
    git(workspace, "commit", "-m", "Create textproc scaffold")
    base = git(workspace, "rev-parse", "HEAD")
    resources = root / "resources.json"
    native = {"harness": "native", "model": "scripted-demo", "effort": "high"}
    develop = {"harness": "codex_exec", "model": args.model, "effort": "medium"} if args.codex else native
    resources.write_text(json.dumps({"demo": {"maxConcurrent": 1, "pool": {"test": [native], "develop": [develop]}}}),
                         encoding="utf-8")
    core = Controller(home, resources)
    operator = Caller("textproc-demo", "operator")
    request_ids = count(1)

    def next_request():
        return f"demo-{next(request_ids)}"

    def call(command, *, write=False, scope=SCOPE, **fields):
        payload = {"scope_id": scope, **fields}
        if write:
            payload["request_id"] = next_request()
        response = core.execute(command, payload, operator)
        return response["result"] if write else response

    try:
        call("project.register", write=True, expected_absent=True, workspace=str(workspace),
             name="Textproc demo", repository_id="local-textproc", target_branch="main")
        baseline = call("baseline.confirm", write=True, expected_revision=0,
                        baseline={"requirements": ["Collapse whitespace runs into one ASCII space and trim edges."]},
                        raw_message="Approve the bundled demo baseline.", actor_id=operator.identity)
        call("plan.commit", write=True, expected_revision=0, baseline_ref=baseline["baseline_ref"], tasks=[
            task("test", "test", "verification", "Author the whitespace normalization tests.", ["tests"]),
            task("impl", "develop", "change", "Implement normalize_whitespace according to the reviewed Oracle. "
                 "Only edit textproc/__init__.py.", ["textproc"], **({"max_execution_wall_seconds": 300} if args.codex else {})),
            task("summary", "test", "analysis", "Summarize local delivery evidence.", [], dependencies=["impl"]),
            task("remote", "test", "analysis", "Consume remote delivery evidence.", [], dependencies=["impl"], deliver_to="pr"),
        ])
        call("run.start", write=True, expected_revision=0)
        for harness in {native["harness"], develop["harness"]}:
            call("resources.observe", scope="authority", write=True,
                 observation={"signal": "HOST_EXPOSED", "source": "textproc demo", "harness": harness})
        for task_id in ("test", "impl"):
            prepare_workspace(core.store, SCOPE, task_id, expected_revision=1, branch=f"demo/{task_id}", base_commit=base)
        oracle = call("object.put", write=True, content=SUITE)["object_ref"]
        test_commit, author = scripted_output(call, "test", "tests/test_textproc.py", SUITE,
                                               [{"kind": "object", "ref": oracle}])
        review = call("object.put", write=True,
                      content="Reviewed the bundled literal expectations for empty, mixed, and Unicode whitespace.")["object_ref"]
        develop_record = call("task.get", task_id="impl")
        call("oracle.register", write=True, task_id="impl", expected_revision=develop_record["task_revision"],
             author_attempt_id=author, content_ref=oracle, review_ref=review, oracle_id="textproc-oracle")
        if args.codex:
            evidence = asyncio.run(live_verify(home, resources, call, test_commit, next_request))
        else:
            commit, _ = scripted_output(call, "impl", "textproc/__init__.py", IMPLEMENTATION)
            evidence = call("verification.local", write=True, test_task_id="test", develop_task_id="impl",
                            expected_test_commit=test_commit, expected_develop_commit=commit, wall_seconds=30)
        result = {field: evidence[field] for field in ("status", "failure_class", "delivery_outcome",
                  "closed_task_ids", "passed_cases", "combined_tree", "evidence_ref")}
        result["task_states"] = {key: call("task.get", task_id=key)["state"] for key in ("test", "impl", "summary", "remote")}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if evidence["delivery_outcome"] == "completed_local" else 1
    finally:
        core.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="Use the built-in codex_exec adapter for Develop")
    parser.add_argument("--model", help="Codex model selected for the live Develop attempt")
    args = parser.parse_args()
    if args.codex and (not args.model or not shutil.which("codex") or not find_spec("adapters.cli_harnesses")):
        parser.error("--codex requires --model, the codex CLI, and a CoCo build with the codex_exec adapter")
    try:
        return run(args)
    except DeliveryError as error:
        parser.exit(1, f"{error.code}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
