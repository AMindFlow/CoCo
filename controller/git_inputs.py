"""Resolve specification inputs from immutable local Git objects."""
from collections.abc import Mapping
from os import fsdecode
import re

from .errors import DeliveryError, require
from .specs import ACTIVATION_OBSERVATION, validate_specs, build_effective_snapshot
from .workspaces import _git


class MarkdownTree(Mapping):
    """Index paths first, reading content only for the rules or specs selected."""

    def __init__(self, workspace, commit):
        require(isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit),
                "INPUT_INVALID", "Use a full immutable Git commit")
        resolved = _git(workspace, "rev-parse", "--verify", commit + "^{commit}").stdout.decode("ascii").strip()
        require(resolved == commit, "INPUT_INVALID", "Reference must identify a commit")
        self.workspace, self.commit = workspace, commit
        paths = _git(workspace, "ls-tree", "-r", "--name-only", "-z", commit).stdout.split(b"\0")
        self.paths = frozenset(fsdecode(path) for path in paths if path.endswith(b".md"))
        self.contents = {}

    def __iter__(self):
        return iter(self.paths)

    def __len__(self):
        return len(self.paths)

    def __contains__(self, path):
        return path in self.paths

    def __getitem__(self, path):
        if path not in self.paths:
            raise KeyError(path)
        if path not in self.contents:
            try:
                self.contents[path] = _git(self.workspace, "show", f"{self.commit}:{path}").stdout.decode("utf-8")
            except UnicodeError as exc:
                raise DeliveryError("SPEC_STRUCTURE_INVALID", f"Selected Markdown is not UTF-8: {path}") from exc
        return self.contents[path]


def read_tree(workspace, commit):
    return dict(MarkdownTree(workspace, commit))


def validate_git_specs(workspace, profile, dimensions, commit):
    return validate_specs(profile, read_tree(workspace, commit), dimensions, commit)


def activation_commit(workspace, activation_ref):
    observed = _git(workspace, "show-ref", "--verify", "--hash", activation_ref, check=False)
    require(observed.returncode == 0, "SPEC_SOURCE_MISSING", "The configured local activation branch is unavailable")
    return observed.stdout.decode("ascii").strip()


def snapshot_git_specs(workspace, profile, dimensions, official_commit, changes, decisions):
    activation_ref = profile["activation_ref"]
    require(official_commit == activation_commit(workspace, activation_ref), "EVIDENCE_STALE",
            "The supplied official commit does not match the current local activation branch")
    official = validate_git_specs(workspace, profile, dimensions, official_commit)
    require(not official["blocking_reasons"], "SPEC_STRUCTURE_INVALID", "Pinned official structure is invalid")
    spike_entries = []
    for commit in dict.fromkeys(change["spike_source"]["commit"] for change in changes):
        parsed = validate_git_specs(workspace, profile, dimensions, commit)
        require(not parsed["blocking_reasons"], "SPEC_STRUCTURE_INVALID", "Pinned spike structure is invalid")
        spike_entries.extend(entry for entry in parsed["entries"] if entry["stage"] == "spike")
    return build_effective_snapshot(profile, {"commit": official_commit, "activation_ref": activation_ref,
        "path": profile["paths"]["official"], "observation_source": ACTIVATION_OBSERVATION},
        [entry for entry in official["entries"] if entry["stage"] == "official"],
        changes, spike_entries, decisions)
