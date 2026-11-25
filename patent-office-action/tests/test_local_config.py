"""Credential fallback tests: temporary fake values only, no network."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import patent_api as api


class LocalConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.json"
        self.config_patch = patch.object(api, "LOCAL_CONFIG", self.path)
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.env_patch = patch.dict(os.environ, {}, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def put(self, obj):
        self.path.write_text(json.dumps(obj), encoding="utf-8")

    def test_file_key_used_without_env(self):
        self.put({"api_key": " FAKE_LOCAL_TEST_KEY "})
        self.assertEqual(api.get_api_key(), "FAKE_LOCAL_TEST_KEY")

    def test_env_takes_precedence(self):
        self.put({"api_key": "FAKE_LOCAL_TEST_KEY"})
        os.environ[api.ENV_KEY] = " FAKE_ENV_TEST_KEY "
        self.assertEqual(api.get_api_key(), "FAKE_ENV_TEST_KEY")

    def test_blank_env_falls_back(self):
        self.put({"api_key": "FAKE_LOCAL_TEST_KEY"})
        os.environ[api.ENV_KEY] = "   "
        self.assertEqual(api.get_api_key(), "FAKE_LOCAL_TEST_KEY")

    def test_env_does_not_read_bad_config(self):
        self.path.write_text("INVALID", encoding="utf-8")
        os.environ[api.ENV_KEY] = "FAKE_ENV_TEST_KEY"
        self.assertEqual(api.get_api_key(), "FAKE_ENV_TEST_KEY")

    def test_missing_sources_fail_before_network(self):
        with patch.object(api, "_import_requests") as loader:
            with self.assertRaises(api.ConfigError):
                api._request("GET", "/x")
            loader.assert_not_called()

    def test_invalid_json_is_redacted(self):
        self.path.write_text('FAKE_SECRET_BAD_JSON', encoding="utf-8")
        with self.assertRaises(api.ConfigError) as caught:
            api.get_api_key()
        self.assertNotIn("FAKE_SECRET_BAD_JSON", str(caught.exception))

    def test_invalid_key_types(self):
        for value in (None, 123, [], {}, "", "   "):
            with self.subTest(value=value):
                self.put({"api_key": value})
                with self.assertRaises(api.ConfigError):
                    api.get_api_key()

    def test_config_must_be_object(self):
        self.put(["FAKE_TEST_KEY"])
        with self.assertRaises(api.ConfigError):
            api.get_api_key()

    def test_base_url_cannot_change_api_host(self):
        self.put({"api_key": "FAKE_LOCAL_TEST_KEY", "base_url": "https://example.invalid"})
        self.assertEqual(api.get_api_key(), "FAKE_LOCAL_TEST_KEY")
        self.assertEqual(api.API_BASE, "https://connect.zhihuiya.com")

    def test_unicode_error_is_config_error(self):
        self.path.write_bytes(b"\xff\xfe")
        with self.assertRaises(api.ConfigError):
            api.get_api_key()


if __name__ == "__main__":
    unittest.main()
