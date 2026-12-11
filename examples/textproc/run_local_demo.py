"""Run a scratch Tier 1 textproc delivery with scripted outputs or live Codex."""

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
import time

from controller.core import Caller, Controller
from controller.errors import DeliveryError
from controller.workspaces import prepare_workspace


SCOPE = "textproc"
CASES = [
    ("slug_words", "slugify('Hello World')", "'hello-world'"),
    ("slug_punctuation", "slugify(' Hi, world!!! ')", "'hi-world'"),
    ("slug_unicode", "slugify('CAFÉ 世界')", "'café-世界'"),
    ("slug_empty", "slugify('')", "''"),
    ("slug_separators", "slugify('one___two---three')", "'one-two-three'"),
    ("count_empty", "word_count('')", "0"),
    ("count_spaces", "word_count('  one \\t two\\nthree ')", "3"),
    ("count_unicode", "word_count('你好 世界 café')", "3"),
    ("count_punctuation", "word_count('one,two !')", "2"),
    ("wrap_empty", "wrap_lines('', 8)", "[]"),
    ("wrap_exact", "wrap_lines('one two', 7)", "['one two']"),
    ("wrap_split", "wrap_lines('one two three', 7)", "['one two', 'three']"),
    ("wrap_long", "wrap_lines('abcdefgh', 3)", "['abc', 'def', 'gh']"),
    ("wrap_unicode", "wrap_lines('你好 世界', 2)", "['你好', '世界']"),
    ("normalize_empty", "normalize_whitespace('')", "''"),
    ("normalize_mixed", "normalize_whitespace(' a\\t b\\n c ')", "'a b c'"),
    ("normalize_unicode", "normalize_whitespace('a\\u00a0b\\u2003c')", "'a b c'"),
    ("headings_empty", "extract_headings('')", "[]"),
    ("headings_levels", "extract_headings('# Title\\ntext\\n## Sub')", "[(1, 'Title'), (2, 'Sub')]"),
    ("headings_invalid", "extract_headings('#no\\n####### too deep\\nplain')", "[]"),
    ("headings_unicode", "extract_headings('### 世界')", "[(3, '世界')]"),
    ("table_empty", "align_table([])", "''"),
    ("table_rectangle", "align_table([['a', 'bb'], ['ccc', 'd']])", "'a   | bb\\nccc | d '"),
    ("table_unicode", "align_table([['猫', 'é'], ['ab', '世界']])", "'猫  | é \\nab | 世界'"),
]
SUITE = (
    "import pytest\nfrom textproc import (slugify, word_count, wrap_lines, "
    "normalize_whitespace, extract_headings, align_table)\n\n"
    + "\n\n".join(
        f"def test_{name}():\n    assert {expression} == {expected}"
        for name, expression, expected in CASES
    )
    + "\n\ndef test_wrap_invalid_width():\n"
    "    with pytest.raises(ValueError):\n        wrap_lines('x', 0)\n"
    "\ndef test_table_ragged():\n"
    "    with pytest.raises(ValueError):\n        align_table([['x'], ['y', 'z']])\n"
)
IMPLEMENTATION = '''import re
import textwrap


def slugify(value: str) -> str:
    return re.sub(r"[\\W_]+", "-", value.lower(), flags=re.UNICODE).strip("-")


def word_count(value: str) -> int:
    return len(value.split())


def normalize_whitespace(value: str) -> str:
    return " ".join(value.split())


def wrap_lines(value: str, width: int) -> list[str]:
    if width <= 0:
        raise ValueError("width must be positive")
    return textwrap.wrap(normalize_whitespace(value), width=width)


def extract_headings(value: str) -> list[tuple[int, str]]:
    headings = []
    for line in value.splitlines():
        match = re.fullmatch(r"(#{1,6}) +(.+)", line)
        if match:
            headings.append((len(match[1]), match[2].strip()))
    return headings


def align_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    if any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("ragged table")
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\\n".join(" | ".join(cell.ljust(width) for cell, width in zip(row, widths)) for row in rows)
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


async def live_verify(home, resources, test_commit, next_request):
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
        token = next((key for key, binding in bindings.items() if binding["role"] == "operator"), None)
        if token is None:
            raise RuntimeError(f"Operator credential missing in {home / 'connections.json'}")

        async def send(command, *, scope=SCOPE, write=False, **fields):
            payload = {"scope_id": scope, **fields}
            if write:
                payload["request_id"] = next_request()
            response = await request(command, payload, home=home, token=token)
            return response["result"] if write else response

        probe = await send("harness.probe", scope="authority", harness="codex", family="codex")
        if not probe.get("found"):
            raise RuntimeError(f"codex binary not found via harness.probe: {probe}")

        record = await send("task.get", task_id="impl")
        candidates = await send("resources.candidates", role="develop", task_id="impl", config_groups=["demo"])
        option = candidates["candidates"][0]
        chain = await send("subagent.plan_chain", write=True, task_id="impl",
                           expected_revision=record["task_revision"], config_groups=["demo"],
                           ordered_option_ids=[option["option_id"]],
                           selection_reason="Run live Codex Develop attempt via built-in codex_exec adapter.")
        attempt = await send("subagent.reserve", write=True, task_id="impl",
                             expected_revision=record["task_revision"], chain_id=chain["chain_id"],
                             invocation={"mode": "cli", "adapter": "codex_exec", "harness_family": "codex"},
                             requested_model=option["entry"]["model"], requested_effort=option["entry"]["effort"])
        await send("subagent.start", write=True, **launch_fields(attempt))

        async with asyncio.timeout(310):
            while True:
                status = await send("subagent.status", attempt_id=attempt["attempt_id"])
                if status["state"] in {"SUCCEEDED", "FAILED", "CANCELLED", "LOST", "SUSPECT", "WAITING_INPUT"}:
                    if status["state"] != "SUCCEEDED" or status.get("terminal_confirmed") is not True:
                        raise RuntimeError(
                            f"Codex attempt {attempt['attempt_id']} ended at {status['state']} "
                            f"(failure_class={status.get('failure_class')}, result_error={status.get('result_error')}). See {log}"
                        )
                    break
                await asyncio.sleep(0.5)

        develop = await send("task.get", task_id="impl")
        output_manifest = json.loads((await send("object.get", object_ref=develop["output_manifest_ref"]))["content"])
        git_out = next((item for item in output_manifest["outputs"] if item.get("source_kind") == "git_commit"), None)
        if git_out is None:
            raise RuntimeError(f"Missing git_commit output in manifest for impl: {output_manifest}")
        git_receipt = json.loads((await send("object.get", object_ref=git_out["ref"]))["content"])

        evidence = await send("verification.local", write=True, test_task_id="test", develop_task_id="impl",
                              expected_test_commit=test_commit,
                              expected_develop_commit=develop["verified_git_commits"][-1], wall_seconds=30)
        states = {key: (await send("task.get", task_id=key))["state"] for key in ("test", "impl", "summary", "remote")}
        return evidence, states, probe, git_receipt
    finally:
        if daemon.returncode is None:
            try:
                if token is not None:
                    await asyncio.wait_for(request("daemon.stop", {"cancel_running": True}, home=home, token=token), 5)
                    await asyncio.wait_for(daemon.wait(), 5)
            except (OSError, TimeoutError, DeliveryError):
                pass
            finally:
                if daemon.returncode is None:
                    daemon.terminate()
                    try:
                        await asyncio.wait_for(daemon.wait(), 3)
                    except TimeoutError:
                        daemon.kill()
                        await daemon.wait()


def run(args):
    started = time.monotonic()
    if args.workdir:
        root = Path(args.workdir).resolve()
        if (root / "repo").exists() or (root / "state").exists():
            raise SystemExit(f"Provide a fresh or empty --workdir path (already initialized: {root})")
        root.mkdir(parents=True, exist_ok=True)
    else:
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
    develop = {"harness": "codex", "model": args.model, "effort": args.effort} if args.codex else native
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

    closed = False
    try:
        call("project.register", write=True, expected_absent=True, workspace=str(workspace),
             name="Textproc demo", repository_id="local-textproc", target_branch="main")
        baseline = call("baseline.confirm", write=True, expected_revision=0,
                        baseline={"requirements": ["Implement textproc utilities satisfying the 26-case Oracle."]},
                        raw_message="Approve the bundled demo baseline.", actor_id=operator.identity)
        call("plan.commit", write=True, expected_revision=0, baseline_ref=baseline["baseline_ref"], tasks=[
            task("test", "test", "verification", "Author the 26-case textproc acceptance tests.", ["tests"]),
            task("impl", "develop", "change",
                 "Implement slugify, word_count, normalize_whitespace, wrap_lines, extract_headings, and align_table "
                 "in textproc/__init__.py to satisfy every single assertion in the reviewed Oracle. "
                 "Edit ONLY textproc/__init__.py. Do NOT create untracked files or run git commit.",
                 ["textproc"], **({"max_execution_wall_seconds": 300} if args.codex else {})),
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
                      content="Reviewed all 26 literal expectations for textproc.")["object_ref"]
        develop_record = call("task.get", task_id="impl")
        call("oracle.register", write=True, task_id="impl", target_task_ids=["test"],
             expected_revision=develop_record["task_revision"], author_attempt_id=author,
             content_ref=oracle, review_ref=review, oracle_id="textproc-oracle")
        probe, git_receipt = None, None
        if args.codex:
            # Close direct SQLite connection before launching deliveryd as the single authority.
            core.close()
            closed = True
            evidence, task_states, probe, git_receipt = asyncio.run(
                live_verify(home, resources, test_commit, next_request)
            )
        else:
            commit, _ = scripted_output(call, "impl", "textproc/__init__.py", IMPLEMENTATION)
            evidence = call("verification.local", write=True, test_task_id="test", develop_task_id="impl",
                            expected_test_commit=test_commit, expected_develop_commit=commit, wall_seconds=30)
            task_states = {key: call("task.get", task_id=key)["state"] for key in ("test", "impl", "summary", "remote")}
        result = {
            "wall_seconds": round(time.monotonic() - started, 2),
            "verification_id": evidence["verification_id"],
            **{field: evidence[field] for field in (
                "status", "failure_class", "delivery_outcome", "closed_task_ids", "combined_tree", "evidence_ref"
            )},
            "passed_count": len(evidence["passed_cases"]),
            "failed_count": len(evidence["failed_cases"]),
            "skipped_count": len(evidence["skipped_cases"]),
            "task_states": task_states,
        }
        if probe is not None:
            result["harness_probe"] = {
                key: probe[key] for key in ("harness", "version", "adapter", "version_status", "allowed_deliver_to")
            }
        if git_receipt is not None:
            result["runner_commit"] = {
                key: git_receipt.get(key) for key in ("commit", "commit_mode", "author", "committer", "signature_status")
            }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if evidence["delivery_outcome"] == "completed_local" else 1
    finally:
        if not closed:
            core.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", action="store_true", help="Use the built-in codex_exec adapter for Develop")
    parser.add_argument("--model", default="gpt-6-astra", help="Codex model selected for the live Develop attempt")
    parser.add_argument("--effort", default="medium", help="Codex reasoning effort for the live Develop attempt")
    parser.add_argument("--workdir", help="Optional directory for the scratch demo repository and state")
    args = parser.parse_args()
    if args.codex and (not args.model or not shutil.which("codex") or not find_spec("adapters.cli_harnesses")):
        parser.error("--codex requires --model, the codex CLI, and a CoCo build with the codex_exec adapter")
    try:
        return run(args)
    except DeliveryError as error:
        parser.exit(1, f"{error.code}: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
