"""Exercise production startup in fresh subprocesses with isolated settings."""

import base64
import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase


class SettingsStartupTests(SimpleTestCase):
    # Test-only fixtures. Never print the configured key from the subprocess.
    strong = "test-only-asdfghjkl1234567890ABCDEFGHIJKLMNOPQRSTUVWXYZ!@#"
    render_key = base64.b64encode(bytes(range(32))).decode("ascii")
    script = """
import os
from unittest.mock import patch
# Ignore any local .env; only the test's explicit environment is relevant.
with patch("dotenv.load_dotenv"):
    from team_task_manager import settings
expected = os.environ.get("DJANGO_SECRET_KEY", os.environ.get("SECRET_KEY"))
default_debug = "True" if "RENDER" not in os.environ else "False"
assert settings.DEBUG == (os.environ.get("DEBUG", default_debug) == "True")
if expected:
    assert settings.SECRET_KEY == expected
else:
    assert settings.DEBUG and settings.SECRET_KEY.startswith("django-insecure-")
"""

    def run_settings(self, **values):
        env = os.environ.copy()
        for name in (
            "DJANGO_SECRET_KEY", "SECRET_KEY", "DEBUG", "RENDER", "RENDER_EXTERNAL_HOSTNAME",
            "DATABASE_URL", "SENTRY_DSN",
        ):
            env.pop(name, None)
        env.update(values)
        return subprocess.run(
            [sys.executable, "-c", self.script],
            env=env,
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=30,
        )

    def assert_rejected(self, **values):
        result = self.run_settings(**values)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Configure a strong DJANGO_SECRET_KEY", result.stderr)
        for name in ("DJANGO_SECRET_KEY", "SECRET_KEY"):
            if values.get(name):
                self.assertNotIn(values[name], result.stdout + result.stderr)

    def assert_accepted(self, **values):
        result = self.run_settings(**values)
        self.assertEqual(result.returncode, 0, "settings startup unexpectedly failed")

    def test_production_rejects_missing_empty_and_weak_keys(self):
        for key in (
            None, "", "change-me", "short", "a" * 60, "django-insecure-" + self.strong,
            "CHANGE-ME" * 8, "dev-only-" + self.strong, "replace-me-" + self.strong,
            " " + self.strong, self.strong + " ",
        ):
            with self.subTest(case="missing" if key is None else len(key)):
                supplied = {} if key is None else {"DJANGO_SECRET_KEY": key}
                self.assert_rejected(DEBUG="False", **supplied)
        self.assert_rejected(DEBUG="False", DJANGO_SECRET_KEY="", SECRET_KEY=self.strong)

    def test_production_accepts_explicit_key_and_preserves_precedence(self):
        self.assert_accepted(DEBUG="False", DJANGO_SECRET_KEY=self.strong, SECRET_KEY="ignored")
        self.assert_accepted(DEBUG="False", SECRET_KEY=self.strong)

    def test_render_generated_256_bit_key_without_rotation(self):
        self.assertEqual(len(self.render_key), 44)
        self.assert_accepted(RENDER="true", DJANGO_SECRET_KEY=self.render_key)
        self.assert_accepted(RENDER="true", SECRET_KEY=self.render_key)
        self.assert_rejected(DEBUG="False", DJANGO_SECRET_KEY=self.render_key)
        self.assert_rejected(RENDER="true")
        self.assert_rejected(RENDER="true", DJANGO_SECRET_KEY="x" * 44)
        self.assert_rejected(RENDER="true", DJANGO_SECRET_KEY="!" * 44)
        self.assert_rejected(RENDER="true", DJANGO_SECRET_KEY=self.render_key[:-1] + "A")
        self.assert_rejected(RENDER="true", DJANGO_SECRET_KEY=self.render_key[:-2] + "9=")
        low_diversity = base64.b64encode(b"\x01" * 32).decode("ascii")
        self.assert_rejected(RENDER="true", DJANGO_SECRET_KEY=low_diversity)

    def test_development_can_use_fallback_and_local_example(self):
        self.assert_accepted(DEBUG="True")
        self.assert_accepted(DEBUG="True", DJANGO_SECRET_KEY="")
        self.assert_accepted(DEBUG="True", DJANGO_SECRET_KEY="change-me")
