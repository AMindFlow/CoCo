"""Architect workpack validation and isolated read-only decomposition CLI (`coco-architect`).

Implements COCO-BETA-R41, R48, R49, and R52:
- `extract_and_validate_workpacks(raw: str | dict) -> dict`:
  Parses raw JSON, a pre-parsed dict, or Markdown containing a fenced
  ```` ```coco-workpacks ... ``` ```` JSON block and strictly validates the
  `coco-workpacks` v1 contract (intent decisions, acceptance checks, 2..8 tasks
  with exact 1 verification Test task and 1..7 parallel Develop tasks,
  repository-relative pairwise-disjoint `owned_paths`, optional `dependencies`,
  optional tiered `resource_policy`, design brief, and traceable design and verification entries).
- `coco-architect validate --file <path>`:
  Deterministic offline validation emitting structured JSON.
- `coco-architect decompose --brief <file_or_text> --workspace <dir> ... --out <blueprint.json>`:
  Runs an isolated read-only `codex exec --disable multi_agent --sandbox read-only`
  Principal Systems & UI Aesthetic Architect subagent, validates the resulting
  `coco-workpacks` block, and writes a verified blueprint JSON artifact.
"""
from __future__ import annotations

import argparse
from collections import deque
from copy import deepcopy
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

from controller.command_contracts import DELIVERY_MODES, validate_delivery_mode
from controller.design_references import DESIGN_PHILOSOPHY_PROFILES, LAYOUT_ARCHETYPES, render_design_catalogue_summary
from controller.errors import DeliveryError


_ALLOWED_TOP_KEYS = frozenset({
    "schema_version", "intent_decisions", "acceptance_checks", "tasks", "design_brief",
    "design_decisions", "verification_plan", "requirement_coverage",
})
_DESIGN_BRIEF_FIELDS = {
    "layout_archetype", "design_system_basis", "exemplars", "responsive_rule",
    "anti_patterns", "ui_locale", "view_archetypes",
}
_EXEMPLAR_FIELDS = {"name", "borrow", "adapt_or_reject"}
_DESIGN_TOKEN_FIELDS = {"spacing_grid", "type_scale", "control_height", "palette_roles", "border_depth", "radius_scale"}
_UI_LOCALE_LANGTAG_RE = re.compile(
    r"(?P<language>[A-Za-z]{2,3}(?:-[A-Za-z]{3}){0,3})"
    r"(?:-(?P<script>[A-Za-z]{4}))?"
    r"(?:-(?P<region>[A-Za-z]{2}|[0-9]{3}))?"
    r"(?P<variants>(?:-(?:[A-Za-z0-9]{5,8}|[0-9][A-Za-z0-9]{3}))*)"
    r"(?P<extensions>(?:-[0-9A-WY-Za-wy-z](?:-[A-Za-z0-9]{2,8})+)*)"
    r"(?:-(?P<privateuse>[Xx](?:-[A-Za-z0-9]{1,8})+))?"
)
_UI_LOCALE_PRIVATEUSE_RE = re.compile(r"[Xx](?:-[A-Za-z0-9]{1,8})+")
_UI_LOCALE_EXT_RE = re.compile(r"-([0-9A-WY-Za-wy-z])(?:-[A-Za-z0-9]{2,8})+")
_ALLOWED_INTENT_KEYS = frozenset({"topic", "decision", "source"})
_ALLOWED_INTENT_SOURCES = frozenset({"user_explicit", "agent_default"})
_ALLOWED_TASK_KEYS = frozenset({
    "task_id",
    "role",
    "kind",
    "goal",
    "owned_paths",
    "dependencies",
    "deliver_to",
    "resource_policy",
})
_ALLOWED_POLICY_KEYS = frozenset({"constraints", "config_group", "allowed_roles"})
_ALLOWED_CONSTRAINT_KEYS = frozenset({"option_id", "model", "effort", "harness"})
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,})[ \t]*([A-Za-z0-9_.-]+)?[ \t]*$")
_CLOSE_FENCE_RE = re.compile(r"^ {0,3}(`{3,})[ \t]*$")

_MIN_TASKS = 2
_MAX_TASKS = 8
_MIN_DEVELOP_TASKS = 1
_MAX_DEVELOP_TASKS = 7


class _ArchitectArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise DeliveryError("INPUT_INVALID", message)


def _is_non_blank_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_trimmed_non_blank_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _fenced_workpacks_ranges(markdown: str) -> list[tuple[int, int]]:
    blocks = []
    fence_len = 0
    body_start = None
    for span in re.finditer(r"[^\r\n]*(?:\r\n|[\r\n]|$)", markdown):
        line = span[0].rstrip("\r\n")
        if not fence_len:
            match = _OPEN_FENCE_RE.match(line)
            if match:
                fence_len = len(match.group(1))
                if (match.group(2) or "").lower() == "coco-workpacks":
                    body_start = span.end()
        else:
            close = _CLOSE_FENCE_RE.match(line)
            if close and len(close.group(1)) >= fence_len:
                if body_start is not None:
                    blocks.append((body_start, span.start()))
                    body_start = None
                fence_len = 0

    if body_start is not None:
        raise DeliveryError(
            "INPUT_INVALID",
            "Unterminated ```coco-workpacks fenced code block",
            details={"field_path": "/"},
        )
    return blocks


def amended_workpacks_document(raw_text: str | None, workpacks_json: str) -> str:
    """Keep the author's Markdown and replace the contents of its workpacks fence."""
    try:
        blocks = _fenced_workpacks_ranges(raw_text) if raw_text else []
    except DeliveryError:
        blocks = []
    if len(blocks) == 1:
        start, end = blocks[0]
        newline = "\r\n" if raw_text[start - 2:start] == "\r\n" else raw_text[start - 1]
        return raw_text[:start] + workpacks_json + newline + raw_text[end:]
    return f"```coco-workpacks\n{workpacks_json}\n```\n"


