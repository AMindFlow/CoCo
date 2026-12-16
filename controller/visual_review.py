"""Run visual reviews against the verified screenshots and frozen design inputs."""

import json
import re
import time

from adapters.cli_harnesses import MANAGED_ADAPTERS

from . import harness_dispatch, local_verification, stages
from .command_contracts import VISUAL_REVIEW_VERDICTS
from .errors import DeliveryError, require
from .observability import request_secrets
from .recovery import _portable_object, _transaction
from .resources import ResourceError, infer_model_family, resource_admission_inputs
from .runner import environment_secrets
from .storage import canonical, digest


ROLE = "visual_review"
_AXES = ("ergonomics_passed", "aesthetics_passed")
_RESULT_FIELDS = {"verdict", "summary", "findings", *_AXES}
_MANUAL_ACTION = {"recoverable_action": "Inspect the verified screenshots and use review.record_visual."}


def author_provenance(store, scope, verification):
    models, families = {}, {}
    ids = verification.get("develop_attempt_ids") or [verification.get("develop_attempt_id")]
    for attempt_id in filter(None, ids):
        attempt = (local_verification._find(store, scope, "attempt", attempt_id)
                   or local_verification._find(store, scope, "historical_attempt", attempt_id) or {})
        entry = (attempt.get("option") or {}).get("entry", {})
        model = attempt.get("requested_model") or entry.get("model")
        if model:
            models[model] = None
            families[infer_model_family(model, entry.get("harness"))] = None
    return {"author_models": list(models), "author_families": list(families)}


def approved(review, *, independent_required):
    return bool(review and review["verdict"] == "PASS" and (
        not independent_required
        or review.get("review_source") == "managed_slot" and review.get("independent_readonly") is True
    ))


def record(store, scope, caller, p, binding, fields):
    review_id = digest([caller.identity, p["request_id"]])
    result = store.put(scope, ROLE, review_id, {
        **binding, **fields, "review_id": review_id, "recorded_at": time.time(),
    }, None)
    cursor = store.event(scope, "review.visual_recorded", {
        "review_id": review_id, "verification_id": binding["verification_id"],
        "run_id": binding["run_id"], "verdict": result["verdict"],
    })
    return result, cursor


def _configured_groups(core, groups=None):
    snapshot = (core.resource_status or {}).get("snapshot")
    pools = snapshot["groups"] if snapshot else {}
    return [group for group in (pools if groups is None else dict.fromkeys(groups))
            if ROLE in pools.get(group, {}).get("pool", {})]


def slot_summary(core, project):
    empty = {"slot_configured": False, "slot_available": False, "configured_candidates": []}
    groups = _configured_groups(core)
    if not groups:
        return empty
    allowed = resource_admission_inputs(project)["config_groups"]
    if allowed is not None:
        groups = [group for group in groups if group in allowed]
        if not groups:
            return empty
    result = core.candidates(ROLE, groups, project=project, diagnose=True)
    available_groups = {
        group for group, capacity in result["capacity_by_group"].items()
        if harness_dispatch.has_capacity(core, group, capacity)
    }
    candidates = []
    for eligible, items in ((True, result["candidates"]), (False, result["excluded_candidates"])):
        for option in items:
            candidates.append({
                **{key: option[key] for key in ("option_id", "config_group", "model_family")},
                **{key: option["entry"][key] for key in ("model", "effort", "harness")},
                "available": (eligible and option["config_group"] in available_groups
                              and harness_dispatch.managed_adapter(core, option) in MANAGED_ADAPTERS),
            })
    return {"slot_configured": True, "slot_available": any(option["available"] for option in candidates),
            "configured_candidates": candidates}


