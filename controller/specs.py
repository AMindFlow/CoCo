"""Deterministic checks for project specification inputs and delivery gates."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from copy import deepcopy
import hashlib
from pathlib import PurePosixPath
import re

from .storage import digest as canonical_digest


STAGES = ("spike", "official", "superseded")
ACTIVATION_OBSERVATION = "local_git_exact_ref"
REFERENCE_ADAPTER = "markdown-dimension-reference"
PROFILE_ERROR = "SPEC_PROFILE_MISMATCH"
SOURCE_ERROR = "SPEC_SOURCE_MISSING"
CONFLICT_ERROR = "SPEC_CHANGE_CONFLICT"
STRUCTURE_ERROR = "SPEC_STRUCTURE_INVALID"
ORACLE_ERROR = "ORACLE_NOT_READY"
INDEPENDENCE_ERROR = "ORACLE_INDEPENDENCE_UNSATISFIED"

_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REVISION = re.compile(r"sha256:[0-9a-f]{64}")
_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*-[0-9]+")
_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)\s*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_ANNOTATION = re.compile(r"^\s*[-+*]\s+(?:\*\*)?([^*：:]+?)(?:[：:]\*\*|\*\*[：:]?|[：:])\s*(.*)$")
_ADAPTER_FIELDS = {"要求": "requirement", "来源": "source", "验收": "acceptance"}
_ARCHIVE_FIELDS = {
    "原修订": "original_revision",
    "原文件": "original_source_ref",
    "原阶段": "former_stage",
    "曾生效": "ever_active",
    "撤销原因": "reason",
    "决策": "decision_ref",
    "后继": "successor_ref",
}


class SpecError(ValueError):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self) -> dict:
        return {"code": self.code, "message": str(self), **self.details}


def _require(condition, code: str, message: str, **details) -> None:
    if not condition:
        raise SpecError(code, message, **details)


def _digest(value) -> str:
    return "sha256:" + canonical_digest(value)


def _text_digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _matches(pattern: re.Pattern, value) -> bool:
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def _path(path: str, code: str = PROFILE_ERROR) -> str:
    _require(_is_text(path) and "\\" not in path, code, "Expected a relative repository path", path=path)
    value = PurePosixPath(path)
    _require(
        not value.is_absolute() and value.parts and ".." not in value.parts,
        code, "Expected a relative repository path", path=path,
    )
    return value.as_posix()


def _under(path: str, directory: str) -> bool:
    return directory == "." or path == directory or path.startswith(directory + "/")


def validate_profile(profile: dict) -> dict:
    """Normalize the selected profile and verify its reproducible content revision."""
    _require(isinstance(profile, dict), PROFILE_ERROR, "Specification profile must be an object")
    normalized = deepcopy(profile)
    claimed_revision = normalized.pop("profile_revision", None)
    schema = normalized.setdefault("schema_version", 1)
    semantic_version = normalized.setdefault("profile_semantic_version", 1)
    _require(type(schema) is int and schema == 1, PROFILE_ERROR, "Unsupported specification profile schema")
    _require(
        type(semantic_version) is int and semantic_version > 0
        and _is_text(normalized.get("profile_id")),
        PROFILE_ERROR, "Profile ID and a positive semantic version are required",
    )
    reference = normalized["profile_id"] == "dimension-sdd-v1"
    if reference:
        normalized.setdefault(
            "template_adapter", {"id": REFERENCE_ADAPTER, "source_compatibility_version": 1}
        )
    adapter = normalized.get("template_adapter")
    _require(
        isinstance(adapter, dict) and _is_text(adapter.get("id"))
        and type(adapter.get("source_compatibility_version")) is int
        and adapter["source_compatibility_version"] > 0,
        PROFILE_ERROR, "A template adapter and its source compatibility version are required",
    )
    _require(
        adapter["id"] != REFERENCE_ADAPTER or adapter["source_compatibility_version"] == 1,
        PROFILE_ERROR, "Unsupported reference Markdown adapter version",
    )
    paths = normalized.setdefault("paths", {})
    _require(isinstance(paths, dict), PROFILE_ERROR, "Profile paths must be an object")
    if reference:
        for key, path in {
            **{stage: f"docs/specs/{stage}" for stage in STAGES},
            "requirements_index": "docs/project/requirements.md",
            "workflow": "docs/workflow/sdd.md",
            "template": "docs/templates/spec.md",
        }.items():
            paths.setdefault(key, path)
    _require(all(stage in paths for stage in STAGES), PROFILE_ERROR, "Profile must map all specification stages")
    for key, path in paths.items():
        paths[key] = _path(path)
    _require(
        all(not _under(paths[left], paths[right]) for left in STAGES for right in STAGES if left != right),
        PROFILE_ERROR, "Specification stage paths must be distinct and non-overlapping",
    )
    activation_ref = normalized.setdefault("activation_ref", "refs/heads/main")
    _require(
        _is_text(activation_ref) and activation_ref.startswith("refs/heads/")
        and len(activation_ref) > len("refs/heads/"),
        PROFILE_ERROR, "Expected fully qualified activation branch",
    )
    for field, default in (
        ("issue_link_required_for_implementation", reference),
        ("oracle_required_before_delegated_implementation", True),
    ):
        _require(
            type(normalized.setdefault(field, default)) is bool,
            PROFILE_ERROR, f"{field} must be a boolean",
        )
    for field in ("scope", "source_refs"):
        _require(isinstance(normalized.get(field, {}), dict), PROFILE_ERROR, f"{field} must be an object")
    _require(
        normalized.setdefault("oracle_independence", "separate_attempt")
        in ("separate_attempt", "different_harness_family"),
        PROFILE_ERROR, "Unsupported Oracle independence policy",
    )
    revision = _digest(normalized)
    _require(
        claimed_revision is None or claimed_revision == revision,
        PROFILE_ERROR, "Specification profile revision does not match its content",
        expected_revision=revision, actual_revision=claimed_revision,
    )
    normalized["profile_revision"] = revision
    return normalized


def resolve_instruction_refs(profile: dict, files: dict[str, str], owned_paths: list[str]) -> list[dict]:
    """Project rules apply only to repository paths within their actual directory scope."""
    profile = validate_profile(profile)
    owned = [_path(path, SOURCE_ERROR) for path in owned_paths]
    instructions = {}
    for path in sorted(files, key=lambda name: (name.count("/"), name)):
        file_path = PurePosixPath(path)
        if file_path.name != "AGENTS.md":
            continue
        scope = file_path.parent.as_posix()
        if scope == "." or any(_under(target, scope) for target in owned):
            instructions[path] = scope

    project_files = profile["paths"]
    source_refs = profile.get("source_refs", {})
    applies_to_specs = any(
        _under(target, project_files[stage]) or _under(project_files[stage], target)
        for target in owned for stage in STAGES
    )
    directory_scope = profile.get("scope", {}).get("directory_rules")
    if directory_scope and any(_under(target, _path(directory_scope)) for target in owned):
        applies_to_specs = True
    for kind, scope in (("workflow", "project_workflow"), ("template", "spec_template")):
        if kind == "template" and not applies_to_specs:
            continue
        source = source_refs.get(kind)
        path = source.get("path", project_files.get(kind)) if isinstance(source, dict) else project_files.get(kind)
        if path is None:
            continue
        path = _path(path)
        if source is not None or path in files:
            _require(path in files, SOURCE_ERROR, "Selected instruction source is missing", path=path, scope=scope)
            instructions[path] = scope

    directory_source = source_refs.get("directory_rules")
    if isinstance(directory_source, dict) and directory_source.get("path"):
        path = _path(directory_source["path"])
        scope = PurePosixPath(path).parent.as_posix()
        if any(_under(target, scope) for target in owned):
            _require(path in files, SOURCE_ERROR, "Selected instruction source is missing", path=path, scope=scope)
            instructions[path] = scope

    refs = []
    for path, scope in instructions.items():
        revision = _text_digest(files[path].encode("utf-8"))
        source = next(
            (source_refs[key] for key in ("directory_rules", "workflow", "template")
             if isinstance(source_refs.get(key), dict) and source_refs[key].get("path") == path),
            {},
        )
        _require(
            source.get("revision", revision) == revision,
            PROFILE_ERROR, "Instruction content differs from the profile source revision", path=path,
        )
        refs.append({"path": path, "scope": scope, "revision": revision})
    return refs


def _markdown_structure(lines: list[str]):
    """Yield visible Markdown lines and preserve fence ranges for archive extraction."""
    start = None
    marker = ""
    for index, line in enumerate(lines):
        fence = _FENCE.fullmatch(line)
        if start is None:
            if fence and not (fence[1].startswith("`") and "`" in fence[2]):
                start, marker = index, fence[1]
                continue
            yield index, line, None
        elif fence and fence[1][0] == marker[0] and len(fence[1]) >= len(marker) and not fence[2].strip():
            yield start, "", index
            start = None


def _heading(line: str):
    match = _HEADING.fullmatch(line)
    if match:
        title = re.sub(r"[ \t]+#+$", "", match[2])
        return len(match[1]), title
    return 0, ""


def _item_heading(title: str):
    words = title.split(maxsplit=1)
    if words and _ID.fullmatch(words[0]):
        return words[0], words[1] if len(words) > 1 else ""
    return None, ""


def _normalized_text(lines: list[str]) -> str:
    return "\n".join(lines).rstrip("\n") + "\n"


def _fields(lines: list[str], labels: dict[str, str], *, path: str, item_id: str) -> dict:
    sections = {}
    active_field = None
    for _, line, fence_end in _markdown_structure(lines):
        if fence_end is not None:
            continue
        level, title = _heading(line)
        if level:
            active_field = None
            label, value = (title if level == 3 else None), ""
        else:
            match = _ANNOTATION.fullmatch(line)
            label, value = (match[1].strip(), match[2].strip()) if match else (None, "")
        if label in labels:
            active_field = labels[label]
            _require(active_field not in sections, STRUCTURE_ERROR, f"Duplicate {label} field", path=path, item_id=item_id)
            sections[active_field] = value
        elif active_field:
            sections[active_field] += "\n" + line
    sections = {field: content.strip() for field, content in sections.items()}
    for label, field in labels.items():
        _require(
            sections.get(field), STRUCTURE_ERROR, f"Missing {label} field", path=path, item_id=item_id, field=field
        )
    return sections


def _read_entry(
    lines: list[str], dimension_id: str, stage: str, commit: str, path: str, line_number: int
) -> dict:
    title = _heading(lines[0])[1]
    item_id, name = _item_heading(title)
    _require(item_id and name, STRUCTURE_ERROR, "Expected a numbered specification heading with a title", path=path)
    body = _normalized_text(lines)
    entry = {
        "dimension_id": dimension_id,
        "item_id": item_id,
        "revision_id": _text_digest(body.encode("utf-8")),
        "name": name,
        "text": body,
        "stage": stage,
        "source": {"commit": commit, "path": path, "line": line_number},
        "fields": _fields(lines[1:], _ADAPTER_FIELDS, path=path, item_id=item_id),
    }
    return entry


def _read_archive(
    lines: list[str], dimension_id: str, commit: str, path: str, line_number: int
) -> dict:
    item_id, _ = _item_heading(_heading(lines[0])[1])
    structure = list(_markdown_structure(lines))
    original = next((index for index, line, _ in structure if _heading(line) == (3, "原条目")), None)
    _require(original is not None, STRUCTURE_ERROR, "Archived item is missing its original entry", path=path, item_id=item_id)
    archive = _fields(lines[1:original], _ARCHIVE_FIELDS, path=path, item_id=item_id)
    first_original_block = next(
        ((index, end) for index, line, end in structure if index > original and (line.strip() or end is not None)),
        (None, None),
    )
    start, end = first_original_block
    _require(end is not None and end > start + 1, STRUCTURE_ERROR, "Original entry must be in a Markdown fence", path=path, item_id=item_id)
    entry = _read_entry(lines[start + 1:end], dimension_id, "superseded", commit, path, line_number)
    _require(
        entry["item_id"] == item_id and entry["revision_id"] == archive["original_revision"],
        STRUCTURE_ERROR, "Archived original item or revision does not match its metadata",
        path=path, item_id=item_id, revision_id=entry["revision_id"],
    )
    _require(
        (archive["former_stage"], archive["ever_active"]) in (("official", "true"), ("spike", "false")),
        STRUCTURE_ERROR, "Archive former stage and activation history disagree", path=path, item_id=item_id,
    )
    archive["ever_active"] = archive["ever_active"] == "true"
    entry["archive"] = archive
    return entry


def _parse_markdown(content: str, dimension_id: str, stage: str, commit: str, path: str) -> tuple[list, list]:
    lines = content.replace("\r\n", "\n").split("\n")
    boundaries = []
    for index, line, _ in _markdown_structure(lines):
        level, title = _heading(line)
        if level == 2:
            boundaries.append((index, title))
    entries, decisions = [], []
    ends = [index for index, _ in boundaries[1:]] + [len(lines)]
    for (start, title), end in zip(boundaries, ends):
        block = lines[start:end]
        item_id, _ = _item_heading(title)
        if item_id and stage == "superseded":
            entries.append(_read_archive(block, dimension_id, commit, path, start + 1))
        elif item_id:
            entries.append(_read_entry(block, dimension_id, stage, commit, path, start + 1))
        elif title == "设计决定":
            body = _normalized_text(block)
            decisions.append({
                "dimension_id": dimension_id,
                "revision_id": _text_digest(body.encode("utf-8")),
                "text": body,
                "source": {"commit": commit, "path": path, "line": start + 1},
            })
    return entries, decisions


def validate_specs(
    profile: dict,
    files: dict[str, str],
    dimensions: dict[str, str],
    commit: str,
    semantic_review_refs: Iterable[str] = (),
    *,
    adapter: Callable | None = None,
) -> dict:
    """Check supplied pinned stage files against the selected dimension registry and adapter."""
    profile = validate_profile(profile)
    _require(_matches(_COMMIT, commit), SOURCE_ERROR, "A full immutable Git commit is required", commit=commit)
    adapter_id = profile["template_adapter"]["id"]
    if adapter_id == REFERENCE_ADAPTER:
        parser = _parse_markdown
    else:
        _require(adapter is not None, PROFILE_ERROR, "Selected template adapter is unavailable", adapter_id=adapter_id)
        parser = adapter
    basenames = {}
    for dimension_id, basename in dimensions.items():
        _require(
            _is_text(dimension_id) and _is_text(basename) and _path(basename) == basename
            and PurePosixPath(basename).name == basename and basename.endswith(".md"),
            PROFILE_ERROR, "Dimension must have a stable Markdown basename", dimension_id=dimension_id,
        )
        _require(basename not in basenames, PROFILE_ERROR, "Dimension basenames collide", path=basename)
        basenames[basename] = dimension_id

    entries, design_decisions, problems, seen, file_revisions = [], [], [], set(), {}
    for stage in STAGES:
        root = profile["paths"][stage]
        for path, content in sorted(files.items()):
            filename = PurePosixPath(path)
            if not _under(path, root) or filename.suffix != ".md" or filename.name == "AGENTS.md":
                continue
            try:
                _require(
                    filename.parent.as_posix() == root and filename.name in basenames,
                    STRUCTURE_ERROR, "Specification file does not match its registered dimension basename",
                    path=path, registered_basenames=sorted(basenames),
                )
                dimension_id = basenames[filename.name]
                file_revisions[path] = _text_digest(content.encode("utf-8"))
                found, decisions = parser(content, dimension_id, stage, commit, path)
                for entry in found:
                    identity = (stage, dimension_id, entry["item_id"])
                    if stage == "superseded":
                        identity += (entry["revision_id"],)
                    _require(
                        identity not in seen, STRUCTURE_ERROR, "Duplicate specification entry",
                        path=path, item_id=entry["item_id"], revision_id=entry["revision_id"],
                    )
                    seen.add(identity)
                    entries.append(entry)
                design_decisions.extend(decisions)
            except SpecError as error:
                problems.append(error.as_dict())
    return {
        "structural_check_result": "FAIL" if problems else "PASS",
        "blocking_reasons": problems,
        "semantic_review_refs": list(semantic_review_refs),
        "profile_revision": profile["profile_revision"],
        "commit": commit,
        "entries": entries,
        "design_decisions": design_decisions,
        "file_revisions": file_revisions,
    }


def _entry_key(entry: dict) -> tuple[str, str]:
    return entry.get("dimension_id"), entry.get("item_id")


def _entry_ref(entry: dict) -> dict:
    return {key: entry[key] for key in ("dimension_id", "item_id", "revision_id")}


def _check_source(entry: dict, stage: str, commit: str, path: str, *, directory: bool = False) -> None:
    source = entry.get("source", {})
    source_path = source.get("path", "")
    _require(
        all(_is_text(part) for part in _entry_key(entry)) and _matches(_REVISION, entry.get("revision_id"))
        and _is_text(entry.get("text")) and entry.get("stage") == stage
        and source.get("commit") == commit
        and (PurePosixPath(source_path).parent.as_posix() == path if directory else source_path == path),
        SOURCE_ERROR, "Specification entry does not match its pinned source",
        path=path, commit=commit, item_id=entry.get("item_id"), stage=stage,
    )
    _require(
        _text_digest(entry["text"].encode("utf-8")) == entry["revision_id"],
        SOURCE_ERROR, "Specification entry content does not match its revision",
        path=source_path, item_id=entry["item_id"],
    )


def change_set_digest(change_set: dict) -> str:
    """Digest of the inputs a Decision authorizes, excluding the Decision itself."""
    fields = ("profile_revision", "spike_source", "changes")
    _require(
        all(key in change_set for key in fields), SOURCE_ERROR, "Change set inputs are incomplete",
        change_set_id=change_set.get("change_set_id"),
    )
    return _digest({key: change_set[key] for key in fields})


def build_effective_snapshot(
    profile: dict,
    official_ref: dict,
    official_entries: list[dict],
    approved_change_sets: list[dict],
    spike_entries: list[dict],
    decisions: dict[str, dict],
    *,
    design_decision_refs: Iterable[str] = (),
) -> dict:
    """Apply only approved changes to the pinned activation-branch entries."""
    profile = validate_profile(profile)
    profile_revision = profile["profile_revision"]
    official_dir = profile["paths"]["official"]
    archive_dir = profile["paths"]["superseded"]
    commit = official_ref.get("commit")
    _require(
        official_ref.get("activation_ref") == profile["activation_ref"]
        and official_ref.get("path") == official_dir and _matches(_COMMIT, commit),
        SOURCE_ERROR, "Expected a pinned official source for the selected activation ref",
        official_ref=official_ref, activation_ref=profile["activation_ref"],
    )
    original = {}
    for entry in official_entries:
        _check_source(entry, "official", commit, official_dir, directory=True)
        key = _entry_key(entry)
        _require(key not in original, CONFLICT_ERROR, "Duplicate official entry", **_entry_ref(entry))
        original[key] = entry

    resolved = original.copy()
    consumed = set()
    change_refs = set()
    affected_entries, required_official_paths, required_superseded_paths = [], set(), set()
    for change_set in approved_change_sets:
        digest = change_set_digest(change_set)
        _require(
            change_set.get("profile_revision") == profile_revision,
            PROFILE_ERROR, "Change set uses a different profile revision", change_set_digest=digest,
        )
        _require(
            change_set.get("change_set_digest") == digest and digest not in change_refs
            and type(change_set.get("schema_version", 1)) is int and change_set.get("schema_version", 1) == 1,
            CONFLICT_ERROR, "Invalid or duplicate approved change set", change_set_digest=digest,
        )
        decision_ref = change_set.get("decision_ref")
        decision = decisions.get(decision_ref, {})
        _require(
            decision.get("change_set_digest") == digest and _is_text(decision.get("source_ref"))
            and _is_text(decision.get("recorded_by")) and isinstance(decision.get("scope"), list),
            SOURCE_ERROR, "No Decision covering this exact change set", change_set_digest=digest,
            decision_ref=decision_ref,
        )
        scoped_keys = {_entry_key(ref) for ref in decision["scope"]}
        changes = change_set["changes"]
        _require(isinstance(changes, list) and changes, CONFLICT_ERROR, "Approved change set is empty", change_set_digest=digest)
        source = change_set["spike_source"]
        spike_path, spike_commit = source.get("path"), source.get("commit")
        _require(
            _is_text(spike_path) and _path(spike_path, SOURCE_ERROR) == spike_path
            and PurePosixPath(spike_path).parent.as_posix() == profile["paths"]["spike"]
            and _matches(_COMMIT, spike_commit),
            SOURCE_ERROR, "Expected a pinned spike file", change_set_digest=digest, spike_source=source,
        )
        change_refs.add(digest)
        for change in changes:
            operation = change.get("operation")
            key = _entry_key(change)
            old = original.get(key)
            previous = change.get("previous_revision_id")
            next_revision = change.get("next_revision_id")
            replacement = change.get("replacement_item_ref")
            context = {"dimension_id": key[0], "item_id": key[1], "change_set_digest": digest}
            _require(
                operation in ("add", "modify", "retire", "replace") and all(_is_text(part) for part in key),
                CONFLICT_ERROR, "Invalid specification change operation or identity", **context,
            )
            _require(
                (old is None and previous is None if operation == "add"
                 else old is not None and old["revision_id"] == previous),
                CONFLICT_ERROR, "Previous revision does not match pinned official entry", **context,
            )
            _require(
                (next_revision is None if operation in ("retire", "replace") else _matches(_REVISION, next_revision))
                and (replacement is None if operation != "replace" else isinstance(replacement, dict)),
                CONFLICT_ERROR, "Invalid next or replacement revision", **context,
            )
            next_key = key
            if operation == "replace":
                next_key = _entry_key(replacement)
                next_revision = replacement.get("revision_id")
                _require(
                    all(_is_text(part) for part in next_key) and next_key[1] != key[1] and next_key not in original
                    and _matches(_REVISION, next_revision),
                    CONFLICT_ERROR, "Replacement must introduce a new item and revision", **context,
                )
            identities = {key, next_key}
            _require(identities <= scoped_keys, SOURCE_ERROR, "Decision scope does not cover this change", **context)
            _require(not identities & consumed, CONFLICT_ERROR, "Approved changes overlap on the same entry", **context)

            new = None
            if next_revision is not None:
                matches = [
                    entry for entry in spike_entries
                    if _entry_key(entry) == next_key and entry.get("revision_id") == next_revision
                    and entry.get("source", {}).get("commit") == spike_commit
                    and entry.get("source", {}).get("path") == spike_path
                ]
                _require(
                    len(matches) == 1, SOURCE_ERROR, "Approved revision is missing or ambiguous in pinned spike file",
                    spike_source=source, next_revision_id=next_revision, **context,
                )
                new = matches[0]
                _check_source(new, "spike", spike_commit, spike_path)
                _require(next_revision != previous, CONFLICT_ERROR, "Modification does not change the entry revision", **context)

            if old:
                del resolved[key]
                basename = PurePosixPath(old["source"]["path"]).name
                required_official_paths.add(f"{official_dir}/{basename}")
                required_superseded_paths.add(f"{archive_dir}/{basename}")
            if new:
                resolved[next_key] = new
                required_official_paths.add(f"{official_dir}/{PurePosixPath(spike_path).name}")
            affected_entries.append({
                "operation": operation,
                "previous": _entry_ref(old) if old else None,
                "next": _entry_ref(new) if new else None,
                "decision_ref": decision_ref,
            })
            consumed.update(identities)

    entries = [resolved[key] for key in sorted(resolved)]
    snapshot = {
        "schema_version": 1,
        "profile_revision": profile_revision,
        "official_ref": official_ref,
        "approved_change_set_refs": [f"object:{digest}" for digest in sorted(change_refs)],
        "resolved_entries_ref": f"object:{_digest(entries)}",
        "entries": entries,
        "design_decision_refs": sorted(set(design_decision_refs)),
        "changes": sorted(
            affected_entries, key=lambda change: _entry_key(change["previous"] or change["next"])
        ),
        "required_official_paths": sorted(required_official_paths),
        "required_superseded_paths": sorted(required_superseded_paths),
    }
    return {**deepcopy(snapshot), "digest": _digest(snapshot)}


def validate_oracle(
    profile: dict,
    task: dict,
    oracle: dict | None,
    author_attempt: dict | None,
    implementation_attempt: dict,
    *,
    review_decision: dict | None = None,
) -> None:
    """Validate persisted registration, review and author evidence before implementation."""
    profile = validate_profile(profile)
    if task.get("role") != "develop" or task.get("kind") != "change":
        return
    context = {"task_id": task.get("task_id"), "oracle_id": oracle.get("oracle_id") if oracle else None}
    if profile["issue_link_required_for_implementation"]:
        _require(_is_text(task.get("issue_ref")), SOURCE_ERROR, "Implementation requires an Issue reference", **context)
    if not profile["oracle_required_before_delegated_implementation"]:
        return

    _require(oracle and author_attempt and review_decision, ORACLE_ERROR, "Oracle author attempt and Leader review are required", **context)
    effective_digest = task.get("effective_specs_snapshot", {}).get("digest")
    expected_revision = profile["profile_revision"]
    ready_event_id = oracle.get("ready_event_id")
    _require(
        task.get("spec_workflow_profile", {}).get("revision") == expected_revision
        and oracle.get("profile_revision") == expected_revision,
        PROFILE_ERROR, "Oracle and task must use the selected profile revision", **context,
    )
    _require(
        _matches(_REVISION, effective_digest) and oracle.get("effective_specs_digest") == effective_digest
        and _is_text(task.get("task_id")) and task["task_id"] in oracle.get("task_ids", [])
        and _is_text(oracle.get("oracle_id"))
        and task.get("oracle_ref", oracle["oracle_id"]) == oracle["oracle_id"]
        and (_is_text(ready_event_id) or type(ready_event_id) is int and ready_event_id > 0)
        and _is_text(oracle.get("oracle_content_ref"))
        and _matches(_SHA256, oracle.get("oracle_content_sha256"))
        and not oracle.get("blocking_reasons"),
        ORACLE_ERROR, "Oracle is not ready for the task's effective specification snapshot", **context,
    )
    review = oracle.get("review", {})
    _require(
        review.get("reviewer_role") == review_decision.get("reviewer_role") == "leader"
        and review.get("outcome") == review_decision.get("outcome") == "accepted"
        and _is_text(review.get("decision_ref")) and review["decision_ref"] == review_decision.get("decision_id")
        and oracle["oracle_id"] == review_decision.get("oracle_id")
        and _is_text(review.get("evidence_ref")) and review["evidence_ref"] == review_decision.get("evidence_ref"),
        ORACLE_ERROR, "Oracle review does not match the persisted Leader Decision", **context,
    )
    executor = oracle.get("executor", {})
    actual_attempt_id = author_attempt.get("attempt_id")
    status = author_attempt.get("state", author_attempt.get("status"))
    _require(
        _is_text(actual_attempt_id) and oracle.get("author_attempt_id") == actual_attempt_id
        and author_attempt.get("role") == "test"
        and status in ("SUCCEEDED", "succeeded")
        and author_attempt.get("effective_specs_digest") == effective_digest,
        ORACLE_ERROR, "Oracle has no matching completed Test author attempt", **context,
    )
    for field in (
        "execution_handle_ref", "requested_model", "configuration_revision", "launch_plan_ref"
    ):
        _require(
            _is_text(executor.get(field)) and executor[field] == author_attempt.get(field),
            ORACLE_ERROR, "Oracle executor differs from the persisted author attempt", field=field, **context,
        )
    for field in ("requested_effort", "reported_model", "reported_effort"):
        _require(
            executor.get(field) == author_attempt.get(field),
            ORACLE_ERROR, "Oracle execution parameters differ from the persisted author attempt", field=field, **context,
        )

    implementation_attempt_id = implementation_attempt.get("attempt_id")
    _require(
        _is_text(implementation_attempt_id) and implementation_attempt_id != actual_attempt_id,
        INDEPENDENCE_ERROR, "Oracle authoring and implementation require separate attempts", **context,
    )
    if profile["oracle_independence"] == "different_harness_family":
        author_family = author_attempt.get("harness_family")
        implementation_family = implementation_attempt.get("harness_family")
        _require(
            _is_text(author_family) and _is_text(implementation_family)
            and executor.get("harness_family") == author_family and author_family != implementation_family,
            INDEPENDENCE_ERROR, "Oracle authoring and implementation require different harness families",
            author_harness_family=author_family, implementation_harness_family=implementation_family, **context,
        )


def validate_same_pr(
    profile: dict,
    snapshot: dict,
    changed_paths: list[str],
    *,
    implementation_paths: list[str],
    target_ref: str,
    exception_ref: str | None = None,
    pr_entries: list[dict] | None = None,
) -> dict:
    """Check implementation PR coverage, without declaring a PR's entries active."""
    profile = validate_profile(profile)
    _require(
        snapshot.get("profile_revision") == profile["profile_revision"],
        PROFILE_ERROR, "PR was checked against a different specification profile revision",
    )
    changed = {_path(path, SOURCE_ERROR) for path in changed_paths}
    implementation = [_path(path, SOURCE_ERROR) for path in implementation_paths]
    spec_paths = set(snapshot["required_official_paths"]) | set(snapshot["required_superseded_paths"])
    if spec_paths:
        _require(
            spec_paths <= changed, CONFLICT_ERROR, "Implementation PR is missing its specification changes",
            missing_paths=sorted(spec_paths - changed),
        )
        _require(
            any(path not in spec_paths and any(_under(path, scope) for scope in implementation) for path in changed),
            CONFLICT_ERROR, "Specification changes must accompany implementation in the same PR",
        )
    if exception_ref is not None:
        _require(
            not spec_paths and _is_text(exception_ref), CONFLICT_ERROR,
            "A one-time exception requires a recorded reason and no approved specification changes",
        )
    if pr_entries is not None:
        official = {_entry_key(entry): entry for entry in pr_entries if entry["stage"] == "official"}
        archived = {
            (*_entry_key(entry), entry["revision_id"]): entry
            for entry in pr_entries if entry["stage"] == "superseded"
        }
        for change in snapshot["changes"]:
            previous, next_entry = change["previous"], change["next"]
            if previous:
                key = _entry_key(previous)
                archive = archived.get((*key, previous["revision_id"]), {}).get("archive", {})
                successor = archive.get("successor_ref")
                _require(
                    archive.get("former_stage") == "official" and archive.get("ever_active") is True
                    and _is_text(successor) and (successor != "none" if next_entry else successor == "none"),
                    CONFLICT_ERROR, "Implementation PR is missing the required official archive",
                    **previous,
                )
                if not next_entry or key != _entry_key(next_entry):
                    _require(key not in official, CONFLICT_ERROR, "Retired specification is still official", **previous)
            if next_entry:
                found = official.get(_entry_key(next_entry), {})
                _require(
                    found.get("revision_id") == next_entry["revision_id"],
                    CONFLICT_ERROR, "Implementation PR does not contain the approved specification revision",
                    **next_entry,
                )
    return {
        "structural_check_result": "PASS",
        "required_spec_paths": sorted(spec_paths),
        "target_ref": target_ref,
        "spec_status": "prospective",
        "exception_ref": exception_ref,
    }
