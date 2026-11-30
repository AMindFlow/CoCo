"""Resolve specification inputs from immutable local Git objects."""
import re
import subprocess

from .errors import require
from .specs import validate_specs, build_effective_snapshot


def read_tree(workspace, commit):
    require(isinstance(commit, str) and re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit),
            "INPUT_INVALID", "Use a full immutable Git commit")
    def git(*args):
        return subprocess.run(["git", "-C", workspace, *args], check=True, capture_output=True).stdout
    resolved = git("rev-parse", "--verify", commit + "^{commit}").decode().strip()
    require(resolved == commit, "INPUT_INVALID", "Reference must identify a commit")
    paths = git("ls-tree", "-r", "--name-only", "-z", commit).decode().split("\0")
    files = {}
    for path in paths:
        if path.endswith(".md"):
            files[path] = git("show", f"{commit}:{path}").decode()
    return files


def validate_git_specs(workspace, profile, dimensions, commit):
    return validate_specs(profile, read_tree(workspace, commit), dimensions, commit)


def snapshot_git_specs(workspace, profile, dimensions, official_commit, changes, decisions):
    official = validate_git_specs(workspace, profile, dimensions, official_commit)
    require(not official["blocking_reasons"], "SPEC_STRUCTURE_INVALID", "Pinned official structure is invalid")
    spike_entries = []
    for commit in dict.fromkeys(change["spike_source"]["commit"] for change in changes):
        parsed = validate_git_specs(workspace, profile, dimensions, commit)
        require(not parsed["blocking_reasons"], "SPEC_STRUCTURE_INVALID", "Pinned spike structure is invalid")
        spike_entries.extend(entry for entry in parsed["entries"] if entry["stage"] == "spike")
    return build_effective_snapshot(profile, {"commit": official_commit, "activation_ref": profile["activation_ref"],
        "path": profile["paths"]["official"]}, [entry for entry in official["entries"] if entry["stage"] == "official"],
        changes, spike_entries, decisions)
