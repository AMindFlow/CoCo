"""Read and estimate resources without executing their configured harness hints."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import reduce
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory, mkdtemp
from threading import RLock


READER_VERSIONS = ("legacy-v0", 1)
MIGRATION_PATHS = (("legacy-v0", 1),)
SIGNALS = ("MODEL_LISTED", "CREDENTIAL_PRESENT", "HOST_EXPOSED")
RESOURCE_FAILURES = (
    "RESOURCE_AUTH", "RESOURCE_UNSUPPORTED", "RESOURCE_TRANSIENT", "START_NOT_CREATED",
)
TRANSIENT_FAILURE_COOLDOWN = timedelta(seconds=60)
ENTRY_KEYS = ("model", "effort", "harness")
HARNESS_FAMILY_ALIASES = {
    "codex_exec": "codex", "codex_app_server": "codex", "agy_exec": "agy",
    "dsh_headless": "dsh", "stdio_file": "stdio",
}
_AGY_MODEL_ALIASES = {"hydrogen": "gemini-4-hydrogen", "agy-hydrogen": "gemini-4-hydrogen"}
_AGY_MODEL_EFFORTS = {"low", "medium", "high", "xhigh", "ultra", "max"}
_EFFORT_ALIASES = {
    "agy": {"ultra": "xhigh", "xhigh": "ultra"},
    "codex": {"max": "ultra", "ultra": "max"},
}


def infer_model_family(model: str | None, harness: str | None = None) -> str:
    """Identify the model independently of the harness that hosts it."""
    name = (model or "").strip().casefold()
    if re.search(r"(?:^|[\s/:._-])(?:claude|opus|sonnet|haiku)(?:$|[\s/:._0-9-])", name):
        return "claude"
    if re.search(r"(?:^|[\s/:._-])(?:gemini|hydrogen)(?:$|[\s/:._0-9-])", name) or name in _AGY_MODEL_ALIASES:
        return "gemini"
    if re.search(r"(?:^|[\s/:._-])(?:gpt|o[134]|codex)(?:$|[\s/:._0-9-])", name):
        return "gpt"
    if re.search(r"(?:^|[\s/:._-])deepseek", name):
        return "deepseek"
    if re.search(r"(?:^|[\s/:._-])qwen", name):
        return "qwen"
    return "other"


class _LayeredConstraints(dict):
    """Keep family-specific effort intersections while selecting candidates in-process."""

    def __init__(self, values, efforts_by_family):
        super().__init__(values)
        self.efforts_by_family = efforts_by_family


class ResourceError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def as_dict(self):
        return {"code": self.code, "message": str(self), **self.details}


def _digest(data):
    return sha256(data).hexdigest()


def _revision(value):
    return _digest(json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("ascii"))


def _pointer(parent, key):
    token = str(key).replace("~", "~0").replace("/", "~1")
    return f"{parent}/{token}"


def _invalid(pointer, message):
    return ResourceError("RESOURCE_CONFIG_INVALID", message, pointer=pointer)


def _name(value):
    return isinstance(value, str) and bool(value.strip())


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object key")
        result[key] = value
    return result


def _nonfinite(_):
    raise ValueError("Non-finite JSON number")


def _unknown_fields(obj, known, parent, diagnostics):
    for field in obj.keys() - set(known):
        diagnostics.append({
            "code": "RESOURCE_FIELD_UNMAPPED",
            "pointer": _pointer(parent, field),
            "message": "Field preserved without execution semantics",
        })


def _read_bytes(path):
    # A resource source is a regular file; opening a FIFO must not stall reload.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ResourceError("RESOURCE_SOURCE_INVALID", "Resource source must be a regular file")
            return stream.read()
    except OSError as exc:
        raise ResourceError("RESOURCE_SOURCE_UNREADABLE", "Cannot read resource source",
                            source=str(path), reason=exc.strerror) from exc


def _parse_resources(data):
    source_file_digest = _digest(data)
    try:
        return _normalize_resources(data, source_file_digest)
    except ResourceError as exc:
        exc.details["source_file_digest"] = source_file_digest
        raise


def _normalize_resources(data, source_file_digest):
    try:
        raw = json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                         parse_constant=_nonfinite)
        configuration_revision = _revision(raw)
    except json.JSONDecodeError as exc:
        raise ResourceError("RESOURCE_JSON_INVALID", exc.msg, line=exc.lineno,
                            column=exc.colno) from exc
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ResourceError("RESOURCE_JSON_INVALID", str(exc)) from exc

    if not isinstance(raw, dict):
        raise _invalid("", "Resource configuration must be a JSON object")

    diagnostics = []
    if "schemaVersion" in raw:
        schema = raw["schemaVersion"]
        if type(schema) is not int:
            raise _invalid("/schemaVersion", "schemaVersion must be an integer")
        if schema != 1:
            raise ResourceError("RESOURCE_SCHEMA_UNSUPPORTED", "Unsupported resource schema",
                                schema=schema, supported=list(READER_VERSIONS))
        raw_groups = raw.get("groups")
        group_root = "/groups"
        if not isinstance(raw_groups, dict):
            raise _invalid(group_root, "groups must be an object")
        _unknown_fields(raw, {"schemaVersion", "groups"}, "", diagnostics)
        unmapped_root = []
    else:
        schema = "legacy-v0"
        group_root = ""
        raw_groups = {
            key: value for key, value in raw.items()
            if isinstance(value, dict) and value.keys() & {"maxConcurrent", "pool"}
        }
        if not raw_groups:
            raise _invalid("", "Cannot identify configuration groups in legacy resources")
        _unknown_fields(raw, raw_groups, "", diagnostics)
        unmapped_root = sorted(raw.keys() - raw_groups.keys())

    groups = {}
    options = {}
    semantic_groups = {}
    for group, raw_group in raw_groups.items():
        group_pointer = _pointer(group_root, group)
        if not _name(group) or not isinstance(raw_group, dict):
            raise _invalid(group_pointer, "Configuration group must have a name and an object value")
        limit = raw_group.get("maxConcurrent")
        if type(limit) is not int or limit < 0:
            raise _invalid(_pointer(group_pointer, "maxConcurrent"),
                           "maxConcurrent must be a non-negative integer")
        group_enabled = raw_group.get("enabled", True)
        if type(group_enabled) is not bool:
            raise _invalid(_pointer(group_pointer, "enabled"), "enabled must be a boolean")
        host_reserve = raw_group.get("hostReserve", 0)
        if type(host_reserve) is not int or host_reserve < 0:
            raise _invalid(_pointer(group_pointer, "hostReserve"),
                           "hostReserve must be a non-negative integer")
        if host_reserve > limit:
            raise _invalid(_pointer(group_pointer, "hostReserve"),
                           "hostReserve must not exceed maxConcurrent")
        effective_cap = 0 if not group_enabled else max(0, limit - host_reserve)
        pool = raw_group.get("pool")
        pool_pointer = _pointer(group_pointer, "pool")
        if not isinstance(pool, dict):
            raise _invalid(pool_pointer, "pool must be an object")
        _unknown_fields(raw_group, {"maxConcurrent", "pool", "enabled", "hostReserve"}, group_pointer, diagnostics)
        groups[group] = {
            "maxConcurrent": limit,
            "hostReserve": host_reserve,
            "enabled": group_enabled,
            "effective_cap": effective_cap,
            "pool": {},
        }
        semantic_groups[group] = {
            "maxConcurrent": limit,
            "hostReserve": host_reserve,
            "enabled": group_enabled,
            "effective_cap": effective_cap,
            "pool": {},
        }
        for role, raw_entries in pool.items():
            role_pointer = _pointer(pool_pointer, role)
            if not _name(role) or not isinstance(raw_entries, list):
                raise _invalid(role_pointer, "Role pool must have a name and an array value")
            entries = []
            semantic_entries = []
            for index, raw_entry in enumerate(raw_entries):
                pointer = _pointer(role_pointer, index)
                if not isinstance(raw_entry, dict):
                    raise _invalid(pointer, "Resource entry must be an object")
                entry = {}
                for field in ENTRY_KEYS:
                    value = raw_entry.get(field)
                    if not _name(value):
                        raise _invalid(_pointer(pointer, field), f"{field} must be a non-blank string")
                    entry[field] = value
                enabled = raw_entry.get("enabled", True)
                if type(enabled) is not bool:
                    raise _invalid(_pointer(pointer, "enabled"), "enabled must be a boolean")
                if "allow_nested_subagents" in raw_entry:
                    allow_nested = raw_entry["allow_nested_subagents"]
                    if type(allow_nested) is not bool:
                        raise _invalid(
                            _pointer(pointer, "allow_nested_subagents"),
                            "allow_nested_subagents must be a boolean",
                        )
                    entry["allow_nested_subagents"] = allow_nested
                _unknown_fields(raw_entry, {*ENTRY_KEYS, "enabled", "allow_nested_subagents"}, pointer, diagnostics)
                option_id = _revision([group, role, *(entry[key] for key in ENTRY_KEYS)])
                entries.append(option_id)
                semantic_entry = {"option_id": option_id, "enabled": enabled}
                if entry.get("allow_nested_subagents") is True:
                    semantic_entry["allow_nested_subagents"] = True
                semantic_entries.append(semantic_entry)
                option = options.setdefault(option_id, {
                    "option_id": option_id, "config_group": group, "role": role,
                    "entry": entry, "enabled": False, "source_pointer": pointer, "sources": [],
                })
                option["sources"].append({"pointer": pointer, "enabled": enabled})
                if enabled and not option["enabled"]:
                    option["source_pointer"] = pointer
                    option["enabled"] = True
                    option["entry"] = entry
            groups[group]["pool"][role] = entries
            semantic_groups[group]["pool"][role] = semantic_entries

    return {
        "source_schema": schema, "source_file_digest": source_file_digest,
        "configuration_revision": configuration_revision, "semantic_digest": _revision(semantic_groups),
        "raw": raw, "groups": groups, "options": options, "unmapped_root": unmapped_root,
        "diagnostics": sorted(diagnostics, key=lambda item: item["pointer"]),
    }


def read_resources(path):
    """Read a fresh, normalized snapshot while preserving the source JSON."""
    return _parse_resources(_read_bytes(Path(path).expanduser()))


def inspect_schema(path):
    """Report supported formats and source diagnostics without modifying the file."""
    report = {
        "reader_versions": list(READER_VERSIONS),
        "migration_paths": [{"from": source, "to": target} for source, target in MIGRATION_PATHS],
    }
    try:
        snapshot = read_resources(path)
    except ResourceError as exc:
        return {
            **report, "valid": False, "source_schema": exc.details.get("schema"),
            "source_file_digest": exc.details.get("source_file_digest"),
            "diagnostics": [exc.as_dict()],
        }
    return {
        **report, "valid": True,
        **{key: snapshot[key] for key in (
            "source_schema", "source_file_digest", "configuration_revision", "semantic_digest",
            "diagnostics",
        )},
    }


def _utc_now():
    return datetime.now(timezone.utc)


def _time(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Use an ISO 8601 timestamp") from exc
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Timestamp must identify a timezone")
    return value.astimezone(timezone.utc)


def _text_time(value):
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


class ResourceManager:
    """Keep one resource source's current snapshot and local scoped observations."""

    def __init__(self, source, *, device_id="local", clock=_utc_now):
        self.source = Path(source).expanduser()
        self.device_id = device_id
        self._clock = clock
        self._lock = RLock()
        self._snapshot = None
        self._last_loaded = None
        self._observations = {}
        self._failures = {}

    def restore(self, snapshot, last_loaded):
        """Restore a trusted Controller snapshot before reading a changed source."""
        with self._lock:
            self._snapshot = deepcopy(snapshot)
            self._last_loaded = last_loaded

    def reload(self):
        with self._lock:
            try:
                snapshot = read_resources(self.source)
            except ResourceError as exc:
                loaded, error = False, exc.as_dict()
            else:
                loaded, error = True, None
                self._snapshot = snapshot
                self._last_loaded = _text_time(self._clock())
            return {
                "loaded": loaded, "snapshot": deepcopy(self._snapshot),
                "configuration_revision": (
                    self._snapshot["configuration_revision"] if self._snapshot else None
                ),
                "last_successful_load_at": self._last_loaded,
                "diagnostic": error,
                "new_dispatch_blocked": self._snapshot is None,
            }

    def observation(self, signal, *, source, device_id=None, option_id=None, config_group=None,
                    harness=None, model=None, credential_ref=None, credential_revision=None,
                    checked_at=None, expires_at=None):
        """Validate and identify a positive signal before publishing it."""
        scope = {key: value for key, value in {
            "option_id": option_id, "config_group": config_group, "harness": harness, "model": model,
        }.items() if value is not None}
        if signal not in SIGNALS or not all(map(_name, scope.values())):
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Invalid signal or observation scope")
        if not option_id and not harness:
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Provide an option or execution path scope")
        if signal == "MODEL_LISTED" and not (option_id or model):
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Model-list signal must identify a model")
        observation = self._observation(
            source, device_id, credential_ref, credential_revision, checked_at, expires_at,
        )
        observation.update({"signal": signal, "scope": scope})
        observation["observation_id"] = _revision(observation)
        return observation

    def observe(self, signal, **arguments):
        observation = self.observation(signal, **arguments)
        key = (observation["device_id"], observation["source"], signal,
               tuple(observation["scope"].items()), observation["credential_ref"])
        with self._lock:
            prev = self._observations.get(key)
            if prev is None or prev["checked_at"] <= observation["checked_at"]:
                self._observations[key] = observation
        return deepcopy(observation)

    def observe_host(self, **kwargs):
        return self.observe("HOST_EXPOSED", **kwargs)

    def failure_observation(self, option_id, failure, *, source, device_id=None, credential_ref=None,
                            credential_revision=None, checked_at=None, retry_at=None):
        """Build a confirmed failure without publishing it to the resource reader."""
        if not _name(option_id) or failure not in RESOURCE_FAILURES:
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Invalid option or resource failure")
        checked = self._clock() if checked_at is None else _time(checked_at)
        if failure == "RESOURCE_TRANSIENT" and retry_at is None:
            retry_at = checked + TRANSIENT_FAILURE_COOLDOWN
        observation = self._observation(
            source, device_id, credential_ref, credential_revision, checked, retry_at,
        )
        observation.update({
            "option_id": option_id, "failure": failure, "retry_at": observation.pop("expires_at"),
        })
        observation["observation_id"] = _revision(observation)
        return observation

    def publish_failure(self, observation):
        key = (observation["device_id"], observation["option_id"], observation["credential_ref"])
        with self._lock:
            prev = self._failures.get(key)
            if prev is None or prev["checked_at"] <= observation["checked_at"]:
                self._failures[key] = observation

    def negative(self, option_id, failure, **arguments):
        observation = self.failure_observation(option_id, failure, **arguments)
        self.publish_failure(observation)
        return deepcopy(observation)

    def current_failure_id(self, configuration_revision, option_id):
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None or snapshot["configuration_revision"] != configuration_revision:
                return None
            option = snapshot["options"].get(option_id)
            if option is None:
                return None
            _, failure = self._availability(option, _text_time(self._clock()))
            return failure["observation_id"] if failure else None

    def clear_failure(self, option_id, observation_id):
        with self._lock:
            key = next((key for key, item in self._failures.items()
                        if key[:2] == (self.device_id, option_id) and item["observation_id"] == observation_id), None)
            if key is not None:
                del self._failures[key]

    def _observation(self, source, device_id, credential_ref, credential_revision, checked_at, expires_at):
        device_id = self.device_id if device_id is None else device_id
        if not _name(source) or not _name(device_id):
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Provide observation source and device")
        if credential_ref is not None and not _name(credential_ref):
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Invalid credential reference")
        if credential_revision is not None and (credential_ref is None or not _name(credential_revision)):
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Credential revision requires a reference")
        checked = self._clock() if checked_at is None else _time(checked_at)
        expires = None if expires_at is None else _time(expires_at)
        if expires is not None and expires <= checked:
            raise ResourceError("RESOURCE_OBSERVATION_INVALID", "Observation must expire after checked_at")
        return {
            "source": source, "device_id": device_id, "credential_ref": credential_ref,
            "credential_revision": credential_revision, "checked_at": _text_time(checked),
            "expires_at": _text_time(expires) if expires is not None else None,
        }

    def _availability(self, option, now):
        checked = {"availability": "UNKNOWN", "basis": "NO_POSITIVE_SIGNAL", "checked_at": None}
        scope = {
            "option_id": option["option_id"], "config_group": option["config_group"],
            "harness": option["entry"]["harness"], "model": option["entry"]["model"],
        }
        relevant = [
            item for item in self._observations.values()
            if item["device_id"] == self.device_id and item["checked_at"] <= now
            and all(scope[key] == value for key, value in item["scope"].items())
        ]
        positives = [item for item in relevant if item["expires_at"] is None or item["expires_at"] > now]
        negatives = []
        for item in self._failures.values():
            if (item["device_id"] != self.device_id or item["option_id"] != option["option_id"]
                    or item["checked_at"] > now):
                continue
            relevant.append(item)
            if item["retry_at"] is not None and item["retry_at"] <= now:
                continue
            credentials = [
                signal for signal in relevant if signal.get("signal") == "CREDENTIAL_PRESENT"
                and signal["credential_ref"] == item["credential_ref"]
                and signal["credential_revision"] is not None
                and signal["checked_at"] > item["checked_at"]
            ]
            if credentials and item["credential_revision"] is not None and max(
                credentials, key=lambda value: (value["checked_at"], value["observation_id"]),
            )["credential_revision"] != item["credential_revision"]:
                continue
            negatives.append(item)
        blocking_failure = None
        if not option["enabled"]:
            checked.update({"availability": "UNAVAILABLE", "basis": "DISABLED"})
        elif negatives:
            # An indefinite failure takes precedence over temporary feedback.
            blocking_failure = item = max(negatives, key=lambda value: (
                value["retry_at"] is None, value["checked_at"], value["observation_id"],
            ))
            checked.update({
                "availability": "UNAVAILABLE" if item["retry_at"] is None else "COOLDOWN",
                "basis": item["failure"], "checked_at": item["checked_at"],
                "retry_at": item["retry_at"],
            })
        elif positives:
            item = max(positives, key=lambda value: (value["checked_at"], value["observation_id"]))
            checked.update({
                "availability": "EXPECTED_AVAILABLE", "basis": item["signal"],
                "checked_at": item["checked_at"], "expires_at": item["expires_at"],
            })
        elif any(item.get("signal") for item in relevant):
            checked["basis"] = "POSITIVE_SIGNAL_EXPIRED"
        return {
            **option, **checked,
            "observation_refs": sorted(item["observation_id"] for item in relevant),
        }, blocking_failure

    def candidates(self, role, config_groups, *, policy_revision=None, constraints=None,
                   include_unavailable=False, snapshot_status=None):
        """Return the CandidateSet for the caller's already authorized group scope."""
        if not _name(role):
            raise ResourceError("RESOURCE_SCOPE_INVALID", "Provide a role")
        config_groups = _selection_groups(config_groups)
        efforts_by_family = constraints.efforts_by_family if isinstance(constraints, _LayeredConstraints) else {}
        constraints = _selection_constraints(constraints)
        with self._lock:
            status = self.reload() if snapshot_status is None else snapshot_status
            snapshot = status["snapshot"]
            if snapshot is None:
                raise ResourceError("RESOURCE_CONFIG_UNAVAILABLE", "Load a valid resource configuration",
                                    diagnostic=status["diagnostic"])
            for group in config_groups:
                if group not in snapshot["groups"]:
                    raise ResourceError("RESOURCE_GROUP_UNKNOWN", "Configuration group is not present",
                                        config_group=group,
                                        configured_groups=sorted(snapshot["groups"].keys()),
                                        resources_source=str(self.source) if self.source is not None else None,
                                        recoverable_action=(
                                            f"Use one of the configured groups ({', '.join(sorted(snapshot['groups'])) or 'none'}) "
                                            "or restart deliveryd/deliveryctl daemon.start with --resources <path-to-resources.json>."))
            results, excluded = [], []
            now = _text_time(self._clock())
            pool = []
            exact_efforts_by_family: dict[str, set[str]] = {}
            default_efforts = efforts_by_family.get(None, constraints.get("effort"))
            for group in config_groups:
                group_info = snapshot["groups"][group]
                group_enabled = group_info.get("enabled", True)
                for option_id in dict.fromkeys(group_info["pool"].get(role, [])):
                    option = snapshot["options"][option_id]
                    values = {"option_id": option_id, **option["entry"]}
                    family = HARNESS_FAMILY_ALIASES.get(values["harness"], values["harness"])
                    matches = all(_constraint_matches(key, values[key], allowed)
                                  for key, allowed in constraints.items() if key != "effort")
                    efforts = efforts_by_family.get(family, default_efforts)
                    pool.append((option, group_enabled, matches, family, efforts))
                    if (group_enabled and option["enabled"] and matches
                            and efforts is not None and values["effort"] in efforts):
                        exact_efforts_by_family.setdefault(family, set()).add(values["effort"])
            for option, group_enabled, matches, family, efforts in pool:
                item, _ = self._availability(option, now)
                if not group_enabled:
                    item.update(availability="UNAVAILABLE", basis="GROUP_DISABLED", exclusion_reason="GROUP_DISABLED")
                elif not matches or (efforts is not None and not _constraint_matches(
                        "effort", option["entry"]["effort"], efforts, family=family,
                        exact_efforts=exact_efforts_by_family.get(family, ()))):
                    item["exclusion_reason"] = "TASK_CONSTRAINT"
                elif item["availability"] == "EXPECTED_AVAILABLE":
                    results.append(item)
                    continue
                else:
                    item["exclusion_reason"] = item["basis"]
                excluded.append(item)
            basis = [
                [item["option_id"], item["availability"], item["basis"], item["observation_refs"]]
                for item in [*results, *excluded] if item.get("exclusion_reason") != "TASK_CONSTRAINT"
            ]
            output = {
                "role": role, "config_groups": config_groups, "constraints": constraints,
                "configuration_revision": snapshot["configuration_revision"],
                "semantic_digest": snapshot["semantic_digest"], "source_schema": snapshot["source_schema"],
                "policy_revision": policy_revision, "probe_revision": _revision(basis),
                "capacity_by_group": {
                    group: {
                        "maxConcurrent": snapshot["groups"][group]["maxConcurrent"],
                        "hostReserve": snapshot["groups"][group].get("hostReserve", 0),
                        "enabled": snapshot["groups"][group].get("enabled", True),
                        "effective_cap": snapshot["groups"][group].get(
                            "effective_cap",
                            0 if not snapshot["groups"][group].get("enabled", True)
                            else max(0, snapshot["groups"][group]["maxConcurrent"]
                                     - snapshot["groups"][group].get("hostReserve", 0)),
                        ),
                    }
                    for group in config_groups
                },
                "candidates": results,
                "exclusions": {"count": len(excluded), "diagnostic_ref": _revision(excluded)},
            }
            if not results:
                output["wait_reason"] = "NO_EXPECTED_AVAILABLE"
            output["candidate_set_id"] = _revision(output)
            # Display metadata does not change existing candidate-set or exclusion digests.
            for item in (*results, *excluded):
                item["model_family"] = infer_model_family(item["entry"]["model"], item["entry"]["harness"])
            output["source_diagnostic"] = status["diagnostic"]
            output["last_successful_load_at"] = status["last_successful_load_at"]
            if include_unavailable:
                output["excluded_candidates"] = excluded
                refs = {ref for item in [*results, *excluded] for ref in item["observation_refs"]}
                output["observations"] = {
                    item["observation_id"]: item
                    for item in [*self._observations.values(), *self._failures.values()]
                    if item["observation_id"] in refs
                }
            return deepcopy(output)

    def diagnose(self, role, config_groups, **kwargs):
        return self.candidates(role, config_groups, include_unavailable=True, **kwargs)


