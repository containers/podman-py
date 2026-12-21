"""Unit tests for registry credential lookup from containers auth files."""

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests_mock

from podman import PodmanClient, tests
from podman.api.auth_file import find_registry_auth


def _entry(user: str, password: str) -> dict:
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"auth": token}


class FindRegistryAuthTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _write(self, name: str, content) -> str:
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return str(path)

    def _env(self, **extra):
        env = {"HOME": str(self.tmp / "home"), "XDG_RUNTIME_DIR": str(self.tmp / "run")}
        env.update(extra)
        return patch.dict(os.environ, env, clear=True)

    def test_env_var_base64_auth(self):
        path = self._write("a.json", {"auths": {"quay.io": _entry("u", "p:w")}})
        with self._env(REGISTRY_AUTH_FILE=path):
            self.assertEqual(find_registry_auth("quay.io"), {"username": "u", "password": "p:w"})

    def test_env_var_read_at_call_time(self):
        first = self._write("a.json", {"auths": {"quay.io": _entry("one", "x")}})
        second = self._write("b.json", {"auths": {"quay.io": _entry("two", "y")}})
        with self._env(REGISTRY_AUTH_FILE=first):
            self.assertEqual(find_registry_auth("quay.io")["username"], "one")
            os.environ["REGISTRY_AUTH_FILE"] = second
            self.assertEqual(find_registry_auth("quay.io")["username"], "two")

    def test_username_password_fields_and_registry_normalized(self):
        path = self._write(
            "a.json",
            {"auths": {"https://quay.io/v2": {"username": "u", "password": "p"}}},
        )
        with self._env(REGISTRY_AUTH_FILE=path):
            self.assertEqual(find_registry_auth("quay.io"), {"username": "u", "password": "p"})

    def test_identity_token(self):
        path = self._write("a.json", {"auths": {"quay.io": {"identitytoken": "tok"}}})
        with self._env(REGISTRY_AUTH_FILE=path):
            self.assertEqual(find_registry_auth("quay.io"), {"identitytoken": "tok"})

    def test_env_overrides_default_file(self):
        default = self.tmp / "run" / "containers" / "auth.json"
        self._write(str(default.relative_to(self.tmp)), {"auths": {"quay.io": _entry("d", "d")}})
        path = self._write("env.json", {"auths": {"quay.io": _entry("env", "env")}})
        with self._env(REGISTRY_AUTH_FILE=path):
            self.assertEqual(find_registry_auth("quay.io")["username"], "env")

    def test_env_file_without_registry_does_not_fall_back(self):
        default = self.tmp / "run" / "containers" / "auth.json"
        self._write(str(default.relative_to(self.tmp)), {"auths": {"quay.io": _entry("d", "d")}})
        path = self._write("env.json", {"auths": {}})
        with self._env(REGISTRY_AUTH_FILE=path):
            self.assertIsNone(find_registry_auth("quay.io"))

    def test_default_files_without_env(self):
        self._write("home/.config/containers/auth.json", {"auths": {"quay.io": _entry("h", "h")}})
        with self._env():
            self.assertEqual(find_registry_auth("quay.io")["username"], "h")
        self._write("run/containers/auth.json", {"auths": {"quay.io": _entry("x", "x")}})
        with self._env():
            self.assertEqual(find_registry_auth("quay.io")["username"], "x")

    def test_missing_file(self):
        with self._env(REGISTRY_AUTH_FILE=str(self.tmp / "nope.json")):
            self.assertIsNone(find_registry_auth("quay.io"))

    def test_malformed_files(self):
        cases = [
            "not json",
            "[]",
            {"auths": []},
            {"auths": {"quay.io": "str"}},
            {"auths": {"quay.io": {"auth": "!!!notbase64"}}},
            {"auths": {"quay.io": {"auth": base64.b64encode(b"nocolon").decode()}}},
            {"auths": {"quay.io": {}}},
        ]
        for i, content in enumerate(cases):
            with self.subTest(content=content):
                path = self._write(f"m{i}.json", content)
                with self._env(REGISTRY_AUTH_FILE=path):
                    self.assertIsNone(find_registry_auth("quay.io"))

    def test_empty_registry(self):
        with self._env():
            self.assertIsNone(find_registry_auth(""))


class ImagesUseAuthFileTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = PodmanClient(base_url=tests.BASE_SOCK)
        self.addCleanup(self.client.close)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.auth_path = Path(self._tmp.name) / "auth.json"
        self.auth_path.write_text(json.dumps({"auths": {"quay.io": _entry("fileuser", "filepw")}}))

    @staticmethod
    def _decode(header: str) -> dict:
        return json.loads(base64.urlsafe_b64decode(header))

    @requests_mock.Mocker()
    def test_push_uses_env_auth_file(self, mock):
        m = mock.post(tests.LIBPOD_URL + "/images/quay.io%2Ffedora%3Alatest/push", text="")
        with patch.dict(os.environ, {"REGISTRY_AUTH_FILE": str(self.auth_path)}):
            self.client.images.push("quay.io/fedora", "latest")
        header = m.last_request.headers["X-Registry-Auth"]
        self.assertEqual(self._decode(header), {"username": "fileuser", "password": "filepw"})

    @requests_mock.Mocker()
    def test_pull_uses_env_auth_file(self, mock):
        m = mock.post(
            tests.LIBPOD_URL + "/images/pull?reference=quay.io%2Ffedora%3Alatest",
            json={"images": ["sha256:abc"]},
        )
        mock.get(tests.LIBPOD_URL + "/images/sha256:abc/json", json={"Id": "sha256:abc"})
        with patch.dict(os.environ, {"REGISTRY_AUTH_FILE": str(self.auth_path)}):
            self.client.images.pull("quay.io/fedora", "latest")
        header = m.last_request.headers["X-Registry-Auth"]
        self.assertEqual(self._decode(header)["username"], "fileuser")

    @requests_mock.Mocker()
    def test_explicit_auth_config_wins(self, mock):
        m = mock.post(tests.LIBPOD_URL + "/images/quay.io%2Ffedora%3Alatest/push", text="")
        with patch.dict(os.environ, {"REGISTRY_AUTH_FILE": str(self.auth_path)}):
            self.client.images.push(
                "quay.io/fedora", "latest", auth_config={"username": "e", "password": "e"}
            )
        header = m.last_request.headers["X-Registry-Auth"]
        self.assertEqual(self._decode(header)["username"], "e")

    @requests_mock.Mocker()
    def test_login_credentials_win_over_auth_file(self, mock):
        m = mock.post(tests.LIBPOD_URL + "/images/quay.io%2Ffedora%3Alatest/push", text="")
        self.client.api.set_registry_auth("quay.io", {"username": "mem", "password": "mem"})
        with patch.dict(os.environ, {"REGISTRY_AUTH_FILE": str(self.auth_path)}):
            self.client.images.push("quay.io/fedora", "latest")
        header = m.last_request.headers["X-Registry-Auth"]
        self.assertEqual(self._decode(header)["username"], "mem")

    @requests_mock.Mocker()
    def test_no_credentials_sends_empty_header(self, mock):
        m = mock.post(tests.LIBPOD_URL + "/images/quay.io%2Ffedora%3Alatest/push", text="")
        env = {"HOME": self._tmp.name, "XDG_RUNTIME_DIR": self._tmp.name}
        with patch.dict(os.environ, env, clear=True):
            self.client.images.push("quay.io/fedora", "latest")
        self.assertFalse(m.last_request.headers.get("X-Registry-Auth"))


if __name__ == "__main__":
    unittest.main()
