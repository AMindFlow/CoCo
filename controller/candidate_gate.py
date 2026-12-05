"""Read-only progressive evaluation of frozen candidate integrity, evidence, and release gates."""

import hashlib
import json

from . import delivery, project_policy
from .errors import DeliveryError, require
from .recovery import _transaction
from .storage import digest


VALID_TARGETS = ("Candidate", "human_acceptance", "Release")
_TRUSTED_OBSERVER_CHANNELS = {"verifier_receipt", "controller_local_verification", "github_ci", "verifier"}
_UNTRUSTED_OBSERVER_ROLES = {"develop", "worker"}
_TRUSTED_DECISION_SOURCES = {"operator_cli", "leader_attested"}
_TRUSTED_DECISION_CHANNELS = {"operator_cli", "leader_attested", "human_decision"}


def _nonempty_str_list(value, field_name):
    if not (isinstance(value, list) and all(isinstance(item, str) and bool(item.strip()) for item in value)):
        raise DeliveryError(
            "INPUT_INVALID",
            f"{field_name} must be a list of non-empty strings",
            details={"field_path": f"/{field_name}"},
        )
    return list(value)


def _policy_digest(project):
    return digest({"policy": project.get("policy", {}), "spec_profile": project.get("spec_profile")})


def _asset_sha256(candidate):
    artifacts = candidate.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        return None
    if len(artifacts) == 1 and isinstance(artifacts[0], dict):
        return artifacts[0].get("sha256")
    entries = []
    for item in artifacts:
        if not isinstance(item, dict):
            return None
        entries.append((item.get("file_name"), item.get("sha256"), item.get("size_bytes")))
    return digest(sorted(entries))


def _binding(project, candidate, oracle_record=None):
    oracle_id = candidate.get("oracle_id")
    oracle_revision = candidate.get("oracle_revision") or candidate.get("oracle_object_ref")
    if oracle_revision is None and isinstance(oracle_record, dict):
        oracle_revision = oracle_record.get("oracle_content_ref")
    return {
        "project_id": candidate.get("project_id"),
        "candidate_id": candidate.get("candidate_id"),
        "candidate_digest": candidate.get("candidate_digest"),
        "source_commit": candidate.get("source_commit"),
        "policy_digest": _policy_digest(project),
        "oracle_id": oracle_id,
        "oracle_revision": oracle_revision,
        "asset_sha256": _asset_sha256(candidate),
        "main_base_sha": candidate.get("main_base_sha"),
    }


def _verify_asset_bytes(store, scope, candidate):
    artifacts = candidate.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        return False, ["Candidate manifest contains no verifiable artifacts"]
    reasons = []
    for item in artifacts:
        if not isinstance(item, dict):
            reasons.append("Malformed artifact entry in candidate manifest")
            continue
        file_name = item.get("file_name") or "<unnamed>"
        declared_sha = item.get("sha256")
        ref = item.get("object_ref") or declared_sha
        declared_size = item.get("size_bytes")
        if not isinstance(declared_sha, str) or not declared_sha or not isinstance(ref, str) or not ref:
            reasons.append(f"Artifact {file_name} is missing sha256 or object_ref")
            continue
        try:
            raw = store.object_get(scope, ref)
        except (DeliveryError, OSError) as exc:
            reasons.append(f"Artifact {file_name} bytes could not be verified: {exc}")
            continue
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != declared_sha:
            reasons.append(f"Artifact {file_name} sha256 mismatch")
        elif declared_size is not None and len(raw) != declared_size:
            reasons.append(f"Artifact {file_name} size mismatch")
    return not reasons, reasons


def _case_matches(observed, required):
    base = observed.split("[", 1)[0]
    return (
        observed == required
        or observed.endswith(f"::{required}")
        or base == required
        or base.endswith(f"::{required}")
    )


