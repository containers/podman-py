import io
import json
import unittest

import requests

from collections.abc import Iterable
from unittest.mock import patch

import pytest
import requests_mock

from podman import PodmanClient, api, tests
from podman.domain.images import Image
from podman.domain.images_build import BuildMixin
from podman.errors import BuildError, DockerException

good_image_id = "032b8b2855fc"
good_stream = [
    {"stream": " ---\u003e a9eb17255234"},
    {"stream": "Step 1 : VOLUME /data"},
    {"stream": " ---\u003e Running in abdc1e6896c6"},
    {"stream": " ---\u003e 713bca62012e"},
    {"stream": "Removing intermediate container abdc1e6896c6"},
    {"stream": "Step 2 : CMD [\"/bin/sh\"]"},
    {"stream": " ---\u003e Running in dba30f2a1a7e"},
    {"stream": " ---\u003e 032b8b2855fc"},
    {"stream": "Removing intermediate container dba30f2a1a7e"},
    {"stream": f"{good_image_id}\n"},
]


class TestBuildCase(unittest.TestCase):
    """Test ImagesManager build().

    Note:
        Mock responses need to be coded for libpod returns.  The python bindings are responsible
            for mapping to compatible output.
    """

    def setUp(self) -> None:
        super().setUp()

        self.client = PodmanClient(base_url=tests.BASE_SOCK)

    def tearDown(self) -> None:
        super().tearDown()

        self.client.close()

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build(self, mock_prepare_containerfile, mock_create_tar):
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = good_stream
        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.JSONEncoder().encode(entry))
            buffer.write("\n")

        with requests_mock.Mocker() as mock:
            mock.post(
                tests.LIBPOD_URL + "/build"
                "?t=latest"
                "&buildargs=%7B%22BUILD_DATE%22%3A+%22January+1%2C+1970%22%7D"
                "&cpuperiod=10"
                "&extrahosts=%5B%22database%3A127.0.0.1%22%5D"
                "&labels=%7B%22Unittest%22%3A+%22true%22%7D"
                "&manifest=example%3Av1.2.3"
                "&secrets=%5B%22id%3Dexample%2Csrc%3Dpodman-build-secret123%22%5D"
                "&ssh=%5B%22default%22%5D",
                text=buffer.getvalue(),
            )
            mock.get(
                tests.LIBPOD_URL + f"/images/{good_image_id}/json",
                json={
                    "Id": good_image_id,
                    "ParentId": "",
                    "RepoTags": ["fedora:latest", "fedora:33", "<none>:<none>"],
                    "RepoDigests": [
                        "fedora@sha256:9598a10fa72b402db876ccd4b3d240a4061c7d1e442745f1896ba37e1bf38664"
                    ],
                    "Created": 1614033320,
                    "Size": 23855104,
                    "VirtualSize": 23855104,
                    "SharedSize": 0,
                    "Labels": {},
                    "Containers": 2,
                },
            )

            image, logs = self.client.images.build(
                path="/tmp/context_dir",
                tag="latest",
                buildargs={
                    "BUILD_DATE": "January 1, 1970",
                },
                container_limits={
                    "cpuperiod": 10,
                },
                extra_hosts={"database": "127.0.0.1"},
                labels={"Unittest": "true"},
                manifest="example:v1.2.3",
                secrets=["id=example,src=podman-build-secret123"],
                ssh=["default"],
            )
            self.assertIsInstance(image, Image)
            self.assertEqual(image.id, good_image_id)
            self.assertIsInstance(logs, Iterable)

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build_with_envs(self, mock_prepare_containerfile, mock_create_tar):
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = good_stream
        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.JSONEncoder().encode(entry))
            buffer.write("\n")

        with requests_mock.Mocker() as mock:
            mock.post(
                tests.LIBPOD_URL + "/build"
                "?t=latest"
                "&setenv=FOO%3Dbar"
                "&setenv=BAZ%3Dqux"
                "&unsetenv=REMOVED",
                text=buffer.getvalue(),
            )
            mock.get(
                tests.LIBPOD_URL + f"/images/{good_image_id}/json",
                json={
                    "Id": good_image_id,
                    "ParentId": "",
                    "RepoTags": ["fedora:latest"],
                    "RepoDigests": [],
                    "Created": 1614033320,
                    "Size": 23855104,
                    "VirtualSize": 23855104,
                    "SharedSize": 0,
                    "Labels": {},
                    "Containers": 0,
                },
            )

            image, logs = self.client.images.build(
                path="/tmp/context_dir",
                tag="latest",
                envs=["FOO=bar", "BAZ=qux"],
                unsetenvs=["REMOVED"],
            )
            self.assertIsInstance(image, Image)
            self.assertEqual(image.id, good_image_id)
            self.assertIsInstance(logs, Iterable)

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build_logged_error(self, mock_prepare_containerfile, mock_create_tar):
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = [
            {"error": "We do not need any stinking badges."},
        ]

        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.JSONEncoder().encode(entry))
            buffer.write("\n")

        with requests_mock.Mocker() as mock:
            mock.post(
                tests.LIBPOD_URL + "/build",
                text=buffer.getvalue(),
            )

            with self.assertRaises(BuildError) as e:
                self.client.images.build(path="/tmp/context_dir")
            self.assertEqual(e.exception.msg, "We do not need any stinking badges.")

    @requests_mock.Mocker()
    def test_build_no_context(self, mock):
        mock.post(tests.LIBPOD_URL + "/build")
        with self.assertRaises(TypeError):
            self.client.images.build()

    @requests_mock.Mocker()
    def test_build_encoding(self, mock):
        mock.post(tests.LIBPOD_URL + "/build")
        with self.assertRaises(DockerException):
            self.client.images.build(path="/root", gzip=True, encoding="utf-8")

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build_defaults(self, mock_prepare_containerfile, mock_create_tar):
        """Check the defaults used by images.build"""
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = good_stream
        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.dumps(entry))
            buffer.write("\n")

        with requests_mock.Mocker() as mock:
            query = "?outputformat=" + (
                requests.utils.quote("application/vnd.oci.image.manifest.v1+json", safe='')
                + "&layers=True"
            )
            mock.post(
                tests.LIBPOD_URL + "/build" + query,
                text=buffer.getvalue(),
            )
            mock.get(
                tests.LIBPOD_URL + f"/images/{good_image_id}/json",
                json={
                    "Id": "unittest",
                },
            )
            img, _ = self.client.images.build(path="/tmp/context_dir")
        assert img.id == "unittest"

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build_with_registry_auth(self, mock_prepare_containerfile, mock_create_tar):
        """Test that build passes X-Registry-Config header when credentials are stored."""
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = good_stream
        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.dumps(entry))
            buffer.write("\n")

        # Set up registry credentials
        auth_config = {
            "username": "testuser",
            "password": "testpass",
        }
        self.client.api.set_registry_auth("https://quay.io/v2", auth_config)

        with requests_mock.Mocker() as mock:

            def custom_matcher(request):
                # Verify X-Registry-Config header is present
                self.assertIn("X-Registry-Config", request.headers)
                # Verify it's not empty
                self.assertTrue(request.headers["X-Registry-Config"])
                return True

            mock.post(
                tests.LIBPOD_URL + "/build",
                additional_matcher=custom_matcher,
                text=buffer.getvalue(),
            )
            mock.get(
                tests.LIBPOD_URL + f"/images/{good_image_id}/json",
                json={
                    "Id": good_image_id,
                },
            )

            img, _ = self.client.images.build(path="/tmp/context_dir")
            assert img.id == good_image_id

    @patch.object(api, "create_tar")
    @patch.object(api, "prepare_containerfile")
    def test_build_without_registry_auth(self, mock_prepare_containerfile, mock_create_tar):
        """Test that build doesn't send X-Registry-Config header when no credentials are stored."""
        mock_prepare_containerfile.return_value = "Containerfile"
        mock_create_tar.return_value = b"This is a mocked tarball."

        stream = good_stream
        buffer = io.StringIO()
        for entry in stream:
            buffer.write(json.dumps(entry))
            buffer.write("\n")

        # Ensure no credentials are stored
        self.client.api.clear_registry_auth()

        with requests_mock.Mocker() as mock:

            def custom_matcher(request):
                # Verify X-Registry-Config header is NOT present
                self.assertNotIn("X-Registry-Config", request.headers)
                return True

            mock.post(
                tests.LIBPOD_URL + "/build",
                additional_matcher=custom_matcher,
                text=buffer.getvalue(),
            )
            mock.get(
                tests.LIBPOD_URL + f"/images/{good_image_id}/json",
                json={
                    "Id": good_image_id,
                },
            )

            img, _ = self.client.images.build(path="/tmp/context_dir")
            assert img.id == good_image_id


