"""Private, repository-bound credentials used only for Review trigger comments."""

import json
from os.path import lexists
from pathlib import Path

from . import github
from .github_auth import _private_bytes, _unique_fields
from controller.delivery import DeliveryError


class ReviewUserTrigger:
    def __init__(self, config, *, transport=None):
        self._config = Path(config)
        self._http = transport or github._http

    def _entry(self, repository_id, repository):
        if not lexists(self._config):
            return None
        try:
            data = json.loads(_private_bytes(self._config, label="review_trigger"), object_pairs_hook=_unique_fields)
            if set(data) != {"schema_version", "actor", "repositories"} or type(data["schema_version"]) is not int or data["schema_version"] != 1:
                raise ValueError
            actor, entries = data["actor"], data["repositories"]
            if (not isinstance(actor, dict) or actor.keys() != {"id", "login"}
                    or type(actor["id"]) is not int or actor["id"] <= 0
                    or not isinstance(actor["login"], str) or not actor["login"].strip()
                    or not isinstance(entries, dict)):
                raise ValueError
            if str(repository_id) not in entries:
                return None
            entry = entries[str(repository_id)]
            if (not isinstance(entry, dict) or entry.keys() != {"repository", "token_file"}
                    or not isinstance(entry["repository"], str) or entry["repository"].casefold() != repository.casefold()
                    or not isinstance(entry["token_file"], str) or not entry["token_file"].strip()
                    or "\0" in entry["token_file"]):
                raise ValueError
        except (TypeError, ValueError, KeyError):
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_CONFIG_INVALID", "Invalid private Review trigger configuration") from None
        return {**actor, "kind": "github_user"}, self._config.parent / Path(entry["token_file"]).expanduser()

    def binding(self, repository_id, repository):
        entry = self._entry(repository_id, repository)
        if entry:
            return {"repository_id": repository_id, "repository": repository, "actor": entry[0]}
        return None

    def authenticate(self, binding):
        if "comment" in binding:
            marker = binding["marker"]
            if github._review_request_body(marker, binding) != github._review_request_body(marker, None):
                raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE",
                                    "Use a new Review attempt to send a compact request")
        entry = self._entry(binding["repository_id"], binding["repository"])
        if entry is None or entry[0] != binding["actor"]:
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "The persisted Review trigger identity is unavailable")
        try:
            token = _private_bytes(entry[1], label="review_trigger_token").decode("ascii").strip()
        except UnicodeError:
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_AUTH_REJECTED", "The private Review trigger credential is invalid") from None
        if not token.startswith("github_pat_") or any(char.isspace() for char in token):
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_AUTH_REJECTED", "Use a fine-grained personal access token")
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": github.GITHUB_API_VERSION, "User-Agent": "CoCo"}
        try:
            status, _, body = self._http("GET", "https://api.github.com/user", headers, None)
            user = json.loads(body) if status == 200 else None
        except (OSError, ValueError):
            user = None
        actor = binding["actor"]
        if (not isinstance(user, dict) or user.get("type") != "User" or type(user.get("id")) is not int
                or user["id"] != actor["id"] or user.get("login") != actor["login"]):
            raise DeliveryError("GITHUB_REVIEW_TRIGGER_AUTH_REJECTED", "GitHub did not authenticate the approved Review trigger user")

        def post(pr_number, marker):
            if "comment" in binding and (pr_number != binding["pr_number"] or marker != binding["marker"]):
                raise DeliveryError("GITHUB_REVIEW_TRIGGER_UNAVAILABLE", "The original Review request does not match this pull request and marker")
            url = f"https://api.github.com/repos/{binding['repository']}/issues/{int(pr_number)}/comments"
            body = github._review_request_body(marker, None)
            try:
                posted, _, response = self._http("POST", url, headers | {"Content-Type": "application/json"},
                                                json.dumps({"body": body}).encode())
                if posted in {401, 403, 404, 410, 422}:
                    raise DeliveryError("GITHUB_HTTP_ERROR", "GitHub rejected the Review trigger comment",
                                        status=posted, operation_marker=marker)
                if posted == 201:
                    return json.loads(response)
            except (OSError, json.JSONDecodeError, UnicodeError):
                pass
            raise DeliveryError("GITHUB_WRITE_UNKNOWN", "Review trigger comment outcome is unavailable",
                                operation_marker=marker)

        return post