def _agy_model_base(model):
    base, _, effort = model.rpartition("-")
    return base if base.startswith("gemini-4-") and effort in _AGY_MODEL_EFFORTS else model


def _constraint_matches(key, actual, allowed, *, family=None, exact_efforts=()):
    if actual in allowed:
        return True
    if key == "harness":
        family = HARNESS_FAMILY_ALIASES.get(actual, actual)
        return any(HARNESS_FAMILY_ALIASES.get(value, value) == family for value in allowed)
    if key == "effort":
        aliases = _EFFORT_ALIASES.get(family, {})
        return any(value not in exact_efforts and actual == aliases.get(value) for value in allowed)
    if key == "model":
        actual = _AGY_MODEL_ALIASES.get(actual, actual)
        actual_base = _agy_model_base(actual)
        for value in allowed:
            model = _AGY_MODEL_ALIASES.get(value, value)
            model_base = _agy_model_base(model)
            if model == actual or (
                model_base == actual_base and (model == model_base or actual == actual_base)
            ):
                return True
    return False


def _selection_constraints(constraints):
    if constraints is None:
        return {}
    if not isinstance(constraints, dict) or constraints.keys() - {"option_id", *ENTRY_KEYS}:
        raise ResourceError("RESOURCE_SCOPE_INVALID", "Unsupported resource selection constraints")
    normalized = {}
    for field, value in constraints.items():
        selection = [value] if isinstance(value, str) else value
        if not isinstance(selection, (list, tuple)) or not all(map(_name, selection)):
            raise ResourceError("RESOURCE_SCOPE_INVALID", "Constraint must select string values", field=field)
        normalized[field] = sorted(set(selection))
    return normalized


