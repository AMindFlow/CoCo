"""Combine independently adopted Git outputs and record actual local pytest evidence."""

import ast
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from xml.etree import ElementTree

from .context import task_profile, unlock_ready_tasks
from .errors import DeliveryError, require
from .schemas import DEFAULT_CLI_WALL_SECONDS
from .stages import run_id
from .storage import canonical, digest
from .workspaces import _COMMIT, _git, _repo, registered_checkout_digest


KIND = "local_verification"


def _find(store, scope, kind, key):
    try:
        return store.get(scope, kind, key)
    except DeliveryError as error:
        if error.code != "NOT_FOUND":
            raise
        return None


def _output(core, scope, task, expected):
    store = core.store
    attempt = _find(store, scope, "attempt", task.get("current_attempt_id"))
    require(attempt and attempt["state"] == "SUCCEEDED" and attempt.get("terminal_confirmed") is True
            and attempt["task_id"] == task["task_id"] and attempt["task_revision"] == task["task_revision"],
            "DEPENDENCY_UNSATISFIED", "Each task needs a confirmed successful current attempt")
    commits = task.get("verified_git_commits", [])
    require(commits and task.get("output_manifest_ref"), "DEPENDENCY_UNSATISFIED", "Verified Git output is required")
    require(expected is None or expected == commits[-1], "EVIDENCE_STALE", "Expected Git commit changed")
    commit = commits[-1]
    require(_COMMIT.fullmatch(commit), "DEPENDENCY_UNSATISFIED", "Verified Git output needs a full commit ID")
    manifest = json.loads(store.object_get(scope, task["output_manifest_ref"]))
    for item in manifest["outputs"]:
        if item.get("source_kind") == "git_commit" and item["commit"] == commit:
            receipt = json.loads(store.object_get(scope, item["ref"]))
            base = receipt.get("base_commit")
            require(receipt.get("commit") == commit and base and _COMMIT.fullmatch(base),
                    "DEPENDENCY_UNSATISFIED", "Verified output needs a Git receipt with its base commit")
            return attempt, commit, base
    raise DeliveryError("DEPENDENCY_UNSATISFIED", "Verified output is missing its Git receipt")


def _oracle(store, scope, project, test, develop):
    oracle_id = develop.get("oracle_ref")
    required = task_profile(store, project, develop)["oracle_required_before_delegated_implementation"]
    require(not test.get("oracle_ref") or test["oracle_ref"] == oracle_id,
            "ORACLE_NOT_READY", "Test and Develop refer to different Oracles")
    if not oracle_id:
        require(not required, "ORACLE_NOT_READY", "Local verification requires a reviewed Oracle")
        return None
    oracle = _find(store, scope, "oracle", oracle_id)
    require(oracle and oracle.get("oracle_content_ref"), "ORACLE_NOT_READY", "Oracle record is missing")
    require(oracle.get("state") not in {"draft", "rejected"}
            and develop["task_id"] in oracle.get("task_ids", []),
            "ORACLE_NOT_READY", "Local verification requires an accepted Oracle bound to the Develop task")
    if required:
        review = oracle.get("review") or {}
        decision = _find(store, scope, "decision", review.get("decision_ref"))
        require(oracle.get("effective_specs_digest") == develop["effective_specs_digest"]
                and not oracle.get("blocking_reasons") and review.get("outcome") == "accepted"
                and review.get("reviewer_role") == "leader"
                and decision and decision.get("outcome") == "accepted" and decision.get("reviewer_role") == "leader"
                and decision.get("oracle_id") == oracle_id and review.get("evidence_ref") == decision.get("evidence_ref")
                and review.get("evidence_ref"),
                "ORACLE_NOT_READY", "Local verification requires an accepted Oracle for the effective specs")
        store.object_get(scope, review["evidence_ref"])
    store.object_get(scope, oracle["oracle_content_ref"])
    return oracle