class TestRenderParamsCase(unittest.TestCase):
    """Test BuildMixin._render_params() parameter mapping."""

    def test_envs_mapped_to_setenv(self):
        """Verify envs kwarg maps to the setenv API query parameter."""
        params = BuildMixin._render_params(
            {
                "path": "/tmp/context_dir",
                "envs": ["FOO=bar", "BAZ=qux"],
            }
        )
        self.assertEqual(params["setenv"], ["FOO=bar", "BAZ=qux"])

    def test_unsetenvs_mapped_to_unsetenv(self):
        """Verify unsetenvs kwarg maps to the unsetenv API query parameter."""
        params = BuildMixin._render_params(
            {
                "path": "/tmp/context_dir",
                "unsetenvs": ["FOO", "BAR"],
            }
        )
        self.assertEqual(params["unsetenv"], ["FOO", "BAR"])

    def test_envs_not_present_when_omitted(self):
        """Verify setenv is not in params when envs kwarg is not provided."""
        params = BuildMixin._render_params(
            {
                "path": "/tmp/context_dir",
            }
        )
        self.assertNotIn("setenv", params)
        self.assertNotIn("unsetenv", params)

    def test_extra_hosts_not_present_when_omitted(self):
        """Verify extrahosts is not in params when extra_hosts kwarg is not provided."""
        params = BuildMixin._render_params({"path": "/tmp/context_dir"})
        self.assertNotIn("extrahosts", params)


@pytest.mark.parametrize(
    ("extra_hosts", "expected"),
    [
        pytest.param({"database": "127.0.0.1"}, ["database:127.0.0.1"], id="single-host"),
        pytest.param(
            {"database": "127.0.0.1", "cache": "10.0.0.2"},
            ["database:127.0.0.1", "cache:10.0.0.2"],
            id="multiple-hosts",
        ),
        pytest.param({"database": "2001:db8::1"}, ["database:2001:db8::1"], id="ipv6"),
        pytest.param({}, [], id="empty-dict"),
        pytest.param(
            ["database:127.0.0.1", "cache:2001:db8::1"],
            ["database:127.0.0.1", "cache:2001:db8::1"],
            id="preformatted-list",
        ),
        pytest.param([], [], id="empty-list"),
    ],
)
def test_extra_hosts_rendered_as_json_array(extra_hosts, expected):
    """Verify extra_hosts is sent as a JSON array of "hostname:IP" strings."""
    params = BuildMixin._render_params({"path": "/tmp/context_dir", "extra_hosts": extra_hosts})
    assert json.loads(params["extrahosts"]) == expected


if __name__ == '__main__':
    unittest.main()