def _selection_groups(config_groups):
    groups = [config_groups] if isinstance(config_groups, str) else config_groups
    if not isinstance(groups, (list, tuple)) or not groups or not all(map(_name, groups)):
        raise ResourceError("RESOURCE_SCOPE_INVALID", "Provide configuration groups")
    return list(dict.fromkeys(groups))


def _selection_policy(project, task):
    policy = project["policy"] if project else {}
    project_policy = policy.get("resources", {})
    task_policy = task.get("resource_policy", {}) if task else {}
    if not isinstance(project_policy, dict) or not isinstance(task_policy, dict):
        raise ResourceError("RESOURCE_SCOPE_INVALID", "Resource policies must be objects")
    allowed_groups = _selection_groups(project_policy["config_groups"]) if "config_groups" in project_policy else None
    if task:
        allowed_roles = task_policy.get("allowed_roles", [task["role"]])
        if not isinstance(allowed_roles, list) or not all(map(_name, allowed_roles)) or task["role"] not in allowed_roles:
            raise ResourceError("RESOURCE_SCOPE_INVALID", "Role is outside the task resource policy")

    project_constraints = _selection_constraints(project_policy.get("constraints"))
    task_constraints = _selection_constraints(task_policy.get("constraints"))
    selection_policy = {"config_groups": sorted(allowed_groups) if allowed_groups else None,
                        "constraints": project_constraints, "allow_cross_group": policy.get("allow_cross_group") is True}
    if task_policy:
        selection_policy["task"] = {"config_group": task_policy.get("config_group"),
                                    "allowed_roles": sorted(set(allowed_roles)), "constraints": task_constraints}
    return selection_policy


