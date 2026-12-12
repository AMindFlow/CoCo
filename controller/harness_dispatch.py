"""Admission and durable results for task-independent managed harness execution."""

from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import time
import uuid

from adapters.cli_harnesses import _ADAPTER_BY_HARNESS, MANAGED_ADAPTERS, resolve_cli_invocation, safe_flag_value
from adapters.wakeup_harnesses import validate_wakeup

from . import stages
from .errors import DeliveryError, require
from .home_security import require_private_home
from .observability import request_secrets
from .recovery import _machine_path, _OMIT, _portable, _sha
from .runner import environment_secrets, redact_text
from .storage import canonical, digest

KIND = "harness_dispatch"
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}
_PROBE_PREFIX = ("artifacts", "ui-probe")
_MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024
_MACHINE_PATH_TOKEN = re.compile(
    r"""(?i)(?:(?<![\w/])(?:file:|~/|~\\|[a-z]:[\\/]|\\\\)[^\s<>"'`]+"""
    r"""|(?<![\w/<])/(?!/)[A-Za-z0-9._-]+(?:/[^\s<>"'`]*)*)"""
)


def _parts(value, field):
    require(isinstance(value, str) and value.strip() and not _machine_path(value)
            and not any(ord(ch) < 32 or 127 <= ord(ch) <= 159 or ch == "\\" for ch in value)
            and ".." not in value.split("/"), "INPUT_INVALID", f"{field} requires a relative POSIX path")
    return tuple(segment for segment in value.split("/") if segment not in {"", "."})


def _open_fd(root, parts, *, directory):
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    current = os.open(root.anchor, dir_flags)
    segments = (*root.parts[1:], *parts)
    try:
        for i, part in enumerate(segments):
            flags = dir_flags if directory or i + 1 < len(segments) else os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            child = os.open(part, flags, dir_fd=current)
            os.close(current)
            current = child
        info = os.fstat(current)
        if not directory:
            if not stat.S_ISREG(info.st_mode):
                raise OSError("Attachment is not a regular file")
            if info.st_size > _MAX_ATTACHMENT_BYTES:
                raise OSError("Attachment exceeds maximum allowed size")
        return current, str(root.joinpath(*parts))
    except BaseException:
        os.close(current)
        raise


def _open_path(root, parts, *, directory):
    fd, path = _open_fd(root, parts, directory=directory)
    os.close(fd)
    return path


def _open_attachment(root, home_root, scope, parts, *, persisted_only):
    if not persisted_only:
        try:
            return _open_fd(root, parts, directory=False)
        except FileNotFoundError:
            if parts[:2] != _PROBE_PREFIX:
                raise
    return _open_fd(home_root, ("projects", digest(scope), *parts), directory=False)


def resolve_paths(home, scope, workspace, cwd_relpath, relpaths, *, persisted_only=False):
    """Check each descendant via its parent descriptor, without following symlinks."""
    root = Path(workspace).resolve()
    home_root = Path(home).resolve()
    try:
        cwd = _open_path(root, _parts(cwd_relpath, "cwd_relpath"), directory=True)
        attachments = []
        for value in relpaths:
            parts = _parts(value, "attachment_relpaths")
            require(parts, "INPUT_INVALID", "Attachment must name a file")
            fd, path = _open_attachment(root, home_root, scope, parts, persisted_only=persisted_only)
            os.close(fd)
            attachments.append(path)
    except OSError as exc:
        raise DeliveryError("INPUT_INVALID", "Working directory and attachments must exist inside their registered roots without symlinks") from exc
    return cwd, attachments