def _parse_workpacks_source(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        data = deepcopy(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise DeliveryError(
                "INPUT_INVALID",
                "Workpacks input must be non-empty JSON or Markdown with a ```coco-workpacks block",
                details={"field_path": "/"},
            )
        blocks = _fenced_workpacks_ranges(raw)
        if blocks:
            if len(blocks) > 1:
                raise DeliveryError(
                    "INPUT_INVALID",
                    "Multiple ```coco-workpacks blocks found; expected exactly one",
                    details={"field_path": "/"},
                )
            start, end = blocks[0]
            try:
                data = json.loads(raw[start:end])
            except ValueError as exc:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Malformed JSON inside ```coco-workpacks block: {exc}",
                    details={"field_path": "/"},
                ) from exc
        else:
            if not text.startswith("{"):
                raise DeliveryError(
                    "INPUT_INVALID",
                    "Missing fenced ```coco-workpacks JSON block in Markdown input",
                    details={"field_path": "/"},
                )
            try:
                data = json.loads(text)
            except ValueError as exc:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Malformed workpacks JSON: {exc}",
                    details={"field_path": "/"},
                ) from exc
    else:
        raise DeliveryError(
            "INPUT_INVALID",
            "Workpacks input must be a JSON object or string",
            details={"field_path": "/"},
        )

    if not isinstance(data, dict):
        raise DeliveryError(
            "INPUT_INVALID",
            "Workpacks root must be a JSON object",
            details={"field_path": "/"},
        )
    return data


def _normalize_relative_path(raw_path: Any, *, field_path: str) -> str:
    if not _is_trimmed_non_blank_str(raw_path):
        raise DeliveryError(
            "INPUT_INVALID",
            f"Owned path must be a trimmed non-blank relative path string: {field_path}",
            details={"field_path": field_path},
        )
    if "\x00" in raw_path or "\\" in raw_path:
        raise DeliveryError(
            "INPUT_INVALID",
            f"Owned path must not contain NUL bytes or backslashes: {raw_path!r}",
            details={"field_path": field_path},
        )
    if raw_path.startswith("/") or raw_path.startswith("~") or _WIN_DRIVE_RE.match(raw_path):
        raise DeliveryError(
            "INPUT_INVALID",
            f"Owned path must be repository-relative, not absolute: {raw_path!r}",
            details={"field_path": field_path},
        )
    raw_segments = raw_path.rstrip("/").split("/") if raw_path.rstrip("/") else []
    if not raw_segments or any(seg in ("", ".", "..") for seg in raw_segments):
        raise DeliveryError(
            "INPUT_INVALID",
            f"Owned path contains invalid or traversal segment: {raw_path!r}",
            details={"field_path": field_path},
        )
    posix = PurePosixPath(raw_path)
    if posix.is_absolute() or not posix.parts or ".." in posix.parts or posix.as_posix() == ".":
        raise DeliveryError(
            "INPUT_INVALID",
            f"Owned path must be a valid repository-relative path: {raw_path!r}",
            details={"field_path": field_path},
        )
    return posix.as_posix()


def _paths_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def _validate_resource_policy(policy: Any, *, role: str, field_path: str) -> dict[str, Any]:
    if not isinstance(policy, dict):
        raise DeliveryError(
            "INPUT_INVALID",
            f"resource_policy must be a JSON object: {field_path}",
            details={"field_path": field_path},
        )
    unknown = sorted(set(policy.keys()) - _ALLOWED_POLICY_KEYS)
    if unknown:
        raise DeliveryError(
            "INPUT_INVALID",
            f"Unsupported resource_policy keys: {', '.join(unknown)}",
            details={"field_path": field_path, "unknown_fields": [f"{field_path}/{k}" for k in unknown]},
        )
    normalized: dict[str, Any] = {}
    if "config_group" in policy:
        group = policy["config_group"]
        if not _is_trimmed_non_blank_str(group):
            raise DeliveryError(
                "INPUT_INVALID",
                "resource_policy.config_group must be a non-blank string",
                details={"field_path": f"{field_path}/config_group"},
            )
        normalized["config_group"] = group
    if "allowed_roles" in policy:
        roles = policy["allowed_roles"]
        if not isinstance(roles, list) or not roles or not all(_is_trimmed_non_blank_str(r) for r in roles):
            raise DeliveryError(
                "INPUT_INVALID",
                "resource_policy.allowed_roles must be a non-empty list of role strings",
                details={"field_path": f"{field_path}/allowed_roles"},
            )
        if role not in roles:
            raise DeliveryError(
                "INPUT_INVALID",
                f"resource_policy.allowed_roles must include task role {role!r}",
                details={"field_path": f"{field_path}/allowed_roles"},
            )
        normalized["allowed_roles"] = list(dict.fromkeys(roles))
    if "constraints" in policy:
        constraints = policy["constraints"]
        c_path = f"{field_path}/constraints"
        if not isinstance(constraints, dict):
            raise DeliveryError(
                "INPUT_INVALID",
                "resource_policy.constraints must be a JSON object",
                details={"field_path": c_path},
            )
        unknown_c = sorted(set(constraints.keys()) - _ALLOWED_CONSTRAINT_KEYS)
        if unknown_c:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Unsupported resource_policy.constraints keys: {', '.join(unknown_c)}",
                details={"field_path": c_path, "unknown_fields": [f"{c_path}/{k}" for k in unknown_c]},
            )
        norm_c: dict[str, Any] = {}
        for key, value in constraints.items():
            k_path = f"{c_path}/{key}"
            if isinstance(value, str):
                if not _is_trimmed_non_blank_str(value):
                    raise DeliveryError(
                        "INPUT_INVALID",
                        f"Constraint {key!r} must be a non-blank string or list of non-blank strings",
                        details={"field_path": k_path},
                    )
                norm_c[key] = value
            elif isinstance(value, list) and value and all(_is_trimmed_non_blank_str(v) for v in value):
                norm_c[key] = list(dict.fromkeys(value))
            else:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Constraint {key!r} must be a non-blank string or non-empty list of non-blank strings",
                    details={"field_path": k_path},
                )
        normalized["constraints"] = norm_c
    return normalized


def _is_valid_ui_locale(value: Any) -> bool:
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if value == "auto" or _UI_LOCALE_PRIVATEUSE_RE.fullmatch(value):
        return True
    match = _UI_LOCALE_LANGTAG_RE.fullmatch(value)
    if not match:
        return False
    variants_raw = match.group("variants") or ""
    if variants_raw:
        variants = [v.lower() for v in variants_raw[1:].split("-")]
        if len(variants) != len(set(variants)):
            return False
    extensions_raw = match.group("extensions") or ""
    if extensions_raw:
        singletons = [m.group(1).lower() for m in _UI_LOCALE_EXT_RE.finditer(extensions_raw)]
        if len(singletons) != len(set(singletons)):
            return False
    return True