def _intersect_constraint_values(field, left, right, *, family=None):
    if field == "harness":
        out = set()
        for a in left:
            fa = HARNESS_FAMILY_ALIASES.get(a, a)
            for b in right:
                if a == b:
                    out.add(a)
                elif fa == HARNESS_FAMILY_ALIASES.get(b, b):
                    out.add(fa)
        return sorted(out)
    if field == "model":
        out = set()
        for a in left:
            na = _AGY_MODEL_ALIASES.get(a, a)
            ba = _agy_model_base(na)
            for b in right:
                if a == b:
                    out.add(a)
                    continue
                nb = _AGY_MODEL_ALIASES.get(b, b)
                bb = _agy_model_base(nb)
                if na == nb:
                    out.add(na)
                elif ba == bb:
                    if na == ba:
                        out.add(nb)
                    elif nb == bb:
                        out.add(na)
        return sorted(out)
    if field == "effort":
        # Retain the narrower layer's requested spelling for exact-first selection.
        return sorted(value for value in right if _constraint_matches("effort", value, left, family=family))
    return sorted(set(left) & set(right))


def _intersection(*layers):
    merged = {}
    efforts = []
    for constraints in layers:
        for field, values in constraints.items():
            if field == "effort":
                efforts.append(values)
            else:
                merged[field] = (_intersect_constraint_values(field, merged[field], values)
                                 if field in merged else values)
    if not efforts:
        return merged
    families = ({HARNESS_FAMILY_ALIASES.get(value, value) for value in merged["harness"]}
                if "harness" in merged else {None, *_EFFORT_ALIASES})
    by_family = {
        family: reduce(lambda left, right: _intersect_constraint_values("effort", left, right, family=family), efforts)
        for family in families
    }
    merged["effort"] = sorted({value for values in by_family.values() for value in values})
    if any(values != merged["effort"] for values in by_family.values()):
        return _LayeredConstraints(merged, by_family)
    return merged


