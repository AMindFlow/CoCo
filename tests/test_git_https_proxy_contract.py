"""Narrow contracts for the owner configured Git HTTPS CONNECT proxy."""

import json
import socket
from threading import Thread

import pytest

from adapters.github_auth import InstallationTokenProvider
from controller.core import Caller
from controller.delivery import DeliveryError as RuntimeDeliveryError
from controller.git_push import _GitPushUnconfirmed, _push_git
from controller.storage import Store


def app_config(path, proxy_marker=True):
    config = {
        "schema_version": 1,
        "apps": {
            "integrate": {
                "app_id": 8,
                "installation_id": 72,
                "private_key_path": "unused-fixture.pem",
                "repository_ids": [222],
                "permissions": {"contents": "write"},
            },
        },
    }
    if proxy_marker:
        config["git_https_proxy"] = "http://127.0.0.1:3128"
    path.write_text(json.dumps(config), encoding="utf-8")
    path.chmod(0o600)
    return config


@pytest.mark.parametrize("proxy", [
    "http://127.0.0.1:3128",
    "http://127.255.255.254:65535",
    "http://[::1]:8080",
])
def test_owner_config_accepts_only_literal_loopback_proxy_authority(tmp_path, proxy):
    config_path = tmp_path / "github-apps.json"
    config = app_config(config_path)
    config["git_https_proxy"] = proxy
    config_path.write_text(json.dumps(config), encoding="utf-8")
    config_path.chmod(0o600)

    assert InstallationTokenProvider(config_path).git_https_proxy == proxy


@pytest.mark.parametrize("proxy", [
    "http://proxy.example:3128",
    "http://192.0.2.1:3128",
    "http://user:password@127.0.0.1:3128",
    "http://127.0.0.1:3128/path",
    "http://127.0.0.1:3128?query",
    "http://127.0.0.1:3128#fragment",
    "http://127.0.0.1%2e:3128",
    "https://127.0.0.1:3128",
    "http://127.0.0.1:0",
    "http://127.0.0.1:65536",
])
def test_owner_config_rejects_unsafe_proxy_authorities_before_token_issuance(tmp_path, proxy):
    config_path = tmp_path / "github-apps.json"
    config = app_config(config_path)
    config["git_https_proxy"] = proxy
    config_path.write_text(json.dumps(config), encoding="utf-8")
    config_path.chmod(0o600)

    with pytest.raises(RuntimeDeliveryError) as rejected:
        InstallationTokenProvider(config_path)
    assert rejected.value.code == "GITHUB_APP_CONFIG_INVALID"


def test_missing_proxy_keeps_direct_mode(tmp_path):
    config_path = tmp_path / "github-apps.json"
    app_config(config_path, proxy_marker=False)

    assert InstallationTokenProvider(config_path).git_https_proxy is None


@pytest.mark.parametrize("command,payload", [
    ("verification.prepare", {"scope_id": "p", "request_id": "prepare", "expected_revision": 1,
                               "test_task_id": "test", "develop_task_id": "develop"}),
    ("verification.retry", {"scope_id": "p", "request_id": "retry", "expected_revision": 1,
                             "verification_id": "a" * 64, "decision_ref": "approved-retry"}),
])
def test_public_verification_commands_bind_configured_proxy_to_shared_push(tmp_path, monkeypatch, command, payload):
    from controller import github_runtime

    home = tmp_path / "controller"
    store = Store(home)
    store.put("p", "project", "p", {"project_id": "p", "repository_id": "222", "epoch": "epoch",
                                      "control_status": "ACTIVE", "policy": {}}, None)
    store.close()
    config_path = home / "github-apps.json"
    app_config(config_path)
    proxy = "http://127.0.0.1:3128"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["git_https_proxy"] = proxy
    config_path.write_text(json.dumps(config), encoding="utf-8")
    config_path.chmod(0o600)

    class Provider:
        git_https_proxy = proxy

        def __init__(self, path):
            assert path == config_path

        def identities(self, repository_id, *, permissions_by_role):
            assert repository_id == 222
            return {"integrate": {"app_id": 8, "installation_id": 72}}

    received = []

    def fake_push(root, url, token, pin, *, proxy_url=None):
        received.append(proxy_url)
        return "observed"

    class Flow:
        def __init__(self, store, adapter, *, push_git):
            self.push_git = push_git

        def execute(self, command, payload, caller):
            return self.push_git("fixture", "https://github.com/Fixture/Bound.git", "fixture-token", {})

    monkeypatch.setattr(github_runtime, "InstallationTokenProvider", Provider)
    monkeypatch.setattr(github_runtime.GitHubAdapter, "for_repository_id", lambda *args, **kwargs: object())
    monkeypatch.setattr(github_runtime, "VerificationFlow", Flow)
    monkeypatch.setattr(github_runtime, "_push_git", fake_push)

    assert github_runtime.run_github(home, command, payload, Caller("leader", "leader", "p")) == "observed"
    assert received == [proxy]


def test_git_push_uses_one_credential_free_connect_and_does_not_fallback(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess

    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "-m", "fixture"], check=True, capture_output=True)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True,
                          text=True).stdout.strip()

    requests = []
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5)
        proxy = f"http://127.0.0.1:{listener.getsockname()[1]}"

        def refuse_connect():
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(5)
                data = bytearray()
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data.extend(chunk)
                requests.append(bytes(data))
                connection.sendall(b"HTTP/1.1 502 Proxy refused CONNECT\r\nContent-Length: 0\r\n\r\n")

        server = Thread(target=refuse_connect, daemon=True)
        server.start()
        with pytest.raises(_GitPushUnconfirmed):
            _push_git(repo, "https://github.com/Fixture/Bound.git", "synthetic-github-token",
                      {"ref": "refs/heads/feature/x", "previous_sha": None, "head_sha": head},
                      proxy_url=proxy)
        server.join(timeout=5)

    assert len(requests) == 1
    connect = requests[0].lower()
    assert connect.startswith(b"connect github.com:443 http/")
    assert b"authorization:" not in connect
    assert b"bearer " not in connect
    assert b"synthetic-github-token" not in connect
