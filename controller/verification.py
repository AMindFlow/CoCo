"""Build and verify the exact combined inputs of independent Test and Develop PRs."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from adapters.github_auth import InstallationTokenProvider

from . import delivery
from .ci_checkout import checkout_binding, checkout_selection, evaluate_checkout
from .errors import DeliveryError, require
from .git_push import _GitPushUnconfirmed, _git_push_diagnostic, _local_git, _mark_git_push_unknown, _push_git, _scratch_commits, _task_lock
from .github_flow import GitHubFlow, _gate_error, _require_branch, _required_text, _requires_pr, _sha, _write_transaction
from .observability import correlation
from .permissions import require_supported_permission
from .planned_handoff import assert_authority
from .stages import INITIAL_RUN_ID, run_id
from .storage import canonical, digest


RETRY = "verification.retry"
RETRY_DECISION = "verification_retry"
COMMANDS = {"verification.prepare", "verification.observe", "verification.reconcile", RETRY}
_ROLE = "integrate"
_OPERATION = "pull_request.verification_set"
_SYNC_PUSH_SOURCE = "54591d52415e01119080994e0c9da399682f4b9c"
_PREPARE_PUSH_UNKNOWN = "Reconcile the prepared verification ref before continuing"
_RETRY_PUSH_UNKNOWN = "Reconcile the retried verification ref before continuing"


def validate_verification_payload(command, payload):
    require(command in COMMANDS and isinstance(payload, dict), "INPUT_INVALID", "Unsupported verification command")
    fields = {"scope_id", "request_id"}
    fields |= {"test_task_id", "develop_task_id"} if command == "verification.prepare" else {"verification_id"}
    for field in fields:
        _required_text(payload, field)
    if "verification_id" in fields:
        value = payload["verification_id"]
        require(len(value) == 64 and _sha(value), "INPUT_INVALID", "Use the prepared verification record ID")
    if command != "verification.reconcile":
        fields.add("expected_revision")
        require(type(payload.get("expected_revision")) is int and payload["expected_revision"] > 0,
                "INPUT_INVALID", "An existing revision is required")
    if command == RETRY:
        fields.add("decision_ref")
        _required_text(payload, "decision_ref")
    if command == "verification.observe":
        evidence = {"workflow_run_id", "run_attempt", "artifact_id"}
        try:
            checkout_selection({key: payload.get(key) for key in evidence})
        except delivery.DeliveryError as exc:
            raise _gate_error(exc) from None
        fields |= evidence
    require(payload.keys() == fields, "INPUT_INVALID", "Use the exact verification command fields")


def retry_exit_evidence(store, scope, reference):
    require(isinstance(reference, str), "INPUT_INVALID", "A scoped push completion evidence object is required")
    try:
        evidence = json.loads(store.object_get(scope, reference))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise DeliveryError("INPUT_INVALID", "Use a structured push completion evidence object") from None
    require(isinstance(evidence, dict) and evidence.keys() in (
                {"original_job_id", "completed_event_seq", "source_commit"},
                {"previous_job_id", "completed_event_seq"})
            and type(evidence["completed_event_seq"]) is int and evidence["completed_event_seq"] > 0,
            "INPUT_INVALID", "Reference the original or previous push job and its completed event")
    job_id = evidence["previous_job_id"] if "previous_job_id" in evidence else evidence["original_job_id"]
    require(isinstance(job_id, str) and bool(job_id), "INPUT_INVALID", "Provide the push job ID")
    if "original_job_id" in evidence:
        require(evidence["source_commit"] == _SYNC_PUSH_SOURCE, "EVIDENCE_STALE",
                "The evidence does not identify the supported historical synchronous push")
    return evidence


def read_retry_proxy(store):
    proxy = InstallationTokenProvider(store.root / "github-apps.json").git_https_proxy
    require(proxy is not None, "GITHUB_APP_CONFIG_INVALID", "Configure the approved Git HTTPS push proxy")
    return proxy


def retry_transport_digest(proxy):
    return digest(["git_https", "tls_verify", "no_redirects", proxy])


def _completed_push(store, scope, project, verification_id, operation_id, job_id, event_seq, command, message):
    job = store.get(scope, "job", job_id)
    completed = store.db.execute("SELECT data FROM events WHERE scope=? AND seq=? AND kind='job.completed'",
                                 (scope, event_seq)).fetchone()
    event = json.loads(completed["data"]) if completed else {}
    error = job.get("error") or {}
    require(job["command"] == command and job["status"] == "UNKNOWN"
            and job.get("remote_operation_id") == operation_id and job.get("verification_id") == verification_id
            and job.get("run_id", INITIAL_RUN_ID) == run_id(project)
            and error.get("code") == "OPERATION_UNKNOWN" and error.get("message") == message
            and event.get("job_id") == job["job_id"] and event.get("status") == "UNKNOWN",
            "EVIDENCE_STALE", "The synchronous push completion was not verified")
    source = store.original_job_input(scope, job)
    require(source is not None, "EVIDENCE_STALE", "The verification request ledger does not match")
    caller, payload = source
    payload.pop("run_id", None)
    payload["request_id"] = "github-flow:" + payload["request_id"]
    fingerprint = digest([command, payload])
    inner = store.db.execute("SELECT digest,response FROM commands WHERE caller=? AND request_id=?",
                             (caller, payload["request_id"])).fetchone()
    require(inner is not None and inner["digest"] == fingerprint
            and json.loads(inner["response"]) == {"operation_id": operation_id, "verification_id": verification_id},
            "EVIDENCE_STALE", "The request does not identify this verification dispatch")
    return job, event, payload, {"caller": caller, "request_id": payload["request_id"], "digest": fingerprint}


def _original_push_completion(store, scope, project, record, evidence):
    job, _, payload, request = _completed_push(store, scope, project, record["verification_id"], record["operation_id"],
        evidence["original_job_id"], evidence["completed_event_seq"], "verification.prepare", _PREPARE_PUSH_UNKNOWN)
    require(all(payload.get(f"{role}_task_id") == record["basis"][role]["task_id"] for role in ("test", "develop")),
            "EVIDENCE_STALE", "The original verification request targets a different pair")
    error = job["error"]
    return {**evidence, "error": {"code": error["code"], "message": error["message"]}}, request


def _followup_binding(store, scope, project, record, previous, target, evidence, transport_digest):
    require(transport_digest is not None, "EVIDENCE_STALE", "The retry decision must bind the private Git transport")
    job, event, payload, request = _completed_push(store, scope, project, record["verification_id"], record["operation_id"],
        evidence["previous_job_id"], evidence["completed_event_seq"], RETRY, _RETRY_PUSH_UNKNOWN)
    diagnostic = job.get("git_push_diagnostic", {})
    require(request == previous["request"] and payload["decision_ref"] == previous["decision_ref"]
            and payload["verification_id"] == record["verification_id"]
            and event.get("remote_operation_id") == record["operation_id"]
            and event.get("git_push_diagnostic") == diagnostic
            and diagnostic.get("reason") == "process_exit" and type(diagnostic.get("exit_code")) is int
            and diagnostic["exit_code"] >= 0 and type(diagnostic.get("target_porcelain")) is bool,
            "EVIDENCE_STALE", "The latest retry has no matching Git process exit receipt")
    decision = store.get(scope, "decision", previous["decision_ref"])
    approved = decision.get(RETRY_DECISION) or {}
    require(decision["kind"] == RETRY_DECISION and decision["authentication_source"] == "operator_cli"
            and decision["recorded_by"] == request["caller"]
            and all(approved.get(key) == target[key] for key in target if key != "verification_revision")
            and approved.get("verification_revision") == payload["expected_revision"] == record["revision"] - 1,
            "EVIDENCE_STALE", "The previous dispatch is not bound to its consumed retry decision")
    original = approved["original_completion"]
    original_evidence = {key: original[key] for key in ("original_job_id", "completed_event_seq", "source_commit")}
    completion, origin = _original_push_completion(store, scope, project, record, original_evidence)
    require(completion == original and origin == record["retry"]["origin"] == approved["origin"],
            "EVIDENCE_STALE", "The previous retry is bound to a different original write")
    return {"original_completion": completion, "origin": origin, "transport_digest": transport_digest,
            "previous_completion": {**evidence, "decision_ref": previous["decision_ref"],
                                    "git_push_diagnostic": diagnostic}}


def retry_decision_binding(store, scope, project, verification_id, expected_revision, reference, evidence,
                           transport_digest):
    require(isinstance(verification_id, str) and len(verification_id) == 64 and _sha(verification_id)
            and type(expected_revision) is int and expected_revision > 0,
            "INPUT_INVALID", "Provide a verification record ID and its current revision")
    record = store.get(scope, "verification_set", verification_id)
    require(record["revision"] == expected_revision, "STATE_CONFLICT", "Verification record revision changed")
    followup = "previous_job_id" in evidence
    require(record["state"] == "PUSH_UNKNOWN" and followup == ("retry" in record),
            "STATE_CONFLICT", "Bind an unsettled verification to the latest push attempt")
    basis = record["basis"]
    operation_id = record["operation_id"]
    require(basis["project_id"] == scope and basis["authority_epoch"] == project["epoch"]
            and str(basis["repository_id"]) == project["repository_id"], "AUTHORITY_LOST",
            "The original push belongs to another project authority")
    require(verification_id == digest(basis) == record["verification_id"] and _sha(record["tested_sha"])
            and record["branch"] == "verification/" + verification_id and operation_id == delivery.operation_marker(
                "verification-ref", scope=scope, basis=verification_id, sha=record["tested_sha"]),
            "EVIDENCE_STALE", "The original verification target does not match its durable basis")
    intent = store.db.execute("SELECT status,data FROM outbox WHERE scope=? AND id=? AND kind=?",
                              (scope, operation_id, _OPERATION)).fetchone()
    require(intent is not None and intent["status"] == "UNKNOWN", "EVIDENCE_STALE",
            "The original verification dispatch is not an unsettled write")
    saved = json.loads(intent["data"])
    require(all(saved.get(key) == record.get(key) for key in ("verification_id", "operation_id", "basis", "branch",
                                                             "tested_sha", "tree", "stages", "retry", "retry_attempts")),
            "EVIDENCE_STALE", "The verification record and original dispatch disagree")
    target = {
        "scope_id": scope, "run_id": run_id(project), "authority_epoch": project["epoch"],
        "repository_id": basis["repository_id"], "verification_id": verification_id,
        "verification_revision": expected_revision, "operation_id": operation_id,
        "ref": f"refs/heads/{record['branch']}", "tested_sha": record["tested_sha"],
        "basis_digest": digest(basis),
    }
    if followup:
        previous = record["retry_attempts"][-1] if "retry_attempts" in record else record["retry"]
        proof = _followup_binding(store, scope, project, record, previous, target, evidence, transport_digest)
    else:
        completion, origin = _original_push_completion(store, scope, project, record, evidence)
        proof = {"original_completion": completion, "origin": origin}
    return {**target, "exit_evidence_ref": reference, **proof}


def _policy(project):
    github = project.get("policy", {}).get("github", {})
    checkout = github.get("verification_checkout")
    checks, pairs = github.get("verification_checks"), github.get("pr_pairs")
    require(isinstance(checkout, dict) and type(checkout.get("workflow_id")) is int and checkout["workflow_id"] > 0
            and checkout.get("workflow_path") and _sha(checkout.get("workflow_blob"))
            and isinstance(checks, list) and checks and isinstance(pairs, list) and pairs,
            "VERIFICATION_POLICY_REQUIRED", "Configure independent PR pairs, approved verification workflow, and exact required checks")
    return {"checkout": checkout, "checks": checks, "pairs": pairs,
            "required": github.get("combined_verification_required") is True}


def _compose(source, folder, basis):
    commits = [basis["base_sha"], basis["develop"]["head_sha"], basis["test"]["head_sha"]]
    require(all(len(commit) == len(commits[0]) for commit in commits), "VERIFICATION_SOURCE_UNAVAILABLE",
            "Verification commits must be from the same Git object format")
    bare = folder / "verification.git"
    _scratch_commits(source, bare, commits)
    stamp = max(map(int, _local_git(bare, "show", "-s", "--format=%ct", *commits).stdout.split()))
    current = commits[0]
    stages = []
    for role in ("develop", "test"):
        source_sha = basis[role]["head_sha"]
        ancestry = _local_git(bare, "merge-base", "--is-ancestor", source_sha, current, check=False)
        require(ancestry.returncode in {0, 1}, "VERIFICATION_SOURCE_UNAVAILABLE", "Cannot verify combination ancestry")
        if ancestry.returncode == 0:
            stages.append({"role": role, "source_sha": source_sha, "commit": current, "already_included": True})
            continue
        merged = _local_git(bare, "merge-tree", "--write-tree", current, source_sha, check=False)
        require(merged.returncode != 1, "VERIFICATION_MERGE_CONFLICT", "Resolve the combination conflict in the source pull requests")
        require(merged.returncode == 0, "VERIFICATION_SOURCE_UNAVAILABLE", "Git could not form the exact source combination")
        tree = merged.stdout.splitlines()[0].decode("ascii")
        current = _local_git(bare, "-c", "user.name=CoCo Integrate", "-c", "user.email=coco@users.noreply.github.com",
                             "commit-tree", tree, "-p", current, "-p", source_sha,
                             "-m", f"Verify {role} in the independent PR combination", commit_time=stamp).stdout.decode("ascii").strip()
        stages.append({"role": role, "source_sha": source_sha, "commit": current, "tree": tree, "already_included": False})
    require(current != basis["base_sha"], "VERIFICATION_NO_CHANGES", "Both pull requests are already included in the phase")
    return bare, {"tested_sha": current, "tree": _local_git(bare, "rev-parse", current + "^{tree}").stdout.decode("ascii").strip(),
                  "stages": stages}


class VerificationFlow:
    def __init__(self, store, adapter, *, push_git=_push_git):
        self.store = store
        self.adapter = adapter
        self.github = GitHubFlow(store, adapter)
        self.push_git = push_git

    def _project(self, scope):
        project = self.store.get(scope, "project", scope)
        assert_authority(project)
        repository = project["repository_id"]
        require(repository.isascii() and repository.isdecimal() and int(repository) > 0,
                "GITHUB_REPOSITORY_UNBOUND", "Bind the numeric GitHub repository ID")
        require_supported_permission(project)
        return project

    def _inputs(self, scope, project, test_task_id, develop_task_id):
        policy = _policy(project)
        pair = {"test_task_id": test_task_id, "develop_task_id": develop_task_id}
        require(test_task_id != develop_task_id and policy["pairs"].count(pair) == 1
                and sum(test_task_id in configured.values() or develop_task_id in configured.values()
                        for configured in policy["pairs"]) == 1,
                "VERIFICATION_PAIR_MISMATCH", "Bind the approved independent Test and Develop pull requests")
        target = _require_branch(project["target_branch"])
        require(target.startswith("phase/"), "VERIFICATION_PAIR_MISMATCH", "Verify a configured phase target")
        bound = {"project_id": scope, "repository_id": int(project["repository_id"]), "authority_epoch": project["epoch"],
                 "baseline_ref": project["baseline_ref"], "spec_revision": project.get("effective_specs_digest") or project["baseline_ref"],
                 "target": target, "policy_digest": digest(policy), "order": ["develop", "test"]}
        for role, ident in (("test", test_task_id), ("develop", develop_task_id)):
            task, pr = self.github._task_pr(scope, ident)
            attempt = self.store.get(scope, "attempt", pr["attempt_id"])
            require(task["role"] == role and _requires_pr(task) and task["state"] in {"OUTPUT_READY", "VERIFYING", "DONE"}
                    and task.get("verified_git_commits") and task.get("output_manifest_ref")
                    and attempt["task_id"] == ident and attempt["state"] == "SUCCEEDED" and attempt.get("terminal_confirmed"),
                    "VERIFICATION_SOURCE_UNVERIFIED", "Each source needs verified current task Git output")
            bound[role] = {"task_id": ident, "task_revision": task["task_revision"], "brief_digest": task["brief_digest"],
                           "output_manifest_ref": task["output_manifest_ref"], "attempt_id": pr["attempt_id"],
                           "pr_number": pr["number"], "head_ref": pr["head_ref"]}
        require(bound["test"]["pr_number"] != bound["develop"]["pr_number"], "VERIFICATION_PAIR_MISMATCH",
                "Verification must preserve independent source pull requests")
        return bound, policy

    def _remote_basis(self, scope, project, inputs):
        base = self.adapter.branch_sha(_ROLE, inputs["target"])
        require(_sha(base), "VERIFICATION_SOURCE_UNAVAILABLE", "Read the actual phase base")
        basis = {**inputs, "base_sha": base}
        for role in inputs["order"]:
            source = inputs[role]
            task, saved = self.github._task_pr(scope, source["task_id"])
            remote = self.adapter.pull_request(_ROLE, source["pr_number"])
            require(self.github._matches_pr(project, saved, remote) and remote.get("head_sha") in task["verified_git_commits"],
                    "VERIFICATION_SOURCE_UNVERIFIED", "Source PR head does not match the authorized task output")
            for ref in [source["output_manifest_ref"], *task.get("required_object_refs", [])]:
                self.store.object_get(scope, ref)
            if remote["merged"]:
                proof = saved.get("integration") or {}
                require(role == "develop" and task["state"] == "DONE" and proof.get("write_mode") in {"atomic_base", "native_merge_queue"}
                        and proof.get("head_sha") == remote["head_sha"] and _sha(remote["merge_commit_sha"])
                        and proof.get("merge_commit") == remote["merge_commit_sha"]
                        and self.adapter.is_ancestor(_ROLE, remote["merge_commit_sha"], base)
                        and self.adapter.is_ancestor(_ROLE, remote["head_sha"], base),
                        "VERIFICATION_SOURCE_UNVERIFIED", "Integrated Develop must be proven in the current phase base")
            else:
                require(remote["state"] == "open" and remote["base_sha"] == base
                        and self.adapter.branch_head(_ROLE, source["head_ref"]) == remote["head_sha"], "VERIFICATION_SOURCE_UNVERIFIED",
                        "Each open source pull request must target the current phase base")
            basis[role] = {**source, "head_sha": remote["head_sha"], "included": remote["merged"]}
        require(self.adapter.branch_sha(_ROLE, inputs["target"]) == base, "EVIDENCE_STALE",
                "Phase base changed while reading the combination inputs")
        return basis

    def _current(self, scope, project, test_task_id, develop_task_id):
        inputs, policy = self._inputs(scope, project, test_task_id, develop_task_id)
        return inputs, policy, self._remote_basis(scope, project, inputs)

    def required_record(self, scope, project, task_id, *, base_sha, head_sha):
        if not project.get("policy", {}).get("github", {}).get("combined_verification_required"):
            return None
        policy = _policy(project)
        matching = [pair for pair in policy["pairs"] if task_id in pair.values()]
        require(len(matching) == 1, "VERIFICATION_PAIR_MISMATCH", "Task must belong to one configured verification pair")
        _, _, basis = self._current(scope, project, **matching[0])
        role = "test" if task_id == matching[0]["test_task_id"] else "develop"
        require(basis["base_sha"] == base_sha and basis[role]["head_sha"] == head_sha,
                "EVIDENCE_STALE", "Combined verification inputs no longer match integration")
        record = self.github._find_record(scope, "verification_set", digest(basis))
        require(record and record["state"] == "PASS" and record["basis"] == basis,
                "INTEGRATION_COMBINATION_UNVERIFIED", "Current independent PR heads and phase base need a passed VerificationSet")
        require(self.adapter.branch_head(_ROLE, record["branch"]) == record["tested_sha"], "EVIDENCE_STALE",
                "The checked verification ref no longer identifies the tested combination")
        evidence = record["ci"]["checkout_evidence"]
        evaluate_checkout(policy["checks"], self.adapter.check_runs(_ROLE, evidence["reported_sha"]), evidence,
                          self._checkout_binding(record, policy))
        return record["evidence_ref"]

    def _checkout_binding(self, record, policy):
        basis = record["basis"]
        return checkout_binding(policy["checkout"], repository_id=basis["repository_id"], head_sha=record["tested_sha"],
                                base_sha=basis["base_sha"], tested_sha=record["tested_sha"],
                                workflow_commits=[basis["base_sha"], basis["develop"]["head_sha"], basis["test"]["head_sha"],
                                                  record["tested_sha"]], verification_ref=record["branch"])

    def _result(self, scope, command, caller, request, identity, record):
        fields = correlation(scope, {}, record=record, operation_id=record["operation_id"])
        cursor = self.store.event(scope, command, {**fields, "verification_id": record["verification_id"], "state": record["state"]})
        response = {"accepted": True, "result": record, "events_cursor": cursor}
        self.github._save_response(caller, request, identity, response)
        return response

    def execute(self, command, payload, caller):
        validate_verification_payload(command, payload)
        scope = payload["scope_id"]
        require(caller.role in {"operator", "leader"} and not caller.delegated
                and (caller.role == "operator" or caller.project_id == scope), "PERMISSION_REQUIRED",
                "An authenticated project coordinator must run verification")
        if command == RETRY:
            require(caller.role == "operator", "PERMISSION_REQUIRED",
                    "An operator must apply the approved verification retry")
        self._project(scope)
        fingerprint = digest([command, payload])
        request = payload["request_id"]
        try:
            if command == "verification.prepare":
                previous = self.github._command(caller, request, fingerprint)
                if previous and previous.get("accepted"):
                    return previous
                return self._prepare(scope, payload, caller, request, fingerprint, previous)
            verification_id = payload["verification_id"]
            with _task_lock(self.store, scope, "verification_" + verification_id):
                previous = self.github._command(caller, request, fingerprint)
                if previous and previous.get("accepted"):
                    return previous
                if command == RETRY:
                    return self._retry(scope, payload, caller, request, fingerprint, previous)
                return self._observe(scope, command, payload, caller, request, fingerprint)
        except delivery.DeliveryError as exc:
            raise _gate_error(exc) from None

    def _prepare(self, scope, payload, caller, request, fingerprint, previous):
        if previous:
            verification_id = previous["verification_id"]
            with _task_lock(self.store, scope, "verification_" + verification_id):
                record = self.store.get(scope, "verification_set", verification_id)
                return self._confirm(scope, record, caller, request, fingerprint, previous=True, dispatch=False)
        project = self._project(scope)
        require(project["revision"] == payload["expected_revision"], "STATE_CONFLICT", "Project revision changed")
        inputs, policy, basis = self._current(scope, project, payload["test_task_id"], payload["develop_task_id"])
        verification_id = digest(basis)
        branch = "verification/" + verification_id
        with _task_lock(self.store, scope, "verification_" + verification_id):
            if record := self.github._find_record(scope, "verification_set", verification_id):
                return self._confirm(scope, record, caller, request, fingerprint, previous=False, dispatch=False)
            require(self.adapter.branch_head(_ROLE, branch) is None, "VERIFICATION_REF_CONFLICT",
                    "An unowned remote verification ref already exists")
            path = project.get("workspace")
            require(path and Path(path).is_dir(), "WORKSPACE_REQUIRED", "Fetch the exact source commits into the authorized local workspace")
            with TemporaryDirectory(prefix="coco-verify-", dir=self.store.root) as directory:
                bare, result = _compose(Path(path), Path(directory).resolve(), basis)
                self._checkout_binding({**result, "basis": basis, "branch": branch}, policy)
                token = self.adapter.lease_token(_ROLE)
                require(self._remote_basis(scope, project, inputs) == basis, "EVIDENCE_STALE", "Source inputs changed before ref push")
                with _write_transaction(self.store):
                    current = self._project(scope)
                    require(current == project and self._inputs(scope, current, payload["test_task_id"], payload["develop_task_id"]) == (inputs, policy),
                            "EVIDENCE_STALE", "Verification inputs or authority changed before dispatch")
                    operation = delivery.operation_marker("verification-ref", scope=scope, basis=verification_id, sha=result["tested_sha"])
                    record = self.store.put(scope, "verification_set", verification_id, {**result, "basis": basis, "branch": branch,
                        "verification_id": verification_id, "operation_id": operation, "state": "PUSH_UNKNOWN"}, None)
                    self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                                          (operation, scope, _OPERATION, "DISPATCHED", canonical(record)))
                    self.github._save_response(caller, request, fingerprint, {"verification_id": verification_id, "operation_id": operation})
                    fields = correlation(scope, {}, record=record, operation_id=operation)
                    self.store.event(scope, "verification.prepared", {**fields, "verification_id": verification_id})
                url = f"https://github.com/{self.adapter.owner}/{self.adapter.repo}.git"
                pin = {"ref": f"refs/heads/{branch}", "head_sha": record["tested_sha"], "previous_sha": None}
                try:
                    outcome = self.push_git(bare, url, token, pin)
                except _GitPushUnconfirmed as exc:
                    raise self._unknown(scope, record, _PREPARE_PUSH_UNKNOWN,
                                        diagnostic=exc.diagnostic) from None
                if outcome == "REJECTED":
                    with _write_transaction(self.store):
                        record = self.store.put(scope, "verification_set", verification_id,
                                                {**record, "state": "REF_REJECTED"}, record["revision"])
                        self.store.db.execute("UPDATE outbox SET status='REJECTED' WHERE id=?", (operation,))
                    raise DeliveryError("VERIFICATION_REF_CONFLICT", "Git refused the exact new verification ref",
                                        details={"operation_status": "REJECTED", "operation_id": operation})
                if outcome != "UPDATED":
                    raise self._unknown(scope, record, _PREPARE_PUSH_UNKNOWN)
                return self._confirm(scope, record, caller, request, fingerprint, previous=True, dispatch=True)

    def _retry(self, scope, payload, caller, request, fingerprint, previous):
        verification_id = payload["verification_id"]
        record = self.store.get(scope, "verification_set", verification_id)
        if previous:
            return self._confirm(scope, record, caller, request, fingerprint, previous=True, dispatch=False)

        project = self._project(scope)
        decision = self.store.get(scope, "decision", payload["decision_ref"])
        require(decision["kind"] == RETRY_DECISION and decision["recorded_by"] == caller.identity
                and decision["authentication_source"] == "operator_cli", "PERMISSION_REQUIRED",
                "Use an approved verification retry recorded by this operator")
        binding = decision[RETRY_DECISION]
        evidence_ref = binding["exit_evidence_ref"]
        evidence = retry_exit_evidence(self.store, scope, evidence_ref)
        transport = binding.get("transport_digest")
        current_binding = retry_decision_binding(self.store, scope, project, verification_id,
                                                payload["expected_revision"], evidence_ref, evidence, transport)
        require(binding == current_binding, "EVIDENCE_STALE", "The retry decision binds another verification input")

        head = self.adapter.branch_head(_ROLE, record["branch"])
        if head == record["tested_sha"]:
            return self._confirm(scope, record, caller, request, fingerprint, previous=False, dispatch=False,
                                 observed_head=head, origin=binding["origin"])
        require(head is None, "VERIFICATION_REF_CONFLICT", "The verification ref is occupied by another commit")

        basis = record["basis"]
        task_ids = basis["test"]["task_id"], basis["develop"]["task_id"]
        inputs, policy, current_basis = self._current(scope, project, *task_ids)
        require(current_basis == basis, "EVIDENCE_STALE", "The original verification basis is no longer current")
        path = project.get("workspace")
        require(path and Path(path).is_dir(), "WORKSPACE_REQUIRED",
                "Fetch the exact source commits into the authorized local workspace")
        with TemporaryDirectory(prefix="coco-verify-", dir=self.store.root) as directory:
            bare, result = _compose(Path(path), Path(directory).resolve(), basis)
            require(all(result[key] == record[key] for key in ("tested_sha", "tree", "stages")), "EVIDENCE_STALE",
                    "The rebuilt verification commit does not match the original")
            self._checkout_binding(record, policy)
            token = self.adapter.lease_token(_ROLE)
            require(self._remote_basis(scope, project, inputs) == basis, "EVIDENCE_STALE",
                    "Source inputs changed before verification retry")
            head = self.adapter.branch_head(_ROLE, record["branch"])
            if head == record["tested_sha"]:
                return self._confirm(scope, record, caller, request, fingerprint, previous=False, dispatch=False,
                                     observed_head=head, origin=binding["origin"])
            require(head is None, "VERIFICATION_REF_CONFLICT", "The verification ref is occupied by another commit")
            push_options = {}
            if "previous_job_id" in evidence:
                proxy = read_retry_proxy(self.store)
                require(retry_transport_digest(proxy) == transport, "EVIDENCE_STALE",
                        "The approved Git HTTPS push transport changed")
                push_options = {"proxy_url": proxy}
            with _write_transaction(self.store):
                current = self._project(scope)
                require(current == project and self._inputs(scope, current, *task_ids) == (inputs, policy),
                        "EVIDENCE_STALE", "Verification inputs or authority changed before retry")
                require(retry_decision_binding(self.store, scope, current, verification_id, record["revision"],
                                               evidence_ref, evidence, transport) == binding,
                        "EVIDENCE_STALE", "The original push changed before verification retry")
                retry = {"decision_ref": payload["decision_ref"],
                         "request": {"caller": caller.identity, "request_id": request, "digest": fingerprint}}
                if "retry" in record:
                    key, history = "retry_attempts", [*record.get("retry_attempts", []), retry]
                else:
                    key, history = "retry", {**retry, "origin": binding["origin"]}
                record = self.store.put(scope, "verification_set", verification_id, {**record, key: history},
                                        record["revision"])
                operation = record["operation_id"]
                self.store.db.execute(
                    "UPDATE outbox SET status='DISPATCHED',data=json_set(data,?,json(?))"
                    " WHERE id=? AND scope=? AND kind=?",
                    ("$." + key, canonical(history), operation, scope, _OPERATION),
                )
                self.github._save_response(caller, request, fingerprint,
                                           {"verification_id": verification_id, "operation_id": operation})
                self.store.event(scope, "verification.retry_dispatched",
                                 {"verification_id": verification_id, "operation_id": operation,
                                  "decision_ref": payload["decision_ref"]})
            pin = {"ref": binding["ref"], "head_sha": record["tested_sha"], "previous_sha": None}
            url = f"https://github.com/{self.adapter.owner}/{self.adapter.repo}.git"
            try:
                outcome = self.push_git(bare, url, token, pin, **push_options)
            except _GitPushUnconfirmed as exc:
                raise self._unknown(scope, record, _RETRY_PUSH_UNKNOWN, diagnostic=exc.diagnostic) from None
            return self._confirm(scope, record, caller, request, fingerprint, previous=True,
                                 dispatch=outcome == "UPDATED")

    def _unknown(self, scope, record, message, *, cause_code=None, diagnostic=None, observe=False):
        operation = record["operation_id"]
        with _write_transaction(self.store):
            saved = _mark_git_push_unknown(self.store, scope, operation, diagnostic)
        details = {"operation_id": operation, "verification_id": record["verification_id"]}
        if saved is not None and (diagnostic is not None or observe):
            details.update(git_push_diagnostic=saved, task_ids=_verification_task_ids(record))
        if cause_code:
            details["cause_code"] = cause_code
        return DeliveryError("OPERATION_UNKNOWN", message, details=details)

    def _confirm(self, scope, record, caller, request, fingerprint, *, previous, dispatch, observed_head=None, origin=None):
        operation = record["operation_id"]
        if record["state"] == "REF_REJECTED":
            raise DeliveryError("VERIFICATION_REF_CONFLICT", "The exact verification ref was rejected",
                                details={"operation_status": "REJECTED", "operation_id": operation})
        if record["state"] == "PUSH_UNKNOWN":
            try:
                head = observed_head if observed_head is not None else self.adapter.branch_head(_ROLE, record["branch"])
            except delivery.DeliveryError as exc:
                raise self._unknown(scope, record, "Could not read the prepared verification ref",
                                    cause_code=exc.code, observe=not previous) from None
            if head != record["tested_sha"]:
                raise self._unknown(scope, record, "The remote verification ref has not confirmed the pinned combination",
                                    observe=not previous)
        with _write_transaction(self.store):
            project = self._project(scope)
            require(project["epoch"] == record["basis"].get("authority_epoch"), "AUTHORITY_LOST", "Verification operation belongs to another authority")
            if record["state"] == "PUSH_UNKNOWN":
                record = self.store.put(scope, "verification_set", record["verification_id"], {**record, "state": "PUSHED",
                    "push_evidence": "git_update_and_remote_head" if dispatch else "reconciled_remote_head"}, record["revision"])
                diagnostic = _git_push_diagnostic(self.store, scope, operation)
                outbox = {**record, "git_push_diagnostic": diagnostic} if diagnostic is not None else record
                self.store.db.execute("UPDATE outbox SET status='CONFIRMED',data=? WHERE id=?",
                                      (canonical(outbox), operation))
            response = {"accepted": True, "result": record, "events_cursor": self.store.event(scope, "verification.confirmed",
                        correlation(scope, {}, record=record, operation_id=operation))}
            self.github._save_response(caller, request, fingerprint, response, already_saved=previous)
            retry = record.get("retry")
            linked_commands = (retry["origin"], retry["request"],
                               *(attempt["request"] for attempt in record.get("retry_attempts", []))) if retry else (origin,)
            for linked in linked_commands:
                if linked is not None:
                    self.store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=? AND digest=?"
                                          " AND json_extract(response,'$.operation_id')=?",
                                          (canonical(response), linked["caller"], linked["request_id"], linked["digest"], operation))
            return response

    def _observe(self, scope, command, payload, caller, request, fingerprint):
        record = self.store.get(scope, "verification_set", payload["verification_id"])
        if command == "verification.reconcile":
            return self._confirm(scope, record, caller, request, fingerprint, previous=False, dispatch=False)
        require(record["revision"] == payload["expected_revision"] and record["state"] in {"PUSHED", "PASS", "FAIL", "BLOCKED"},
                "STATE_CONFLICT", "Confirm the verification ref and supply its current revision")
        project = self._project(scope)
        original = record["basis"]
        inputs, policy, basis = self._current(scope, project, original["test"]["task_id"], original["develop"]["task_id"])
        require(basis == original and self.adapter.branch_head(_ROLE, record["branch"]) == record["tested_sha"],
                "EVIDENCE_STALE", "Heads, phase base, specification or verification ref changed")
        identity = {key: payload[key] for key in ("workflow_run_id", "run_attempt", "artifact_id")}
        try:
            binding = self._checkout_binding(record, policy)
            checkout = self.adapter.checkout_evidence(_ROLE, binding, identity)
            facts = evaluate_checkout(policy["checks"], self.adapter.check_runs(_ROLE, checkout["reported_sha"]), checkout, binding)
        except delivery.DeliveryError as error:
            failures = error.details.get("blocked", [])
            status = "FAIL" if any(check.get("conclusion") == "failure" for check in failures) else "BLOCKED"
            facts = {"status": status, "code": error.code, "details": error.details, **identity}
        require(self._remote_basis(scope, project, inputs) == basis
                and self.adapter.branch_head(_ROLE, record["branch"]) == record["tested_sha"],
                "EVIDENCE_STALE", "Source heads or verification ref changed during observation")
        with _write_transaction(self.store):
            current = self._project(scope)
            require(current == project and self._inputs(scope, current, original["test"]["task_id"], original["develop"]["task_id"]) == (inputs, policy),
                    "EVIDENCE_STALE", "Verification policy or task inputs changed during observation")
            evidence_ref = None
            if facts["status"] == "PASS":
                evidence = {"basis": {key: value for key, value in basis.items() if key != "authority_epoch"},
                            **{key: record[key] for key in ("verification_id", "tested_sha", "branch", "stages", "tree")},
                            "ci": facts}
                evidence_ref = self.store.object_put(scope, canonical(evidence))
            saved = self.store.put(scope, "verification_set", record["verification_id"],
                                   {**record, "state": facts["status"], "ci": facts, "evidence_ref": evidence_ref}, record["revision"])
            return self._result(scope, command, caller, request, fingerprint, saved)


def verifies_integration(store, scope, project, task, pr, integration):
    if not project.get("policy", {}).get("github", {}).get("combined_verification_required"):
        return True
    ref = integration.get("verification_evidence_ref")
    if not ref:
        return False
    policy = _policy(project)
    evidence = json.loads(store.object_get(scope, ref))
    basis = evidence["basis"]
    own = basis.get(task["role"], {})
    pair = {role + "_task_id": basis[role]["task_id"] for role in ("test", "develop")}
    return (pair in policy["pairs"] and basis["repository_id"] == int(project["repository_id"])
            and basis["target"] == pr["base_ref"] and basis["base_sha"] == integration["base_sha"]
            and basis["policy_digest"] == digest(policy)
            and basis["spec_revision"] == (project.get("effective_specs_digest") or project["baseline_ref"])
            and own.get("task_id") == task["task_id"] and own.get("task_revision") == task["task_revision"]
            and own.get("brief_digest") == task["brief_digest"] and own.get("attempt_id") == task["current_attempt_id"]
            and own.get("pr_number") == pr["number"] and own.get("head_sha") == integration["head_sha"]
            and evidence["ci"]["status"] == "PASS" and evidence["ci"]["tested_sha"] == evidence["tested_sha"])


def has_pending_test_verification_write(store, scope, task_id):
    """Find an unsettled VerificationSet write bound to this Test task."""
    pending = store.db.execute(
        "SELECT 1 FROM outbox AS o WHERE o.scope=? AND o.status IN ('PREPARED','DISPATCHED','UNKNOWN') AND ("
        " (o.kind=? AND json_extract(o.data,'$.basis.test.task_id')=?)"
        " OR (o.kind='verification.prepare' AND json_extract(o.data,'$.test_task_id')=?)"
        " OR (o.kind=? AND EXISTS (SELECT 1 FROM records AS v WHERE v.scope=o.scope AND v.kind='verification_set'"
        " AND v.id=json_extract(o.data,'$.verification_id') AND json_extract(v.data,'$.basis.test.task_id')=?))) LIMIT 1",
        (scope, _OPERATION, task_id, task_id, RETRY, task_id),
    ).fetchone()
    return pending is not None


def _verification_task_ids(record):
    return [record["basis"][role]["task_id"] for role in ("test", "develop")]


def verification_operation(store, scope, operation_id):
    """Read the durable dispatch state and the settled prepare receipt, if any."""
    row = store.db.execute("SELECT status,data FROM outbox WHERE scope=? AND id=? AND kind=?",
                           (scope, operation_id, _OPERATION)).fetchone()
    if row is None:
        return None
    record = json.loads(row["data"])
    result = {"status": row["status"], "verification_id": record["verification_id"]}
    if row["status"] == "CONFIRMED":
        record.pop("git_push_diagnostic", None)
        event = store.db.execute("SELECT MIN(seq) AS cursor FROM events WHERE scope=? AND kind='verification.confirmed'"
                                 " AND json_extract(data,'$.operation_id')=?", (scope, operation_id)).fetchone()
        result["response"] = {"accepted": True, "result": record, "events_cursor": event["cursor"]}
    return result