def _verify_github_candidate_observation(store, scope, candidate):
    integration_ref = candidate.get("integration_checkout_ref")
    review_ref = candidate.get("candidate_review_ref")
    evidence_refs = candidate.get("evidence_refs") or []
    if (
        not isinstance(integration_ref, str)
        or not isinstance(review_ref, str)
        or integration_ref not in evidence_refs
        or review_ref not in evidence_refs
    ):
        return False, "observation_missing", ["Missing independent verifier observation"]
    try:
        integration = json.loads(store.object_get(scope, integration_ref))
        review = json.loads(store.object_get(scope, review_ref))
    except (DeliveryError, ValueError, OSError):
        return False, "observation_binding_mismatch", ["Frozen GitHub verification evidence is missing or unreadable"]
    source_commit = candidate.get("source_commit")
    if (
        not isinstance(integration, dict)
        or integration.get("status") != "PASS"
        or integration.get("target_sha") != source_commit
        or not integration.get("checks")
        or not isinstance(review, dict)
        or review.get("status") not in {"PASS", "NOT_REQUIRED"}
        or review.get("head_sha") != source_commit
    ):
        return False, "observation_binding_mismatch", ["Frozen GitHub verification evidence does not match candidate source"]
    return True, None, []


def _evaluate_observation(store, scope, candidate, all_verifications, oracle_record, requested_obs_ref):
    by_id = {row["verification_id"]: row for row in all_verifications if row.get("verification_id")}
    manifest_ref = candidate.get("observation_ref") or candidate.get("local_verification_id")
    candidate_id = candidate["candidate_id"]
    candidate_obs = [row for row in all_verifications if row.get("candidate_id") == candidate_id]
    if not candidate_obs and manifest_ref and manifest_ref in by_id:
        candidate_obs = [by_id[manifest_ref]]
    latest = candidate_obs[-1] if candidate_obs else None

    if requested_obs_ref is not None:
        if latest is None:
            return "observation_missing", ["No verifier observation found for candidate"]
        if requested_obs_ref != latest.get("verification_id"):
            return "observation_selection_mismatch", [
                "Selected observation_ref does not match the latest observation for this candidate",
            ]
    elif manifest_ref is not None and latest is not None and manifest_ref != latest.get("verification_id"):
        return "observation_selection_mismatch", [
            "Candidate references a superseded observation instead of the latest observation",
        ]

    if latest is None:
        ok, verdict, reasons = _verify_github_candidate_observation(store, scope, candidate)
        return (None, []) if ok else (verdict, reasons)

    obs = latest
    channel = obs.get("channel")
    observer_role = obs.get("observer_role")
    role = obs.get("role")
    actor_id = obs.get("actor_id")
    untrusted = (
        obs.get("delegated") is True
        or (channel is not None and channel not in _TRUSTED_OBSERVER_CHANNELS)
        or (observer_role is not None and observer_role in _UNTRUSTED_OBSERVER_ROLES)
        or (role is not None and role in _UNTRUSTED_OBSERVER_ROLES)
        or (isinstance(actor_id, str) and actor_id.startswith(("worker:", "develop:")))
    )
    if untrusted:
        return "observer_untrusted", ["Verifier observation originated from an untrusted worker/develop observer"]

    binding_errors = []
    source_commit = candidate.get("source_commit")
    obs_source = obs.get("source_commit")
    obs_develop = obs.get("develop_commit")
    if obs_source is None and obs_develop is None:
        binding_errors.append("Verifier observation is missing source_commit")
    elif (obs_source is not None and obs_source != source_commit) or (
        obs_develop is not None and obs_develop != source_commit
    ):
        binding_errors.append("Verifier observation commit does not match candidate source_commit")
    if candidate.get("source_tree") and obs.get("combined_tree") and obs["combined_tree"] != candidate["source_tree"]:
        binding_errors.append("Verifier observation combined_tree does not match candidate source_tree")
    if (
        candidate.get("effective_specs_snapshot")
        and obs.get("effective_specs_digest")
        and obs["effective_specs_digest"] != candidate["effective_specs_snapshot"]
    ):
        binding_errors.append("Verifier observation effective_specs_digest does not match candidate snapshot")

    cand_oracle_id = candidate.get("oracle_id")
    cand_oracle_ref = candidate.get("oracle_object_ref")
    cand_oracle_rev = candidate.get("oracle_revision")
    if cand_oracle_id is not None and obs.get("oracle_id") != cand_oracle_id:
        binding_errors.append("Verifier observation oracle_id does not match candidate oracle_id")
    if cand_oracle_ref is not None and obs.get("oracle_object_ref") != cand_oracle_ref:
        binding_errors.append("Verifier observation oracle_object_ref does not match candidate oracle_object_ref")
    if obs.get("oracle_revision") is not None:
        valid_revs = {v for v in (cand_oracle_rev, cand_oracle_id, cand_oracle_ref) if v is not None}
        if valid_revs and obs["oracle_revision"] not in valid_revs:
            binding_errors.append("Verifier observation oracle_revision does not match candidate oracle")
    if oracle_record is not None:
        if oracle_record.get("state") in {"draft", "rejected"} or oracle_record.get("blocking_reasons"):
            binding_errors.append("Candidate oracle is not frozen and accepted")
        if cand_oracle_ref is not None and oracle_record.get("oracle_content_ref") != cand_oracle_ref:
            binding_errors.append("Candidate oracle_object_ref does not match current frozen oracle content")
    if obs.get("evidence_ref"):
        try:
            store.object_get(scope, obs["evidence_ref"])
        except (DeliveryError, OSError):
            binding_errors.append("Verifier observation evidence object is missing or corrupted")
    if binding_errors:
        return "observation_binding_mismatch", binding_errors

    if (
        obs.get("actually_observed", True) is not True
        or obs.get("terminal", "completed") != "completed"
        or obs.get("status") == "PENDING"
        or obs.get("exit_code") is None
    ):
        return "execution_unobserved", ["Verifier execution was not observed to terminal completion"]

    passed_cases = list(obs.get("passed_cases") or [])
    failed_cases = list(obs.get("failed_cases") or [])
    skipped_cases = list(obs.get("skipped_cases") or [])
    required_cases = list(obs.get("required_cases") or [])
    missing_required = list(obs.get("missing_required_cases") or [])
    raw_cases = obs.get("cases")
    if isinstance(raw_cases, list):
        for entry in raw_cases:
            if not isinstance(entry, dict):
                continue
            name = entry.get("case") or entry.get("name")
            st = str(entry.get("status", "")).lower()
            if st in {"fail", "failed", "error"}:
                if name and name not in failed_cases:
                    failed_cases.append(name)
                elif not name:
                    failed_cases.append("<unnamed-failed-case>")
            elif st in {"skip", "skipped"} and name and name not in skipped_cases:
                skipped_cases.append(name)
            elif st in {"pass", "passed"} and name and name not in passed_cases:
                passed_cases.append(name)

    no_cases_ran = (
        not passed_cases
        and not failed_cases
        and not skipped_cases
        and (raw_cases is None or (isinstance(raw_cases, list) and len(raw_cases) == 0))
    )
    exit_code = obs.get("exit_code")
    failure_class = obs.get("failure_class")
    if (
        failed_cases
        or failure_class == "VERIFICATION_TESTS_FAILED"
        or (exit_code != 0 and not (exit_code == 5 and no_cases_ran))
    ):
        return "test_failure", ["Verifier observed failing test cases or non-zero exit code"]
    if failure_class == "VERIFICATION_ZERO_TESTS" or no_cases_ran:
        return "empty_test_run", ["Verifier executed zero test cases"]

    unmatched_required = [
        req for req in required_cases
        if not any(_case_matches(p, req) for p in passed_cases)
        or any(_case_matches(s, req) for s in skipped_cases)
    ]
    if (
        not passed_cases
        or missing_required
        or unmatched_required
        or obs.get("tree_mutated") is True
        or obs.get("status") != "PASSED"
    ):
        return "required_tests_incomplete", ["Required verifier test cases were missing, skipped, or incomplete"]
    return None, []