def validate_design_brief(value, field_path="/design_brief") -> dict:
    """Validate the frozen brief schema and return an independent copy."""
    def invalid(message, suffix=""):
        raise DeliveryError("INPUT_INVALID", message, details={"field_path": field_path + suffix})

    if not isinstance(value, dict) or value.keys() - (_DESIGN_BRIEF_FIELDS | {"tokens"}):
        invalid("design_brief must be an object with supported fields")
    if value.get("layout_archetype") not in LAYOUT_ARCHETYPES:
        invalid("layout_archetype must be a supported layout archetype", "/layout_archetype")
    for key in ("design_system_basis", "responsive_rule"):
        if not _is_non_blank_str(value.get(key)):
            invalid(f"{key} must be a non-blank string", f"/{key}")
    exemplars = value.get("exemplars")
    if not isinstance(exemplars, list) or not 1 <= len(exemplars) <= 4:
        invalid("exemplars must contain 1 to 4 named references", "/exemplars")
    for idx, exemplar in enumerate(exemplars):
        if (not isinstance(exemplar, dict) or exemplar.keys() != _EXEMPLAR_FIELDS
                or not all(map(_is_non_blank_str, exemplar.values()))):
            invalid("Exemplars require non-blank name, borrow and adapt_or_reject fields", f"/exemplars/{idx}")
    anti_patterns = value.get("anti_patterns")
    if (not isinstance(anti_patterns, list) or not 1 <= len(anti_patterns) <= 8
            or not all(map(_is_non_blank_str, anti_patterns))):
        invalid("anti_patterns must contain 1 to 8 non-blank strings", "/anti_patterns")
    if "tokens" in value:
        tokens = value["tokens"]
        if not isinstance(tokens, dict) or tokens.keys() - _DESIGN_TOKEN_FIELDS:
            invalid("tokens must be an object with supported token keys", "/tokens")
        for key, token in tokens.items():
            if not _is_non_blank_str(token):
                invalid(f"{key} must be a non-blank string", f"/tokens/{key}")
    if "ui_locale" in value:
        if not _is_valid_ui_locale(value["ui_locale"]):
            invalid(
                "ui_locale must be 'auto' or a valid BCP-47 language tag (e.g. 'zh-CN', 'en-US')",
                "/ui_locale",
            )
    if "view_archetypes" in value:
        view_archetypes = value["view_archetypes"]
        if not isinstance(view_archetypes, dict) or not (1 <= len(view_archetypes) <= 12):
            invalid(
                "view_archetypes must be an object with 1 to 12 view-to-archetype entries",
                "/view_archetypes",
            )
        for view_name, arch in view_archetypes.items():
            if not _is_non_blank_str(view_name):
                invalid("view_archetypes keys must be non-blank view names", "/view_archetypes")
            if not isinstance(arch, str) or arch not in LAYOUT_ARCHETYPES:
                invalid(
                    f"view_archetypes[{view_name!r}] must be a supported layout archetype",
                    f"/view_archetypes/{view_name}",
                )
    return deepcopy(value)


def _validate_traceability_entries(data, field, required_strings, references, optional_string, *, layers=()):
    entries = data[field]
    path = f"/{field}"
    if not isinstance(entries, list):
        raise DeliveryError("INPUT_INVALID", f"{field} must be an array", details={"field_path": path})
    allowed = {*required_strings, references, optional_string}
    if layers:
        allowed.add("layer")
    else:
        allowed.add("kind")
    ids = set()
    normalized = []
    for idx, entry in enumerate(entries):
        entry_path = f"{path}/{idx}"
        if not isinstance(entry, dict) or entry.keys() - allowed:
            raise DeliveryError("INPUT_INVALID", f"Invalid {field} entry or unsupported fields",
                                details={"field_path": entry_path})
        for key in required_strings + ((optional_string,) if optional_string in entry else ()):
            if not _is_non_blank_str(entry.get(key)):
                raise DeliveryError("INPUT_INVALID", f"{key} must be a non-blank string",
                                    details={"field_path": f"{entry_path}/{key}"})
        if not _is_trimmed_non_blank_str(entry["id"]):
            raise DeliveryError("INPUT_INVALID", "id must be a trimmed non-blank string",
                                details={"field_path": f"{entry_path}/id"})
        values = entry.get(references)
        if not isinstance(values, list) or not values or not all(map(_is_non_blank_str, values)):
            raise DeliveryError("INPUT_INVALID", f"{references} must be a non-empty array of non-blank strings",
                                details={"field_path": f"{entry_path}/{references}"})
        if layers and entry.get("layer") not in layers:
            raise DeliveryError("INPUT_INVALID", f"layer must be one of {', '.join(layers)}",
                                details={"field_path": f"{entry_path}/layer"})
        if not layers and entry.get("kind", "behavior") not in ("behavior", "craft"):
            raise DeliveryError("INPUT_INVALID", "kind must be behavior or craft",
                                details={"field_path": f"{entry_path}/kind"})
        if entry["id"] in ids:
            raise DeliveryError("INPUT_INVALID", f"{field} IDs must be unique",
                                details={"field_path": f"{entry_path}/id"})
        ids.add(entry["id"])
        copied = {**entry, references: [v.strip() for v in values]}
        normalized.append(copied)
    return normalized


