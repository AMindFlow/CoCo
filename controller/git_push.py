"""Push one verified task ref via its repository-scoped GitHub App."""

from base64 import b64encode
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider

from . import delivery
from .errors import DeliveryError, require
from .github_flow import _require_branch, _required_text, _requires_pr, _sha, _write_transaction
from .outputs import validate_git_changes
from .planned_handoff import assert_authority
from .permissions import require_github_identity_mode, require_supported_permission
from . import pr_sync
from .storage import Store, canonical, digest
from .workspaces import validate_workspace


_OPERATION = "pull_request.branch_push"
_FIELDS = {"scope_id", "task_id", "request_id", "expected_revision", "expected_commit"}
_RECONCILE_FIELDS = {"scope_id", "task_id", "request_id", "original_request_id"}
_AUTH_ENV = "COCO_GIT_PUSH_AUTH_HEADER"


class _GitPushUnconfirmed(DeliveryError):
    def __init__(self, reason, **facts):
        super().__init__("OPERATION_UNKNOWN", "Git did not confirm the exact push")
        self.diagnostic = {"reason": reason, **facts}


def _git_push_diagnostic(store, scope, operation):
    row = store.db.execute("SELECT json_extract(data,'$.git_push_diagnostic') FROM outbox WHERE scope=? AND id=?",
                           (scope, operation)).fetchone()
    return json.loads(row[0]) if row and row[0] is not None else None


def _mark_git_push_unknown(store, scope, operation, diagnostic):
    if diagnostic is not None:
        store.db.execute("UPDATE outbox SET data=json_set(data,'$.git_push_diagnostic',json(?)) WHERE scope=? AND id=?",
                         (canonical(diagnostic), scope, operation))
    store.db.execute("UPDATE outbox SET status='UNKNOWN' WHERE scope=? AND id=? AND status='DISPATCHED'",
                     (scope, operation))
    return diagnostic if diagnostic is not None else _git_push_diagnostic(store, scope, operation)


def validate_branch_payload(payload, *, reconcile=False):
    require(isinstance(payload, dict), "INPUT_INVALID", "Supply a branch command input object")
    if reconcile:
        require(payload.keys() == _RECONCILE_FIELDS, "INPUT_INVALID", "Supply scope, task, and both request IDs")
        for field in _RECONCILE_FIELDS:
            _required_text(payload, field)
        return
    require(not (payload.keys() - _FIELDS), "INPUT_INVALID", "Unexpected branch.push input fields")
    for field in ("scope_id", "task_id", "request_id"):
        _required_text(payload, field)
    revision = payload.get("expected_revision")
    require(type(revision) is int and revision > 0
            and ("expected_commit" not in payload or _sha(payload["expected_commit"])),
            "INPUT_INVALID", "Supply the task row revision and an optional full commit ID")


def _git_command(root):
    return ["git", "--no-replace-objects", "-C", str(root), "-c", f"core.hooksPath={os.devnull}",
            "-c", "protocol.allow=never"]


def _git_environment():
    return {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "NETRC": os.devnull, "GIT_TERMINAL_PROMPT": "0"}


def _local_git(root, *args, check=True, input_bytes=None, commit_time=None):
    environment = _git_environment()
    if commit_time is not None:
        environment["GIT_AUTHOR_DATE"] = environment["GIT_COMMITTER_DATE"] = f"@{commit_time} +0000"
    input_options = {"stdin": subprocess.DEVNULL} if input_bytes is None else {"input": input_bytes}
    try:
        result = subprocess.run([*_git_command(root), *args], env=environment,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=120, check=False, **input_options)
    except (OSError, subprocess.TimeoutExpired):
        raise DeliveryError("BRANCH_SOURCE_UNAVAILABLE", "Cannot read the pinned Git objects") from None
    require(not check or result.returncode == 0, "BRANCH_SOURCE_UNAVAILABLE", "Cannot read the pinned Git objects")
    return result