def stage_attachments(stage_dir, home, scope, workspace, cwd_relpath, relpaths, *, screenshot_digests=None):
    """Verify paths via O_NOFOLLOW descriptors and copy attachments into a private immutable spool directory."""
    root = Path(workspace).resolve()
    home_root = Path(home).resolve()
    try:
        cwd = _open_path(root, _parts(cwd_relpath, "cwd_relpath"), directory=True)
        if not relpaths:
            return cwd, [], []
        stage_root = Path(stage_dir)
        stage_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(stage_root, 0o700)
        resolved_sources = []
        staged = []
        for idx, value in enumerate(relpaths):
            parts = _parts(value, "attachment_relpaths")
            require(parts, "INPUT_INVALID", "Attachment must name a file")
            fd, source_path = _open_attachment(root, home_root, scope, parts,
                                               persisted_only=screenshot_digests is not None)
            try:
                stream = os.fdopen(fd, "rb")
            except BaseException:
                os.close(fd)
                raise
            with stream as src:
                data = src.read(_MAX_ATTACHMENT_BYTES + 1)
            if len(data) > _MAX_ATTACHMENT_BYTES:
                raise OSError("Attachment exceeds maximum allowed size")
            if screenshot_digests is not None:
                require(sha256(data).hexdigest() == screenshot_digests[idx],
                        "EVIDENCE_STALE", "Staged screenshot differs from the verification receipt")
            safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", parts[-1]) or "attachment"
            dst = stage_root / f"{idx:02d}-{safe_name}"
            mode = 0o400 if screenshot_digests is not None else 0o600
            dst_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
            try:
                out_stream = os.fdopen(dst_fd, "wb")
            except BaseException:
                os.close(dst_fd)
                raise
            with out_stream as out:
                out.write(data)
            resolved_sources.append(source_path)
            staged.append(str(dst.resolve()))
    except OSError as exc:
        raise DeliveryError("INPUT_INVALID", "Working directory and attachments must exist inside their registered roots without symlinks") from exc
    return cwd, resolved_sources, staged


def validate_selection(p):
    groups = p["config_groups"]
    require(groups and all(isinstance(g, str) and g.strip() for g in groups),
            "INPUT_INVALID", "Provide nonempty configuration groups")
    ordered = p.get("ordered_option_ids")
    if ordered is not None:
        require(ordered and all(isinstance(key, str) and key.strip() for key in ordered)
                and len(set(ordered)) == len(ordered), "INPUT_INVALID", "Provide distinct, nonempty option IDs")
    constraints = p.get("constraints", {})
    require(constraints.keys() <= {"harness", "model", "effort"}, "INPUT_INVALID", "Unknown resource constraint")
    for key, value in constraints.items():
        values = value if isinstance(value, list) else [value]
        require(values and all(safe_flag_value(item) and item.strip() for item in values),
                "INPUT_INVALID", f"Invalid resource constraint: {key}")


def managed_adapter(core, option):
    harness = option["entry"]["harness"]
    return _ADAPTER_BY_HARNESS.get(harness) or _ADAPTER_BY_HARNESS.get(core.harness_family(option))


def has_capacity(core, group, capacity):
    return (capacity["available_for_admission"] > 0
            and not any(a["state"] == "QUEUED" for _, a in core._eligible_waiters(group)))


def select(core, p, project, *, prefer_outside=()):
    groups = p["config_groups"]
    ordered = p.get("ordered_option_ids")
    roles = [p["role"]] if "role" in p else (
        ["visual_review", "review"] if p["purpose"] == "visual_review" else ["review", "test"])
    eligible_options = False
    for role in roles:
        candidates = core.candidates(role, groups, project=project, constraints=p.get("constraints"))
        options = {}
        for option in candidates["candidates"]:
            adapter = managed_adapter(core, option)
            if adapter in MANAGED_ADAPTERS:
                options[option["option_id"]] = (option, adapter)
        keys = ordered if ordered is not None else sorted(
            options, key=lambda key: options[key][0]["model_family"] in prefer_outside)
        for key in keys:
            if key not in options:
                continue
            eligible_options = True
            option, adapter = options[key]
            group = option["config_group"]
            if has_capacity(core, group, candidates["capacity_by_group"][group]):
                return option, adapter, candidates
    if eligible_options:
        raise DeliveryError("RESOURCE_CAPACITY_FULL", "Managed harness slots are occupied",
                            details={"recoverable_action": "Retry after an active attempt finishes."})
    raise DeliveryError("RESOURCE_UNAVAILABLE", "No available managed harness for the requested roles and constraints",
                        details={"recoverable_action": "Configure and observe a managed harness for one of the requested roles.",
                                 "roles": roles})