def _settings(payload):
    if "required_cases" in payload and payload["required_cases"] is not None:
        require(isinstance(payload["required_cases"], list) and len(payload["required_cases"]) > 0,
                "INPUT_INVALID", "required_cases must be a non-empty list when supplied")
    for field in ("required_cases", "test_targets"):
        values = payload.get(field)
        if values is not None:
            require(all(isinstance(value, str) and value.strip() and "\0" not in value for value in values),
                    "INPUT_INVALID", f"{field} must contain nonempty strings")
    targets = payload.get("test_targets", [])
    for target in targets:
        path = PurePosixPath(target.split("::", 1)[0])
        require(not target.startswith("-") and not path.is_absolute() and ".." not in path.parts,
                "INPUT_INVALID", "Test targets must be repository-relative pytest paths")
    wall = payload.get("wall_seconds", DEFAULT_CLI_WALL_SECONDS)
    require(0 < wall <= 86400, "INPUT_INVALID", "wall_seconds must be finite, positive and at most 86400")
    settings = {"required_cases": payload.get("required_cases"), "test_targets": targets, "wall_seconds": wall}
    python_executable = payload.get("python_executable")
    if python_executable is not None:
        if not isinstance(python_executable, str) or not python_executable.strip() or "\0" in python_executable:
            raise DeliveryError("INPUT_INVALID", "python_executable must be a non-empty path without NUL characters",
                                details={"field_path": "/python_executable"})
        settings["python_executable"] = python_executable
    return settings


def prepare_and_execute(core, scope, payload, caller):
    settings = _settings(payload)
    store = core.store
    project = core.project(scope)
    workspace = Path(project["workspace"]).resolve()
    executable = settings.get("python_executable")
    if executable is not None:
        if not Path(executable).is_absolute():
            executable = str(workspace / executable)
        if not os.access(executable, os.X_OK) or not Path(executable).is_file():
            raise DeliveryError("INPUT_INVALID", "python_executable must be an existing executable file",
                                details={"field_path": "/python_executable"})
    test = core.task(scope, payload["test_task_id"])
    develop = core.task(scope, payload["develop_task_id"])
    require(test["role"] == "test" and test["state"] in {"OUTPUT_READY", "DONE"}
            and develop["role"] == "develop" and develop["kind"] == "change"
            and (develop["state"] == "OUTPUT_READY"
                 or develop["state"] == "DONE" and develop.get("completion_tier") == "local")
            and not any(task.get("pending_change_id") or task.get("policy_revalidation") for task in (test, develop)),
            "DEPENDENCY_UNSATISFIED", "Current independent Test and Develop outputs are required")
    require(test["baseline_ref"] == develop["baseline_ref"]
            and test["effective_specs_digest"] == develop["effective_specs_digest"],
            "DEPENDENCY_UNSATISFIED", "Test and Develop must use the same baseline and effective specs")
    test_paths = [(workspace / path).resolve() for path in test["owned_paths"]]
    develop_paths = [(workspace / path).resolve() for path in develop["owned_paths"]]
    require(not any(a.is_relative_to(b) or b.is_relative_to(a) for a in test_paths for b in develop_paths),
            "WRITE_SCOPE_CONFLICT", "Test and Develop ownership must be disjoint")
    test_attempt, test_commit, base = _output(core, scope, test, payload.get("expected_test_commit"))
    dev_attempt, dev_commit, dev_base = _output(core, scope, develop, payload.get("expected_develop_commit"))
    if base != dev_base:
        raise DeliveryError(
            "DEPENDENCY_UNSATISFIED", "Test and Develop outputs must share a Git base",
            details={"test_base_commit": base, "develop_base_commit": dev_base,
                     "recoverable_action": f"Re-dispatch Test or Develop on a shared base commit "
                                           f"(e.g. {base} or {dev_base}) so both share one Git base."},
        )
    oracle = _oracle(store, scope, project, test, develop)
    checkout = registered_checkout_digest(project)
    attempts = (test_attempt, dev_attempt)
    tasks = (test, develop)
    inputs = {
        "run_id": run_id(project), "authority_epoch": project["epoch"], "baseline_ref": develop["baseline_ref"],
        "test_task_id": test["task_id"], "develop_task_id": develop["task_id"],
        "test_attempt_id": test_attempt["attempt_id"], "develop_attempt_id": dev_attempt["attempt_id"],
        "test_output_ref": test["output_manifest_ref"], "develop_output_ref": develop["output_manifest_ref"],
        "base_commit": base, "test_commit": test_commit, "develop_commit": dev_commit,
        "effective_specs_digest": develop["effective_specs_digest"],
        "oracle_id": oracle["oracle_id"] if oracle else None,
        "oracle_object_ref": oracle["oracle_content_ref"] if oracle else None,
    }
    verification_id = digest([checkout, inputs, settings])
    if _find(store, scope, KIND, verification_id):
        return verification_id, checkout, tasks, attempts, oracle, None
    require(develop["state"] == "OUTPUT_READY", "DEPENDENCY_UNSATISFIED", "Develop output must be awaiting verification")
    evidence = _run(workspace, inputs, settings, executable, home=store.root)
    return verification_id, checkout, tasks, attempts, oracle, {**inputs, **evidence, "verification_id": verification_id}