def resource_admission_inputs(project, task=None):
    actual = _selection_policy(project, task)
    selected = actual.get("task", {})
    groups = actual["config_groups"]
    if group := selected.get("config_group"):
        groups = [group] if groups is None or group in groups else []
    constraints = _intersection(actual["constraints"], selected.get("constraints", {}))
    result = {"config_groups": groups, "constraints": constraints, "allow_cross_group": actual["allow_cross_group"]}
    if isinstance(constraints, _LayeredConstraints):
        # Policy impact compares the effective family restrictions as well as their display union.
        result["effort_by_harness"] = {family or "*": values for family, values in constraints.efforts_by_family.items()}
    return result


def resource_selection(project, task, role, config_groups, constraints):
    """Combine the project policy, optional task policy and this selection's constraints."""
    groups = _selection_groups(config_groups)
    policy = _selection_policy(project, task)
    allowed = policy["config_groups"]
    if allowed is not None and not set(groups) <= set(allowed):
        raise ResourceError("RESOURCE_SCOPE_INVALID", "Configuration group is outside the project resource policy")
    selected = policy.get("task", {})
    if task:
        if role != task["role"]:
            raise ResourceError("RESOURCE_SCOPE_INVALID", "Role is outside the task resource policy")
        if "config_group" in task.get("resource_policy", {}) and groups != [selected["config_group"]]:
            raise ResourceError("RESOURCE_SCOPE_INVALID", "Configuration group is outside the task resource policy")
    effective = _intersection(policy["constraints"], selected.get("constraints", {}), _selection_constraints(constraints))
    return groups, effective, "sha256:" + _revision(policy)


def _migration_plan(source_bytes, to):
    if type(to) is not int or to != 1:
        raise ResourceError("RESOURCE_MIGRATION_UNSUPPORTED", "Unsupported resource migration target",
                            target_schema=to)
    source = _parse_resources(source_bytes)
    target_bytes = source_bytes
    changed = source["source_schema"] != to
    blockers = []
    diff = []
    if changed:
        blockers = [_pointer("", field) for field in source["unmapped_root"]]
        diff = [{"operation": "add", "path": "/schemaVersion", "value": to}]
        diff.extend({
            "operation": "move", "from": _pointer("", group),
            "path": _pointer("/groups", group),
        } for group in source["groups"])
        # Preserve legacy field names, lexemes and array order inside the new envelope.
        legacy = source_bytes.strip().replace(b"\n", b"\n  ")
        target_bytes = b'{\n  "schemaVersion": 1,\n  "groups": ' + legacy + b"\n}\n"
    target = None if blockers else _parse_resources(target_bytes)
    equivalent = target is not None and source["semantic_digest"] == target["semantic_digest"]
    unknown_fields = []
    for diagnostic in source["diagnostics"]:
        pointer = diagnostic["pointer"]
        if pointer in blockers:
            unknown_fields.append({"from": pointer, "status": "unmapped"})
        else:
            unknown_fields.append({
                "from": pointer, "to": f"/groups{pointer}" if changed else pointer,
                "status": "preserved",
            })
    plan = {
        "source_schema": source["source_schema"], "target_schema": to,
        "source_file_digest": source["source_file_digest"],
        "target_file_digest": target["source_file_digest"] if target else None,
        "configuration_revision": source["configuration_revision"],
        "target_configuration_revision": target["configuration_revision"] if target else None,
        "semantic_digest": source["semantic_digest"], "semantic_equivalent": equivalent,
        "changed": changed, "applicable": equivalent, "diff": diff,
        "unknown_fields": unknown_fields,
    }
    return plan, target_bytes