def dispatch(core, scope, p, *, screenshot_digests=None):
    project = core.project(scope)
    require(project["control_status"] == "RUNNING" and project["state"] != "CANCELLED",
            "STATE_CONFLICT", "Project is not dispatching")
    require_private_home(core.store.root)
    sandbox_mode = p.get("sandbox_mode", "read_only")
    purpose = p["purpose"]
    require(sandbox_mode == "read_only",
            "INPUT_INVALID", "Auxiliary harness.dispatch requires a read-only sandbox; use task.dispatch for worktree-bound writes")
    timeout = p.get("timeout_seconds", 300)
    require(10 <= timeout <= 3600, "INPUT_INVALID", "timeout_seconds must be within 10..3600")
    prompt = p["prompt"]
    require(bool(prompt.strip()) and len(prompt.encode("utf-8")) <= 131072 and "\x00" not in prompt, "INPUT_INVALID",
            "Prompt must be non-empty, at most 131072 UTF-8 bytes, and contain no NUL")

    validate_selection(p)

    relpaths, refs = p.get("attachment_relpaths", []), p.get("input_refs", [])
    require(len(relpaths) <= 16, "INPUT_INVALID", "At most 16 attachments are supported")
    require(len(refs) <= 16 and all(_sha(ref) for ref in refs), "INPUT_INVALID",
            "Provide at most 16 lowercase object digests")
    cwd_relpath = p.get("cwd_relpath", ".")
    cwd, attachments = resolve_paths(core.store.root, scope, project["workspace"], cwd_relpath, relpaths,
                                     persisted_only=screenshot_digests is not None)
    sensitive = (*request_secrets.get(), *environment_secrets())
    require(all(redact_text(path, sensitive) == path for path in [cwd, *attachments, *relpaths]),
            "INPUT_INVALID", "Working directory and attachments must not contain credential values")
    sections = [f"Purpose: {purpose}", redact_text(prompt, sensitive)]
    for ref in refs:
        try:
            content = core.store.object_get(scope, ref).decode("utf-8")
        except DeliveryError as exc:
            if exc.code != "RECOVERY_INCOMPLETE":
                raise
            raise DeliveryError("NOT_FOUND", "Input object is missing from this project") from exc
        except UnicodeDecodeError:
            raise DeliveryError("INPUT_INVALID", "Input objects must contain UTF-8 text") from None
        content = redact_text(content, sensitive).replace("\x00", "\\0")
        sections.append(f"Read-only input {ref}:\n{content}")
    if attachments and screenshot_digests is None:
        entries = [f"- {relpath} ({os.path.relpath(path, cwd)})" for relpath, path in zip(relpaths, attachments)]
        sections.append("Read-only attachments (path relative to the working directory in parentheses):\n" + "\n".join(entries))

    callback = validate_wakeup(p["callback"]) if "callback" in p else None
    if callback and callback["harness"] == "file_signal":
        require(not Path(callback["signal_path"]).resolve().is_relative_to(core.store.root.resolve()),
                "INPUT_INVALID", "signal_path must be outside Controller state")

    option, adapter, candidates = select(core, p, project)
    selected = {key: option[key] for key in ("option_id", "config_group")}
    selected.update({key: option["entry"].get(key) for key in ("model", "effort", "harness")})
    require(all(value is None or redact_text(value, sensitive) == value for value in selected.values()),
            "LAUNCH_PLAN_INVALID", "Resource option metadata must not contain credential values")
    invocation = resolve_cli_invocation({"mode": "cli", "adapter": adapter},
                                        requested_model=selected["model"], requested_effort=selected["effort"])
    dispatch_id, attempt_id = str(uuid.uuid4()), str(uuid.uuid4())
    run_id = stages.run_id(project)
    context = {"auxiliary": True, "sandbox_mode": sandbox_mode, "prompt": "\n\n".join(sections)}
    if screenshot_digests is None:
        context.update(workspace=cwd, attachment_paths=attachments)
    else:
        context["screenshot_digests"] = screenshot_digests
    now = time.time()
    core.store.put(scope, "attempt", attempt_id, {
        "attempt_id": attempt_id, "project_id": scope, "task_id": None, "auxiliary": True,
        "dispatch_id": dispatch_id, "run_id": run_id, "epoch": project["epoch"],
        "option": option, "option_id": selected["option_id"], "config_group": selected["config_group"],
        "configuration_revision": candidates["configuration_revision"],
        "policy_revision": candidates["policy_revision"], "probe_revision": candidates["probe_revision"],
        "requested_model": selected["model"], "requested_effort": selected["effort"],
        "state": "STARTING", "created_at": now, "began_at": now, "invocation": invocation,
        "workspace": cwd, "context_ref": core.store.object_put(scope, canonical(context)),
        "context_transport": "env_path", "delegated_start": True, "max_execution_wall_seconds": timeout,
        **({"managed_visual_review": True} if screenshot_digests is not None else {}),
    }, None)
    record = core.store.put(scope, KIND, dispatch_id, {
        "dispatch_id": dispatch_id, "attempt_id": attempt_id, "run_id": run_id, "purpose": purpose,
        "sandbox_mode": sandbox_mode, "selected_option": selected, "status": "RUNNING",
        "deadline": now + timeout, "cwd_relpath": cwd_relpath, "attachment_relpaths": relpaths,
        "verification_id": p.get("verification_id"), "callback": callback,
        "notify_on": p.get("notify_on", "wave_terminal"), "wakeup_receipt": None,
        "output_ref": None, "output_excerpt": None, "error": None,
    }, None)
    return view(record)