def validate_oracle_design(data: dict[str, Any]) -> dict[str, Any]:
    """Validate optional adopted design and verification fields at both Oracle entry points."""
    result = {}
    if "design_brief" in data:
        result["design_brief"] = validate_design_brief(data["design_brief"])
    if "design_decisions" in data:
        result["design_decisions"] = _validate_traceability_entries(
            data, "design_decisions", ("id", "topic", "decision", "rationale"), "satisfies_constraints", "reference",
        )
    if "verification_plan" in data:
        result["verification_plan"] = _validate_traceability_entries(
            data, "verification_plan", ("id", "outcome"), "covers", "prunes_redundant",
            layers=("unit", "integration", "browser", "manual"),
        )
    verification_covers = {entry["id"]: set(entry["covers"]) for entry in result.get("verification_plan", [])}
    covered = set().union(*verification_covers.values())
    for decision in result.get("design_decisions", []):
        if decision.get("kind", "behavior") == "craft" and "design_brief" in result:
            continue
        if decision["id"] not in covered:
            raise DeliveryError("INPUT_INVALID", f"Verification plan does not cover design decision {decision['id']!r}",
                                details={"field_path": "/verification_plan"})
    if "requirement_coverage" in data:
        rows = data["requirement_coverage"]
        fields = {"requirement", "entry_point", "behavior_ids", "verification_ids"}
        references = {
            "behavior_ids": {row["id"] for row in result.get("design_decisions", [])
                             if row.get("kind", "behavior") == "behavior"},
            "verification_ids": verification_covers,
        }
        if not isinstance(rows, list) or not rows:
            raise DeliveryError("INPUT_INVALID", "requirement_coverage must be a non-empty array",
                                details={"field_path": "/requirement_coverage"})
        normalized = []
        for index, row in enumerate(rows):
            path = f"/requirement_coverage/{index}"
            if not isinstance(row, dict) or row.keys() != fields:
                raise DeliveryError("INPUT_INVALID", "Use exactly requirement, entry_point, behavior_ids and verification_ids",
                                    details={"field_path": path})
            for field in ("requirement", "entry_point"):
                if not _is_non_blank_str(row[field]):
                    raise DeliveryError("INPUT_INVALID", f"{field} must be a non-blank string",
                                        details={"field_path": f"{path}/{field}"})
            for field, available in references.items():
                ids = row[field]
                if (not isinstance(ids, list) or not ids
                        or not all(isinstance(ref, str) and ref in available for ref in ids)
                        or len(set(ids)) != len(ids)):
                    raise DeliveryError("INPUT_INVALID", f"{field} must be a non-empty array of distinct known IDs",
                                        details={"field_path": f"{path}/{field}"})
            normalized.append({**deepcopy(row), "requirement": row["requirement"].strip(),
                               "entry_point": row["entry_point"].strip()})
        result["requirement_coverage"] = normalized
    return result