def _discover(git, base, test, targets):
    paths = [PurePosixPath(target.split("::", 1)[0]) for target in targets]
    changed = git("diff", "--name-only", "--no-renames", "--diff-filter=AMT", "-z", base, test, "--").stdout
    required = set()
    for raw_path in filter(None, changed.split(b"\0")):
        path = PurePosixPath(os.fsdecode(raw_path))
        if path.suffix == ".py" and (not paths or any(path.is_relative_to(target) for target in paths)):
            source = git("show", f"{test}:{path}").stdout
            try:
                tree = ast.parse(source, filename=str(path))
            except SyntaxError:
                continue  # Pytest reports invalid source as a collection failure.
            required.update(node.name for node in ast.walk(tree)
                            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"))
    return sorted(required)


def _cases(path):
    passed, failed, skipped = [], [], []
    if path.is_file():
        for case in ElementTree.parse(path).iter("testcase"):
            name = case.attrib["name"]
            if classname := case.get("classname"):
                name = f"{classname}::{name}"
            if case.find("failure") is not None or case.find("error") is not None:
                failed.append(name)
            elif case.find("skipped") is not None:
                skipped.append(name)
            else:
                passed.append(name)
    return passed, failed, skipped


def _matches(case, required):
    name = case.split("[", 1)[0]
    return case == required or case.endswith(f"::{required}") or name == required or name.endswith(f"::{required}")


def _select_pytest(workspace, probe_cwd, executable, env):
    if executable is not None:
        candidates = [executable]
    else:
        candidates = [sys.executable]
        for folder in (".venv", "venv"):
            path = workspace / folder / "bin" / "python"
            if os.access(path, os.X_OK) and path.is_file():
                candidates.append(str(path))
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, "-m", "pytest", "--version"], cwd=probe_cwd, env=env,
                                   capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
            stderr = str(error)
        else:
            if probe.returncode == 0:
                lines = [line.strip() for line in probe.stdout.splitlines() if line.strip()]
                if lines and "pytest" in lines[0].lower() and len(lines[0].split()) >= 2:
                    pytest_version = lines[0].split()[-1]
                    py_version = sys.version.split()[0] if candidate == sys.executable else "unknown"
                    try:
                        py_probe = subprocess.run(
                            [candidate, "-c", "import sys; print(sys.version.split()[0])"],
                            cwd=probe_cwd, env=env, capture_output=True, text=True, timeout=15,
                        )
                        if py_probe.returncode == 0 and py_probe.stdout.strip():
                            py_version = py_probe.stdout.strip().splitlines()[0].strip()
                    except (OSError, subprocess.TimeoutExpired, UnicodeError):
                        pass
                    return candidate, pytest_version, py_version
            stderr = probe.stderr or probe.stdout
    raise DeliveryError("TEST_RUNNER_UNAVAILABLE", f"pytest is unavailable in {candidate}", details={
        "python_executable": candidate, "stderr": stderr,
        "recoverable_action": "Create an isolated project test environment with "
                              "`python3 -m venv <project-test-venv> && <project-test-venv>/bin/pip install pytest`. "
                              "Pass `<project-test-venv>/bin/python` as python_executable to verification.local.",
    })