def plan_migration(source, *, to=1):
    """Plan a supported migration without creating files or locking the source."""
    plan, _ = _migration_plan(_read_bytes(Path(source).expanduser()), to)
    return plan


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _durable_write(path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _migration_metadata(directory, name, record):
    _durable_write(directory / name, json.dumps(record, indent=2, allow_nan=False).encode() + b"\n")
    _sync_dir(directory)


def _ensure_private_backup_dir(backup_dir):
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = backup_dir.lstat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.geteuid() or mode.st_mode & 0o077:
        raise ResourceError("RESOURCE_BACKUP_NOT_PRIVATE",
                            "Use a backup directory owned by the Controller user with private permissions")


@contextmanager
def _source_lock(source):
    if os.name != "posix":
        raise ResourceError("RESOURCE_MIGRATION_UNSUPPORTED",
                            "Resource migration requires POSIX private storage and file locking")
    from fcntl import LOCK_EX, flock

    # Use the filesystem's name matching and retain the lock inode across source replacements.
    lock_dir = source.parent / ".coco-resource-migration-locks"
    lock_dir.mkdir(mode=0o700, exist_ok=True)
    directory_fd = os.open(lock_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        directory_stat = os.fstat(directory_fd)
        if directory_stat.st_uid != os.geteuid() or directory_stat.st_mode & 0o077:
            raise ResourceError("RESOURCE_MIGRATION_IO", "Resource migration lock directory must be private")
        lock_flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        # Concurrent nonexclusive openat(O_CREAT) can return ENOENT on macOS.
        try:
            lock_fd = os.open(source.name, lock_flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory_fd)
        except FileExistsError:
            lock_fd = os.open(source.name, lock_flags, dir_fd=directory_fd)
        try:
            lock_stat = os.fstat(lock_fd)
            if (not stat.S_ISREG(lock_stat.st_mode) or lock_stat.st_uid != os.geteuid()
                    or lock_stat.st_mode & 0o077):
                raise ResourceError("RESOURCE_MIGRATION_IO", "Resource migration lock must be a private file")
            flock(lock_fd, LOCK_EX)
            yield
        finally:
            os.close(lock_fd)
    finally:
        os.close(directory_fd)


@contextmanager
def _migration_lock(source, backup_dir):
    if os.name != "posix":
        raise ResourceError("RESOURCE_MIGRATION_UNSUPPORTED",
                            "Resource migration requires POSIX private storage and file locking")
    _ensure_private_backup_dir(backup_dir)
    with _source_lock(source):
        yield


def _source_changed(expected, current):
    return ResourceError(
        "RESOURCE_SOURCE_CHANGED", "Resource source changed. Generate a new migration plan",
        expected_source_digest=expected, source_file_digest=current,
    )


def _file_identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_mtime_ns, info.st_ctime_ns, info.st_size)


def apply_migration(source, *, expected_source_digest, backup_dir, to=1):
    """Apply an explicitly authorized migration, using a verified backup and content CAS."""
    source = Path(source).expanduser().resolve()
    backup_dir = Path(backup_dir).expanduser()
    if backup_dir.resolve() == source.parent:
        raise ResourceError("RESOURCE_BACKUP_NOT_PRIVATE", "Use a separate private migration backup directory")
    if (not isinstance(expected_source_digest, str) or len(expected_source_digest) != 64
            or any(char not in "0123456789abcdef" for char in expected_source_digest)):
        raise ResourceError("RESOURCE_SOURCE_DIGEST_REQUIRED", "Provide the source digest from a migration plan")

    backup = None
    committed = False
    try:
        with _migration_lock(source, backup_dir):
            source_stat = source.lstat()
            original = _read_bytes(source)
            actual = _digest(original)
            if actual != expected_source_digest:
                raise _source_changed(expected_source_digest, actual)
            plan, target = _migration_plan(original, to)
            if not plan["applicable"]:
                raise ResourceError("RESOURCE_MIGRATION_UNMAPPED",
                                    "Migration cannot preserve the source semantics", plan=plan)
            if not plan["changed"]:
                return {**plan, "applied": False, "backup_ref": None}

            backup = Path(mkdtemp(prefix=f"{actual[:12]}-", dir=backup_dir))
            _durable_write(backup / "source.json", original)
            if _digest(_read_bytes(backup / "source.json")) != actual:
                raise ResourceError("RESOURCE_BACKUP_INVALID", "Resource backup verification failed",
                                    backup_ref=str(backup))
            metadata = {
                "source": str(source), "mode": stat.S_IMODE(source_stat.st_mode),
                "uid": source_stat.st_uid, "gid": source_stat.st_gid,
                "mtime_ns": source_stat.st_mtime_ns, "atime_ns": source_stat.st_atime_ns,
                "plan": plan,
            }
            _migration_metadata(backup, "migration-plan.json", metadata)
            _sync_dir(backup_dir)
            _sync_dir(backup_dir.parent)

            with TemporaryDirectory(prefix=".coco-migration-", dir=source.parent) as staging:
                staged = Path(staging) / source.name
                _durable_write(staged, target)
                with staged.open("rb") as stream:
                    fd = stream.fileno()
                    staged_stat = os.fstat(fd)
                    if (staged_stat.st_uid, staged_stat.st_gid) != (source_stat.st_uid, source_stat.st_gid):
                        os.fchown(fd, source_stat.st_uid, source_stat.st_gid)
                    os.fchmod(fd, stat.S_IMODE(source_stat.st_mode))
                    os.fsync(fd)
                latest = _digest(_read_bytes(source))
                latest_stat = source.lstat()
                if latest != actual or _file_identity(latest_stat) != _file_identity(source_stat):
                    raise _source_changed(expected_source_digest, latest)
                os.replace(staged, source)
                committed = True
            _sync_dir(source.parent)
            current = read_resources(source)
            if current["source_file_digest"] != plan["target_file_digest"]:
                raise ResourceError(
                    "RESOURCE_MIGRATION_VERIFY_FAILED", "Committed resource source changed before verification",
                    source_file_digest=current["source_file_digest"],
                )
            result = {**plan, "applied": True, "backup_ref": str(backup)}
            _migration_metadata(backup, "migration-result.json", result)
            return result
    except (OSError, ResourceError) as exc:
        if isinstance(exc, OSError):
            error = ResourceError("RESOURCE_MIGRATION_IO", "Resource migration filesystem operation failed",
                                  reason=exc.strerror)
        else:
            error = exc
        error.details.update({"committed": committed, "backup_ref": str(backup) if backup else None})
        if error is exc:
            raise
        raise error from exc


_GROUP_MUTABLE_FIELDS = frozenset({"maxConcurrent", "hostReserve", "enabled"})
_OPTION_MUTABLE_FIELDS = frozenset({"enabled"})


def _validate_update_changes(changes):
    if not isinstance(changes, dict) or not changes:
        raise ResourceError("RESOURCE_CONFIG_INVALID", "changes must be a non-empty object")
    unknown_top = set(changes.keys()) - {"groups", "options"}
    if unknown_top:
        raise ResourceError(
            "RESOURCE_CONFIG_INVALID",
            "changes may only contain 'groups' and 'options'",
            pointer=_pointer("", sorted(unknown_top)[0]),
        )
    group_changes = changes.get("groups")
    option_changes = changes.get("options")
    if group_changes is not None and not isinstance(group_changes, dict):
        raise ResourceError("RESOURCE_CONFIG_INVALID", "changes.groups must be an object", pointer="/groups")
    if option_changes is not None and not isinstance(option_changes, dict):
        raise ResourceError("RESOURCE_CONFIG_INVALID", "changes.options must be an object", pointer="/options")
    if not group_changes and not option_changes:
        raise ResourceError("RESOURCE_CONFIG_INVALID", "Provide at least one group or option change")

    for group_name, patch in (group_changes or {}).items():
        group_ptr = _pointer("/groups", group_name)
        if not _name(group_name) or not isinstance(patch, dict) or not patch:
            raise ResourceError("RESOURCE_CONFIG_INVALID", "Group change must be a non-empty object", pointer=group_ptr)
        unknown_fields = set(patch.keys()) - _GROUP_MUTABLE_FIELDS
        if unknown_fields:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                "Unsupported group update field",
                pointer=_pointer(group_ptr, sorted(unknown_fields)[0]),
            )
        if "maxConcurrent" in patch:
            value = patch["maxConcurrent"]
            if type(value) is not int or value < 0:
                raise ResourceError(
                    "RESOURCE_CONFIG_INVALID",
                    "maxConcurrent must be a non-negative integer",
                    pointer=_pointer(group_ptr, "maxConcurrent"),
                )
        if "hostReserve" in patch:
            value = patch["hostReserve"]
            if type(value) is not int or value < 0:
                raise ResourceError(
                    "RESOURCE_CONFIG_INVALID",
                    "hostReserve must be a non-negative integer",
                    pointer=_pointer(group_ptr, "hostReserve"),
                )
        if "enabled" in patch and type(patch["enabled"]) is not bool:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                "enabled must be a boolean",
                pointer=_pointer(group_ptr, "enabled"),
            )

    for option_id, patch in (option_changes or {}).items():
        option_ptr = _pointer("/options", option_id)
        if not _name(option_id) or not isinstance(patch, dict) or not patch:
            raise ResourceError("RESOURCE_CONFIG_INVALID", "Option change must be a non-empty object", pointer=option_ptr)
        unknown_fields = set(patch.keys()) - _OPTION_MUTABLE_FIELDS
        if unknown_fields:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                "Unsupported option update field",
                pointer=_pointer(option_ptr, sorted(unknown_fields)[0]),
            )
        if "enabled" not in patch or type(patch["enabled"]) is not bool:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                "Option enabled must be a boolean",
                pointer=_pointer(option_ptr, "enabled"),
            )


