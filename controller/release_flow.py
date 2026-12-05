"""Durable acceptance, guarded promotion evidence and same-byte release progression."""

import json
import re

from . import delivery
from .errors import DeliveryError, require
from .github_flow import (GitHubFlow, _branch, _gate_error, _nonempty, _positive, _repo_matches, _require_branch,
                          _required_text, _sha, _write_transaction)
from .permissions import bind_report_permissions, permission_view, require_supported_permission
from .project_policy import release_approval_mode, require_current_candidate_policy
from .planned_handoff import assert_authority
from .release_smoke import current_release_smoke, newer_release_smoke, observe_release_smoke, smoke_policy
from .storage import canonical, digest


COMMANDS = frozenset({
    "candidate.accept", "candidate.reject", "release.approve", "promotion.open", "promotion.open.reconcile", "promotion.prepare",
    "promotion.reconcile", "release.request", "release.advance", "release.smoke.observe", "release.finalize", "release.status",
})
_DECISIONS = {"candidate.accept", "candidate.reject", "release.approve"}
LOCAL_RELEASE_COMMIT_COMMANDS = _DECISIONS | {"promotion.prepare", "promotion.reconcile", "release.request", "release.finalize"}
_DECISION_FIELDS = {"expected_candidate_digest", "artifact_digests", "spec_revision", "raw_message", "actor_id"}
_APPROVAL_META_FIELDS = {"human_ac_covered", "real_world_observed", "release_target"}
_FIELDS = {
    "candidate.accept": _DECISION_FIELDS | {"hold"} | _APPROVAL_META_FIELDS,
    "candidate.reject": _DECISION_FIELDS,
    "release.approve": _DECISION_FIELDS | _APPROVAL_META_FIELDS,
    "promotion.open": set(),
    "promotion.open.reconcile": {"original_request_id"},
    "promotion.prepare": set(),
    "promotion.reconcile": {"main_commit"},
    "release.request": {"release_notes_ref"},
    "release.advance": set(),
    "release.smoke.observe": {"workflow_run_id", "run_attempt", "artifact_id"},
    "release.finalize": {"report_ref"},
    "release.status": set(),
}
_REMOTE_WRITES = {"tag", "draft", "asset", "publish"}
_REMOTE_WRITE_KINDS = tuple(f"release.{step}" for step in sorted(_REMOTE_WRITES))
_REMOTE_CONFLICTS = {"GITHUB_TAG_CONFLICT", "GITHUB_RELEASE_CONFLICT", "GITHUB_ASSET_CONFLICT",
                     "ARTIFACT_BYTES_MISMATCH", "RELEASE_SOURCE_UNCONFIRMED"}


def _error(code, message, **details):
    return DeliveryError(code, message, details=details)


def _without_revision(record):
    return {key: val for key, val in record.items() if key != "revision"}


def _main_ref(project):
    return _branch(project.get("spec_profile", {}).get("activation_ref", "refs/heads/main"))


def _verified_promotion(promotion):
    require(promotion and promotion["state"] == "PROMOTED", "RELEASE_SOURCE_UNCONFIRMED",
            "Release requires verified main promotion")
    verified = promotion["verified_promotion"]
    require(not promotion.get("serial_pr_number") or verified.get("write_mode") == "atomic_base",
            "RELEASE_SOURCE_UNCONFIRMED", "Recorded serial promotion lacks proof of atomic main base enforcement")
    require(not promotion.get("native_queue_operation_id") or verified.get("write_mode") == "native_merge_queue"
            and verified.get("entry_id") and _sha(verified.get("checkout_receipt_digest"))
            and (verified.get("gate_receipt") or {}).get("head_sha") == verified.get("tested_sha"),
            "RELEASE_SOURCE_UNCONFIRMED", "Recorded queue promotion lacks its verified merge group check")
    return verified


def validate_release_payload(command, payload):
    require(command in COMMANDS and isinstance(payload, dict), "INPUT_INVALID", "Unsupported release command")
    common = {"scope_id", "candidate_id"}
    for key in common:
        _required_text(payload, key)
    if command != "release.status":
        common |= {"request_id", "expected_revision"}
        _required_text(payload, "request_id")
        expected = payload.get("expected_revision")
        require(type(expected) is int and expected > 0, "INPUT_INVALID", "expected_revision is required")
    require(not payload.keys() - common - _FIELDS[command], "INPUT_INVALID",
            "Request contains fields outside this release command contract")
    if command == "promotion.open.reconcile":
        _required_text(payload, "original_request_id")
    if command == "release.smoke.observe":
        for key in _FIELDS[command]:
            require(type(payload.get(key)) is int and payload[key] > 0, "INPUT_INVALID", f"{key} must be a positive ID")
    if command in {"candidate.accept", "release.approve"}:
        if "human_ac_covered" in payload:
            covered = payload["human_ac_covered"]
            require(
                isinstance(covered, list) and all(isinstance(item, str) and bool(item.strip()) for item in covered),
                "INPUT_INVALID", "human_ac_covered must be a list of non-empty strings",
            )
        if "real_world_observed" in payload:
            require(
                type(payload["real_world_observed"]) is bool,
                "INPUT_INVALID", "real_world_observed must be a boolean",
            )
        if "release_target" in payload:
            target = payload["release_target"]
            require(
                isinstance(target, str) and bool(target.strip()),
                "INPUT_INVALID", "release_target must be a non-empty string",
            )


def release_operation_receipt(store, scope, operation_id, candidate_id):
    """Read the original receipt for a confirmed release operation."""
    row = store.db.execute(
        "SELECT kind,data FROM outbox WHERE scope=? AND id=? AND status='CONFIRMED'", (scope, operation_id),
    ).fetchone()
    if row is None or row["kind"] not in _REMOTE_WRITE_KINDS:
        return None
    result = json.loads(row["data"])["result"]
    if result["candidate_id"] != candidate_id or result["operation_id"] != operation_id:
        return None
    event = store.db.execute(
        "SELECT seq FROM events WHERE scope=? AND kind='release.advance'"
        " AND json_extract(data,'$.operation_id')=? AND json_extract(data,'$.candidate_id')=? ORDER BY seq LIMIT 1",
        (scope, operation_id, candidate_id),
    ).fetchone()
    if event is None:
        return None
    return {"accepted": True, "result": result, "events_cursor": event["seq"]}