def _prompt(store, scope, project, verification, screenshots):
    oracle_id = verification.get("oracle_id")
    oracle = store.get(scope, "oracle", oracle_id) if oracle_id else {}
    design_brief = oracle.get("design_brief") if oracle.get("state") == "frozen" else None
    baseline_ref = verification.get("baseline_ref")
    require(isinstance(baseline_ref, str) and bool(baseline_ref), "EVIDENCE_STALE",
            "Verification record is missing its baseline_ref")
    baseline = json.loads(store.object_get(scope, baseline_ref))
    policy = project.get("policy") or {}
    design_profile = baseline.get("design_profile") or policy.get("design_profile") or "auto"
    design_guidance = (baseline["design_guidance"] if baseline.get("design_guidance") is not None
                       else policy.get("design_guidance"))
    probe = local_verification.ui_probe_summary(verification["ui_probe_result"])
    context = {
        "screenshots": [shot["rel_path"] for shot in screenshots],
        "design_brief": design_brief,
        "ui_locale": (design_brief or {}).get("ui_locale"),
        "baseline": {"requirements": baseline.get("requirements")},
        "design_profile": design_profile,
        "design_guidance": design_guidance,
        "ui_probe": {"viewports": list(dict.fromkeys(shot["viewport"] for shot in screenshots)),
                     "audit_passed": probe["audit_passed"],
                     "ergonomics": {"warnings": probe["ergonomics_warnings"], "telemetry": probe["visual_telemetry"]}},
    }
    run_id = verification.get("run_id")
    current_vid = verification.get("verification_id")
    current_tree = verification.get("combined_tree")
    cutoff = verification.get("verified_at")
    if cutoff is None:
        cutoff = verification.get("created_at")
    if hasattr(store, "find") and run_id and current_tree:
        prior_reviews = [
            row for row in store.find(scope, ROLE)
            if row.get("run_id") == run_id
            and row.get("verification_id") != current_vid
            and row.get("combined_tree")
            and row.get("combined_tree") != current_tree
            and (cutoff is None or (row.get("recorded_at") or 0) <= cutoff)
        ]
        if prior_reviews:
            prior_reviews.sort(key=lambda row: (row.get("recorded_at") or 0, row.get("review_id") or ""))
            latest_prior = prior_reviews[-1]
            distinct_prior_trees = {row["combined_tree"] for row in prior_reviews}
            sensitive = (*request_secrets.get(), *environment_secrets())
            sanitized_findings = [
                harness_dispatch.portable_text(str(item), sensitive)
                for item in (latest_prior.get("findings") or [])[:12]
            ]
            context["polish_history"] = {
                "round": len(distinct_prior_trees) + 1,
                "prior_verdict": latest_prior["verdict"],
                "prior_findings": sanitized_findings,
            }
    return (
        "Evaluate the staged screenshots against the supplied design and probe evidence. "
        "Judge ergonomics and aesthetics independently. "
        "Distinguish blocking defects from minor advisory polish notes: use NEEDS_POLISH and set the failing axis to false "
        "only for blocking defects that materially impair task flow, legibility, or visual coherence (such as clipped, "
        "occluded, overlapping, or overflowing controls, zero-size interactive targets, unreadable contrast, broken "
        "hierarchy, raw template or debug error leaks, ui_locale language mismatch, or missing primary feedback). "
        "When both axes meet the bar and only minor optional or advisory refinements remain, return PASS with "
        "ergonomics_passed=true and aesthetics_passed=true and list those advisory notes in findings. "
        "If polish_history is present, verify whether prior blocking findings were resolved without introducing new blockers "
        "instead of escalating minor stylistic preferences into another NEEDS_POLISH cycle. "
        "Return only a JSON object with exactly these fields: "
        'verdict ("PASS" or "NEEDS_POLISH"), ergonomics_passed (boolean), aesthetics_passed (boolean), '
        "summary (non-empty string), and findings (array of strings). Use PASS only if both axes pass.\n\n"
        + canonical(context)
    )


def start(core, scope, p):
    harness_dispatch.validate_selection(p)
    require(10 <= p.get("timeout_seconds", 300) <= 3600, "INPUT_INVALID", "timeout_seconds must be within 10..3600")
    store = core.store
    project = core.project(scope)
    verification = local_verification.active_probe_verification(
        store, scope, stages.run_id(project), p.get("verification_id"), passed_only=True,
    )
    require(verification["status"] == "PASSED", "STATE_CONFLICT", "Visual evaluation requires a passed verification")
    screenshots = local_verification.resolve_screenshots(store, scope, verification)
    require(screenshots, "CANDIDATE_PHASE_INCOMPLETE", "Visual review requires persisted screenshots")
    if not _configured_groups(core, p["config_groups"]):
        raise DeliveryError("RESOURCE_ROLE_UNCONFIGURED", "No requested group configures the visual_review role",
                            details=_MANUAL_ACTION)

    authors = author_provenance(store, scope, verification)
    binding = local_verification.visual_review_binding(verification)
    dispatch = {key: p[key] for key in ("config_groups", "constraints", "ordered_option_ids", "timeout_seconds") if key in p}
    dispatch.update(purpose=ROLE, role=ROLE, sandbox_mode="read_only", wait=True,
                    verification_id=binding["verification_id"], attachment_relpaths=[shot["rel_path"] for shot in screenshots])
    try:
        option, _, _ = harness_dispatch.select(core, dispatch, project, prefer_outside=authors["author_families"])
        same_family = option["model_family"] in authors["author_families"]
        require(not same_family or p.get("allow_same_family")
                or (project.get("policy") or {}).get("require_heterogeneous_visual_review") is not True,
                "RESOURCE_FAMILY_CONFLICT", "Selected visual reviewer shares a model family with a Develop author")
        dispatch.update(ordered_option_ids=[option["option_id"]],
                        prompt=_prompt(store, scope, project, verification, screenshots))
        result = harness_dispatch.dispatch(core, scope, dispatch, screenshot_digests=binding["screenshot_digests"])
    except (DeliveryError, ResourceError) as exc:
        if exc.code not in {"RESOURCE_UNAVAILABLE", "RESOURCE_CAPACITY_FULL", "RESOURCE_CONFIG_UNAVAILABLE"}:
            raise
        raise DeliveryError("RESOURCE_UNAVAILABLE", "No managed visual reviewer is available",
                            details=_MANUAL_ACTION) from exc
    # Keep the exact dispatch and verification in the request ledger for retries.
    return {**result, **authors, "visual_binding": binding, "same_family_warning": same_family,
            "reviewer_family": option["model_family"]}