def _conflict_diff(current, changes, expected_configuration_revision):
    diff = []
    group_root = "/groups" if current["source_schema"] == 1 else ""
    raw_groups = current["raw"]["groups"] if current["source_schema"] == 1 else current["raw"]
    for group_name, patch in (changes.get("groups") or {}).items():
        if group_name not in current["groups"]:
            continue
        group_ptr = _pointer(group_root, group_name)
        raw_group = raw_groups[group_name]
        for field in ("maxConcurrent", "hostReserve", "enabled"):
            if field in patch:
                default_val = 0 if field == "hostReserve" else (True if field == "enabled" else None)
                before_val = raw_group.get(field, default_val)
                after_val = patch[field]
                if before_val != after_val:
                    diff.append({"path": _pointer(group_ptr, field), "before": before_val, "after": after_val})
    for option_id, patch in (changes.get("options") or {}).items():
        option = current["options"].get(option_id)
        if option is None or "enabled" not in patch:
            continue
        after_val = patch["enabled"]
        if option["enabled"] != after_val:
            diff.append({
                "path": _pointer(option["source_pointer"], "enabled"),
                "before": option["enabled"],
                "after": after_val,
            })
    if not diff:
        diff.append({
            "path": "/configuration_revision",
            "before": expected_configuration_revision,
            "after": current["configuration_revision"],
        })
    return diff