def _approval_trusted(store, scope, row):
    auth_src = row.get("authentication_source")
    channel = row.get("channel")
    recorded_by = row.get("recorded_by")
    actor = row.get("actor")
    if auth_src not in _TRUSTED_DECISION_SOURCES:
        return False
    if channel is not None and channel not in _TRUSTED_DECISION_CHANNELS:
        return False
    if row.get("delegated") is True or row.get("requires_reconfirmation") is True:
        return False
    if row.get("role") in {"develop", "test", "worker"}:
        return False
    if not isinstance(recorded_by, str) or not recorded_by.strip() or recorded_by.startswith(("worker:", "develop:")):
        return False
    if not isinstance(actor, str) or not actor.strip():
        return False
    if row.get("decision") not in {"accepted", "accepted_hold", "rejected", "release"}:
        return False
    msg_ref = row.get("raw_message_ref")
    if not isinstance(msg_ref, str) or not msg_ref:
        return False
    try:
        raw_msg = store.object_get(scope, msg_ref).decode("utf-8")
    except (DeliveryError, UnicodeDecodeError, OSError):
        return False
    return bool(raw_msg.strip())


def _approval_binding_matches(candidate, binding, row):
    expected_digests = {
        item["file_name"]: item["sha256"]
        for item in candidate.get("artifacts", [])
        if isinstance(item, dict) and "file_name" in item and "sha256" in item
    }
    expected_spec = candidate.get("effective_specs_snapshot") or (candidate.get("baseline_refs") or {}).get("specs")
    if (
        row.get("project_id") != candidate.get("project_id")
        or row.get("candidate_id") != candidate.get("candidate_id")
        or row.get("candidate_digest") != candidate.get("candidate_digest")
        or row.get("artifact_digests") != expected_digests
        or row.get("spec_revision") != expected_spec
    ):
        return False
    if row.get("source_commit") is not None and row.get("source_commit") != candidate.get("source_commit"):
        return False
    if row.get("policy_digest") is not None and row.get("policy_digest") != binding.get("policy_digest"):
        return False
    return True