def _verification_tmp_parent(home, root):
    coco_tmp = Path(home).resolve() / "tmp" if home is not None else None
    if coco_tmp is None or coco_tmp.is_relative_to(root):
        temp_parent = Path(gettempdir()).resolve()
        require(not temp_parent.is_relative_to(root), "WORKSPACE_CONFLICT",
                "The temporary directory for local verification must be outside the project checkout")
    else:
        try:
            require(not coco_tmp.is_symlink(), "WORKSPACE_CONFLICT",
                    "The CoCo temporary directory must not be a symlink")
            coco_tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(coco_tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
        except OSError as exc:
            raise DeliveryError("WORKSPACE_CONFLICT",
                                "The CoCo temporary directory must be a private non-symlink directory") from exc
        temp_parent = coco_tmp
    return temp_parent


def _combine_tree(repo, common, inputs, git):
    """Reconstruct the same ordered Test/Develop merge for verification and export."""
    base = inputs["base_commit"]
    git("init", "--template=", f"--object-format={'sha256' if len(base) == 64 else 'sha1'}")
    (repo / ".git" / "objects" / "info" / "alternates").write_text(str(common / "objects") + "\n", encoding="utf-8")
    git("checkout", "--detach", base)
    for commit in (inputs["test_commit"], inputs["develop_commit"]):
        merge = git("merge", "--no-edit", "--no-ff", commit, check=False)
        if merge.returncode:
            return merge
    return None


def _safe_delivery_scope(scope):
    if (
        isinstance(scope, str)
        and scope
        and scope not in {".", ".."}
        and "/" not in scope
        and "\\" not in scope
        and "\0" not in scope
        and (Path("deliveries") / scope).parent == Path("deliveries")
    ):
        return scope
    return digest(str(scope))


def materialized_delivery_path(store_root, scope, verification_id):
    return Path(store_root).resolve() / "deliveries" / _safe_delivery_scope(scope) / verification_id[:12]


def _normalize_platform_root_symlinks(path):
    if sys.platform != "darwin":
        return path
    parts = path.parts
    if len(parts) >= 2 and parts[0] == "/" and parts[1] in {"tmp", "var", "etc"}:
        alias = Path("/", parts[1])
        if alias.is_symlink():
            return Path(alias.resolve(), *parts[2:])
    return path


def _target_receipt_path(deliveries_root, resolved_target):
    return deliveries_root / ".targets" / (sha256(str(resolved_target).encode("utf-8")).hexdigest() + ".json")


def prepare_materialize_local(core, scope, p, caller):
    require(not caller.delegated and caller.role in {"operator", "leader"},
            "PERMISSION_REQUIRED", "Materializing local delivery requires operator or project leader access")
    project = core.project(scope)
    require(project.get("control_status") != "RECOVERY_READ_ONLY",
            "AUTHORITY_LOST", "Recovery remains read-only")
    if p.get("verification_id") is not None:
        record = core.store.get(scope, KIND, p["verification_id"])
        require(record["status"] == "PASSED", "STATE_CONFLICT", "Local verification must have passed")
    else:
        passed = [row for row in core.store.find(scope, KIND) if row["status"] == "PASSED"]
        require(passed, "NOT_FOUND", "No passed local verification is available")
        # Store.find returns insertion order; break timestamp ties by that order.
        record = max(enumerate(passed), key=lambda item: (item[1].get("created_at", 0), item[0]))[1]
    checkout_root = Path(project["workspace"]).resolve()
    coco_home = core.store.root.resolve()
    deliveries_root = coco_home / "deliveries"
    targets_root = deliveries_root / ".targets"
    explicit_output = "output_dir" in p
    if explicit_output:
        raw = p["output_dir"]
        require(isinstance(raw, str) and raw.strip() and "\0" not in raw,
                "INPUT_INVALID", "output_dir must be a nonempty path")
        expanded = Path(raw).expanduser()
        require(expanded.is_absolute() and ".." not in expanded.parts,
                "INPUT_INVALID", "output_dir must be an absolute path without '..' segments")
        output_dir = _normalize_platform_root_symlinks(expanded)
    else:
        output_dir = materialized_delivery_path(coco_home, scope, record["verification_id"])
    return {
        "scope": scope,
        "record": dict(record),
        "checkout_root": checkout_root,
        "coco_home": coco_home,
        "deliveries_root": deliveries_root,
        "targets_root": targets_root,
        "explicit_output": explicit_output,
        "output_dir": output_dir,
        "target_branch": project.get("target_branch", "main"),
    }


def execute_materialize_local(plan):
    scope = plan["scope"]
    record = plan["record"]
    checkout_root = plan["checkout_root"]
    coco_home = plan["coco_home"]
    deliveries_root = plan["deliveries_root"]
    targets_root = plan["targets_root"]
    explicit_output = plan["explicit_output"]
    output_dir = plan["output_dir"]

    def protect_target():
        message = "Materialization output_dir must be a non-symlink path outside the checkout and CoCo state"
        require(not any(path.is_symlink() for path in (output_dir, *output_dir.parents)),
                "WORKSPACE_CONFLICT", message)
        resolved = output_dir.resolve()
        require(not resolved.is_relative_to(checkout_root) and not checkout_root.is_relative_to(resolved),
                "WORKSPACE_CONFLICT", "Materialization output_dir must be outside the registered project checkout")
        require(resolved != coco_home and not coco_home.is_relative_to(resolved),
                "WORKSPACE_CONFLICT", "Materialization output_dir cannot overwrite or contain COCO_HOME")
        if resolved.is_relative_to(coco_home):
            require(resolved != deliveries_root and resolved.is_relative_to(deliveries_root)
                    and not resolved.is_relative_to(targets_root),
                    "WORKSPACE_CONFLICT", "Inside COCO_HOME, output_dir must be a subdirectory under deliveries/")
        if os.path.lexists(output_dir):
            st = os.lstat(output_dir)
            require(stat.S_ISDIR(st.st_mode), "WORKSPACE_CONFLICT",
                    "Materialization output_dir cannot overwrite an existing non-directory file")
            if explicit_output and not resolved.is_relative_to(deliveries_root):
                receipt = _target_receipt_path(deliveries_root, resolved)
                is_empty = not any(output_dir.iterdir())
                if not is_empty and not receipt.is_file():
                    raise DeliveryError(
                        "WORKSPACE_CONFLICT",
                        "Refusing to overwrite an existing non-empty directory not materialized by CoCo; "
                        "choose a new or empty output_dir.",
                    )
        return resolved

    try:
        resolved_target = protect_target()
        _, common = _repo(str(checkout_root))
        temp_parent = _verification_tmp_parent(coco_home, checkout_root)
        lock_dir = temp_parent if temp_parent is not None else Path(gettempdir())
        lock_path = Path(lock_dir) / f"coco-materialize-{sha256(str(resolved_target).encode('utf-8')).hexdigest()[:16]}.lock"
        with lock_path.open("a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                with TemporaryDirectory(prefix="coco-local-materialize-", dir=temp_parent) as directory:
                    repo = Path(directory) / "repo"
                    repo.mkdir()
                    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
                    env.update(HOME=directory, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")

                    def git(*args, check=True):
                        return _git(repo, "-c", "user.name=CoCo Local Verification", "-c", "user.email=local-verification@example.invalid",
                                    "-c", "commit.gpgsign=false", *args, env=env, check=check)

                    merge = _combine_tree(repo, common, record, git)
                    require(merge is None, "EVIDENCE_STALE", "Verified commits no longer combine cleanly")
                    tree = git("rev-parse", "HEAD^{tree}").stdout.decode("ascii").strip()
                    require(tree == record["combined_tree"], "EVIDENCE_STALE", "Materialized tree differs from verified evidence")
                    resolved_target = protect_target()
                    output_dir.parent.mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(prefix=".coco-materialize-", dir=output_dir.parent) as staging:
                        fresh = Path(staging) / "tree"
                        fresh.mkdir()
                        git("checkout-index", "-a", f"--prefix={fresh}/")
                        resolved_target = protect_target()
                        previous = Path(staging) / "previous"
                        if os.path.lexists(output_dir):
                            output_dir.rename(previous)
                        try:
                            fresh.rename(output_dir)
                        except OSError:
                            if os.path.lexists(previous):
                                previous.rename(output_dir)
                            raise
                    if explicit_output and not resolved_target.is_relative_to(deliveries_root):
                        targets_root.mkdir(parents=True, exist_ok=True, mode=0o700)
                        _target_receipt_path(deliveries_root, resolved_target).write_text(
                            canonical({"output_dir": str(resolved_target), "scope_id": scope,
                                       "verification_id": record["verification_id"]}),
                            encoding="utf-8",
                        )
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except OSError as exc:
        raise DeliveryError("WORKSPACE_CONFLICT", f"Failed to materialize delivery directory: {exc}") from exc
    resolved_output = str(output_dir.resolve())
    return {"verification_id": record["verification_id"], "combined_tree": record["combined_tree"],
            "output_dir": resolved_output, "materialized_delivery_dir": resolved_output,
            "test_commit": record.get("test_commit"), "develop_commit": record.get("develop_commit"),
            "target_branch": plan["target_branch"]}


def materialize_local(core, scope, p, caller):
    return execute_materialize_local(prepare_materialize_local(core, scope, p, caller))


def _run(workspace, inputs, settings, executable, *, home=None):
    root, common = _repo(str(workspace))
    temp_parent = _verification_tmp_parent(home, root)
    isolation = {}
    with TemporaryDirectory(prefix="coco-local-verify-", dir=temp_parent) as directory:
        evidence = _run_in_directory(workspace, common, inputs, settings, executable, home, directory, isolation)
    isolation["cleaned_up"] = True
    return evidence


def _run_in_directory(workspace, common, inputs, settings, executable, home, directory, isolation):
    repo = Path(directory) / "repo"
    scratch = Path(directory) / "scratch"
    evidence_dir = Path(directory) / "evidence"
    repo.mkdir()
    scratch.mkdir()
    evidence_dir.mkdir()
    env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL") if key in os.environ}
    env.update(HOME=str(scratch), TMPDIR=str(scratch), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPYCACHEPREFIX=str(scratch / "pycache"))
    executable, pytest_version, python_version = _select_pytest(workspace, scratch, executable, env)
    isolation.update(
        work_dir_parent=str(Path(directory).parent.resolve()),
        work_dir_mode=f"{stat.S_IMODE(Path(directory).stat().st_mode):04o}",
        tmpdir=str(scratch), python_executable=executable,
        coco_home_tmp_isolated=(home is not None and
                                Path(directory).parent.resolve() == Path(home).resolve() / "tmp"),
        cleaned_up=False,
    )
    git_env = {**env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}

    def git(*args, check=True):
        return _git(repo, "-c", "user.name=CoCo Local Verification", "-c", "user.email=local-verification@example.invalid",
                    "-c", "commit.gpgsign=false", *args, env=git_env, check=check)

    junit = evidence_dir / "junit.xml"
    targets = settings["test_targets"]
    command = [executable, "-m", "pytest", "-q", "--junitxml=../evidence/junit.xml",
               "-p", "no:cacheprovider", "--", *targets]
    base, test, develop = (inputs[f"{role}_commit"] for role in ("base", "test", "develop"))
    evidence = {"input_order": ["test", "develop"], "combined_tree": None, "command": command,
                "isolation_mode": "temporary_git_repository", "isolation": isolation,
                "required_cases_mode": ("explicit" if settings["required_cases"] is not None
                                        else "auto_discovered_all_tests"),
                "test_targets": targets,
                "wall_seconds": settings["wall_seconds"], "exit_code": None, "stdout": "", "stderr": "",
                "tool_versions": {"git": os.fsdecode(git("--version").stdout).strip(),
                                  "python": python_version, "pytest": pytest_version},
                "passed_cases": [], "failed_cases": [], "skipped_cases": [], "tree_mutated": False}
    required = settings["required_cases"]
    merge = _combine_tree(repo, common, inputs, git)
    if merge is not None:
        return {**evidence, "status": "FAILED", "failure_class": "COMBINATION_CONFLICT",
                "required_cases": required or [], "missing_required_cases": required or [],
                "stdout": merge.stdout.decode("utf-8", errors="replace"),
                "stderr": merge.stderr.decode("utf-8", errors="replace")}
    tree = git("rev-parse", "HEAD^{tree}").stdout
    evidence["combined_tree"] = tree.decode("ascii").strip()
    if required is None:
        required = _discover(git, base, test, targets)
    evidence["required_cases"] = required
    timed_out = False
    try:
        result = subprocess.run(command, cwd=repo, env=env, capture_output=True, timeout=settings["wall_seconds"])
        evidence["exit_code"] = result.returncode
    except subprocess.TimeoutExpired as error:
        result = error
        timed_out = True
    evidence.update(stdout=(result.stdout or b"").decode("utf-8", errors="replace"),
                    stderr=(result.stderr or b"").decode("utf-8", errors="replace"))
    post_tree = git("rev-parse", "HEAD^{tree}", check=False)
    status = git("status", "--porcelain=v1", "-z", "--untracked-files=all", check=False)
    mutated = bool(post_tree.returncode or post_tree.stdout != tree or status.returncode or status.stdout)
    try:
        passed, failed, skipped = _cases(junit)
    except ElementTree.ParseError:
        passed, failed, skipped = [], [], []
        if not timed_out and evidence["exit_code"] == 0:
            failed.append("Invalid pytest JUnit evidence")
    missing = [case for case in required if not any(_matches(p, case) for p in passed)
               or any(_matches(s, case) for s in skipped)]
    exit_code = evidence["exit_code"]
    if timed_out:
        failure = "EXECUTION_TIMEOUT"
    # Pytest uses exit code 5 specifically for an empty collection.
    elif failed or (exit_code != 0 and (exit_code != 5 or passed or skipped)):
        failure = "VERIFICATION_TESTS_FAILED"
    elif not passed:
        failure = "VERIFICATION_ZERO_TESTS"
    elif missing:
        failure = "VERIFICATION_REQUIRED_CASES_MISSING"
    elif mutated:
        failure = "VERIFICATION_TREE_MUTATED"
    else:
        failure = None
    return {**evidence, "status": "FAILED" if failure else "PASSED", "failure_class": failure,
            "tree_mutated": mutated, "missing_required_cases": missing,
            "passed_cases": passed, "failed_cases": failed, "skipped_cases": skipped}


def persist(core, scope, prepared):
    verification_id, checkout, tasks, attempts, oracle, evidence = prepared
    store = core.store
    existing = _find(store, scope, KIND, verification_id)
    require(registered_checkout_digest(core.project(scope)) == checkout, "EVIDENCE_STALE",
            "Project authority, workspace or run changed during local verification")
    if existing:
        return existing
    require(all(_find(store, scope, "task", task["task_id"]) == task for task in tasks)
            and all(_find(store, scope, "attempt", attempt["attempt_id"]) == attempt for attempt in attempts)
            and (oracle is None or _find(store, scope, "oracle", oracle["oracle_id"]) == oracle),
            "EVIDENCE_STALE", "Task, attempt or Oracle changed during local verification")
    test, develop = tasks
    closed = []
    if evidence["status"] != "PASSED":
        outcome = "evidence_incomplete"
    elif develop.get("deliver_to", "pr") != "local":
        outcome = "local_verified_remote_target_pending"
    else:
        outcome = "completed_local"
        closed.append(develop["task_id"])
        if test.get("deliver_to") == "local" and test["state"] == "OUTPUT_READY":
            closed.append(test["task_id"])
    evidence.update(
        delivery_outcome=outcome,
        closed_task_ids=closed,
        stdout_sha256=sha256(evidence.get("stdout", "").encode("utf-8")).hexdigest(),
        stderr_sha256=sha256(evidence.get("stderr", "").encode("utf-8")).hexdigest(),
    )
    portable_isolation = (
        {
            key: value for key, value in evidence["isolation"].items()
            if key in {"work_dir_mode", "coco_home_tmp_isolated", "cleaned_up"}
        }
        if isinstance(evidence.get("isolation"), dict)
        else None
    )
    portable_evidence = {
        key: (portable_isolation if key == "isolation" else value)
        for key, value in evidence.items()
        if key not in {"authority_epoch", "stdout", "stderr"}
    }
    evidence_ref = store.object_put(scope, canonical(portable_evidence))
    verification = {"local_verification_id": verification_id, "local_verification_ref": evidence_ref,
                    "verified_combined_tree": evidence["combined_tree"], "delivery_outcome": outcome}
    for task in (develop, test):
        task_id = task["task_id"]
        if task_id in closed:
            store.put(scope, "task", task_id, {**task, **verification, "state": "DONE", "completion_tier": "local",
                      "completion_review_ref": evidence_ref, "verified_output_ref": task["output_manifest_ref"]}, task["revision"])
        elif task_id == develop["task_id"] and outcome == "local_verified_remote_target_pending":
            store.put(scope, "task", task_id, {**task, **verification}, task["revision"])
    if closed:
        unlock_ready_tasks(store, scope)
    return store.put(scope, KIND, verification_id, {**evidence, "evidence_ref": evidence_ref}, None)


def local_verification_evidence_metadata(value):
    """Validate local verification evidence and normalize the host interpreter entry for portability checks."""
    if (not isinstance(value, dict)
            or value.get("isolation_mode") != "temporary_git_repository"
            or "verification_id" not in value
            or "combined_tree" not in value):
        return None
    command = value.get("command")
    if (not isinstance(command, list) or len(command) < 4
            or command[1:4] != ["-m", "pytest", "-q"]
            or not isinstance(command[0], str) or not command[0].strip()):
        return None
    return {**value, "command": ["python", *command[1:]]}