def _scratch_commits(source, bare, commits):
    algorithm = "sha1" if len(commits[0]) == 40 else "sha256"
    _local_git(bare.parent, "init", "--bare", "--template=", f"--object-format={algorithm}", str(bare))
    _local_git(source, "pack-objects", str(bare / "objects" / "pack" / "verified"), "--revs",
               input_bytes=("\n".join(commits) + "\n").encode("ascii"))
    for commit in commits:
        _local_git(bare, "cat-file", "-e", commit + "^{commit}")


def _push_git(root, url, token, pin, *, proxy_url=None):
    ref = pin["ref"]
    expected = pin["previous_sha"] or ""
    environment = _git_environment()
    environment["GIT_ALLOW_PROTOCOL"] = "https"
    environment[_AUTH_ENV] = "Authorization: Basic " + b64encode(("x-access-token:" + token).encode()).decode("ascii")
    command = [*_git_command(root), "-c", "protocol.https.allow=always", "-c", "http.followRedirects=false",
               "-c", "http.sslVerify=true", "-c", f"http.proxy={proxy_url or ''}", "-c", "credential.helper=",
               "-c", "http.emptyAuth=true", f"--config-env=http.{url}.extraHeader={_AUTH_ENV}",
               "push", "--porcelain", "--no-verify", "--no-tags", "--recurse-submodules=no",
               f"--force-with-lease={ref}:{expected}", "--", url, f"{pin['head_sha']}:{ref}"]
    try:
        result = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=120, check=False)
    except subprocess.TimeoutExpired:
        raise _GitPushUnconfirmed("timeout") from None
    except OSError as exc:
        facts = {"errno": exc.errno} if type(exc.errno) is int else {}
        raise _GitPushUnconfirmed("spawn_error", **facts) from None
    # Porcelain reports an already up-to-date ref as '='. In particular, a concurrent
    # creation at our desired SHA must never be treated as an App-created ref.
    fields = [line.split(b"\t") for line in result.stdout.splitlines()]
    updates = [(flag, status) for flag, source, status in (line for line in fields if len(line) == 3)
               if source.endswith(b":" + ref.encode())]
    if any(flag == b"=" or (flag == b"!" and status.startswith((b"[rejected]", b"[remote rejected]")))
           for flag, status in updates):
        return "REJECTED"
    if result.returncode == 0 and {flag for flag, _ in updates} in ({b"*"}, {b" "}):
        return "UPDATED"
    raise _GitPushUnconfirmed("process_exit", exit_code=result.returncode, target_porcelain=bool(updates))


