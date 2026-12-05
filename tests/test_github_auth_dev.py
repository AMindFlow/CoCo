from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

from adapters.github import GitHubAdapter
from adapters.github_auth import InstallationTokenProvider, setup_github_apps
from controller.delivery import DeliveryError


class AppServer:
    def __init__(self, signing_key, clock):
        self.signing_key = signing_key.public_key()
        self.clock = clock
        self.status = 201
        self.token_output = {}
        self.requests = []
        self.used_repository_token = None

    def __call__(self, method, url, headers, body):
        auth = headers["Authorization"]
        scheme, token = auth.split(" ", 1)
        assert scheme == "Bearer"
        if method == "GET":
            self.used_repository_token = token
            assert url.startswith("https://api.github.com/repos/owner/repo/")
            return 200, {}, b'{"check_runs":[]}'
        assert method == "POST"
        assert url in {
            "https://api.github.com/app/installations/71/access_tokens",
            "https://api.github.com/app/installations/72/access_tokens",
        }
        claims = jwt.decode(
            token, self.signing_key, algorithms=["RS256"],
            options={"verify_exp": False, "verify_iat": False, "require": ["iss", "iat", "exp"]},
        )
        request = json.loads(body)
        self.requests.append((url, claims, request))
        if self.status != 201:
            return self.status, {}, b'{"message":"test-body-must-not-leak"}'
        payload = {
            "token": f"ghs_{len(self.requests)}_" + "a" * 130,
            "expires_at": datetime.fromtimestamp(self.clock() + 3600, timezone.utc).isoformat(),
            "permissions": {"metadata": "read", **request["permissions"]},
            "repository_selection": "selected",
            "repositories": [{"id": repository} for repository in request["repository_ids"]],
            **self.token_output,
        }
        return self.status, {}, json.dumps(payload).encode()


class GitHubAuthTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = generate_private_key(public_exponent=65537, key_size=2048)
        self.key_path = self.root / "app_key.pem"
        self.key_path.write_bytes(self.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        self.key_path.chmod(0o600)
        self.config_path = self.root / "apps.json"
        self.config = {
            "schema_version": 1,
            "apps": {
                "leader": {
                    "app_id": 7, "client_id": "Iv1.exampleLeader", "installation_id": 71,
                    "private_key_path": self.key_path.name, "repository_ids": [111, 222],
                    "permissions": {"contents": "write", "checks": "read"},
                    "actor_login": "example-leader[bot]",
                },
                "integrate": {
                    "app_id": 8, "installation_id": 72,
                    "private_key_path": self.key_path.name, "repository_ids": [222],
                    "permissions": {"contents": "write", "actions": "write"},
                },
            },
        }
        self.write_config()
        self.now = int(time())
        self.server = AppServer(self.key, lambda: self.now)
        self.provider = self.make_provider()

    def write_config(self):
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")
        self.config_path.chmod(0o600)

    def make_provider(self):
        return InstallationTokenProvider(self.config_path, transport=self.server, clock=lambda: self.now)

    def test_rs256_mints_only_a_single_selected_repository_and_permission_subset(self):
        roles = self.provider.identities(111, permissions_by_role={"leader": {"contents": "read"}})
        self.assertEqual(list(roles), ["leader"])
        identity = roles["leader"]
        self.assertEqual(identity["actor_login"], "example-leader[bot]")
        self.assertNotIn("private_key_path", identity)
        self.assertNotIn("permissions", identity)
        self.assertNotIn("client_id", identity)
        adapter = GitHubAdapter("owner", "repo", identities=roles, token_provider=self.provider,
                                transport=self.server)
        self.assertEqual(adapter.check_runs("leader", "commit"), [])
        self.assertTrue(self.server.used_repository_token.startswith("ghs_"))
        self.assertGreater(len(self.server.used_repository_token), 100)
        _, claims, request = self.server.requests[0]
        self.assertEqual(request, {"repository_ids": [111], "permissions": {"contents": "read"}})
        self.assertEqual(claims, {"iss": "Iv1.exampleLeader", "iat": self.now - 60, "exp": self.now + 540})

    def test_scope_differences_and_early_expiry_control_the_cache(self):
        first_ref = self.provider.identities(111)["leader"]["token_ref"]
        second = self.provider.identities(222)
        repository_ref = second["leader"]["token_ref"]
        permissions_ref = self.provider.identities(
            111, permissions_by_role={"leader": {"checks": "read"}},
        )["leader"]["token_ref"]
        self.assertEqual(len({first_ref, repository_ref, permissions_ref}), 3)
        first = self.provider(first_ref)
        self.now += 3509
        self.assertEqual(self.provider(first_ref), first)
        self.assertEqual(len(self.server.requests), 1)
        self.now += 1
        renewed = self.provider(first_ref)
        self.assertNotEqual(renewed, first)
        self.assertNotEqual(self.provider(repository_ref), renewed)
        self.assertNotEqual(self.provider(permissions_ref), renewed)
        self.provider(second["integrate"]["token_ref"])
        self.assertEqual(self.server.requests[-1][1]["iss"], "8")
        self.provider.invalidate(first_ref)
        self.assertNotEqual(self.provider(first_ref), renewed)

    def test_concurrent_requests_for_the_same_scope_share_one_mint(self):
        token_ref = self.provider.identities(111)["leader"]["token_ref"]
        with ThreadPoolExecutor(max_workers=4) as executor:
            tokens = list(executor.map(self.provider, [token_ref] * 4))
        self.assertEqual(len(set(tokens)), 1)
        self.assertEqual(len(self.server.requests), 1)

    def test_repository_and_permission_expansion_do_not_call_github(self):
        for repo, overrides in (
            (333, None), (111, {"integrate": {"actions": "read"}}),
            (111, {"leader": {"checks": "write"}}), (111, {"leader": {"metadata": "write"}}),
        ):
            with self.subTest(repo=repo, overrides=overrides):
                with self.assertRaises(DeliveryError) as denied:
                    self.provider.identities(repo, permissions_by_role=overrides)
                self.assertEqual(denied.exception.code, "GITHUB_TOKEN_SCOPE_INVALID")
        self.assertEqual(self.server.requests, [])

    def test_token_endpoint_rejection_has_no_personal_token_fallback(self):
        ref = self.provider.identities(111)["leader"]["token_ref"]
        self.server.status = 401
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_test-cannot-be-used"}):
            with self.assertRaises(DeliveryError) as denied:
                self.provider(ref)
        self.assertEqual(denied.exception.code, "GITHUB_APP_AUTH_REJECTED")
        self.assertEqual(denied.exception.details["status"], 401)
        self.assertNotIn("test-body-must-not-leak", str(denied.exception.as_dict()))
        self.assertEqual(len(self.server.requests), 1)

    def test_refuses_broader_or_unconfirmed_github_response(self):
        ref = self.provider.identities(111, permissions_by_role={"leader": {"checks": "read"}})["leader"]["token_ref"]
        for reply in (
            {"permissions": {"checks": "write"}},
            {"permissions": {"checks": "read", "contents": "write"}},
            {"repositories": [{"id": 222}]},
            {"repository_selection": "all"},
            {"repository_selection": None, "repositories": None},
        ):
            with self.subTest(reply=reply):
                self.server.token_output = reply
                with self.assertRaises(DeliveryError) as denied:
                    self.provider(ref)
                self.assertEqual(denied.exception.code, "GITHUB_TOKEN_SCOPE_UNCONFIRMED")

    @unittest.skipUnless(os.name == "posix", "POSIX owner-only permission checks")
    def test_private_configuration_and_signing_key_reject_public_permissions(self):
        self.config_path.chmod(0o644)
        with self.assertRaises(DeliveryError) as rejected:
            self.make_provider()
        self.assertEqual(rejected.exception.code, "GITHUB_APP_FILE_NOT_PRIVATE")
        self.assertNotIn(str(self.config_path), str(rejected.exception.as_dict()))

        self.config_path.chmod(0o600)
        ref = self.provider.identities(111)["leader"]["token_ref"]
        self.key_path.chmod(0o644)
        with self.assertRaises(DeliveryError) as rejected:
            self.provider(ref)
        self.assertEqual(rejected.exception.code, "GITHUB_APP_FILE_NOT_PRIVATE")
        self.assertNotIn(str(self.key_path), str(rejected.exception.as_dict()))
        self.assertEqual(self.server.requests, [])

    def test_setup_prepares_manifests_and_links_for_known_role_slugs(self):
        names = {role: "Example " + role for role in ("leader", "test", "develop", "integrate")}
        plan = setup_github_apps(
            names=names, homepage="https://example.com", redirect_url="https://example.com/callback",
            organization="sample-organization", app_slugs={"leader": "sample-leader"},
        )
        self.assertEqual(plan["leader"]["installation_url"],
                         "https://github.com/apps/sample-leader/installations/new")
        self.assertIsNone(plan["test"]["installation_url"])
        self.assertEqual(plan["leader"]["manifest"]["default_permissions"]["checks"], "read")
        self.assertEqual(plan["integrate"]["manifest"]["default_permissions"]["actions"], "write")
        self.assertEqual(plan["integrate"]["registration_url"],
                         "https://github.com/organizations/sample-organization/settings/apps/new")
        self.assertNotIn("installation_id", str(plan))
        self.assertNotIn("private_key", str(plan))
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
