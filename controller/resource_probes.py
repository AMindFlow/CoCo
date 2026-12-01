"""Collect local resource hints without executing a Harness or a model."""

from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
from threading import Lock
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .errors import DeliveryError, require
from .resources import ResourceError, read_resources
from .storage import digest


PROBE = "resources.probe"
AUTO_PROBE = "resources.probe_auto"
PROBE_COMMANDS = {PROBE, AUTO_PROBE}
REFRESH_SECONDS = 240
POSITIVE_SECONDS = 300
RETRY_SECONDS = 60
CONFIG_CHECK_SECONDS = 1
_HTTP_TIMEOUT = 3
_MAX_LIST = 1024 * 1024
_MAX_CREDENTIAL = 8192


@dataclass(frozen=True)
class Binding:
    models_url: str | None
    credential_file: Path | None
    credential_revision: int | None

    @property
    def revision(self):
        return digest([self.models_url, str(self.credential_file) if self.credential_file else None,
                       self.credential_revision])


@dataclass(frozen=True)
class ProbeSample:
    configuration_revision: str
    binding_revision: str
    checked_at: str
    results: list[dict]
    observations: list[dict]


def validate_request(payload):
    require(payload.keys() == {"scope_id", "request_id", "configuration_revision", "option_id"}
            and isinstance(payload["request_id"], str) and bool(payload["request_id"].strip())
            and all(isinstance(payload[key], str) and re.fullmatch("[a-f0-9]{64}", payload[key])
                    for key in ("configuration_revision", "option_id")),
            "INPUT_INVALID", "Provide the resource configuration revision and exact option ID")


def _private_bytes(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Invalid private file permissions")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Private file exceeds its size limit")
        return data


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate resource probe binding field")
    return result


def _models_url(value, authenticated):
    if not isinstance(value, str) or any(ord(char) <= 32 or ord(char) >= 127 for char in value):
        raise ValueError
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or "?" in value or "#" in value or not url.path.endswith("/models")
            or url.port == 0 or "\\" in value):
        raise ValueError
    if (authenticated and url.scheme == "http" and url.hostname != "localhost"
            and not ipaddress.ip_address(url.hostname).is_loopback):
        raise ValueError
    return value