def _prepare_resource_update(original, expected_configuration_revision, changes):
    current = _parse_resources(original)
    if current["configuration_revision"] != expected_configuration_revision:
        raise ResourceError(
            "RESOURCE_CONFIG_CONFLICT",
            "Resource configuration changed on disk",
            expected_configuration_revision=expected_configuration_revision,
            actual_configuration_revision=current["configuration_revision"],
            diff=_conflict_diff(current, changes, expected_configuration_revision),
            current_groups=deepcopy(current["groups"]),
        )

    mutated = deepcopy(current["raw"])
    group_root = "/groups" if current["source_schema"] == 1 else ""
    raw_groups = mutated["groups"] if current["source_schema"] == 1 else mutated
    orig_groups = current["raw"]["groups"] if current["source_schema"] == 1 else current["raw"]
    diff = []

    for group_name, patch in (changes.get("groups") or {}).items():
        group_ptr = _pointer(group_root, group_name)
        if group_name not in current["groups"]:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                f"Unknown configuration group: {group_name}",
                pointer=group_ptr,
            )
        raw_group = raw_groups[group_name]
        orig_group = orig_groups[group_name]
        for field in ("maxConcurrent", "hostReserve", "enabled"):
            if field in patch:
                default_val = 0 if field == "hostReserve" else (True if field == "enabled" else None)
                before_val = orig_group.get(field, default_val)
                after_val = patch[field]
                raw_group[field] = after_val
                if before_val != after_val or field not in orig_group:
                    diff.append({"path": _pointer(group_ptr, field), "before": before_val, "after": after_val})

    for option_id, patch in (changes.get("options") or {}).items():
        option = current["options"].get(option_id)
        if option is None:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                f"Unknown resource option: {option_id}",
                pointer=_pointer("/options", option_id),
            )
        group_name = option["config_group"]
        role = option["role"]
        entry = option["entry"]
        after_val = patch["enabled"]
        role_ptr = _pointer(_pointer(_pointer(group_root, group_name), "pool"), role)
        raw_entries = raw_groups[group_name]["pool"][role]
        orig_entries = orig_groups[group_name]["pool"][role]
        matched = False
        for index, raw_entry in enumerate(raw_entries):
            if all(raw_entry.get(key) == entry[key] for key in ENTRY_KEYS):
                matched = True
                orig_entry = orig_entries[index]
                before_val = orig_entry.get("enabled", True)
                raw_entry["enabled"] = after_val
                if before_val != after_val or "enabled" not in orig_entry:
                    diff.append({
                        "path": _pointer(_pointer(role_ptr, index), "enabled"),
                        "before": before_val,
                        "after": after_val,
                    })
        if not matched:
            raise ResourceError(
                "RESOURCE_CONFIG_INVALID",
                f"Unable to locate resource option entry: {option_id}",
                pointer=_pointer("/options", option_id),
            )

    target_bytes = (json.dumps(mutated, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    target = _parse_resources(target_bytes)
    return current, target, target_bytes, diff


def update_resources(source, *, expected_configuration_revision, changes, backup_dir=None, dry_run=False, operation_id=None):
    """Preview or atomically apply hot updates to orchestrator.json with CAS and backup."""
    if type(dry_run) is not bool:
        raise ResourceError("RESOURCE_CONFIG_INVALID", "dry_run must be a boolean")
    if not isinstance(expected_configuration_revision, str) or not expected_configuration_revision.strip():
        raise ResourceError("RESOURCE_CONFIG_INVALID", "expected_configuration_revision is required")
    _validate_update_changes(changes)

    source_path = Path(source).expanduser()
    # Read-only pre-flight check avoids creating lock/backup dirs on dry_run, invalid changes, or stale CAS.
    pre_original = _read_bytes(source_path)
    pre_current, pre_target, _, pre_diff = _prepare_resource_update(
        pre_original, expected_configuration_revision, changes,
    )
    if dry_run:
        return {
            "applied": False,
            "dry_run": True,
            "previous_configuration_revision": pre_current["configuration_revision"],
            "target_configuration_revision": pre_target["configuration_revision"],
            "diff": pre_diff,
            "groups": deepcopy(pre_target["groups"]),
        }

    resolved_source = source_path.resolve()
    if backup_dir is None:
        raise ResourceError("RESOURCE_BACKUP_NOT_PRIVATE", "Provide a private backup directory")
    backup_root = Path(backup_dir).expanduser()
    if backup_root.resolve() == resolved_source.parent:
        raise ResourceError("RESOURCE_BACKUP_NOT_PRIVATE", "Use a separate private backup directory")

    backup = None
    committed = False
    created_backup_root = False

    def _cleanup_uncommitted_backup():
        nonlocal backup
        if not committed:
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
                backup = None
            if created_backup_root:
                try:
                    backup_root.rmdir()
                except OSError:
                    pass

    try:
        with _source_lock(resolved_source):
            source_stat = resolved_source.lstat()
            original = _read_bytes(resolved_source)
            current, target, target_bytes, diff = _prepare_resource_update(
                original, expected_configuration_revision, changes,
            )
            actual_digest = current["source_file_digest"]
            if not diff and target["configuration_revision"] == current["configuration_revision"]:
                return {
                    "applied": False,
                    "dry_run": False,
                    "previous_configuration_revision": current["configuration_revision"],
                    "configuration_revision": current["configuration_revision"],
                    "diff": [],
                    "backup_ref": None,
                    "groups": deepcopy(current["groups"]),
                }

            created_backup_root = not backup_root.exists()
            _ensure_private_backup_dir(backup_root)
            backup = Path(mkdtemp(prefix=f"{actual_digest[:12]}-", dir=backup_root))
            _durable_write(backup / "source.json", original)
            if _digest(_read_bytes(backup / "source.json")) != actual_digest:
                raise ResourceError("RESOURCE_BACKUP_INVALID", "Resource backup verification failed",
                                    backup_ref=str(backup))
            metadata = {
                "source": str(resolved_source),
                "source_dev": source_stat.st_dev,
                "source_ino": source_stat.st_ino,
                "mode": stat.S_IMODE(source_stat.st_mode),
                "uid": source_stat.st_uid,
                "gid": source_stat.st_gid,
                "mtime_ns": source_stat.st_mtime_ns,
                "atime_ns": source_stat.st_atime_ns,
                "previous_configuration_revision": current["configuration_revision"],
                "target_configuration_revision": target["configuration_revision"],
                "diff": diff,
            }
            if operation_id is not None:
                metadata["operation_id"] = operation_id
            _migration_metadata(backup, "update-plan.json", metadata)
            _sync_dir(backup_root)
            _sync_dir(backup_root.parent)

            with TemporaryDirectory(prefix=".coco-update-", dir=resolved_source.parent) as staging:
                staged = Path(staging) / resolved_source.name
                _durable_write(staged, target_bytes)
                with staged.open("rb") as stream:
                    fd = stream.fileno()
                    staged_stat = os.fstat(fd)
                    if (staged_stat.st_uid, staged_stat.st_gid) != (source_stat.st_uid, source_stat.st_gid):
                        os.fchown(fd, source_stat.st_uid, source_stat.st_gid)
                    os.fchmod(fd, stat.S_IMODE(source_stat.st_mode))
                    os.fsync(fd)
                latest_bytes = _read_bytes(resolved_source)
                latest_stat = resolved_source.lstat()
                if _digest(latest_bytes) != actual_digest or _file_identity(latest_stat) != _file_identity(source_stat):
                    latest = _parse_resources(latest_bytes)
                    raise ResourceError(
                        "RESOURCE_CONFIG_CONFLICT",
                        "Resource configuration changed on disk",
                        expected_configuration_revision=expected_configuration_revision,
                        actual_configuration_revision=latest["configuration_revision"],
                        diff=_conflict_diff(latest, changes, expected_configuration_revision),
                        current_groups=deepcopy(latest["groups"]),
                    )
                os.replace(staged, resolved_source)
                committed = True
            _sync_dir(resolved_source.parent)
            verified = read_resources(resolved_source)
            if verified["source_file_digest"] != target["source_file_digest"]:
                raise ResourceError(
                    "RESOURCE_UPDATE_VERIFY_FAILED",
                    "Committed resource source changed before verification",
                    source_file_digest=verified["source_file_digest"],
                )
            result = {
                "applied": True,
                "dry_run": False,
                "previous_configuration_revision": current["configuration_revision"],
                "configuration_revision": target["configuration_revision"],
                "diff": diff,
                "backup_ref": str(backup),
                "groups": deepcopy(target["groups"]),
            }
            result_record = {**result, "operation_id": operation_id} if operation_id is not None else result
            _migration_metadata(backup, "update-result.json", result_record)
            return result
    except OSError as exc:
        _cleanup_uncommitted_backup()
        raise ResourceError(
            "RESOURCE_UPDATE_IO",
            "Resource update filesystem operation failed",
            reason=exc.strerror,
            committed=committed,
            backup_ref=str(backup) if backup else None,
        ) from exc
    except BaseException:
        _cleanup_uncommitted_backup()
        raise
