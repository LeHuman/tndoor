"""Tests for shared utility helpers."""

from __future__ import annotations

import unittest

from my2n_door.util import ci_get, normalize_base_url


class CiGetTests(unittest.TestCase):
    """Case-insensitive dictionary lookup."""

    def test_exact_and_case_insensitive(self) -> None:
        data = {"Credentials": {"ID": 7, "Password": "pw"}}
        self.assertEqual(ci_get(data, "credentials"), {"ID": 7, "Password": "pw"})
        self.assertEqual(ci_get(ci_get(data, "CREDENTIALS"), "id"), 7)
        self.assertEqual(ci_get(ci_get(data, "CREDENTIALS"), "password"), "pw")

    def test_alias_order_and_missing(self) -> None:
        self.assertEqual(ci_get({"name": "a", "title": "b"}, "title", "name"), "b")
        self.assertIsNone(ci_get({"other": 1}, "name"))
        self.assertIsNone(ci_get([], "name"))


class NormalizeBaseUrlTests(unittest.TestCase):
    """Base URL normalization mirrors the Android app's normalizer."""

    def test_defaults_and_schemes(self) -> None:
        self.assertEqual(normalize_base_url(None), "https://my2n.com/")
        self.assertEqual(normalize_base_url(""), "https://my2n.com/")
        self.assertEqual(normalize_base_url("http://my2n.com"), "https://my2n.com/")
        self.assertEqual(normalize_base_url("https://my2n.com"), "https://my2n.com/")
        self.assertEqual(normalize_base_url("my2n.com"), "https://my2n.com/")

    def test_paths_and_case_sensitivity(self) -> None:
        self.assertEqual(normalize_base_url("https://x.test/api"), "https://x.test/api/")
        self.assertEqual(normalize_base_url("https://x.test/middleware/api/hipmo/"), "https://x.test/")
        self.assertEqual(
            normalize_base_url("http://x.test/middleware/api/hipmc/v1/"), "https://x.test/"
        )
        self.assertEqual(normalize_base_url("HTTP://x.test"), "https://HTTP://x.test/")
        self.assertEqual(normalize_base_url("HTTPS://x.test"), "https://HTTPS://x.test/")
        self.assertEqual(normalize_base_url("http://x/http://y"), "https://x/http://y/")


if __name__ == "__main__":
    unittest.main()