def _find_optional(store, scope, kind, key):
    if not key:
        return None
    try:
        return store.get(scope, kind, key)
    except DeliveryError as exc:
        if exc.code != "NOT_FOUND":
            raise
        return None


def evaluate_candidate_in_store(store, scope, candidate_id, payload=None):
    """Evaluate a candidate read-only using an existing store (shared by candidate.evaluate and project.brief)."""
    payload = payload or {}
    target = payload.get("target", "Release")
    if not isinstance(target, str) or target not in VALID_TARGETS:
        raise DeliveryError(
            "INPUT_INVALID",
            f"Unsupported evaluation target: {target}",
            details={"field_path": "/target"},
        )
    expected_binding = payload.get("expected_binding")
    if expected_binding is not None:
        require(isinstance(expected_binding, dict), "INPUT_INVALID", "expected_binding must be an object")
    decision_refs = payload.get("decision_refs")
    if decision_refs is not None:
        decision_refs = _nonempty_str_list(decision_refs, "decision_refs")
    requested_human_ac = payload.get("required_human_ac")
    if requested_human_ac is not None:
        requested_human_ac = _nonempty_str_list(requested_human_ac, "required_human_ac")
    requested_obs_ref = payload.get("observation_ref")
    if requested_obs_ref is not None:
        require(isinstance(requested_obs_ref, str) and bool(requested_obs_ref.strip()),
                "INPUT_INVALID", "observation_ref must be a non-empty string")
    requested_release_target = payload.get("release_target")
    if requested_release_target is not None:
        require(isinstance(requested_release_target, str) and bool(requested_release_target.strip()),
                "INPUT_INVALID", "release_target must be a non-empty string")
    current_main_sha = payload.get("current_main_sha")
    if current_main_sha is not None:
        require(isinstance(current_main_sha, str) and bool(current_main_sha.strip()),
                "INPUT_INVALID", "current_main_sha must be a non-empty string")

    with _transaction(store.db, write=False):
        project = store.get(scope, "project", scope)
        candidate = store.get(scope, "candidate", candidate_id)
        oracle_record = _find_optional(store, scope, "oracle", candidate.get("oracle_id"))
        control = _find_optional(store, scope, "candidate_control", candidate_id)
        all_verifications = store.find(scope, "local_verification")
        all_approvals = store.find(scope, "approval")
        policy_stale = False
        try:
            project_policy.require_current_candidate_policy(store, scope, candidate_id)
        except DeliveryError as exc:
            if exc.code != "EVIDENCE_STALE":
                raise
            policy_stale = True

    candidate_no_rev = {k: v for k, v in candidate.items() if k != "revision"}
    binding = _binding(project, candidate_no_rev, oracle_record=oracle_record)
    asset_digests_verified, asset_errors = _verify_asset_bytes(store, scope, candidate_no_rev)

    candidate_approvals = [row for row in all_approvals if row.get("candidate_id") == candidate_id]
    effective_decision_ids = [row["authority_ref"] for row in candidate_approvals if row.get("authority_ref")]
    by_ref = {row["authority_ref"]: row for row in candidate_approvals if row.get("authority_ref")}
    valid_acceptances = [row for row in candidate_approvals if row.get("decision") in {"accepted", "accepted_hold"}]
    valid_releases = [row for row in candidate_approvals if row.get("decision") == "release"]
    if isinstance(control, dict):
        control_acc = by_ref.get(control.get("acceptance_ref"))
        latest_acceptance = control_acc if control_acc in valid_acceptances else None
        control_rel = by_ref.get(control.get("release_approval_ref"))
        active_release = control_rel if control_rel in valid_releases else None
    else:
        latest_acceptance = valid_acceptances[-1] if valid_acceptances else None
        if latest_acceptance is not None:
            acc_index = candidate_approvals.index(latest_acceptance)
            trailing_releases = [
                row for idx, row in enumerate(candidate_approvals)
                if idx > acc_index and row in valid_releases
            ]
            active_release = trailing_releases[-1] if trailing_releases else None
        else:
            active_release = None
    has_rejection = any(row.get("decision") == "rejected" for row in candidate_approvals) or (
        isinstance(control, dict) and control.get("status") == "REJECTED"
    )
    has_release_approval = active_release is not None
    is_held = bool(latest_acceptance and latest_acceptance.get("decision") == "accepted_hold")
    hold = bool(is_held and not has_release_approval and not has_rejection)

    def _result(*, eligible, verdict, blocking_reasons):
        return {
            "candidate_id": candidate_id,
            "target": target,
            "eligible": eligible,
            "verdict": verdict,
            "hold": hold,
            "binding": binding,
            "asset_digests_verified": asset_digests_verified,
            "effective_decision_ids": effective_decision_ids,
            "blocking_reasons": list(blocking_reasons),
        }

    # 1. Manifest identity & digest integrity
    try:
        require(
            candidate_no_rev.get("project_id") == scope and candidate_no_rev.get("candidate_id") == candidate_id,
            "CANDIDATE_CONTENT_CHANGED",
            "Candidate scope or identifier mismatch",
        )
        delivery._candidate_digest(candidate_no_rev)
    except (DeliveryError, delivery.DeliveryError) as exc:
        return _result(eligible=False, verdict="candidate_binding_mismatch", blocking_reasons=[str(exc)])

    # 2. Real-byte integrity of frozen artifacts
    if not asset_digests_verified:
        return _result(eligible=False, verdict="asset_bytes_mismatch", blocking_reasons=asset_errors)

    # 3. Governance / policy freshness
    if policy_stale or (
        candidate_no_rev.get("policy_digest") is not None
        and candidate_no_rev.get("policy_digest") != binding["policy_digest"]
    ):
        return _result(
            eligible=False,
            verdict="governance_binding_mismatch",
            blocking_reasons=["Project policy changed after candidate freeze"],
        )

    # 4. Caller-supplied expected_binding match
    if expected_binding is not None:
        mismatches = [
            f"expected_binding mismatch for {key}"
            for key, expected_val in expected_binding.items()
            if binding.get(key) != expected_val
        ]
        if mismatches:
            return _result(eligible=False, verdict="candidate_binding_mismatch", blocking_reasons=mismatches)

    # 5. Independent verifier observation checks (ignores any worker_summary claims)
    obs_verdict, obs_reasons = _evaluate_observation(
        store, scope, candidate_no_rev, all_verifications, oracle_record, requested_obs_ref,
    )
    if obs_verdict is not None:
        return _result(eligible=False, verdict=obs_verdict, blocking_reasons=obs_reasons)

    if target == "Candidate":
        return _result(eligible=True, verdict="candidate_ready", blocking_reasons=[])

    # 6. Human decision checks (human_acceptance and Release)
    if decision_refs is not None and set(decision_refs) != set(effective_decision_ids):
        return _result(
            eligible=False,
            verdict="decision_set_mismatch",
            blocking_reasons=["Provided decision_refs do not match the full effective ledger decision set"],
        )

    if not candidate_approvals:
        if has_rejection:
            return _result(eligible=False, verdict="human_rejected", blocking_reasons=["Candidate was rejected"])
        return _result(
            eligible=False,
            verdict="human_acceptance_missing",
            blocking_reasons=["No human acceptance decision recorded for candidate"],
        )

    if any(not _approval_trusted(store, scope, row) for row in candidate_approvals):
        return _result(
            eligible=False,
            verdict="decision_untrusted",
            blocking_reasons=["Candidate decision record lacks trusted authenticated human provenance"],
        )

    if any(not _approval_binding_matches(candidate_no_rev, binding, row) for row in candidate_approvals):
        return _result(
            eligible=False,
            verdict="decision_binding_mismatch",
            blocking_reasons=["Candidate decision record does not match the frozen candidate digest or artifacts"],
        )

    if has_rejection:
        return _result(
            eligible=False,
            verdict="human_rejected",
            blocking_reasons=["Candidate was rejected by human decision"],
        )

    if latest_acceptance is None:
        return _result(
            eligible=False,
            verdict="human_acceptance_missing",
            blocking_reasons=["Human acceptance decision is required before release"],
        )

    policy_release = (project.get("policy") or {}).get("release") or {}
    if not isinstance(policy_release, dict):
        policy_release = {}
    required_ac = set(policy_release.get("required_human_ac") or [])
    if requested_human_ac is not None:
        required_ac |= set(requested_human_ac)
    covered_ac = set(latest_acceptance.get("human_ac_covered") or [])
    if required_ac and not (required_ac <= covered_ac):
        missing_ac = sorted(required_ac - covered_ac)
        return _result(
            eligible=False,
            verdict="human_scope_incomplete",
            blocking_reasons=[f"Missing required human acceptance criteria: {', '.join(missing_ac)}"],
        )

    if bool(policy_release.get("require_real_world_observation", False)) and (
        latest_acceptance.get("real_world_observed") is not True
    ):
        return _result(
            eligible=False,
            verdict="human_observation_missing",
            blocking_reasons=["Human acceptance lacks required real-world observation"],
        )

    if target == "human_acceptance":
        return _result(eligible=True, verdict="human_accepted", blocking_reasons=[])

    # 7. Release gate checks (Release)
    approval_mode = project_policy.release_approval_mode(project.get("policy", {}), error_code="INPUT_INVALID")
    release_authorized = has_release_approval or (not is_held and approval_mode == "acceptance_implies_release")
    if not release_authorized:
        return _result(
            eligible=False,
            verdict="release_not_granted",
            blocking_reasons=["Release authorization has not been granted"],
        )

    policy_target = policy_release.get("release_target")
    latest_release = active_release
    authorizing = latest_release if latest_release is not None else latest_acceptance
    approved_target = authorizing.get("release_target")
    acceptance_target = latest_acceptance.get("release_target")
    target_mismatch = False
    if requested_release_target is not None:
        if policy_target is not None and requested_release_target != policy_target:
            target_mismatch = True
        if approved_target is not None and requested_release_target != approved_target:
            target_mismatch = True
    if policy_target is not None:
        if approved_target is not None and approved_target != policy_target:
            target_mismatch = True
        if acceptance_target is not None and acceptance_target != policy_target:
            target_mismatch = True
    if (
        latest_release is not None
        and approved_target is not None
        and acceptance_target is not None
        and approved_target != acceptance_target
    ):
        target_mismatch = True
    if target_mismatch:
        return _result(
            eligible=False,
            verdict="release_target_mismatch",
            blocking_reasons=["Release target does not match project policy or approved release target"],
        )

    if current_main_sha is not None and current_main_sha != candidate_no_rev.get("main_base_sha"):
        return _result(
            eligible=False,
            verdict="PROMOTION_MAIN_MOVED",
            blocking_reasons=["Main branch moved since candidate main_base_sha was frozen"],
        )

    return _result(eligible=True, verdict="release_eligible", blocking_reasons=[])


def evaluate_candidate(core, scope, payload, caller):
    """Authorize and evaluate a candidate read-only for the Controller query entrypoint."""
    require(
        scope != "authority"
        and caller.role in {"operator", "leader"}
        and not getattr(caller, "delegated", False)
        and (caller.role == "operator" or caller.project_id == scope),
        "PERMISSION_REQUIRED",
        "Candidate evaluation requires an authenticated project coordinator",
    )
    candidate_id = payload.get("candidate_id")
    require(isinstance(candidate_id, str) and bool(candidate_id.strip()), "INPUT_INVALID", "candidate_id is required")
    return evaluate_candidate_in_store(core.store, scope, candidate_id, payload)