def view(record):
    return {key: record[key] for key in ("dispatch_id", "attempt_id", "purpose", "sandbox_mode", "status",
                                        "selected_option", "output_ref", "output_excerpt", "error", "wakeup_receipt")}


def portable_text(value, sensitive):
    text = _MACHINE_PATH_TOKEN.sub("[REDACTED PATH]", redact_text(value, sensitive)).strip()
    text = "[REDACTED PATH]" if _machine_path(text) else text
    portable = _portable(text, ())
    return "[REDACTED]" if portable is _OMIT else portable


def finish(core, scope, attempt, *, status, output="", error=None, failure_class=None, extra_sensitive=()):
    """Persist output and release capacity in the same SQLite transaction."""
    store = core.store
    dispatch_id = attempt["dispatch_id"]
    record = store.get(scope, KIND, dispatch_id)
    if record["status"] in TERMINAL:
        return
    sensitive = (*request_secrets.get(), *environment_secrets(), *extra_sensitive)
    evaluation = None
    if status == "SUCCEEDED" and attempt.get("managed_visual_review"):
        from .visual_review import parse_output

        try:
            evaluation = parse_output(output, sensitive)
            output = canonical(evaluation)
        except DeliveryError as exc:
            status, failure_class, error, output = "FAILED", exc.code, str(exc), ""
    else:
        output = portable_text(output, sensitive)
    option = record["selected_option"]
    evidence = {"dispatch_id": dispatch_id, "purpose": record["purpose"], "status": status, "output_text": output}
    if evaluation is not None:
        evidence["evaluation"] = evaluation
    for field in ("model", "harness", "effort"):
        value = option[field]
        evidence["selected_" + field] = None if value is None else portable_text(value, sensitive)

    output_ref = store.object_put(scope, canonical(evidence))
    store.put(scope, "evidence", output_ref, {"evidence_ref": output_ref, "run_id": record["run_id"]}, None)
    attempt.update(state=status, terminal_confirmed=True, ended_at=time.time(), output_ref=output_ref)
    attempt.pop("suspect_diagnostics", None)
    if failure_class:
        attempt["failure_class"] = failure_class
    if error:
        attempt["error"] = portable_text(error, sensitive)[:1200]
    result = core.save(scope, "attempt", attempt["attempt_id"], attempt)
    record.update(status=status, output_ref=output_ref, output_excerpt=output[:1200], error=result.get("error"))
    store.put(scope, KIND, dispatch_id, record, record["revision"])
    store.event(scope, "harness.terminal", {"dispatch_id": dispatch_id, "attempt_id": attempt["attempt_id"],
                                            "run_id": record["run_id"], "status": status})
    core._finish_cancel(scope)
    return result