def read_bindings(home):
    path = home / "resource-probes.json"
    try:
        raw = _private_bytes(path, _MAX_LIST)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise DeliveryError("RESOURCE_PROBE_CONFIG_INVALID", "Resource probe configuration must be a private file") from None
    try:
        data = json.loads(raw, object_pairs_hook=_unique_fields)
        if (not isinstance(data, dict) or data.keys() != {"schema_version", "options"}
                or type(data["schema_version"]) is not int or data["schema_version"] != 1
                or not isinstance(data["options"], dict)):
            raise ValueError
        bindings = {}
        for option, value in data["options"].items():
            if (not isinstance(value, dict) or not value.keys() <= {"models_url", "credential_file", "credential_revision"}
                    or not value.keys() & {"models_url", "credential_file"}
                    or not option.strip()):
                raise ValueError
            credential = None
            revision = value.get("credential_revision")
            if "credential_file" in value:
                filename = value["credential_file"]
                if (not isinstance(filename, str) or not filename.strip() or "\0" in filename
                        or type(revision) is not int or revision <= 0):
                    raise ValueError
                credential = (home / Path(filename).expanduser()).absolute()
            elif "credential_revision" in value:
                raise ValueError
            url = _models_url(value["models_url"], credential is not None) if "models_url" in value else None
            bindings[option] = Binding(url, credential, revision)
        return bindings
    except (TypeError, ValueError, RecursionError):
        raise DeliveryError("RESOURCE_PROBE_CONFIG_INVALID", "Invalid private resource probe binding") from None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _list_models(url, bearer):
    if url is None:
        return "not_configured", set()
    headers = {"Accept": "application/json"}
    if bearer is not None:
        headers["Authorization"] = "Bearer " + bearer
        target = urlsplit(url)
        if target.scheme == "http" and target.hostname == "localhost":
            headers["Host"] = target.netloc
            loopback = "127.0.0.1" if target.port is None else f"127.0.0.1:{target.port}"
            url = target._replace(netloc=loopback).geturl()
    request = Request(url, headers=headers, method="GET")
    deadline = monotonic() + _HTTP_TIMEOUT
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=_HTTP_TIMEOUT) as response:
            body = bytearray()
            while len(body) <= _MAX_LIST:
                if monotonic() >= deadline:
                    return "unavailable", set()
                chunk = response.read1(min(65536, _MAX_LIST + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
            if len(body) > _MAX_LIST:
                return "invalid_response", set()
    except HTTPError as error:
        error.close()
        return "unavailable", set()
    except (URLError, OSError, ValueError, HTTPException):
        return "unavailable", set()
    try:
        data = json.loads(body, object_pairs_hook=_unique_fields)["data"]
        if not isinstance(data, list) or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                                             for item in data):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        return "invalid_response", set()
    return "retrieved", {item["id"] for item in data}


def _credential(path):
    if path is None:
        return "not_configured", None
    try:
        token = _private_bytes(path, _MAX_CREDENTIAL).decode("ascii").strip()
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        raise DeliveryError("RESOURCE_PROBE_CREDENTIAL_INVALID", "Use a private plain-text credential file") from None
    if not token:
        return "missing", None
    require(all(32 < ord(char) < 127 for char in token), "RESOURCE_PROBE_CREDENTIAL_INVALID",
            "Use a private plain-text credential file")
    return "present", token


def enabled_options(snapshot, bindings):
    return {option_id: binding for option_id, binding in bindings.items()
            if snapshot["options"].get(option_id, {}).get("enabled")}


def verify_binding(home, option_ids, revision):
    try:
        current = read_bindings(home)
    except DeliveryError:
        current = {}
    require(all(option_id in current and current[option_id].revision == revision for option_id in option_ids),
            "EVIDENCE_STALE", "Resource probe binding changed during collection")


class ProbeAdapter:
    def __init__(self, home, resource_source):
        self.home = home
        self.resource_source = resource_source
        self._active = {}
        self._lock = Lock()

    def collect(self, configuration_revision, snapshot, option_ids, binding_revision=None):
        require(snapshot is not None, "RESOURCE_CONFIG_UNAVAILABLE", "No valid resource configuration")
        require(snapshot["configuration_revision"] == configuration_revision, "EVIDENCE_STALE",
                "Resource configuration changed before collection")
        try:
            disk_revision = read_resources(self.resource_source)["configuration_revision"]
        except ResourceError:
            disk_revision = configuration_revision  # The daemon keeps the last valid resource configuration.
        require(disk_revision == configuration_revision, "EVIDENCE_STALE", "Resource configuration changed before collection")
        bindings = read_bindings(self.home)
        options = enabled_options(snapshot, bindings)
        require(all(option_id in options for option_id in option_ids),
                "EVIDENCE_STALE" if binding_revision else "RESOURCE_PROBE_UNCONFIGURED",
                "No active binding for the configured resource option")
        binding = options[option_ids[0]]
        require(all(options[option_id] == binding for option_id in option_ids)
                and (binding_revision is None or binding.revision == binding_revision),
                "EVIDENCE_STALE", "Resource probe binding changed before collection")
        credential, models, listed, sampled = self._sample(option_ids, binding)
        checked = sampled.isoformat()
        expiry = (sampled + timedelta(seconds=POSITIVE_SECONDS)).isoformat()
        observations = []
        results = []
        for option_id in option_ids:
            model = snapshot["options"][option_id]["entry"]["model"]
            status = ("listed" if model in listed else "not_listed") if models == "retrieved" else models
            results.append({"option_id": option_id, "models": status, "credential": credential})
            scope = {"option_id": option_id, "checked_at": checked, "expires_at": expiry}
            if status == "listed":
                observations.append({**scope, "signal": "MODEL_LISTED", "source": "probe.models"})
            if credential == "present":
                observations.append({**scope, "signal": "CREDENTIAL_PRESENT", "source": "probe.credential",
                                     "credential_ref": option_id, "credential_revision": str(binding.credential_revision)})
        return ProbeSample(configuration_revision, binding.revision, checked, results, observations)

    def _sample(self, option_ids, binding):
        with self._lock:
            future = self._active.get(binding)
            reader = future is None
            if reader:
                future = self._active[binding] = Future()
        if reader:
            try:
                verify_binding(self.home, option_ids, binding.revision)
                credential, bearer = _credential(binding.credential_file)
                verify_binding(self.home, option_ids, binding.revision)
                models, listed = _list_models(binding.models_url, bearer)
                future.set_result((credential, models, listed, datetime.now(timezone.utc)))
            except Exception as error:
                future.set_exception(error)
            finally:
                with self._lock:
                    del self._active[binding]
        return future.result()


def due_probe(store, snapshot, bindings, now):
    """Select one batch, sharing a single models read for an exact binding."""
    grouped = {}
    for option_id, binding in enabled_options(snapshot, bindings).items():
        grouped.setdefault(binding.revision, []).append(option_id)
    scheduled = {row["binding_key"]: row for row in store.find("authority", "resource_probe_schedule")}
    due = []
    for binding_revision, options in grouped.items():
        option_ids = sorted(options)
        key = digest([binding_revision, option_ids])
        prior = scheduled.get(key)
        if prior is None:
            due.append((0, key, binding_revision, option_ids, None))
            continue
        job = store.get("authority", "job", prior["job_id"])
        if job["status"] == "RUNNING":
            return None
        if job["status"] == "SUCCEEDED":
            interval = job["result"]["refresh_after_seconds"]
        elif job.get("error", {}).get("code") == "EVIDENCE_STALE" and job["configuration_revision"] != snapshot["configuration_revision"]:
            interval = 0
        else:
            interval = RETRY_SECONDS
        ready_at = job["finished_at"] + interval
        if now >= ready_at:
            due.append((ready_at, key, binding_revision, option_ids, job["job_id"]))
    if due:
        _, key, binding_revision, option_ids, previous_job = min(due)
        return {"scope_id": "authority", "request_id": "auto-resource-probe:" + digest([key, previous_job]),
                "configuration_revision": snapshot["configuration_revision"], "option_ids": option_ids,
                "binding_revision": binding_revision, "binding_key": key,
                "previous_job_id": previous_job}


def register_schedule(store, payload, job_id):
    key = payload["binding_key"]
    prior = next((row for row in store.find("authority", "resource_probe_schedule")
                  if row["binding_key"] == key), None)
    require((prior["job_id"] if prior else None) == payload["previous_job_id"], "STATE_CONFLICT",
            "Automatic resource probe schedule changed")
    store.put("authority", "resource_probe_schedule", key, {"binding_key": key, "job_id": job_id},
              prior["revision"] if prior else None)


def adopt_probe(store, resources, job_id, sample):
    """Persist normalized observations inside the terminal job transaction."""
    pointer = store.get("authority", "resource_source", "current")
    require(pointer["configuration_revision"] == sample.configuration_revision, "EVIDENCE_STALE",
            "Resource configuration changed during collection")
    existing = store.find("authority", "observation")
    previous = {row["probe_key"]: row for row in existing if "probe_key" in row}
    refs = {item["option_id"]: [] for item in sample.results}
    observed = []
    publish = []
    for arguments in sample.observations:
        observation = resources.observation(**arguments)
        observed.append(observation)
        key = "probe:" + digest([arguments["option_id"], arguments["signal"]])
        prior = previous.get(key)
        normalized = {**arguments, "checked_at": observation["checked_at"], "expires_at": observation["expires_at"]}
        if prior is None or prior["arguments"]["checked_at"] <= normalized["checked_at"]:
            store.put("authority", "observation", key, {"probe_key": key, "arguments": normalized},
                      prior["revision"] if prior else None)
            publish.append(normalized)
        refs[arguments["option_id"]].append(observation["observation_id"])
    results = [{**item, "observation_refs": refs[item["option_id"]]} for item in sample.results]
    retry = any(item["models"] in {"unavailable", "invalid_response"} and not item["observation_refs"]
                for item in results)
    result = {"configuration_revision": sample.configuration_revision, "binding_revision": sample.binding_revision,
              "checked_at": sample.checked_at, "observations": observed,
              "refresh_after_seconds": RETRY_SECONDS if retry else REFRESH_SECONDS}
    result.update(results[0] if len(results) == 1 else {"results": results})
    store.event("authority", "resources.probed", {"operation_id": job_id, "option_ids": list(refs),
                                                  "observation_refs": [ref for group in refs.values() for ref in group]})
    return result, publish