def _unique_fields(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON field")
    return result


def parse_output(output, sensitive):
    content = output.strip()
    if fenced := re.fullmatch(r"```json[ \t]*\r?\n(.*?)\r?\n[ \t]*```", content, re.DOTALL):
        content = fenced[1]
    try:
        result = json.loads(content, object_pairs_hook=_unique_fields)
        canonical(result).encode("utf-8")
    except (ValueError, RecursionError) as exc:
        raise DeliveryError("RESULT_INVALID", "Visual reviewer output must be a single JSON object") from exc
    require(isinstance(result, dict) and result.keys() == _RESULT_FIELDS
            and result["verdict"] in VISUAL_REVIEW_VERDICTS and all(type(result[key]) is bool for key in _AXES)
            and isinstance(result["summary"], str) and result["summary"].strip()
            and isinstance(result["findings"], list) and all(isinstance(item, str) for item in result["findings"]),
            "RESULT_INVALID", "Visual reviewer output does not match the dual-axis schema")
    require(result["verdict"] != "PASS" or all(result[key] for key in _AXES),
            "RESULT_INVALID", "Visual PASS requires both axes to pass")
    summary = harness_dispatch.portable_text(result["summary"], sensitive)
    require(bool(summary.strip()), "RESULT_INVALID", "Visual reviewer summary must remain non-empty after sanitization")
    result["summary"] = summary
    cleaned_findings = []
    for item in result["findings"]:
        cleaned = harness_dispatch.portable_text(item, sensitive)
        if cleaned.strip():
            cleaned_findings.append(cleaned)
    result["findings"] = cleaned_findings
    if result["verdict"] == "NEEDS_POLISH" and not result["findings"]:
        result["findings"] = [result["summary"]]
    return result


def finish(core, scope, p, caller, terminal):
    store = core.store
    attempt_id = terminal["attempt_id"]
    require(terminal["status"] in harness_dispatch.TERMINAL, "EXECUTION_TIMEOUT",
            "The visual reviewer has not reached a confirmed terminal state")
    if terminal["status"] != "SUCCEEDED":
        attempt = core.attempt(scope, attempt_id)
        raise DeliveryError(attempt.get("failure_class", "EXECUTION_FAILED"),
                            terminal["error"] or "Managed visual review did not succeed")

    key = (caller.identity, p["request_id"])
    with _transaction(store.db, write=True):
        cached = store.db.execute("SELECT response FROM commands WHERE caller=? AND request_id=?", key).fetchone()
        response = json.loads(cached["response"])
        pending = response["result"]
        if "review_id" in pending:
            return response
        core.authorize(caller, scope, "review.evaluate_visual")
        core.require_mutation_authority(scope, "review.evaluate_visual")
        binding = pending["visual_binding"]
        stages.require_current_run(core.project(scope), binding["run_id"])
        verification = store.get(scope, local_verification.KIND, binding["verification_id"])
        require(binding == local_verification.visual_review_binding(verification),
                "EVIDENCE_STALE", "Visual review verification binding changed")

        evidence_ref = terminal["output_ref"]
        evidence = store.object_get(scope, evidence_ref)
        require(_portable_object([scope], evidence, "evidence"), "RESULT_INVALID", "Visual evidence is not portable")
        evidence_data = json.loads(evidence)
        selected = terminal["selected_option"]
        fields = {
            **evidence_data["evaluation"],
            **{key: pending[key] for key in ("author_models", "author_families", "same_family_warning", "reviewer_family")},
            "review_source": "managed_slot", "independent_readonly": True,
            "reviewer_id": f"managed:{selected['option_id']}", "option_id": selected["option_id"],
            "reviewer_model": evidence_data.get("selected_model", selected["model"]),
            "reviewer_harness": evidence_data.get("selected_harness", selected["harness"]),
            "reviewer_effort": evidence_data.get("selected_effort", selected["effort"]),
            "dispatch_id": terminal["dispatch_id"], "attempt_id": attempt_id,
            "evidence_ref": evidence_ref,
        }
        result, cursor = record(store, scope, caller, p, binding, fields)
        response = {**response, "result": result, "events_cursor": cursor}
        store.db.execute("UPDATE commands SET response=? WHERE caller=? AND request_id=?", (canonical(response), *key))
        return response