class ReleaseFlow:
    """Treat trusted approval and promotion receipts as inputs to each release step."""

    def __init__(self, store, adapter):
        self.store = store
        self.adapter = adapter

    def _find(self, scope, kind, identity):
        row = self.store.db.execute(
            "SELECT revision,data FROM records WHERE scope=? AND kind=? AND id=?", (scope, kind, identity),
        ).fetchone()
        return {**json.loads(row["data"]), "revision": row["revision"]} if row else None

    def _authorize_caller(self, caller, scope):
        require(
            caller.role in {"operator", "leader"} and not getattr(caller, "delegated", False)
            and (caller.role == "operator" or caller.project_id == scope),
            "PERMISSION_REQUIRED", "An authenticated coordinator for this project is required",
        )

    def _project(self, scope):
        project = self.store.get(scope, "project", scope)
        assert_authority(project)
        require_supported_permission(project)
        return project

    def _previous(self, caller, request, fingerprint):
        row = self.store.db.execute(
            "SELECT digest,response FROM commands WHERE caller=? AND request_id=?", (caller.identity, request),
        ).fetchone()
        if row is None:
            return None
        require(row["digest"] == fingerprint, "STATE_CONFLICT", "request_id was used for different input")
        return json.loads(row["response"])

    def _respond(self, caller, request, fingerprint, data, *, existing=False):
        if existing:
            self.store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=? AND digest=?",
                                  (canonical(data), caller.identity, request, fingerprint))
        else:
            self.store.db.execute("INSERT INTO commands VALUES(?,?,?,?)",
                                  (caller.identity, request, fingerprint, canonical(data)))

    def _accepted(self, scope, command, result):
        cursor = self.store.event(scope, command, {
            "candidate_id": result["candidate_id"], "operation_id": result.get("operation_id"),
        })
        return {"accepted": True, "result": result, "events_cursor": cursor}

    def execute(self, command, payload, caller):
        validate_release_payload(command, payload)
        scope = payload["scope_id"]
        candidate_id = payload["candidate_id"]
        self._authorize_caller(caller, scope)
        require(
            getattr(self.adapter, "identity_mode", "distinct_role_apps") != "shared_app",
            "GITHUB_ROLE_IDENTITY_SHARED",
            "shared_app identity_mode cannot be used for promotion or release",
        )
        if command == "release.status":
            return self._status(scope, candidate_id)
        project = self.store.get(scope, "project", scope)
        github_policy = (project.get("policy") or {}).get("github") or {}
        require(
            not isinstance(github_policy, dict) or github_policy.get("identity_mode", "distinct_role_apps") != "shared_app",
            "GITHUB_ROLE_IDENTITY_SHARED",
            "shared_app identity_mode cannot be used for promotion or release",
        )
        request = payload["request_id"]
        expected = payload["expected_revision"]
        fingerprint = digest({"command": command, "payload": payload})
        try:
            return self._execute(scope, candidate_id, command, payload, caller, request, expected, fingerprint)
        except delivery.DeliveryError as error:
            raise _gate_error(error) from None

    def _status(self, scope, candidate_id):
        project = self.store.get(scope, "project", scope)
        candidate = self.store.get(scope, "candidate", candidate_id)
        control = self._find(scope, "candidate_control", candidate_id)
        decision = self._find(scope, "approval", control["acceptance_ref"]) if control else None
        operations = []
        for row in self.store.db.execute(
            "SELECT id,status,data FROM outbox WHERE scope=?"
            f" AND kind IN ({','.join('?' for _ in _REMOTE_WRITE_KINDS)}) ORDER BY rowid",
            (scope, *_REMOTE_WRITE_KINDS),
        ):
            operation = json.loads(row["data"])
            if operation.get("candidate_id") == candidate_id:
                operations.append({
                    "operation_id": row["id"], "status": row["status"], "step": operation["step"],
                    "file_name": operation["file_name"], "error_code": operation.get("error_code"),
                })
        return {
            "candidate_id": candidate_id, "candidate_revision": candidate["revision"], **permission_view(project),
            "decision": control["status"] if control else "FROZEN",
            "hold": bool(decision and decision["decision"] == "accepted_hold" and not control.get("release_approval_ref")),
            "acceptance_ref": control.get("acceptance_ref") if control else None,
            "release_approval_ref": control.get("release_approval_ref") if control else None,
            "promotion": self._find(scope, "promotion", candidate_id),
            "release": self._find(scope, "release", candidate_id),
            "operations": operations,
        }

    def _context(self, scope, candidate_id):
        project = self._project(scope)
        record = self.store.get(scope, "candidate", candidate_id)
        require_current_candidate_policy(self.store, scope, candidate_id)
        candidate = _without_revision(record)
        require(candidate["project_id"] == scope and candidate["candidate_id"] == candidate_id,
                "CANDIDATE_APPROVAL_MISMATCH", "Candidate does not belong to this project")
        delivery._candidate_digest(candidate)
        return {
            "project": project, "candidate": candidate, "candidate_revision": record["revision"],
            "control": self._find(scope, "candidate_control", candidate_id),
            "promotion": self._find(scope, "promotion", candidate_id),
            "release": self._find(scope, "release", candidate_id),
        }

    def _execute(self, scope, ident, command, payload, caller, request, expected, fingerprint):
        if command in {"promotion.open", "promotion.open.reconcile"}:
            original = payload.get("original_request_id")
            return self._promotion_pull(scope, ident, caller, request, expected, fingerprint, original)
        with _write_transaction(self.store):
            previous = self._previous(caller, request, fingerprint)
            if previous and previous.get("accepted") is True:
                return previous
            context = self._context(scope, ident)
            release_command = command in {"release.advance", "release.smoke.observe", "release.finalize"}
            if not previous:
                revision = (context["release"] or {}).get("revision") if release_command else context["candidate_revision"]
                require(expected == revision, "STATE_CONFLICT", "Candidate or release revision changed")
            if command in _DECISIONS:
                result = self._record_decision(scope, command, payload, caller, context)
            elif command == "release.request":
                result = self._request_release(scope, payload, context)
            elif command == "release.finalize":
                result = self._finalize(scope, payload, context)
            else:
                result = None
            if result is not None:
                response = self._accepted(scope, command, result)
                self._respond(caller, request, fingerprint, response)
                return response
            if command == "release.advance":
                step, operation = self._prepare_step(scope, context, previous)
                pending = {"release_pending": operation["operation_id"]} if operation else None
                if pending is not None and previous is None:
                    self._respond(caller, request, fingerprint, pending)
            elif command == "release.smoke.observe":
                require(context["release"]["stage"] == "DOWNLOAD_VERIFIED", "RELEASE_SMOKE_UNVERIFIED",
                        "Verify downloads from the published release before observing installation")
                self._prepare_step(scope, context, previous)

        if command in {"promotion.prepare", "promotion.reconcile"}:
            facts = (self._observe_preflight(scope, context) if command == "promotion.prepare"
                     else self._observe_promotion(scope, context, payload.get("main_commit")))
        elif command == "release.smoke.observe":
            identity = {key: payload[key] for key in _FIELDS[command]}
            try:
                facts = observe_release_smoke(self.adapter, context, **identity)
            except (delivery.DeliveryError, DeliveryError) as exc:
                status = "FAIL" if exc.code in {"ARTIFACT_BYTES_MISMATCH", "GITHUB_ASSET_CONFLICT"} else "BLOCKED"
                facts = {**identity, "status": status, "code": exc.code, "reason": str(exc)}
        else:
            try:
                facts = self._advance(scope, context, step, operation)
            except (delivery.DeliveryError, DeliveryError, OSError) as exc:
                if operation is None:
                    raise
                self._record_unknown(scope, operation, exc)
                if getattr(exc, "code", None) in _REMOTE_CONFLICTS:
                    raise
                raise _error("OPERATION_UNKNOWN", "Reconcile the same release operation before retrying",
                             operation_id=operation["operation_id"], cause=getattr(exc, "code", "GITHUB_IO")) from None

        with _write_transaction(self.store):
            latest = self._previous(caller, request, fingerprint)
            if latest and latest.get("accepted") is True:
                return latest
            if command == "release.advance" and operation:
                completed = self._operation(operation["operation_id"])
                if completed["status"] == "CONFIRMED":
                    response = self._accepted(scope, command, completed["result"])
                    self._respond(caller, request, fingerprint, response, existing=True)
                    return response
            require(self._context(scope, ident) == context, "STATE_CONFLICT",
                    "Candidate, approval or release changed while GitHub facts were collected")
            if command == "promotion.prepare":
                result = self._save_preflight(scope, context, facts)
            elif command == "promotion.reconcile":
                result = self._save_promotion(scope, context, facts)
            elif command == "release.smoke.observe":
                result = self._save_smoke_observation(scope, context["release"], facts)
            else:
                result = self._save_step(scope, context["release"], step, facts)
                if operation:
                    result = {**result, "operation_id": operation["operation_id"]}
                    self._update_operation(scope, operation, "CONFIRMED", result=result)
            response = self._accepted(scope, command, result)
            self._respond(caller, request, fingerprint, response, existing=latest is not None)
            return response

    def _binding(self, candidate):
        return {
            "project_id": candidate["project_id"], "candidate_id": candidate["candidate_id"],
            "candidate_digest": candidate["candidate_digest"],
            "artifact_digests": {item["file_name"]: item["sha256"] for item in candidate["artifacts"]},
            "spec_revision": candidate.get("effective_specs_snapshot") or candidate["baseline_refs"]["specs"],
        }

    def _record_decision(self, scope, command, payload, caller, context):
        from .serial_integration import target_held
        candidate, control = context["candidate"], context["control"]
        ident = candidate["candidate_id"]
        require(not target_held(self.store, scope, ident), "GITHUB_TARGET_BUSY",
                "Resolve the durable protected promotion operation before revising its authorization")
        binding = self._binding(candidate)
        supplied = {
            "candidate_digest": payload.get("expected_candidate_digest"),
            "artifact_digests": payload.get("artifact_digests"), "spec_revision": payload.get("spec_revision"),
        }
        require(all(binding[key] == value for key, value in supplied.items())
                and bool(binding["artifact_digests"]), "CANDIDATE_APPROVAL_MISMATCH",
                "Decisions require the exact candidate, complete digest set, and specification version")
        require(not control or control["status"] != "REJECTED", "CANDIDATE_REJECTED",
                "A rejected candidate is retained for history and needs a replacement")
        require(context["release"] is None and (context["promotion"] or {}).get("state") != "PROMOTED",
                "STATE_CONFLICT", "Accepted version is already promoted or being released")
        if command == "release.approve":
            require(control and control["status"] == "ACCEPTED", "CANDIDATE_APPROVAL_MISMATCH",
                    "A separate release authorization requires accepted candidate evidence")
            decision = "release"
        elif command == "candidate.reject":
            decision = "rejected"
        else:
            hold = payload.get("hold", False)
            require(type(hold) is bool, "INPUT_INVALID", "hold must be a boolean decision flag")
            decision = "accepted_hold" if hold else "accepted"
        message_ref = self.store.object_put(scope, _required_text(payload, "raw_message"))
        actor = caller.identity if caller.role == "operator" else _required_text(payload, "actor_id")
        require(caller.role != "operator" or payload.get("actor_id", actor) == actor, "PERMISSION_REQUIRED",
                "Operator decision identity is derived from the authenticated connection")
        authority = delivery.operation_marker("approval", **binding, actor=actor, decision=decision,
                                              message_ref=message_ref, revision=context["candidate_revision"])
        approval = {
            **binding, "authority_ref": authority, "actor": actor, "decision": decision,
            "recorded_by": caller.identity, "raw_message_ref": message_ref,
            "authentication_source": "operator_cli" if caller.role == "operator" else "leader_attested",
        }
        if command in {"candidate.accept", "release.approve"}:
            for meta_key in ("human_ac_covered", "real_world_observed", "release_target"):
                if meta_key in payload:
                    approval[meta_key] = payload[meta_key]
        self.store.put(scope, "approval", authority, approval, None)
        updated = {
            "candidate_id": ident, "candidate_digest": candidate["candidate_digest"],
            "status": "REJECTED" if decision == "rejected" else "ACCEPTED",
            "acceptance_ref": control["acceptance_ref"] if decision == "release" else authority,
            "release_approval_ref": authority if decision == "release" else None,
        }
        self.store.put(scope, "candidate_control", ident, updated, control["revision"] if control else None)
        revision = self.store.put(scope, "candidate", ident, candidate, context["candidate_revision"])["revision"]
        return {**updated, "candidate_revision": revision, "decision_ref": authority,
                "authentication_source": approval["authentication_source"]}

    def _approval(self, scope, reference):
        record = self.store.get(scope, "approval", reference)
        require(record.get("requires_reconfirmation") is not True and record.get("authority_ref") == reference
                and record.get("authentication_source") in {"operator_cli", "leader_attested"},
                "CANDIDATE_APPROVAL_MISMATCH", "Approval requires a current authenticated decision")
        original = self.store.object_get(scope, record["raw_message_ref"]).decode("utf-8")
        return {**record, "original_text": original}

    def _authorizations(self, scope, context):
        control = context["control"]
        require(control and control["status"] == "ACCEPTED", "CANDIDATE_APPROVAL_MISMATCH",
                "Candidate requires a recorded human acceptance")
        policy = context["project"].get("policy", {})
        mode = release_approval_mode(policy)
        arguments = {
            "approval": self._approval(scope, control["acceptance_ref"]),
            "separate_release_approval": mode == "separate_release_approval",
            "release_approval": self._approval(scope, control["release_approval_ref"])
            if control.get("release_approval_ref") else None,
        }
        facts = delivery.candidate_approval(context["candidate"], **arguments)
        require(facts["release_authorized"], "RELEASE_NOT_AUTHORIZED", "Candidate is held or release approval is missing")
        return arguments, facts

    def _promotion_policy(self, project):
        return {
            "main_ref": _main_ref(project),
            "checks": project.get("policy", {}).get("github", {}).get("promotion_checks"),
            "repository_id": project["repository_id"],
        }

    def require_frozen_candidate_review(self, scope, context, *, pull=None):
        """Require the exact immutable Candidate review before a new promotion or release write."""
        candidate, project = context["candidate"], context["project"]
        code = "CANDIDATE_REVIEW_UNCONFIRMED"
        message = "Freeze and approve a Candidate with evidence for the exact main to candidate comparison"
        ref = candidate.get("candidate_review_ref")
        require(_sha(ref) and len(ref) == 64 and ref in candidate.get("evidence_refs", []), code, message)
        try:
            proof = json.loads(self.store.object_get(scope, ref))
        except (ValueError, OSError) as error:
            raise _error(code, message) from error
        base, head, tree = (candidate[key] for key in ("main_base_sha", "source_commit", "source_tree"))
        require(isinstance(proof, dict) and proof.get("base_sha") == base and proof.get("head_sha") == head
                and proof.get("head_tree") == tree and _sha(proof.get("base_tree")), code, message)
        if proof.get("status") == "NOT_REQUIRED":
            require(proof["base_tree"] == tree, code, message)
            return None
        require(proof.get("status") == "PASS" and proof["base_tree"] != tree, code, message)
        binding, comparison, request, provider = (proof.get(key) for key in (
            "binding", "comparison", "request", "provider_evidence",
        ))
        require(all(isinstance(item, dict) for item in (binding, comparison, request, provider)), code, message)
        github = GitHubFlow(self.store, self.adapter)
        expected = github._candidate_review_identity(project, candidate["candidate_id"], base, head)
        number, remote_id = binding.get("number"), binding.get("remote_id")
        require(all(binding.get(key) == value for key, value in expected.items())
                and _positive(number) and _positive(remote_id) and _nonempty(binding.get("open_marker"))
                and comparison.get("number") == number and comparison.get("remote_id") == remote_id
                and comparison.get("comparison_events") == [] and provider.get("pr_number") == number
                and provider.get("repository_id") == expected["repository_id"]
                and _positive(request.get("remote_id")) and request["remote_id"] == proof.get("request_id"),
                code, message)
        original_ci, final_ci = request.get("integration_ref"), candidate.get("integration_checkout_ref")
        require(_sha(original_ci) and _sha(final_ci)
                and original_ci in candidate["evidence_refs"] and final_ci in candidate["evidence_refs"], code, message)
        for reference in dict.fromkeys((original_ci, final_ci)):
            github.require_candidate_integration_evidence(scope, project, expected, reference)
        if pull is not None:
            require(pull.get("candidate_review_ref") == ref and pull.get("number") == number
                    and pull.get("repository_id") == expected["repository_id"]
                    and pull.get("head") == expected["head_ref"] and pull.get("base") == expected["base_ref"]
                    and pull.get("head_sha") == head and pull.get("base_sha") == base, code, message)
        return binding

    def _promotion_pull(self, scope, ident, caller, request, expected, fingerprint, original):
        command = "promotion.open.reconcile" if original else "promotion.open"
        with _write_transaction(self.store):
            previous = self._previous(caller, request, fingerprint)
            if previous:
                return previous
            try:
                context = self._context(scope, ident)
            except DeliveryError as error:
                if original or error.code != "EVIDENCE_STALE":
                    raise
                pending = self.store.db.execute(
                    "SELECT 1 FROM outbox WHERE scope=? AND kind='promotion.open'"
                    " AND status IN ('DISPATCHED','UNKNOWN') AND json_extract(data,'$.candidate_id')=?"
                    " AND json_extract(data,'$.original_request_id') IS NOT NULL", (scope, ident),
                ).fetchone()
                if pending:
                    raise
                raise _error(error.code, str(error), operation_status="REJECTED") from None
            require(context["candidate_revision"] == expected, "STATE_CONFLICT", "Candidate revision changed")
            try:
                self._authorizations(scope, context)
            except (DeliveryError, delivery.DeliveryError) as error:
                if original:
                    raise
                raise _error(error.code, str(error), **error.details, operation_status="REJECTED") from None
            candidate = context["candidate"]
            source = _require_branch(candidate["phase_id"])
            target = _require_branch(_main_ref(context["project"]))
            require(source.startswith("phase/") and source != target, "INTEGRATION_TARGET_INVALID",
                    "Promotion requires the frozen phase branch and protected activation target")
            repository = int(context["project"]["repository_id"])
            identity = {"head": source, "base": target, "head_sha": candidate["source_commit"],
                        "base_sha": candidate["main_base_sha"], "candidate_id": ident}
            review_ref = candidate.get("candidate_review_ref")
            registered = self._find(scope, "promotion_pull", ident)
            try:
                review_pull = (self.require_frozen_candidate_review(scope, context, pull=registered)
                               if not original or review_ref else None)
            except DeliveryError as error:
                if original:
                    raise
                raise _error(error.code, str(error), **error.details, operation_status="REJECTED") from None
            operation = (delivery.operation_marker("promotion.adopt", repository_id=repository, **identity,
                         request_id=original or request.removeprefix("github-flow:")) if review_pull else
                         delivery.operation_marker("promotion.open", repository_id=repository, **identity))
            owned = self.store.db.execute("SELECT scope,status,data FROM outbox WHERE id=?", (operation,)).fetchone()
            require(not owned or owned["scope"] == scope, "STATE_CONFLICT",
                    "Another project owns this promotion pull request operation")
            if original:
                require(owned is not None, "MERGE_NOT_DISPATCHED", "No original promotion PR operation")
                operation_data = json.loads(owned["data"])
                require(operation_data["original_request_id"] == original, "NOT_FOUND", "Original promotion PR request is different")
                origin = {key: operation_data[key] for key in ("original_request_id", "original_caller_identity")}
                if owned["status"] == "REJECTED":
                    error = operation_data["error"]
                    raise _error(error["code"], error["message"], operation_id=operation, operation_status="REJECTED", **origin)
            elif not owned:
                origin = {"original_request_id": request.removeprefix("github-flow:"), "original_caller_identity": caller.identity}
                self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (operation, scope, "promotion.open", "DISPATCHED",
                                      canonical({**identity, **origin, "repository_id": repository})))
            else:
                require(owned["status"] == "CONFIRMED", "OPERATION_UNKNOWN", "Reconcile the original promotion PR request first")
                origin = {}
        try:
            if review_pull:
                remote = self._observe_review_pull_for_promotion(context, review_pull, identity)
            else:
                receipt = self.adapter.open_promotion_pull(**identity, marker=operation, reconcile_only=bool(owned))
                require(receipt and type(receipt.get("number")) is int, "OPERATION_UNKNOWN", "Promotion pull request is unconfirmed")
                remote = self.adapter.pull_request("integrate", receipt["number"])
                require(remote["repository_id"] == remote["head_repository_id"] == repository
                        and remote["head_ref"] == source and remote["base_ref"] == target,
                        "PR_SCOPE_MISMATCH", "Promotion PR does not match its repository and refs")
        except (DeliveryError, delivery.DeliveryError) as exc:
            rejection = review_pull or (not owned and (exc.code in {"PROMOTION_PREFLIGHT_STALE", "GITHUB_OPERATION_CONFLICT"}
                         or exc.code == "GITHUB_HTTP_ERROR" and exc.details.get("operation_marker") == operation
                         and exc.details.get("status") in {403, 404, 422}))
            status = "REJECTED" if rejection else "UNKNOWN"
            with _write_transaction(self.store):
                self.store.db.execute("UPDATE outbox SET status=?,data=json_set(data,'$.error',json(?))"
                                      " WHERE id=? AND status IN ('DISPATCHED','UNKNOWN')",
                                      (status, canonical({"code": exc.code, "message": str(exc)}), operation))
            raise _error(exc.code, str(exc), operation_id=operation, operation_status=status, **origin) from None
        with _write_transaction(self.store):
            previous = self._previous(caller, request, fingerprint)
            if previous:
                return previous
            require(self._context(scope, ident) == context, "EVIDENCE_STALE", "Candidate changed while opening its promotion PR")
            record = self._find(scope, "promotion_pull", ident)
            if not record:
                record = self.store.put(scope, "promotion_pull", ident, {**identity, "number": remote["number"],
                                        "url": remote["url"], "repository_id": repository, "operation_id": operation,
                                        **({"candidate_review_ref": review_ref} if review_pull else {})}, None)
            self.store.db.execute("UPDATE outbox SET status='CONFIRMED' WHERE id=?", (operation,))
            exact = remote["base_sha"] == identity["base_sha"] and remote["head_sha"] == identity["head_sha"]
            response = self._accepted(scope, command, {**record, **origin, "frozen_refs_current": exact})
            self._respond(caller, request, fingerprint, response)
            return response

    def _observe_review_pull_for_promotion(self, context, binding, identity):
        project, candidate = context["project"], context["candidate"]
        github = GitHubFlow(self.store, self.adapter)
        comparison = github._candidate_review_comparison(binding)
        policy = project["policy"]["github"]
        if (policy.get("merge_queue") or {}).get("promotion"):
            from .merge_queue import _queue_policy, _queue_protection
            _queue_protection(self.adapter, identity["base"], _queue_policy(project, "promotion")["gate"])
            require(self.adapter.commit_tree("integrate", identity["head_sha"]) == candidate["source_tree"],
                    "PROMOTION_SOURCE_MISMATCH", "Frozen candidate tree differs from its pull request source")
        else:
            from .serial_integration import observe_combination
            observe_combination(self.adapter, repository_id=binding["repository_id"], number=binding["number"],
                                target=identity["base"], source=identity["head"], head=identity["head_sha"],
                                base=identity["base_sha"], required_checks=policy.get("promotion_checks"),
                                expected_tree=candidate["source_tree"])
        require(self.adapter.branch_sha("integrate", identity["base"]) == identity["base_sha"]
                and self.adapter.branch_sha("integrate", identity["head"]) == identity["head_sha"],
                "PROMOTION_PREFLIGHT_STALE", "Promotion refs moved during protected preflight")
        return {**comparison, "base_sha": identity["base_sha"], "head_sha": identity["head_sha"]}

    def _observe_preflight(self, scope, context):
        project, candidate = context["project"], context["candidate"]
        require((context["promotion"] or {}).get("state") != "PROMOTED", "STATE_CONFLICT",
                "Candidate already has a verified promotion")
        arguments, approval = self._authorizations(scope, context)
        policy = self._promotion_policy(project)
        main_ref, source, base = policy["main_ref"], candidate["source_commit"], candidate["main_base_sha"]
        pull = self._find(scope, "promotion_pull", candidate["candidate_id"])
        self.require_frozen_candidate_review(scope, context, pull=pull)
        actual = self.adapter.branch_sha("integrate", main_ref)
        require(actual == base, "PROMOTION_MAIN_MOVED", "Main SHA no longer matches the frozen base")
        if pull:
            from .serial_integration import observe_combination
            combination = observe_combination(self.adapter, repository_id=pull["repository_id"], number=pull["number"],
                                              target=main_ref, source=pull["head"], head=source, base=base,
                                              required_checks=policy["checks"], expected_tree=candidate["source_tree"])
            evidence = {"protection_verified": True, "protection_ref": combination["protection"]["digest"],
                        "target_branch": main_ref, "base_sha": base, "source_sha": source,
                        "repository_id": pull["repository_id"], "kind": "serial_integration",
                        "tested_sha": combination["tested_sha"], "evidence_ref": pull["url"]}
        else:
            provider = getattr(self.adapter, "promotion_evidence", None)
            evidence = provider("integrate", target_branch=main_ref, base_sha=base, source_sha=source) if provider else None
        require(
            isinstance(evidence, dict) and evidence.get("protection_verified") is True
            and _nonempty(evidence.get("protection_ref")) and evidence.get("target_branch") == main_ref
            and evidence.get("base_sha") == base and evidence.get("source_sha") == source
            and _repo_matches(project["repository_id"], evidence.get("repository_id"),
                              evidence.get("repository_full_name")),
            "PROMOTION_PROTECTION_UNVERIFIED", "Configured adapter lacks verified promotion protection evidence",
        )
        require(
            _sha(evidence.get("tested_sha")) and _nonempty(evidence.get("evidence_ref"))
            and evidence.get("kind") in {"merge_group", "serial_integration"},
            "PROMOTION_CI_UNCONFIRMED", "Promotion needs the verified current combination and its check evidence",
        )
        tested = evidence["tested_sha"]
        checks = combination["checks"] if pull else delivery.check_ci(
            source, policy["checks"], self.adapter.check_runs("integrate", tested), tested_sha=tested,
            sha_relationship={
                "kind": evidence["kind"], "target_sha": source, "tested_sha": tested,
                "base_sha": base, "evidence_ref": evidence["evidence_ref"],
            },
        )
        require(self.adapter.commit_tree("integrate", source) == candidate["source_tree"],
                "PROMOTION_SOURCE_MISMATCH", "Frozen candidate tree differs from the actual build source")
        preflight = delivery.check_promotion(
            candidate, current_main_sha=actual, source_is_descendant=self.adapter.is_ancestor("integrate", base, source),
            prospective_tree=combination["tree"] if pull else self.adapter.commit_tree("integrate", tested), protection_verified=True,
            promotion_ci=checks, **arguments,
        )
        require(self.adapter.branch_sha("integrate", main_ref) == base, "PROMOTION_MAIN_MOVED",
                "Main moved while the promotion preflight was being verified")
        facts = {
            "preflight": preflight, "policy_digest": digest(policy), "authority_epoch": project["epoch"],
            "acceptance_ref": approval["acceptance_ref"], "release_authority_ref": approval["release_authority_ref"],
            "protection_ref": evidence["protection_ref"], "test_evidence_ref": evidence["evidence_ref"],
            "promotion_checks": checks, "main_ref": main_ref,
        }
        if pull:
            facts.update(serial_pr_number=pull["number"], serial_head_ref=pull["head"])
        return facts

    def _save_preflight(self, scope, context, facts):
        from .serial_integration import target_held
        ident = context["candidate"]["candidate_id"]
        require(not target_held(self.store, scope, ident), "GITHUB_TARGET_BUSY",
                "Resolve the durable protected promotion operation before replacing its preflight")
        existing = context["promotion"]
        return self.store.put(scope, "promotion", ident, {
            **facts, "candidate_id": ident, "state": "PREPARED",
        }, existing["revision"] if existing else None)

    def _observe_promotion(self, scope, context, requested_commit):
        candidate, record = context["candidate"], context["promotion"]
        require(record and record["state"] == "PREPARED", "PROMOTION_PREFLIGHT_REQUIRED",
                "Reconciliation requires the persisted preflight recorded before promotion")
        require(not record.get("serial_pr_number"), "PROMOTION_PREFLIGHT_REQUIRED",
                "Use promotion.apply.reconcile with the original protected merge request")
        _, approval = self._authorizations(scope, context)
        project = context["project"]
        require(
            record["policy_digest"] == digest(self._promotion_policy(project))
            and record["authority_epoch"] == project["epoch"] and record["acceptance_ref"] == approval["acceptance_ref"]
            and record["release_authority_ref"] == approval["release_authority_ref"], "PROMOTION_PREFLIGHT_STALE",
            "Authority, approval or promotion checks changed since preflight",
        )
        if requested_commit is not None:
            require(_sha(requested_commit), "INPUT_INVALID", "Provide the full GitHub main commit SHA")
        tip = self.adapter.branch_sha("integrate", record["main_ref"])
        main = requested_commit or tip
        parents = self.adapter.commit_parents("integrate", main)
        require(
            bool(parents) and parents[0] == candidate["main_base_sha"]
            and self.adapter.is_ancestor("integrate", main, tip),
            "PROMOTION_RESULT_MISMATCH", "Main result must still include the exact preflight base and promoted commit",
        )
        return delivery.verify_promotion(
            candidate, main_commit=main, main_tree=self.adapter.commit_tree("integrate", main),
            source_reachable=self.adapter.is_ancestor("integrate", candidate["source_commit"], main),
            preflight=record["preflight"],
        )

    def _save_promotion(self, scope, context, verified):
        candidate, prepared = context["candidate"], context["promotion"]
        ident = candidate["candidate_id"]
        result = self.store.put(scope, "promotion", ident, {
            **prepared, "state": "PROMOTED", "verified_promotion": verified,
        }, prepared["revision"])
        if candidate.get("effective_specs_snapshot"):
            self.store.put(scope, "spec_activation", ident, {
                "candidate_id": ident, "candidate_digest": candidate["candidate_digest"],
                "source_commit": verified["source_commit"], "activation_commit": verified["main_commit"],
                "activation_ref": f"refs/heads/{prepared['main_ref']}",
                "effective_specs_digest": candidate["effective_specs_snapshot"],
                "acceptance_ref": prepared["acceptance_ref"],
            }, None)
        return result

    def _candidate_assets(self, scope, candidate):
        raw = {
            item["file_name"]: self.store.object_get(scope, item.get("object_ref") or item["sha256"])
            for item in candidate["artifacts"]
        }
        return raw, delivery._validate_asset_bytes(candidate, raw)

    def _request_release(self, scope, payload, context):
        candidate, promotion = context["candidate"], context["promotion"]
        _, approval = self._authorizations(scope, context)
        _verified_promotion(promotion)
        self.require_frozen_candidate_review(scope, context)
        require(context["release"] is None, "STATE_CONFLICT", "Candidate already has a release record")
        require(promotion["authority_epoch"] == context["project"]["epoch"]
                and approval["release_authority_ref"] == promotion["release_authority_ref"],
                "AUTHORITY_LOST", "Promotion and release authorization belong to another authority")
        _, expected = self._candidate_assets(scope, candidate)
        tag = candidate.get("release_tag") or f"v{candidate['version'].removeprefix('v')}"
        require(
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag) and ".." not in tag
            and not tag.endswith((".", ".lock")), "INPUT_INVALID", "Frozen release tag is invalid",
        )
        require(not any(item.get("tag") == tag for item in self.store.find(scope, "release")),
                "STATE_CONFLICT", "Another project release already owns the frozen tag")
        notes = payload.get("release_notes_ref")
        if notes is not None:
            self._read_body(scope, notes)
        ident = candidate["candidate_id"]
        return self.store.put(scope, "release", ident, {
            "candidate_id": ident, "candidate_digest": candidate["candidate_digest"],
            "tag": tag, "version": candidate["version"], "release_notes_ref": notes,
            "source_commit": candidate["source_commit"],
            "stage": "REQUESTED", "health": None, "assets": expected, "uploaded": {},
            "repository_id": context["project"]["repository_id"],
            "authority_epoch": context["project"]["epoch"], "approval_ref": approval["release_authority_ref"],
        }, None)

    def _operation(self, ident):
        row = self.store.db.execute("SELECT status,data FROM outbox WHERE id=?", (ident,)).fetchone()
        return {**json.loads(row["data"]), "status": row["status"]} if row else None

    def _write_stage(self, release):
        stage = release["stage"]
        if stage == "REQUESTED":
            return "tag", None
        if stage == "TAG_VERIFIED":
            return "draft", None
        if stage == "UPLOADING":
            remaining = sorted(release["assets"].keys() - release["uploaded"].keys())
            require(bool(remaining), "STATE_CONFLICT", "Upload stage has no remaining candidate asset")
            return "asset", remaining[0]
        if stage == "READY_TO_PUBLISH":
            return "publish", None
        if stage == "PUBLISHED":
            return "download", None
        if stage == "DOWNLOAD_VERIFIED":
            return "smoke", None
        raise _error("STATE_CONFLICT", "Release has no pending advancement step", stage=stage)

    def _prepare_step(self, scope, context, previous):
        candidate, release = context["candidate"], context["release"]
        require(release is not None, "NOT_FOUND", "Create a release operation for this candidate")
        _, approval = self._authorizations(scope, context)
        require(
            release["candidate_digest"] == candidate["candidate_digest"]
            and release["authority_epoch"] == context["project"]["epoch"]
            and release["repository_id"] == context["project"]["repository_id"]
            and release["approval_ref"] == approval["release_authority_ref"],
            "AUTHORITY_LOST", "Release operation belongs to another authority, approval, or repository",
        )
        if previous:
            operation = self._operation(previous["release_pending"])
            require(operation is not None and operation["scope"] == scope
                    and operation["candidate_id"] == candidate["candidate_id"], "STATE_CONFLICT",
                    "Saved release intent does not match this candidate")
            return operation["step"], {**operation, "reconcile_only": True}
        step, file_name = self._write_stage(release)
        if step not in _REMOTE_WRITES:
            return step, None
        ident = delivery.operation_marker(
            f"release-{step}", scope=scope, repository_id=release["repository_id"],
            candidate_digest=candidate["candidate_digest"], tag=release["tag"], file_name=file_name,
        )
        previous_operation = self._operation(ident)
        if previous_operation:
            return step, {**previous_operation, "reconcile_only": True}
        self.require_frozen_candidate_review(scope, context)
        operation = {
            "scope": scope, "candidate_id": candidate["candidate_id"], "operation_id": ident,
            "step": step, "file_name": file_name, "tag": release["tag"], "revision": release["revision"],
            "candidate_digest": candidate["candidate_digest"], "approval_ref": release["approval_ref"],
        }
        self.store.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)",
                              (ident, scope, f"release.{step}", "PREPARED", canonical(operation)))
        return step, {**operation, "status": "PREPARED", "reconcile_only": False}

    def _update_operation(self, scope, operation, status, **fields):
        record = {key: val for key, val in operation.items() if key not in {"status", "reconcile_only"}}
        self.store.db.execute("UPDATE outbox SET status=?,data=? WHERE id=? AND scope=?",
                              (status, canonical({**record, **fields}), operation["operation_id"], scope))

    def _record_unknown(self, scope, operation, error):
        with _write_transaction(self.store):
            previous = self._operation(operation["operation_id"])
            if previous["status"] != "CONFIRMED":
                self._update_operation(scope, previous, "UNKNOWN",
                                       error_code=getattr(error, "code", "GITHUB_IO"))

    def _release_guard(self, scope, context, *, actual_tag):
        release, candidate, promotion = (context[name] for name in ("release", "candidate", "promotion"))
        arguments, _ = self._authorizations(scope, context)
        verified = _verified_promotion(promotion)
        current = self.adapter.branch_sha("integrate", promotion["main_ref"])
        require(self.adapter.is_ancestor("integrate", verified["main_commit"], current)
                and self.adapter.is_ancestor("integrate", candidate["source_commit"], current),
                "RELEASE_SOURCE_UNCONFIRMED", "Main no longer leads to the verified promotion and build commit")
        raw, expected = self._candidate_assets(scope, candidate)
        require(expected == release["assets"], "ARTIFACT_BYTES_MISMATCH", "Release assets differ from frozen files")
        if actual_tag:
            tag_commit = self.adapter.tag_commit("integrate", release["tag"])
            gate = delivery.check_release(
                candidate, promotion=verified, tag_commit=tag_commit, assets=raw, **arguments,
            )
            return raw, gate
        return raw, None

    def _advance(self, scope, context, step, operation):
        candidate, release = context["candidate"], context["release"]
        ident, source = candidate["candidate_digest"], candidate["source_commit"]
        if operation:
            if operation["status"] == "CONFIRMED":
                return None
            require(operation["approval_ref"] == release["approval_ref"]
                    and operation["tag"] == release["tag"] and operation["candidate_digest"] == ident,
                    "STATE_CONFLICT", "Saved release step is bound to another candidate or approval")
        tag, expected = release["tag"], release["assets"]
        if step == "smoke":
            return self._smoke(scope, context)
        data, gate = self._release_guard(scope, context, actual_tag=step != "tag")
        if step == "download":
            facts = self.adapter.verify_downloaded_assets("integrate", release["remote_id"], expected)
            require(facts == expected, "ARTIFACT_BYTES_MISMATCH",
                    "Downloaded public assets do not match the approved installation files")
            return {"asset_digests_and_sizes": facts, "remote_id": release["remote_id"], "tag": tag}
        reconcile_only = operation["reconcile_only"]
        if step == "tag":
            remote = self.adapter.ensure_tag("integrate", tag, source, reconcile_only=reconcile_only)
        elif step == "draft":
            reference = release["release_notes_ref"]
            notes = self._read_body(scope, reference) if reference else f"Built from {source}."
            remote = self.adapter.ensure_draft_release(
                "integrate", tag, source, candidate_digest=ident, name=release["version"], notes=notes,
                expected_assets=expected, reconcile_only=reconcile_only,
            )
        elif step == "asset":
            name = operation["file_name"]
            remote = self.adapter.ensure_asset(
                "integrate", release["remote_id"], name, data[name], expected=expected[name],
                reconcile_only=reconcile_only,
            )
            if remote is not None:
                require(all(remote.get(key) == value for key, value in expected[name].items()),
                        "GITHUB_ASSET_CONFLICT", "Remote asset does not match the approved installation file")
                remote = {**remote, "file_name": name}
        else:
            remote = self.adapter.publish_release("integrate", tag, release_gate=gate, reconcile_only=reconcile_only)
            if remote is not None and remote.get("draft") is True:
                remote = None
        require(remote is not None, "OPERATION_UNKNOWN", "The remote release operation has not been located yet")
        return remote

    def _smoke(self, scope, context):
        candidate, release, project = context["candidate"], context["release"], context["project"]
        policy = project.get("policy", {}).get("github", {})
        if "release_smoke_workflow" in policy:
            reference = release.get("workflow_smoke_ref")
            try:
                smoke_policy(project)
                if not reference:
                    return {"status": "BLOCKED", "code": "RELEASE_SMOKE_UNVERIFIED",
                            "reason": "Collect the configured installation workflow attempt with release.smoke.observe"}
                observation = json.loads(self.store.object_get(scope, reference))
                return {**current_release_smoke(self.adapter, context, observation), "evidence_ref": reference}
            except (delivery.DeliveryError, DeliveryError) as exc:
                status = "FAIL" if exc.code in {"ARTIFACT_BYTES_MISMATCH", "GITHUB_ASSET_CONFLICT"} else "BLOCKED"
                return {"status": status, "code": exc.code, "reason": str(exc), "evidence_ref": reference}
        required = policy.get("release_smoke_checks")
        provider = getattr(self.adapter, "release_smoke_evidence", None)
        if not required or not provider:
            return {"status": "BLOCKED", "code": "RELEASE_SMOKE_POLICY_REQUIRED",
                    "reason": "Configure the project's release installation workflow and per-platform jobs"}
        evidence = provider(
            "integrate", release_id=release["remote_id"], tag=release["tag"],
            source_sha=candidate["source_commit"], expected_assets=release["assets"],
        )
        if (
            not isinstance(evidence, dict) or evidence.get("release_id") != release["remote_id"]
            or evidence.get("tag") != release["tag"] or evidence.get("source_sha") != candidate["source_commit"]
            or evidence.get("assets") != release["assets"] or not _nonempty(evidence.get("evidence_ref"))
        ):
            return {"status": "BLOCKED", "code": "RELEASE_SMOKE_UNVERIFIED"}
        try:
            result = delivery.check_ci(candidate["source_commit"], required,
                                       self.adapter.check_runs("integrate", candidate["source_commit"]))
        except delivery.DeliveryError as error:
            blocked = error.details.get("blocked", [])
            return {"status": "FAIL" if any(check["conclusion"] == "failure" for check in blocked) else "BLOCKED",
                    "code": error.code, "details": error.details, "evidence_ref": evidence["evidence_ref"]}
        return {"status": "PASS", "checks": result, "evidence_ref": evidence["evidence_ref"],
                "tag": release["tag"], "release_id": release["remote_id"], "assets": release["assets"]}

    def _save_smoke_observation(self, scope, release, facts):
        reference = self.store.object_put(scope, canonical(facts))
        updated = {**release, "smoke_observation_ref": reference}
        previous = release.get("workflow_smoke_ref")
        if facts.get("binding") and (not previous or newer_release_smoke(facts, json.loads(self.store.object_get(scope, previous)))):
            updated["workflow_smoke_ref"] = reference
            if facts["status"] != "PASS":
                updated["health"] = facts["status"]
        elif facts["status"] == "FAIL" and not facts.get("binding"):
            updated["health"] = "FAIL"
        saved = self.store.put(scope, "release", release["candidate_id"], updated, release["revision"])
        return {"candidate_id": saved["candidate_id"], "revision": saved["revision"],
                "stage": saved["stage"], "health": saved.get("health"), "evidence_ref": reference, "observation": facts}

    def _save_step(self, scope, release, step, facts):
        updated = dict(release)
        if step == "tag":
            require(facts.get("tag") == release["tag"] and facts.get("source_commit") == release["source_commit"]
                    and _nonempty(facts.get("operation_marker")),
                    "GITHUB_TAG_CONFLICT", "GitHub did not verify the exact release tag")
            updated.update(stage="TAG_VERIFIED", verified_tag=facts)
        elif step == "draft":
            require(facts.get("tag") == release["tag"] and facts.get("source_commit") == release["source_commit"]
                    and type(facts.get("remote_id")) is int
                    and facts["remote_id"] > 0 and type(facts.get("draft")) is bool
                    and isinstance(facts.get("assets"), dict), "GITHUB_RELEASE_CONFLICT",
                    "Release did not reconcile to the saved tag")
            uploaded = facts["assets"]
            require(all(release["assets"].get(name) == item for name, item in uploaded.items())
                    and (facts["draft"] or uploaded == release["assets"]), "GITHUB_ASSET_CONFLICT",
                    "Existing release assets do not match the accepted source")
            stage = ("PUBLISHED" if not facts["draft"] else
                     "READY_TO_PUBLISH" if uploaded == release["assets"] else "UPLOADING")
            updated.update(stage=stage, uploaded=uploaded, remote_id=facts["remote_id"], url=facts.get("url"))
        elif step == "asset":
            name = facts["file_name"]
            uploaded = {**release["uploaded"], name: release["assets"][name]}
            updated.update(
                uploaded=uploaded, stage="READY_TO_PUBLISH" if uploaded == release["assets"] else "UPLOADING",
                asset_receipts={**release.get("asset_receipts", {}), name: facts},
            )
        elif step == "publish":
            require(facts.get("remote_id") == release["remote_id"] and facts.get("tag") == release["tag"]
                    and facts.get("draft") is False and facts.get("assets") == release["assets"],
                    "GITHUB_RELEASE_CONFLICT", "GitHub did not confirm publication of the exact release")
            updated.update(stage="PUBLISHED", url=facts.get("url"))
        elif step == "download":
            updated.update(stage="DOWNLOAD_VERIFIED", download_evidence_ref=self.store.object_put(scope, canonical(facts)))
        else:
            updated["health"] = facts["status"]
            updated["smoke_observation_ref"] = self.store.object_put(scope, canonical(facts))
            if facts["status"] == "PASS":
                updated.update(stage="SMOKE_VERIFIED", smoke_evidence_ref=updated["smoke_observation_ref"])
        return self.store.put(scope, "release", release["candidate_id"], updated, release["revision"])

    def _read_body(self, scope, ref):
        require(_sha(ref), "REPORT_INVALID", "Expected an immutable report or notes object reference")
        try:
            return self.store.object_get(scope, ref).decode("utf-8")
        except UnicodeError:
            raise _error("REPORT_INVALID", "Release report and notes must be UTF-8") from None

    def _finalize(self, scope, payload, context):
        release, candidate, promotion, project = (context[key] for key in ("release", "candidate", "promotion", "project"))
        require(release and release["stage"] == "SMOKE_VERIFIED", "RELEASE_SMOKE_UNVERIFIED",
                "Finalize after the actual public downloads and installation checks are verified")
        verified = _verified_promotion(promotion)
        _, approval = self._authorizations(scope, context)
        require(release["authority_epoch"] == project["epoch"] and release["approval_ref"] == approval["release_authority_ref"],
                "AUTHORITY_LOST", "Release approval or authority changed before report finalization")
        reference = _required_text(payload, "report_ref")
        try:
            report = json.loads(self._read_body(scope, reference))
        except json.JSONDecodeError:
            raise _error("REPORT_INVALID", "An authored version 1 release report is required") from None
        fields = {
            "candidate_id": candidate["candidate_id"], "candidate_digest": candidate["candidate_digest"],
            "source_commit": candidate["source_commit"], "main_commit": verified["main_commit"],
            "release_id": release["remote_id"], "release_url": release.get("url"),
            "tag": release["tag"], "assets": release["assets"],
            "download_evidence_ref": release["download_evidence_ref"], "smoke_evidence_ref": release["smoke_evidence_ref"],
        }
        require(
            isinstance(report, dict) and type(report.get("schema_version")) is int and report["schema_version"] == 1
            and _nonempty(fields["release_url"]) and all(report.get(key) == value for key, value in fields.items())
            and _nonempty(report.get("summary"))
            and not re.fullmatch(r"<[^>]+>|TBD|TODO|待填写", report["summary"].strip(), re.IGNORECASE),
            "REPORT_EVIDENCE_MISMATCH", "Authored report must reference the actual release, assets and verification",
        )
        for field in ("download_evidence_ref", "smoke_evidence_ref"):
            self.store.object_get(scope, fields[field])
        effective_ref = self.store.object_put(scope, canonical(bind_report_permissions(project, report)))
        result = self.store.put(scope, "release", release["candidate_id"], {
            **release, "stage": "COMPLETE", "report_ref": effective_ref, "authored_report_ref": reference,
        }, release["revision"])
        self.store.put(scope, "project", scope, {
            **project, "state": "RELEASED", "released_candidate_id": candidate["candidate_id"],
            "release_report_ref": effective_ref,
        }, project["revision"])
        return result