@contextmanager
def _task_lock(store, scope, task_id):
    directory = store.root / "branch-push-locks"
    directory.mkdir(mode=0o700, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(directory / digest([scope, task_id]), flags, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _stored(store, scope, kind, key):
    row = store.db.execute("SELECT * FROM records WHERE scope=? AND kind=? AND id=?", (scope, kind, key)).fetchone()
    return {**json.loads(row["data"]), "revision": row["revision"]} if row else None


def _scratch(source, root, pin, task):
    bundle = root / "input.bundle"
    bare = root / "push.git"
    ref = pin["ref"]
    head = pin["head_sha"]
    _local_git(source, "bundle", "create", str(bundle), ref)
    advertised = _local_git(root, "bundle", "list-heads", str(bundle)).stdout.splitlines()
    require(advertised == [f"{head} {ref}".encode()], "EVIDENCE_STALE", "Task branch moved after verification")
    algorithm = "sha1" if len(head) == 40 else "sha256"
    _local_git(root, "init", "--bare", "--template=", f"--object-format={algorithm}", str(bare))
    _local_git(bare, "bundle", "unbundle", str(bundle))
    require(_local_git(bare, "rev-parse", head + "^{tree}").stdout.strip() == pin["tree"].encode(),
            "EVIDENCE_STALE", "Bundled Git tree does not match the output receipt")
    require(_local_git(bare, "merge-base", "--is-ancestor", pin["base_commit"], head, check=False).returncode == 0,
            "EVIDENCE_STALE", "The verified base is not an ancestor of the pinned commit")
    if pin["previous_sha"]:
        require(_local_git(bare, "merge-base", "--is-ancestor", pin["previous_sha"], head, check=False).returncode == 0,
                "BRANCH_NON_FAST_FORWARD", "The pinned commit does not extend the prior App-pushed commit")
    paths = validate_git_changes(bare, pin["base_commit"], head, task["owned_paths"], git=_local_git,
                                 phase_sync=task.get("phase_sync"))
    permissions = {"contents": "write"}
    if pin.get("phase_sync"):
        permissions["pull_requests"] = "read"
    if any(path.startswith(".github/workflows/") for path in paths):
        permissions["workflows"] = "write"
    return bare, permissions


class GitBranchPush:
    def __init__(self, store, *, provider=None, adapter_factory=GitHubAdapter.for_repository_id, push_git=_push_git):
        self.store = store
        self.provider = provider
        self.adapter_factory = adapter_factory
        self.push_git = push_git

    def _context(self, scope, task_id, caller):
        project = self.store.get(scope, "project", scope)
        assert_authority(project)
        task = self.store.get(scope, "task", task_id)
        coordinator = caller.role in {"leader", "operator"} and not caller.delegated
        own_task = caller.role == task["role"] and caller.task_id == task_id
        require(coordinator or own_task, "PERMISSION_REQUIRED", "Caller cannot push this task's branch")
        require_supported_permission(project)
        return project, task

    def _lookup(self, caller, request, fingerprint):
        row = self.store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                                    (caller.identity, request)).fetchone()
        if row:
            require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
            return json.loads(row["response"])
        return None

    def _pin(self, scope, project, task, payload):
        require(task["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Task revision changed")
        require(_requires_pr(task) and task["state"] in {"OUTPUT_READY", "VERIFYING", "DONE"}
                and not task.get("pending_change_id"), "BRANCH_EVIDENCE_REQUIRED", "Task has no current PR output")
        repository_id = project["repository_id"]
        require(repository_id.isascii() and repository_id.isdecimal() and int(repository_id) > 0,
                "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
        require(task.get("current_attempt_id") and task.get("output_manifest_ref"),
                "BRANCH_EVIDENCE_REQUIRED", "Task requires a verified Git output and completed attempt")
        attempt = self.store.get(scope, "attempt", task["current_attempt_id"])
        require(attempt["state"] == "SUCCEEDED" and attempt.get("terminal_confirmed")
                and attempt["task_revision"] == task["task_revision"], "BRANCH_EVIDENCE_REQUIRED",
                "Task's verified Git output requires a confirmed successful attempt")
        workspace = validate_workspace(project, task, allow_advanced=True)
        head, ref = workspace["head"], workspace["branch"]
        require(ref.startswith("refs/heads/feature/") and _require_branch(ref), "INPUT_INVALID",
                "Branch push requires the verified task feature branch")
        require(head in task.get("verified_git_commits", ()) and head != workspace["base_commit"]
                and payload.get("expected_commit", head) == head, "EVIDENCE_STALE",
                "Task branch does not match the requested verified Git HEAD")
        manifest = json.loads(self.store.object_get(scope, task["output_manifest_ref"]))
        item = next((item for item in manifest["outputs"] if item.get("source_kind") == "git_commit"
                     and item.get("commit") == head), None)
        require(item is not None, "BRANCH_EVIDENCE_REQUIRED", "Task is missing its normalized Git output receipt")
        receipt = json.loads(self.store.object_get(scope, item["ref"]))
        require(receipt["schema_version"] == 1 and receipt["kind"] == "git_commit" and receipt["commit"] == head
                and receipt["base_commit"] == workspace["base_commit"] and receipt["task_id"] == task["task_id"]
                and receipt["task_revision"] == task["task_revision"] and _sha(receipt["tree"]),
                "EVIDENCE_STALE", "Git receipt no longer matches the task, base, and commit")
        for child in receipt["objects"]:
            self.store.object_get(scope, child["ref"])
        pin = {"scope_id": scope, "repository_id": int(repository_id), "authority_epoch": project["epoch"],
               "task_id": task["task_id"], "task_revision": task["task_revision"], "task_row_revision": task["revision"],
               "attempt_id": attempt["attempt_id"], "attempt_revision": attempt["revision"], "role": task["role"],
               "ref": ref, "head_sha": head, "base_commit": receipt["base_commit"], "tree": receipt["tree"],
               "git_output_receipt_ref": item["ref"]}
        owner = self._owner(scope, pin)
        pin["previous_sha"] = owner["head_sha"] if owner else None
        if sync := task.get("phase_sync"):
            require(owner and owner["head_sha"] in {sync["head_sha"], head}, "BRANCH_REMOTE_CONFLICT",
                    "The confirmed Test branch no longer matches the prepared sync")
            if owner["head_sha"] == sync["head_sha"]:
                pin["phase_sync"] = sync
        return workspace["workspace"], pin

    def _owner(self, scope, pin):
        owner = _stored(self.store, scope, "branch_push", digest([pin["repository_id"], pin["ref"]]))
        if owner:
            require(owner["task_id"] == pin["task_id"] and owner["role"] == pin["role"], "BRANCH_REMOTE_CONFLICT",
                    "The branch is already bound to another task App")
        return owner

    def _identity(self, pin):
        if self.provider is None:
            self.provider = InstallationTokenProvider(self.store.root / "github-apps.json")
        project = self.store.get(pin["scope_id"], "project", pin["scope_id"])
        identity_mode = getattr(self.provider, "identity_mode", "distinct_role_apps")
        require_github_identity_mode(project, identity_mode)
        identities = self.provider.identities(pin["repository_id"], permissions_by_role={pin["role"]: pin["permissions"]})
        identity = identities[pin["role"]]
        return identities, {key: identity[key] for key in ("app_id", "installation_id")}

    def _verify_pin(self, pin, caller):
        project, task = self._context(pin["scope_id"], pin["task_id"], caller)
        attempt = self.store.get(pin["scope_id"], "attempt", pin["attempt_id"])
        require(project["epoch"] == pin["authority_epoch"] and int(project["repository_id"]) == pin["repository_id"]
                and task["revision"] == pin["task_row_revision"] and attempt["revision"] == pin["attempt_revision"],
                "EVIDENCE_STALE", "Project authority or task inputs changed before the branch push")

    def _reserve(self, pin, caller, request, fingerprint):
        scope = pin["scope_id"]
        with _write_transaction(self.store):
            self._verify_pin(pin, caller)
            owner = self._owner(scope, pin)
            require((owner["head_sha"] if owner else None) == pin["previous_sha"], "STATE_CONFLICT",
                    "The prior App push changed during validation")
            if owner:
                require(all(owner[key] == pin[key] for key in ("app_id", "installation_id")),
                        "BRANCH_REMOTE_CONFLICT", "The branch was bound by a different App installation")
            active = self.store.db.execute(
                "SELECT 1 FROM outbox WHERE kind=? AND status IN ('PREPARED','DISPATCHED','UNKNOWN')"
                " AND json_extract(data,'$.repository_id')=? AND json_extract(data,'$.ref')=?",
                (_OPERATION, pin["repository_id"], pin["ref"]),
            ).fetchone()
            require(active is None, "OPERATION_UNKNOWN", "An earlier branch push must be reconciled first")
            operation = delivery.operation_marker(_OPERATION, request=request, caller=caller.identity, **pin)
            self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                                  (operation, scope, _OPERATION, "PREPARED", canonical(pin)))
            self.store.db.execute("INSERT INTO commands VALUES(?,?,?,?)",
                                  (caller.identity, request, fingerprint, canonical({"operation_id": operation})))
        return operation

    def _finish(self, operation, pin, caller, request, *, evidence=None, error=None, unknown=False, diagnostic=None):
        scope = pin["scope_id"]
        with _write_transaction(self.store):
            if unknown:
                saved = _mark_git_push_unknown(self.store, scope, operation, diagnostic)
                if saved is not None:
                    error.details["git_push_diagnostic"] = saved
            else:
                result = {**pin, "operation_id": operation, "evidence": evidence}
                if error:
                    status = "REJECTED"
                    response = {"error": error.as_dict()}
                else:
                    project, task = self._context(scope, pin["task_id"], caller)
                    require(project["epoch"] == pin["authority_epoch"], "AUTHORITY_LOST", "Project authority changed")
                    owner = self._owner(scope, pin)
                    if pin.get("phase_sync"):
                        result.update(pr_sync.adopt_push(self.store, scope, task, pin))
                    self.store.put(scope, "branch_push", digest([pin["repository_id"], pin["ref"]]), result,
                                   owner["revision"] if owner else None)
                    status = "CONFIRMED"
                    cursor = self.store.event(scope, "branch.push", {"operation_id": operation, "task_id": pin["task_id"]})
                    response = {"accepted": True, "result": result, "events_cursor": cursor}
                self.store.db.execute("UPDATE outbox SET status=? WHERE id=?", (status, operation))
                self.store.db.execute("UPDATE commands SET response=? WHERE request_id=?"
                                      " AND json_extract(response, '$.operation_id')=?",
                                      (canonical(response), request, operation))
        if error:
            raise error from None
        return response

    def _adapter(self, pin):
        identities, identity = self._identity(pin)
        require(all(pin[key] == value for key, value in identity.items()), "BRANCH_REMOTE_CONFLICT",
                "Configured role App differs from the prepared operation")
        identity_mode = getattr(self.provider, "identity_mode", "distinct_role_apps")
        mode = {"identity_mode": identity_mode} if identity_mode == "shared_app" else {}
        return self.adapter_factory(pin["repository_id"], role=pin["role"], identities=identities,
                                    token_provider=self.provider, **mode)

    def _deliver(self, operation, pin, caller, request, *, scratch=None):
        dispatched = scratch is None
        try:
            adapter = self._adapter(pin)
            role, branch = pin["role"], pin["ref"].removeprefix("refs/heads/")
            remote = adapter.branch_head(role, branch)
            if dispatched:
                require(remote == pin["head_sha"], "OPERATION_UNKNOWN", "Remote branch does not yet confirm the pinned push")
                if pin.get("phase_sync"):
                    pr_sync.check_push(adapter, pin, observed_update=True)
                return self._finish(operation, pin, caller, request, evidence="reconciled_remote_head")
            require(remote == pin["previous_sha"], "BRANCH_REMOTE_CONFLICT",
                    "Remote branch does not match this task's previously confirmed App push")
            if remote == pin["head_sha"]:
                return self._finish(operation, pin, caller, request, evidence="verified_existing_app_head")
            if pin.get("phase_sync"):
                pr_sync.check_push(adapter, pin, observed_update=False)
            token = adapter.lease_token(role)
            with _write_transaction(self.store):
                self._verify_pin(pin, caller)
                self.store.db.execute("UPDATE outbox SET status='DISPATCHED' WHERE id=?", (operation,))
            dispatched = True
            url = f"https://github.com/{adapter.owner}/{adapter.repo}.git"
            outcome = self.push_git(scratch, url, token, pin, proxy_url=self.provider.git_https_proxy)
            if outcome == "REJECTED":
                dispatched = False
                raise DeliveryError("BRANCH_REMOTE_CONFLICT", "Git rejected the exact branch update")
            if outcome == "UPDATED" and adapter.branch_head(role, branch) == pin["head_sha"]:
                if pin.get("phase_sync"):
                    pr_sync.check_push(adapter, pin, observed_update=True)
                return self._finish(operation, pin, caller, request, evidence="git_update_and_remote_head")
            raise DeliveryError("OPERATION_UNKNOWN", "Check the prepared push against the remote branch before proceeding")
        except (DeliveryError, delivery.DeliveryError) as exc:
            if dispatched:
                error = DeliveryError("OPERATION_UNKNOWN", "The prepared push requires remote reconciliation",
                                      details={"operation_id": operation})
            else:
                error = DeliveryError(exc.code, str(exc), details={"operation_id": operation})
            diagnostic = exc.diagnostic if isinstance(exc, _GitPushUnconfirmed) else None
            return self._finish(operation, pin, caller, request, error=error, unknown=dispatched, diagnostic=diagnostic)

    def _resume(self, prior, caller, request):
        if "error" in prior:
            error = prior["error"]
            raise DeliveryError(error["code"], error["message"], details=error["details"])
        if prior.get("accepted"):
            return prior
        operation = prior["operation_id"]
        row = self.store.db.execute("SELECT status,data FROM outbox WHERE id=?", (operation,)).fetchone()
        pin = json.loads(row["data"])
        pin.pop("git_push_diagnostic", None)
        if row["status"] == "PREPARED":
            error = DeliveryError("BRANCH_PUSH_NOT_DISPATCHED", "The prior invocation ended before dispatch",
                                  details={"operation_id": operation})
            return self._finish(operation, pin, caller, request, error=error)
        return self._deliver(operation, pin, caller, request)

    def execute(self, payload, caller):
        validate_branch_payload(payload)
        scope, task_id, request = (payload[key] for key in ("scope_id", "task_id", "request_id"))
        require(caller.role == "operator" or caller.project_id == scope, "PERMISSION_REQUIRED",
                "Authenticated caller belongs to another project")
        fingerprint = digest(["branch.push", payload])
        with _task_lock(self.store, scope, task_id):
            project, task = self._context(scope, task_id, caller)
            prior = self._lookup(caller, request, fingerprint)
            if prior:
                return self._resume(prior, caller, request)
            source, pin = self._pin(scope, project, task, payload)
            with TemporaryDirectory(prefix="coco-git-push-", dir=self.store.root) as directory:
                scratch, pin["permissions"] = _scratch(source, Path(directory).resolve(), pin, task)
                _, identity = self._identity(pin)
                pin.update(identity)
                operation = self._reserve(pin, caller, request, fingerprint)
                return self._deliver(operation, pin, caller, request, scratch=scratch)

    def reconcile(self, payload, caller):
        validate_branch_payload(payload, reconcile=True)
        scope, task_id, original = (payload[key] for key in ("scope_id", "task_id", "original_request_id"))
        require(caller.role == "operator" or caller.project_id == scope, "PERMISSION_REQUIRED",
                "Authenticated caller belongs to another project")
        request = "branch-push:" + original
        with _task_lock(self.store, scope, task_id):
            self._context(scope, task_id, caller)
            matches = self.store.db.execute(
                "SELECT caller,response FROM commands AS c JOIN outbox AS o ON o.id=coalesce("
                "json_extract(c.response, '$.operation_id'), json_extract(c.response, '$.result.operation_id'),"
                "json_extract(c.response, '$.error.details.operation_id'))"
                " WHERE c.request_id=? AND o.scope=? AND o.kind=? AND json_extract(o.data,'$.task_id')=?",
                (request, scope, _OPERATION, task_id),
            ).fetchall()
            own = [match for match in matches if match["caller"] == caller.identity]
            coordinator = caller.role in {"leader", "operator"} and not caller.delegated
            eligible = own or (matches if coordinator else [])
            require(eligible, "BRANCH_PUSH_NOT_DISPATCHED", "Original branch push has no dispatch intent for this task")
            require(len(eligible) == 1, "STATE_CONFLICT", "Original request matches multiple branch push operations")
            match = eligible[0]
            origin = {"original_caller_identity": match["caller"], "original_request_id": original}
            try:
                result = self._resume(json.loads(match["response"]), caller, request)
            except DeliveryError as exc:
                status = "UNKNOWN" if exc.code == "OPERATION_UNKNOWN" else "REJECTED"
                raise DeliveryError(exc.code, str(exc), details={**exc.details, **origin, "operation_status": status}) from None
            return {**result, "result": {**result["result"], **origin}}


def run_branch_push(home, payload, caller):
    store = Store(home)
    try:
        inner = {**payload, "request_id": "branch-push:" + payload["request_id"]}
        try:
            return GitBranchPush(store).execute(inner, caller)
        except (DeliveryError, delivery.DeliveryError) as exc:
            if exc.code == "OPERATION_UNKNOWN":
                raise
            raise DeliveryError(exc.code, str(exc), details={**exc.details, "operation_status": "REJECTED"}) from None
    finally:
        store.close()


def run_branch_push_reconcile(home, payload, caller):
    store = Store(home)
    try:
        return GitBranchPush(store).reconcile(payload, caller)
    finally:
        store.close()
