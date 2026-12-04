import unittest

import requests_mock

from podman import PodmanClient, tests
from podman.domain.secrets import SecretsManager
from podman.errors import APIError


class SecretsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()

        self.client = PodmanClient(base_url=tests.BASE_SOCK)

    def tearDown(self) -> None:
        super().tearDown()

        self.client.close()

    def test_podmanclient(self):
        manager = self.client.secrets
        self.assertIsInstance(manager, SecretsManager)

    def test_create_options(self):
        cases = (
            ({}, ""),
            ({"ignore": False, "replace": False}, ""),
            ({"ignore": True}, "&ignore=True"),
            ({"replace": True}, "&replace=True"),
        )
        for options, query in cases:
            with self.subTest(options=options), requests_mock.Mocker() as mock:
                create = mock.post(
                    f"{tests.LIBPOD_URL}/secrets/create?name=example&driver=file{query}",
                    complete_qs=True,
                    status_code=201,
                    json={"ID": "secret-id"},
                )
                mock.get(
                    f"{tests.LIBPOD_URL}/secrets/secret-id/json",
                    json={"ID": "secret-id", "Spec": {"Name": "example"}},
                )

                secret = self.client.secrets.create("example", b"payload", None, "file", **options)

                self.assertEqual(secret.id, "secret-id")
                self.assertEqual(secret.name, "example")
                self.assertEqual(create.last_request.body, b"payload")

    @requests_mock.Mocker()
    def test_create_rejects_conflicting_options(self, mock):
        with self.assertRaisesRegex(ValueError, "mutually exclusive"):
            self.client.secrets.create("example", b"payload", ignore=True, replace=True)
        self.assertFalse(mock.called)

    @requests_mock.Mocker()
    def test_create_propagates_duplicate_error(self, mock):
        mock.post(
            f"{tests.LIBPOD_URL}/secrets/create?name=example",
            complete_qs=True,
            status_code=500,
            json={"cause": "secret name in use", "message": "secret name in use"},
        )
        with self.assertRaisesRegex(APIError, "secret name in use"):
            self.client.secrets.create("example", b"payload")
        self.assertEqual(mock.call_count, 1)


if __name__ == '__main__':
    unittest.main()
