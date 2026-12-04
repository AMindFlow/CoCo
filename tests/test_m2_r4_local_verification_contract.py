"""Independent COCO-BETA-R4 Oracle; EXPECTED_RED until M2 is implemented.

Real local Git histories and real pytest execution through verification.local.
The authoring session only syntax-checks this file. No remote or App is needed.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from controller.errors import DeliveryError
from controller.github_flow import GitHubFlow
from controller.outputs import resolve_git_output
from controller.storage import canonical
from controller.workspaces import prepare_workspace
from test_controller_contract import ControllerFixture, task


# Literal expected values are independent of the implementation below. Each row
# becomes a distinct test function so required-case discovery cannot count one
# parametrized function as the entire acceptance contract.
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
    + "\n\n".join(f"def test_{name}():\n    assert {expression} == {expected}"
                    for name, expression, expected in CASES)
    + "\n\ndef test_wrap_invalid_width():\n"
      "    with pytest.raises(ValueError):\n        wrap_lines('x', 0)\n"
      "\ndef test_table_ragged():\n"
      "    with pytest.raises(ValueError):\n        align_table([['x'], ['y', 'z']])\n"
)
IMPLEMENTATION = '''import re
import textwrap


def slugify(value):
    return re.sub(r"[\\W_]+", "-", value.lower(), flags=re.UNICODE).strip("-")


def word_count(value):
    return len(value.split())


def normalize_whitespace(value):
    return " ".join(value.split())


def wrap_lines(value, width):
    if width <= 0:
        raise ValueError("width must be positive")
    return textwrap.wrap(normalize_whitespace(value), width=width)


def extract_headings(value):
    headings = []
    for line in value.splitlines():
        match = re.fullmatch(r"(#{1,6}) +(.+)", line)
        if match:
            headings.append((len(match[1]), match[2].strip()))
    return headings


def align_table(rows):
    if not rows:
        return ""
    if any(len(row) != len(rows[0]) for row in rows):
        raise ValueError("ragged table")
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\\n".join(" | ".join(cell.ljust(width) for cell, width in zip(row, widths)) for row in rows)
'''
INVOCATION = {"mode": "native", "tool": "spawn", "arguments": {}, "harness_family": "codex"}
SCOPE = "textproc"


def git(root, *args):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=R4 Oracle",
         "-c", "user.email=r4@example.invalid", "-c", "commit.gpgsign=false",
         "-c", f"core.hooksPath={os.devnull}", *args],
        env=env, check=True, capture_output=True, text=True, timeout=15,
    ).stdout.strip()


def commit_files(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(root, "add", "--", *files)
    git(root, "commit", "-m", "Independent R4 fixture output")
    return git(root, "rev-parse", "HEAD")


def checkout_snapshot(root):
    # Include exact index bytes, staged/unstaged files, untracked data and HEAD.
    return {
        "head": git(root, "rev-parse", "HEAD"),
        "main": git(root, "rev-parse", "refs/heads/main"),
        "branch": git(root, "symbolic-ref", "HEAD"),
        "index": (root / ".git" / "index").read_bytes(),
        "status": git(root, "status", "--porcelain=v1", "--untracked-files=all"),
        "files": {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*")
                  if p.is_file() and ".git" not in p.relative_to(root).parts},
    }


class LocalProject:
    def __init__(self, root, *, target="local", variant="good"):
        self.h = ControllerFixture(root)
        self.store = self.h.controller.store
        self.h.register(SCOPE)
        self.repo = root / SCOPE
        git(self.repo, "init", "--initial-branch=main")
        self.base = commit_files(self.repo, {
            "textproc/__init__.py": "raise NotImplementedError('Implement the reviewed Oracle')\n",
            "pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
            "README.md": "Local text processing acceptance fixture.\n",
        })
        assert git(self.repo, "remote") == ""
        baseline = self.h.confirm_baseline(SCOPE)
        downstream = [
            task("summary", dependencies=["impl"]) | {"deliver_to": "local"},
            task("remote", dependencies=["impl"]) | {"deliver_to": "pr"},
            task("opt-in", dependencies=["impl"]) | {
                "deliver_to": "pr", "accepts_local_dependencies": True},
            task("remote-minimum", dependencies=["impl"]) | {
                "deliver_to": "local", "minimum_dependency_tier": "remote"},
        ]
        self.h.write("plan.commit", SCOPE, expected_revision=0, baseline_ref=baseline, tasks=[
            task("test", owned_paths=["tests"]) | {"kind": "verification", "deliver_to": "local"},
            task("impl", owned_paths=["textproc"]) | {
                "role": "develop", "kind": "change", "deliver_to": target},
            *downstream,
        ])
        self.h.write("run.start", SCOPE, expected_revision=0)
        self.h.observe_native()
        suite = SUITE
        if variant == "zero":
            suite = "# Deliberately empty acceptance suite.\n"
        elif variant == "skip":
            suite = suite.replace("def test_slug_words():", "@pytest.mark.skip(reason='required case skipped')\ndef test_slug_words():")
        elif variant == "mutation":
            suite += ("\n\ndef test_mutates_tracked_source():\n"
                      "    from pathlib import Path\n"
                      "    import textproc\n"
                      "    source = Path(textproc.__file__)\n"
                      "    source.write_text(source.read_text() + '\\n# unauthorized mutation\\n')\n"
                      "    assert source.read_text().endswith('# unauthorized mutation\\n')\n")
        self.oracle_ref = self.h.write("object.put", SCOPE, content=SUITE)["result"]["object_ref"]
        self.test_commit, author = self.produce("test", {"tests/test_textproc.py": suite},
                                               extra_outputs=[{"kind": "object", "ref": self.oracle_ref}])
        review = self.h.write("object.put", SCOPE,
                              content="Reviewed literal outputs, Unicode, empty input and invalid shape cases.")["result"]["object_ref"]
        self.h.write("oracle.register", SCOPE, task_id="impl", expected_revision=1,
                     author_attempt_id=author["attempt_id"], content_ref=self.oracle_ref,
                     review_ref=review, oracle_id="textproc-oracle")
        implementation = IMPLEMENTATION
        if variant == "buggy":
            implementation = implementation.replace("return len(value.split())", "return 999")
        self.develop_commit, _ = self.produce("impl", {"textproc/__init__.py": implementation})
        for task_id in ("test", "impl"):
            record = self.get(task_id)
            assert record["state"] == "OUTPUT_READY"
            attempt = self.store.get(SCOPE, "attempt", record["current_attempt_id"])
            assert attempt["state"] == "SUCCEEDED" and attempt["terminal_confirmed"] is True
        # Deliberately retain both staged and unstaged user changes.
        (self.repo / "README.md").write_text("User staged edit.\n")
        git(self.repo, "add", "README.md")
        (self.repo / "README.md").write_text("User unstaged edit over staged edit.\n")
        (self.repo / "user-untracked.txt").write_bytes(b"private user marker\x00\xff")
        self.before = checkout_snapshot(self.repo)

    def get(self, task_id):
        return self.h.query("task.get", SCOPE, task_id=task_id)

    def chain(self, task_id):
        record = self.get(task_id)
        candidates = self.h.query("resources.candidates", SCOPE, role=record["role"], config_groups=["g"])
        return self.h.plan_chain(SCOPE, candidates, task_id=task_id)

    def produce(self, task_id, files, extra_outputs=()):
        record = self.get(task_id)
        prepare_workspace(self.store, SCOPE, task_id, expected_revision=record["task_revision"],
                          branch=f"work/{task_id}", base_commit=self.base)
        reserved = self.h.reserve(SCOPE, self.chain(task_id), task_id=task_id)
        begun = self.h.begin(SCOPE, reserved)
        running = self.h.attempt_command("bind", SCOPE, begun, handle=f"independent:{task_id}")
        record = self.get(task_id)
        head = commit_files(Path(record["workspace"]), files)
        self.h.write("task.submit_result", SCOPE, attempt_id=running["attempt_id"],
                     expected_revision=record["task_revision"], execution_ended=True, exit_code=0,
                     manifest={
                         "schema_version": 1, "project_id": SCOPE, "task_id": task_id,
                         "task_revision": record["task_revision"], "task_brief_digest": record["brief_digest"],
                         "attempt_id": running["attempt_id"],
                         "authority_epoch": self.h.query("project.status", SCOPE)["project"]["epoch"],
                         "outcome": "OUTPUT_READY",
                         "outputs": [{"kind": "git_commit", "ref": head}, *extra_outputs],
                     })
        return head, self.h.query("subagent.status", SCOPE, attempt_id=running["attempt_id"])

    def verify(self, **overrides):
        payload = {"test_task_id": "test", "develop_task_id": "impl",
                   "expected_test_commit": self.test_commit,
                   "expected_develop_commit": self.develop_commit,
                   "test_targets": ["tests/test_textproc.py"], "wall_seconds": 30}
        payload.update(overrides)
        try:
            return self.h.write("verification.local", SCOPE, **payload)
        finally:
            assert checkout_snapshot(self.repo) == self.before

    def assert_incomplete(self, result, failure):
        assert result["status"] == "FAILED"
        assert result["failure_class"] == failure
        assert result["delivery_outcome"] == "evidence_incomplete"
        assert result["closed_task_ids"] == []
        assert self.get("impl")["state"] != "DONE"


@pytest.fixture
def local_project(tmp_path):
    projects = []

    def make(**kwargs):
        root = (tmp_path / str(len(projects))).resolve()
        root.mkdir()
        # Track the harness even if setup fails so SQLite is always closed.
        project = LocalProject.__new__(LocalProject)
        projects.append(project)
        project.__init__(root, **kwargs)
        return project

    yield make
    for project in projects:
        if hasattr(project, "h"):
            project.h.controller.close()


def test_local_closure_persists_real_case_evidence_and_replays_once(local_project):
    p = local_project()
    response = p.verify(request_id="local-once")
    assert response["accepted"] is True
    result = response["result"]
    assert result["status"] == "PASSED"
    assert result["failure_class"] is None
    assert result["delivery_outcome"] == "completed_local"
    assert len(result["passed_cases"]) >= 26
    assert result["failed_cases"] == result["skipped_cases"] == []
    assert result["combined_tree"]
    assert result["input_order"] == ["test", "develop"]
    assert "impl" in result["closed_task_ids"]
    impl = p.get("impl")
    assert impl["state"] == "DONE"
    assert impl["completion_tier"] == "local"
    assert impl["delivery_outcome"] == "completed_local"
    assert impl["completion_review_ref"] == result["evidence_ref"]
    assert impl["verified_output_ref"] == impl["output_manifest_ref"]
    record = p.store.get(SCOPE, "local_verification", result["verification_id"])
    assert record["evidence_ref"] == result["evidence_ref"]
    evidence = json.loads(p.store.object_get(SCOPE, result["evidence_ref"]))
    for field in ("combined_tree", "input_order", "passed_cases", "failed_cases", "skipped_cases", "closed_task_ids"):
        assert evidence[field] == result[field]
    assert evidence["base_commit"] == p.base
    assert evidence["test_commit"] == p.test_commit
    assert evidence["develop_commit"] == p.develop_commit
    assert evidence["oracle_id"] == "textproc-oracle"
    assert evidence["oracle_object_ref"] == p.oracle_ref
    assert evidence["effective_specs_digest"] == impl["effective_specs_digest"]
    assert evidence["exit_code"] == 0
    assert evidence["command"][:4] == [sys.executable, "-m", "pytest", "-q"]
    assert any(str(arg).startswith("--junitxml") for arg in evidence["command"])
    assert evidence["tool_versions"] and evidence["isolation_mode"]
    assert evidence["required_cases"] and evidence["missing_required_cases"] == []
    before = list(p.store.db.iterdump())
    assert p.verify(request_id="local-once") == response
    assert list(p.store.db.iterdump()) == before


@pytest.mark.parametrize("task_id,unlocked", [
    ("summary", True), ("remote", False), ("opt-in", True), ("remote-minimum", False),
])
def test_local_dependency_tiers_control_readiness_admission_and_context(local_project, task_id, unlocked):
    p = local_project()
    assert p.get(task_id)["state"] == "PLANNED"
    assert p.verify()["result"]["status"] == "PASSED"
    assert p.get(task_id)["state"] == ("READY" if unlocked else "PLANNED")
    chain_id = p.chain(task_id)
    chain = p.store.get(SCOPE, "chain", chain_id)
    if not unlocked:
        with pytest.raises(DeliveryError) as error:
            p.h.controller._eligibility(SCOPE, p.get(task_id), chain, chain["options"][0],
                                        "blocked-probe", INVOCATION)
        assert error.value.code == "DEPENDENCY_UNSATISFIED"
        return
    reserved = p.h.reserve(SCOPE, chain_id, task_id=task_id)
    assert reserved["state"] == "RESERVED"
    context = json.loads(p.store.object_get(SCOPE, reserved["context_ref"]))
    dependency = next(row for row in context["dependencies"] if row["task_id"] == "impl")
    assert dependency["output_ref"] == p.get("impl")["verified_output_ref"]
    assert p.h.begin(SCOPE, reserved)["state"] == "STARTING"


@pytest.mark.parametrize("target", ["pr", "release"])
def test_remote_target_is_not_silently_downgraded(local_project, target):
    p = local_project(target=target)
    result = p.verify()["result"]
    assert result["status"] == "PASSED" and result["failure_class"] is None
    assert len(result["passed_cases"]) >= 21
    assert result["delivery_outcome"] == "local_verified_remote_target_pending"
    assert result["closed_task_ids"] == []
    impl = p.get("impl")
    assert impl["state"] == "OUTPUT_READY"
    assert impl["deliver_to"] == target
    assert impl["delivery_outcome"] == "local_verified_remote_target_pending"
    assert impl.get("completion_tier") != "local"
    assert p.get("summary")["state"] == "PLANNED"


def test_remote_candidate_rejects_otherwise_current_local_completion(local_project):
    p = local_project()
    impl = p.get("impl")
    # Isolate the remote gate from verification.local so this regression remains
    # independently executable on the pre-M2 baseline, with valid stored objects.
    review = p.store.object_put(SCOPE, canonical({"status": "PASSED"}))
    local_done = {**impl, "state": "DONE", "completion_tier": "local",
                  "delivery_outcome": "completed_local", "completion_review_ref": review,
                  "verified_output_ref": impl["output_manifest_ref"]}
    flow = GitHubFlow(p.store, None)
    assert flow._task_current(SCOPE, local_done) is False


@pytest.mark.parametrize("variant,failure", [
    ("buggy", "VERIFICATION_TESTS_FAILED"),
    ("zero", "VERIFICATION_ZERO_TESTS"),
    ("skip", "VERIFICATION_REQUIRED_CASES_MISSING"),
    ("mutation", "VERIFICATION_TREE_MUTATED"),
])
def test_failed_verification_never_closes_implementation(local_project, variant, failure):
    p = local_project(variant=variant)
    result = p.verify()["result"]
    p.assert_incomplete(result, failure)
    if variant == "buggy":
        assert result["failed_cases"]
    elif variant == "zero":
        assert result["passed_cases"] == []
    elif variant == "skip":
        assert "test_slug_words" in json.dumps(result["skipped_cases"] + result["missing_required_cases"])
    elif variant == "mutation":
        assert len(result["passed_cases"]) >= 21


@pytest.mark.parametrize("swap", [False, True], ids=["stale-base", "swapped-test-sha"])
def test_stale_or_swapped_commit_is_rejected_before_verification(local_project, swap):
    p = local_project()
    with pytest.raises(DeliveryError) as error:
        p.verify(expected_develop_commit=p.test_commit if swap else p.base)
    assert error.value.code == "EVIDENCE_STALE"
    assert p.get("impl")["state"] == "OUTPUT_READY"
    assert p.store.find(SCOPE, "local_verification") == []


def test_conflicting_combination_records_failure_without_touching_checkout(local_project):
    p = local_project()
    # Controlled historical-output fixture: receipt provenance includes a shared
    # README edit while current ownership stays disjoint. This deliberately
    # bypasses task submission's scope gate ONLY to reach combination failure;
    # all commits, patches and merges remain real Git operations.
    for task_id in ("test", "impl"):
        record = p.get(task_id)
        head = commit_files(Path(record["workspace"]), {"README.md": f"Conflicting {task_id} content.\n"})
        output = resolve_git_output(p.store, p.h.controller.project(SCOPE),
                                    {**record, "owned_paths": [*record["owned_paths"], "README.md"]}, head)
        manifest = json.loads(p.store.object_get(SCOPE, record["output_manifest_ref"]))
        manifest["outputs"] = [output if row.get("source_kind") == "git_commit" else row
                               for row in manifest["outputs"]]
        p.store.put(SCOPE, "task", task_id, {
            **record, "verified_git_commits": [head],
            "output_manifest_ref": p.store.object_put(SCOPE, canonical(manifest)),
            "required_object_refs": list(dict.fromkeys(
                ref for row in manifest["outputs"] for ref in [row["ref"], *row.get("required_object_refs", [])])),
        }, record["revision"])
        attempt = p.store.get(SCOPE, "attempt", record["current_attempt_id"])
        original = json.loads(p.store.object_get(SCOPE, attempt["result_ref"]))
        original["outputs"] = [{"kind": "git_commit", "ref": head} if row["kind"] == "git_commit" else row
                               for row in original["outputs"]]
        p.store.put(SCOPE, "attempt", attempt["attempt_id"],
                    {**attempt, "result_ref": p.store.object_put(SCOPE, canonical(original))}, attempt["revision"])
        if task_id == "test":
            p.test_commit = head
        else:
            p.develop_commit = head
    result = p.verify()["result"]
    p.assert_incomplete(result, "COMBINATION_CONFLICT")
    assert p.store.object_get(SCOPE, result["evidence_ref"])


def test_command_contract_exposes_local_verification(tmp_path):
    h = ControllerFixture(tmp_path.resolve())
    try:
        contract = h.controller.execute("command.contract", {
            "scope_id": "authority", "command": "verification.local"}, h.operator)
        assert contract["command"] == "verification.local"
        assert {"scope_id", "request_id", "test_task_id", "develop_task_id"} <= set(contract["required_fields"])
        assert {"expected_test_commit", "expected_develop_commit", "required_cases", "test_targets"} <= set(contract["optional_fields"])
    finally:
        h.controller.close()