def extract_and_validate_workpacks(
    raw: str | dict[str, Any], *, fallback_design_brief: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract and strictly validate a `coco-workpacks` v1 payload."""
    data = _parse_workpacks_source(raw)

    unknown_top = sorted(set(data.keys()) - _ALLOWED_TOP_KEYS)
    if unknown_top:
        raise DeliveryError(
            "INPUT_INVALID",
            f"Unsupported workpacks top-level fields: {', '.join(unknown_top)}",
            details={"field_path": "/", "unknown_fields": [f"/{k}" for k in unknown_top]},
        )

    if "schema_version" in data:
        if type(data["schema_version"]) is not int or data["schema_version"] != 1:
            raise DeliveryError(
                "INPUT_INVALID",
                "workpacks schema_version must be integer 1",
                details={"field_path": "/schema_version"},
            )

    # 1) Validate intent_decisions (non-empty list of dicts with exact keys topic/decision/source).
    raw_decisions = data.get("intent_decisions")
    if not isinstance(raw_decisions, list) or not raw_decisions:
        raise DeliveryError(
            "INPUT_INVALID",
            "intent_decisions must be a non-empty list",
            details={"field_path": "/intent_decisions"},
        )
    normalized_decisions: list[dict[str, str]] = []
    for idx, entry in enumerate(raw_decisions):
        e_path = f"/intent_decisions/{idx}"
        if (
            not isinstance(entry, dict)
            or set(entry.keys()) != _ALLOWED_INTENT_KEYS
            or not _is_non_blank_str(entry.get("topic"))
            or not _is_non_blank_str(entry.get("decision"))
            or not isinstance(entry.get("source"), str)
            or entry.get("source") not in _ALLOWED_INTENT_SOURCES
        ):
            raise DeliveryError(
                "INPUT_INVALID",
                "Each intent_decision requires exact keys topic, decision (non-blank strings) and source in ('user_explicit', 'agent_default')",
                details={"field_path": e_path},
            )
        normalized_decisions.append({
            "topic": entry["topic"].strip(),
            "decision": entry["decision"].strip(),
            "source": entry["source"],
        })

    # 2) Validate acceptance_checks (non-empty list of non-blank strings).
    raw_checks = data.get("acceptance_checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise DeliveryError(
            "INPUT_INVALID",
            "acceptance_checks must be a non-empty list of non-blank strings",
            details={"field_path": "/acceptance_checks"},
        )
    normalized_checks: list[str] = []
    for idx, check in enumerate(raw_checks):
        if not _is_non_blank_str(check):
            raise DeliveryError(
                "INPUT_INVALID",
                "Each acceptance_check must be a non-blank string",
                details={"field_path": f"/acceptance_checks/{idx}"},
            )
        normalized_checks.append(check.strip())

    # 3) Validate tasks (2..8 tasks, exact 1 verification Test + 1..7 change Develop, disjoint paths).
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not (_MIN_TASKS <= len(raw_tasks) <= _MAX_TASKS):
        raise DeliveryError(
            "INPUT_INVALID",
            f"tasks must be a list of {_MIN_TASKS}..{_MAX_TASKS} task objects",
            details={"field_path": "/tasks"},
        )

    seen_ids: set[str] = set()
    normalized_tasks: list[dict[str, Any]] = []
    test_count = 0
    develop_count = 0

    for idx, item in enumerate(raw_tasks):
        t_path = f"/tasks/{idx}"
        if not isinstance(item, dict):
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task at {t_path} must be a JSON object",
                details={"field_path": t_path},
            )
        unknown_task = sorted(set(item.keys()) - _ALLOWED_TASK_KEYS)
        if unknown_task:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Unsupported task fields at {t_path}: {', '.join(unknown_task)}",
                details={"field_path": t_path, "unknown_fields": [f"{t_path}/{k}" for k in unknown_task]},
            )

        task_id = item.get("task_id")
        if not _is_trimmed_non_blank_str(task_id):
            raise DeliveryError(
                "INPUT_INVALID",
                f"task_id must be a trimmed non-blank string at {t_path}",
                details={"field_path": f"{t_path}/task_id"},
            )
        if task_id in seen_ids:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Duplicate task_id {task_id!r}",
                details={"field_path": f"{t_path}/task_id"},
            )
        seen_ids.add(task_id)

        role = item.get("role")
        kind = item.get("kind")
        deliver_to = item.get("deliver_to")
        if role == "test":
            if kind != "verification":
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Test task {task_id!r} must have kind='verification'",
                    details={"field_path": f"{t_path}/kind"},
                )
            test_count += 1
        elif role == "develop":
            if kind != "change":
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Develop task {task_id!r} must have kind='change'",
                    details={"field_path": f"{t_path}/kind"},
                )
            develop_count += 1
        else:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task {task_id!r} role must be 'test' or 'develop'",
                details={"field_path": f"{t_path}/role"},
            )

        if deliver_to != "local":
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task {task_id!r} must have deliver_to='local'",
                details={"field_path": f"{t_path}/deliver_to"},
            )

        goal = item.get("goal")
        if not _is_non_blank_str(goal):
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task {task_id!r} must have a non-blank goal string",
                details={"field_path": f"{t_path}/goal"},
            )

        raw_owned = item.get("owned_paths")
        if not isinstance(raw_owned, list) or not raw_owned:
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task {task_id!r} must declare a non-empty list of repository-relative owned_paths",
                details={"field_path": f"{t_path}/owned_paths"},
            )
        norm_owned: list[str] = []
        seen_local_paths: set[str] = set()
        for p_idx, raw_p in enumerate(raw_owned):
            norm_p = _normalize_relative_path(raw_p, field_path=f"{t_path}/owned_paths/{p_idx}")
            if norm_p in seen_local_paths:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Duplicate owned_path {norm_p!r} in task {task_id!r}",
                    details={"field_path": f"{t_path}/owned_paths/{p_idx}"},
                )
            seen_local_paths.add(norm_p)
            norm_owned.append(norm_p)

        raw_deps = item.get("dependencies", [])
        if raw_deps is None:
            raw_deps = []
        if not isinstance(raw_deps, list):
            raise DeliveryError(
                "INPUT_INVALID",
                f"Task {task_id!r} dependencies must be a list of task ID strings",
                details={"field_path": f"{t_path}/dependencies"},
            )
        norm_deps: list[str] = []
        seen_deps: set[str] = set()
        for d_idx, dep in enumerate(raw_deps):
            if not _is_trimmed_non_blank_str(dep):
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Task {task_id!r} dependency must be a trimmed non-blank string",
                    details={"field_path": f"{t_path}/dependencies/{d_idx}"},
                )
            if dep == task_id or dep in seen_deps:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Task {task_id!r} has duplicate or self dependency {dep!r}",
                    details={"field_path": f"{t_path}/dependencies/{d_idx}"},
                )
            seen_deps.add(dep)
            norm_deps.append(dep)

        norm_task: dict[str, Any] = {
            "task_id": task_id,
            "role": role,
            "kind": kind,
            "goal": goal.strip(),
            "owned_paths": norm_owned,
            "dependencies": norm_deps,
            "deliver_to": "local",
        }
        if "resource_policy" in item and item["resource_policy"] is not None:
            norm_task["resource_policy"] = _validate_resource_policy(
                item["resource_policy"],
                role=role,
                field_path=f"{t_path}/resource_policy",
            )
        normalized_tasks.append(norm_task)

    if test_count != 1:
        raise DeliveryError(
            "INPUT_INVALID",
            f"Workpacks must contain exactly 1 independent verification Test task (found {test_count})",
            details={"field_path": "/tasks", "test_task_count": test_count},
        )
    if not (_MIN_DEVELOP_TASKS <= develop_count <= _MAX_DEVELOP_TASKS):
        raise DeliveryError(
            "INPUT_INVALID",
            f"Workpacks must contain {_MIN_DEVELOP_TASKS}..{_MAX_DEVELOP_TASKS} Develop tasks (found {develop_count})",
            details={"field_path": "/tasks", "develop_task_count": develop_count},
        )

    # Validate dependency references and acyclicity.
    by_id = {t["task_id"]: t for t in normalized_tasks}
    in_degree = {tid: len(t["dependencies"]) for tid, t in by_id.items()}
    children: dict[str, list[str]] = {tid: [] for tid in by_id}
    for tid, t in by_id.items():
        for dep in t["dependencies"]:
            if dep not in by_id:
                raise DeliveryError(
                    "INPUT_INVALID",
                    f"Task {tid!r} references unknown dependency {dep!r}",
                    details={"field_path": "/tasks", "task_id": tid, "dependency": dep},
                )
            children[dep].append(tid)
    queue = deque(tid for tid, deg in in_degree.items() if deg == 0)
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in children[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    if visited != len(by_id):
        raise DeliveryError(
            "INPUT_INVALID",
            "Task dependencies contain a cycle",
            details={"field_path": "/tasks"},
        )

    # 4) Enforce pairwise disjoint owned_paths across ALL tasks.
    for i in range(len(normalized_tasks)):
        left_task = normalized_tasks[i]
        for j in range(i + 1, len(normalized_tasks)):
            right_task = normalized_tasks[j]
            for left_p in left_task["owned_paths"]:
                for right_p in right_task["owned_paths"]:
                    if _paths_overlap(left_p, right_p):
                        raise DeliveryError(
                            "WRITE_SCOPE_CONFLICT",
                            f"Overlapping owned_paths between tasks {left_task['task_id']!r} ({left_p!r}) "
                            f"and {right_task['task_id']!r} ({right_p!r})",
                            details={
                                "field_path": "/tasks",
                                "tasks": [left_task["task_id"], right_task["task_id"]],
                                "paths": [left_p, right_p],
                            },
                        )

    # Decomposition may supply the brief at the command boundary instead of in the blueprint.
    if fallback_design_brief is not None and "design_brief" not in data:
        data = {**data, "design_brief": fallback_design_brief}
    result: dict[str, Any] = {
        "intent_decisions": normalized_decisions,
        "acceptance_checks": normalized_checks,
        "tasks": normalized_tasks,
        **validate_oracle_design(data),
    }
    if "schema_version" in data:
        result["schema_version"] = 1
    return result


def build_architect_prompt(brief_text: str, *, leaf_effort: str = "high", delivery_mode: str = "quality",
                           design_profile: str = "auto", design_guidance: str | None = None) -> str:
    """Build a domain- and stack-agnostic Principal Systems & Software Architect prompt."""
    delivery_mode = validate_delivery_mode(delivery_mode, "/delivery_mode")
    catalogue = render_design_catalogue_summary(design_profile, design_guidance)
    guidance = (
        "Use industry standards, established design patterns, and HCI knowledge to adopt high-value, low-cost "
        "design decisions that honor baseline constraints. Use the reference catalogue below to shape UI craft "
        "around the actual workflow. Prefer normal runnable Web service architecture "
        "with a managed `ui_probe.server` when the project calls for a service. Route complex interaction work "
        "to higher reasoning effort where warranted.\n\n"
        f"{catalogue}\n\n"
        "When the baseline includes a UI, choose the best-fitting layout_archetype and 2–3 named exemplars. "
        "Emit a top-level `design_brief` object in the workpacks with `layout_archetype`, non-blank "
        "`design_system_basis`, `exemplars` (1–4 objects with non-blank `name`, `borrow`, `adapt_or_reject`), "
        "a non-blank `responsive_rule` for narrow-screen reading/DOM order and collapse, `anti_patterns` "
        "(1–8 non-blank strings), optional `view_archetypes` (1–12 non-blank view names mapped to supported "
        "layout archetypes for multi-view applications), and optional `ui_locale` (valid BCP-47 tag such as "
        "`\"zh-CN\"`, `\"en-US\"`, `\"ja-JP\"`, or `\"auto\"`). Detect the user's original language from the project brief and lock "
        "`design_brief.ui_locale` to match it unless the user explicitly requests a different UI language; "
        "require all user-facing UI labels, navigation, headings, buttons, empty states, and errors to match "
        "that language rather than defaulting to English. Optional `tokens` uses non-blank strings for "
        f"{', '.join(sorted(_DESIGN_TOKEN_FIELDS))}.\n"
        "Tag visual craft decisions as `kind: \"craft\"` for screenshot review under the design brief or explicit "
        "verification. Do not lock brittle visual micro-placements or specific control styling as rigid behavior "
        "contracts. Freeze behavioral outcomes, interface and data contracts, and accessibility invariants."
        if delivery_mode == "quality" else
        "Use the simplest viable implementation of the explicit baseline constraints. Omit additional design "
        "decisions and plan only the minimum verification needed to cover those constraints."
    )
    return (
        "You are a Principal Systems & Software Architect operating in strict READ-ONLY mode.\n"
        "Inspect the target repository and project brief, derive architecture and invariants strictly "
        "from the project's actual stack and domain, and decompose the work into a parallel delivery "
        "wave of cleanly decoupled, disjoint CoCo workpacks.\n"
        "Do NOT edit, create, or delete any files in the workspace.\n\n"
        f"Delivery Mode: {delivery_mode} (`delivery_mode`)\n{guidance}\n"
        "Map verification outcomes to baseline constraints and adopted design decisions. Give each check an "
        "independent failure signal at the strongest meaningful layer. Combine equivalent input and failure "
        "variants with table-driven or parameterized checks. Prune low-level checks implied by stronger design "
        "invariants while preserving coverage of real security boundaries, data integrity, and core user paths.\n\n"
        "Decomposition Sizing Guidance (adaptive, avoid over-fragmentation):\n"
        "- Choose 1..4 parallel `develop` workpacks based strictly on real architectural seams and write-scope "
        "decoupling (plus exactly 1 independent `test` verification workpack):\n"
        "  - 1-2 `develop` workpacks for compact pure-local utilities, CLIs, or single-engine data tools.\n"
        "  - 2-3 `develop` workpacks when a domain/computation/parser engine cleanly separates from storage, "
        "CLI, or UI/presentation layers.\n"
        "  - 3-4 `develop` workpacks when distinct decoupled subsystems genuinely benefit from parallel authoring.\n"
        "- Never invent artificial layers or boilerplate directories that the project does not need.\n\n"
        "Your Markdown blueprint MUST cover the applicable sections below based on the project's real scope:\n"
        "1. **Exact Module, Interface & Data Contracts**:\n"
        "   - Specify exact file paths in the repository's actual language/runtime (e.g., Python modules/CLI "
        "entrypoints, JS/TS ESM exports, schemas, or file formats), function/class signatures, input/output shapes, "
        "and error semantics so independent Test and parallel Develop workers compose cleanly on the first pass.\n"
        "2. **Domain Invariants, Correctness & Performance Boundaries**:\n"
        "   - Derive concrete invariants directly from the brief's domain (for example: exact integer or fixed-point "
        "arithmetic for monetary/decimal quantities; character encoding, BOM, delimiter, and quoting edge cases for "
        "file parsing; O(N) time/memory bounds, streaming, or virtualized/bounded rendering for large datasets; "
        "idempotency, atomic state transitions, and deterministic error codes).\n"
        "   - Include network, server, authentication, or proxy trust boundaries (input/SSRF validation, safe "
        "outbound/redirect handling, allowlist projection, and security headers) ONLY when networked services or "
        "external APIs are actually in scope.\n"
        "3. **UI Aesthetic System, Responsive Layout & Test Hooks (ONLY when a Web UI is in scope)**:\n"
        "   - When the brief includes a browser/Web UI, define `:root` CSS custom property design tokens "
        "(palette, surface hierarchy, typography, spacing) with verified foreground/background contrast, responsive "
        "behavior across desktop (`1440x900`) and mobile (`390x844`) with zero horizontal overflow, zero `0x0` "
        "visible interactive controls, mobile tap targets `>= 28px` (recommended `44px`), semantic landmarks, "
        "stable `data-testid` hooks, and self-checks via `coco-ui-probe --audit`.\n"
        "   - Omit this section cleanly if the project has no Web UI (e.g., pure CLI, library, or headless service).\n"
        "4. **Machine-Validated `coco-workpacks` JSON Block**:\n"
        "   - Emit EXACTLY ONE fenced ```` ```coco-workpacks ```` JSON block with keys:\n"
        "     - `intent_decisions`: non-empty array of `{\"topic\": \"...\", \"decision\": \"...\", \"source\": \"user_explicit\" | \"agent_default\"}`\n"
        "     - `acceptance_checks`: non-empty array of concrete, observable pass/fail check strings\n"
        "     - Optional `design_decisions`: array with unique `id`, `topic`, `decision`, `rationale`, a non-empty "
        "string array `satisfies_constraints`, optional `kind` (`behavior` by default or `craft`), and optional "
        "`reference` for an established principle or standard.\n"
        "     - Optional `verification_plan`: array with unique `id`, observable `outcome`, a non-empty string "
        "array `covers`, `layer` (`unit`, `integration`, `browser`, or `manual`), and optional `prunes_redundant`. "
        "Use non-blank strings for text fields. Cover every behavior decision ID and every craft decision "
        "without a design brief.\n"
        "     - Optional `requirement_coverage`: use a non-empty array mapping each explicit requirement "
        "to its user-facing `entry_point` and non-empty `behavior_ids` and `verification_ids` arrays. "
        "Reference IDs from the design decisions and verification plan.\n"
        "     - `tasks`: array of 2..8 tasks (typically 2..5: exact 1 independent verification `test` task + "
        "1..4 adaptive parallel `develop` tasks). The `test` task MUST have `role: \"test\"`, "
        "`kind: \"verification\"`, `deliver_to: \"local\"`; each `develop` task MUST have `role: \"develop\"`, "
        "`kind: \"change\"`, `deliver_to: \"local\"`. Every task MUST declare a distinct trimmed `task_id`, "
        "clear `goal`, `dependencies: []`, non-empty repository-relative pairwise-DISJOINT `owned_paths` "
        "(no overlaps or parent/child containment, no `..`, no leading `/`), and tiered "
        f"`resource_policy: {{\"constraints\": {{\"effort\": \"{leaf_effort}\"}}}}` "
        "(you may set `effort: \"medium\"` on simpler leaf tasks where appropriate).\n\n"
        "=== PROJECT BRIEF ===\n"
        f"{brief_text.strip()}\n"
    )


def _summarize_workpacks(workpacks: dict[str, Any]) -> dict[str, Any]:
    tasks = workpacks["tasks"]
    test_task_id = next(t["task_id"] for t in tasks if t["role"] == "test")
    develop_task_ids = [t["task_id"] for t in tasks if t["role"] == "develop"]
    return {
        "ok": True,
        "task_count": len(tasks),
        "test_task_id": test_task_id,
        "develop_task_ids": develop_task_ids,
        "disjoint_paths_verified": True,
        "workpacks": workpacks,
    }


def _extract_codex_text(stdout: str) -> str:
    """Accept either direct Markdown/JSON stdout or Codex `--json` JSONL events."""
    agent_messages: list[str] = []
    saw_event = False
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped or not stripped.startswith("{"):
            continue
        try:
            event = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(event, dict) and isinstance(event.get("type"), str):
            saw_event = True
            if event.get("type") == "item.completed":
                item = event.get("item")
                if isinstance(item, dict) and item.get("type") == "agent_message":
                    text = item.get("text")
                    if isinstance(text, str) and text.strip():
                        agent_messages.append(text)
    if saw_event and agent_messages:
        return "\n\n".join(agent_messages)
    return stdout


def _load_brief_input(brief_arg: str) -> str:
    if not _is_non_blank_str(brief_arg):
        raise DeliveryError("INPUT_INVALID", "--brief must be a non-blank file path or brief text")
    if "\x00" not in brief_arg and "\n" not in brief_arg and len(brief_arg) < 4096:
        candidate = Path(brief_arg)
        try:
            if candidate.exists():
                if not candidate.is_file():
                    raise DeliveryError("INPUT_INVALID", f"--brief path is not a regular file: {brief_arg}")
                content = candidate.read_text(encoding="utf-8")
                if not content.strip():
                    raise DeliveryError("INPUT_INVALID", f"--brief file is empty: {brief_arg}")
                return content
        except OSError:
            pass
    return brief_arg


def _validate_out_path(raw_out: str) -> Path:
    if not _is_non_blank_str(raw_out) or "\x00" in raw_out:
        raise DeliveryError("INPUT_INVALID", "--out must be a valid non-blank file path")
    target = Path(raw_out)
    if target.exists() and target.is_dir():
        raise DeliveryError("INPUT_INVALID", f"--out points to an existing directory: {raw_out}")
    return target


def _run_validate(args: argparse.Namespace) -> dict[str, Any]:
    flag_file = args.file
    pos_file = getattr(args, "path", None)
    if flag_file is not None and pos_file is not None:
        raise DeliveryError(
            "INPUT_INVALID",
            "Provide either --file <path> or positional <path>, not both",
            details={"field_path": "/file"},
        )
    raw_file = flag_file if flag_file is not None else pos_file
    if not _is_non_blank_str(raw_file) or "\x00" in raw_file:
        raise DeliveryError(
            "INPUT_INVALID",
            "Provide a valid non-blank file path via --file <path> or positional <path>",
            details={"field_path": "/file"},
        )
    path = Path(raw_file)
    if not path.exists() or not path.is_file():
        raise DeliveryError("INPUT_INVALID", f"Workpacks file does not exist: {raw_file}")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise DeliveryError("INPUT_INVALID", f"Failed to read workpacks file: {exc}") from exc

    # Support validating either raw workpacks JSON/Markdown OR a `coco-architect decompose` blueprint.json.
    candidate: str | dict[str, Any] = raw_text
    stripped = raw_text.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if (
            isinstance(parsed, dict)
            and "tasks" not in parsed
            and isinstance(parsed.get("workpacks"), dict)
            and parsed.get("disjoint_paths_verified") is True
        ):
            candidate = parsed["workpacks"]

    workpacks = extract_and_validate_workpacks(candidate)
    return _summarize_workpacks(workpacks)


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    pgid = proc.pid
    if hasattr(os, "killpg"):
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except OSError:
            if proc.poll() is None:
                proc.terminate()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            proc.poll()
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                break
            time.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            if proc.poll() is None:
                proc.kill()
    else:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        pass


def _run_architect_process(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc)
        raise
    except BaseException:
        _terminate_process_group(proc)
        raise
    return proc.returncode, stdout or "", stderr or ""


def _run_decompose(args: argparse.Namespace) -> dict[str, Any]:
    brief_text = _load_brief_input(args.brief)
    if not _is_non_blank_str(args.workspace) or "\x00" in args.workspace:
        raise DeliveryError("INPUT_INVALID", "--workspace must be a valid directory path")
    workspace = Path(args.workspace).resolve()
    if not workspace.exists() or not workspace.is_dir():
        raise DeliveryError("INPUT_INVALID", f"--workspace directory does not exist: {args.workspace}")
    if not _is_trimmed_non_blank_str(args.model):
        raise DeliveryError("INPUT_INVALID", "--model must be a trimmed non-blank string")
    if not _is_trimmed_non_blank_str(args.effort):
        raise DeliveryError("INPUT_INVALID", "--effort must be a trimmed non-blank string")
    if not _is_trimmed_non_blank_str(args.leaf_effort):
        raise DeliveryError("INPUT_INVALID", "--leaf-effort must be a trimmed non-blank string")
    if not _is_trimmed_non_blank_str(args.binary) or "\x00" in args.binary:
        raise DeliveryError("INPUT_INVALID", "--binary must be a trimmed non-blank executable name or path")
    if not math.isfinite(args.timeout) or not (1.0 <= args.timeout <= 3600.0):
        raise DeliveryError("INPUT_INVALID", "--timeout must be a finite number within 1..3600 seconds")

    prompt = build_architect_prompt(brief_text, leaf_effort=args.leaf_effort, delivery_mode=args.mode,
                                    design_profile=args.design_profile, design_guidance=args.design_guidance)
    out_path = _validate_out_path(args.out)

    resolved_binary = shutil.which(args.binary)
    if not resolved_binary:
        bin_path = Path(args.binary)
        if bin_path.is_file():
            resolved_binary = str(bin_path.resolve())
        else:
            raise DeliveryError(
                "ARCHITECT_OUTPUT_INVALID",
                f"Architect binary not found on PATH: {args.binary}",
                details={"binary": args.binary},
            )

    cmd = [
        resolved_binary,
        "exec",
        "--disable",
        "multi_agent",
        "--sandbox",
        "read-only",
        "-m",
        args.model,
        "-c",
        f'model_reasoning_effort="{args.effort}"',
        "-C",
        str(workspace),
        prompt,
    ]
    try:
        returncode, stdout, stderr = _run_architect_process(cmd, timeout=args.timeout)
    except subprocess.TimeoutExpired as exc:
        raise DeliveryError(
            "ARCHITECT_OUTPUT_INVALID",
            f"Architect decompose timed out after {args.timeout}s",
            details={"timeout_seconds": args.timeout},
        ) from exc
    except OSError as exc:
        raise DeliveryError(
            "ARCHITECT_OUTPUT_INVALID",
            f"Failed to launch architect binary: {exc}",
            details={"binary": resolved_binary},
        ) from exc

    if returncode != 0:
        detail = (stderr or stdout).strip()[:500]
        raise DeliveryError(
            "ARCHITECT_OUTPUT_INVALID",
            f"Architect subagent exited with status {returncode}: {detail or 'no output'}",
            details={"returncode": returncode},
        )

    raw_output = _extract_codex_text(stdout)
    try:
        workpacks = extract_and_validate_workpacks(raw_output)
    except DeliveryError as exc:
        raise DeliveryError(
            "ARCHITECT_OUTPUT_INVALID",
            f"Architect output failed workpack validation ({exc.code}): {exc}",
            details={"cause_code": exc.code, **exc.details},
        ) from exc

    summary = _summarize_workpacks(workpacks)
    blueprint = {
        "schema_version": 1,
        "architect": {
            "model": args.model,
            "effort": args.effort,
            "leaf_effort": args.leaf_effort,
            "workspace": str(workspace),
        },
        "task_count": summary["task_count"],
        "test_task_id": summary["test_task_id"],
        "develop_task_ids": summary["develop_task_ids"],
        "disjoint_paths_verified": True,
        "blueprint_markdown": raw_output,
        "workpacks": workpacks,
    }
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(blueprint, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        raise DeliveryError("IO_ERROR", f"Failed to write blueprint to {out_path}: {exc}") from exc

    return {
        **summary,
        "out_path": str(out_path.resolve()),
        "architect": blueprint["architect"],
    }


def _build_parser() -> _ArchitectArgumentParser:
    parser = _ArchitectArgumentParser(
        prog="coco-architect",
        description="CoCo Architect workpack validator and isolated read-only decomposition CLI.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_val = sub.add_parser("validate", help="Deterministically validate a coco-workpacks JSON or Markdown file offline")
    p_val.add_argument("path", nargs="?", default=None, help="Positional path to JSON or Markdown file containing coco-workpacks")
    p_val.add_argument("--file", default=None, help="Path to JSON or Markdown file containing coco-workpacks")

    p_dec = sub.add_parser(
        "decompose",
        help="Run an isolated read-only high-reasoning architect subagent to generate and validate a blueprint",
    )
    p_dec.add_argument("--brief", required=True, help="Path to brief file or inline brief text")
    p_dec.add_argument("--workspace", required=True, help="Target repository workspace directory (read-only)")
    p_dec.add_argument("--model", default="gpt-6.2-sol", help="Architect model (default: gpt-6.2-sol)")
    p_dec.add_argument("--effort", default="ultra", help="Architect reasoning effort (default: ultra)")
    p_dec.add_argument("--leaf-effort", default="high", help="Default effort hint for leaf tasks (default: high)")
    p_dec.add_argument("--mode", choices=DELIVERY_MODES, default="quality", help="Delivery mode (default: quality)")
    p_dec.add_argument("--design-profile", choices=DESIGN_PHILOSOPHY_PROFILES, default="auto")
    p_dec.add_argument("--design-guidance", help="Custom design guidance that overrides the profile philosophy")
    p_dec.add_argument("--binary", default="codex", help="Codex CLI binary name or path (default: codex)")
    p_dec.add_argument("--out", required=True, help="Output path for validated blueprint.json")
    p_dec.add_argument("--timeout", type=float, default=600.0, help="Subagent timeout in seconds (default: 600)")
    return parser


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        parser = _build_parser()
        args = parser.parse_args(raw_argv)
        if args.subcommand == "validate":
            payload = _run_validate(args)
        elif args.subcommand == "decompose":
            payload = _run_decompose(args)
        else:
            raise DeliveryError("INPUT_INVALID", f"Unknown subcommand: {args.subcommand}")
    except DeliveryError as exc:
        err_payload = {
            "ok": False,
            "code": exc.code,
            "error": {
                "code": exc.code,
                "message": str(exc),
                **exc.details,
            },
        }
        sys.stdout.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0

    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
