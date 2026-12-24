"""Exercise the Windows-path guard embedded in bootstrap, without running CMD."""

import ntpath
from pathlib import Path
from types import SimpleNamespace

from django.test import SimpleTestCase


class WindowsBootstrapGuardTests(SimpleTestCase):
    def test_target_environment_guard_precedes_destructive_rebuild(self):
        script = (Path(__file__).resolve().parents[1] / "bootstrap_ttm_local.cmd").read_text()
        guard_line = next(
            line for line in script.splitlines()
            if line.startswith("%PYTHON_BOOTSTRAP% -c ") and "sys.argv[1]" in line
        )
        self.assertLess(script.index(guard_line), script.index(" -m venv "))
        between = script[script.index(guard_line) : script.index(" -m venv ")]
        self.assertIn("if errorlevel 1", between)
        self.assertIn("exit /b 1", between)
        code = guard_line.split('"', 2)[1]
        # Use the exact guard expression against mocked Windows path objects.
        # This checks lexical/case-insensitive and resolved-path comparisons,
        # including a venv's prefix when an executable resolves to a base installation.
        self.assertTrue(code.startswith("import os, sys; "))
        body = code.removeprefix("import os, sys; ")
        target = r"C:\Work\Project\.venv"
        alias = r"D:\Linked\Project\.venv"
        aliases = {
            ntpath.normcase(alias): target,
            ntpath.normcase(alias + r"\Scripts\python.exe"): target + r"\Scripts\python.exe",
        }
        path = SimpleNamespace(
            normcase=ntpath.normcase,
            abspath=ntpath.abspath,
            realpath=lambda value: aliases.get(ntpath.normcase(value), ntpath.abspath(value)),
        )
        simulated_os = SimpleNamespace(path=path, sep="\\")

        def simulated_exit(status):
            raise SystemExit(status)

        for executable, prefix, expected in (
            (r"c:\WORK\PROJECT\.VENV\Scripts\python.exe", r"C:\Python313", 1),
            (r"C:\Python313\python.exe", r"c:\work\PROJECT\.VENV", 1),
            (alias + r"\Scripts\python.exe", r"C:\Python313", 1),
            (r"C:\Work\Project\.venv-other\Scripts\python.exe",
             r"C:\Work\Project\.venv-other", 0),
            (r"D:\Python313\python.exe", r"D:\Python313", 0),
        ):
            with self.subTest(executable=executable, prefix=prefix):
                simulated_sys = SimpleNamespace(
                    executable=executable, prefix=prefix, argv=["-c", target], exit=simulated_exit
                )
                with self.assertRaises(SystemExit) as exc:
                    exec(body, {"os": simulated_os, "sys": simulated_sys})
                self.assertEqual(exc.exception.code, expected)
