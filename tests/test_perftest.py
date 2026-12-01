from __future__ import annotations

from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from session_manager.perftest import _Measurement, run_perftest


class PerformanceTestTests(unittest.TestCase):
    def test_measurement_notice_only_appears_after_limit(self) -> None:
        within = _Measurement("operation", 0.250, 0.500, "items=1")
        exceeded = _Measurement("operation", 0.750, 0.500, "items=1")

        self.assertNotIn("NOTICE", within.render())
        self.assertIn("NOTICE: limit breached", exceeded.render())

    def test_report_contains_detailed_measurements(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            session_file = Path(directory) / "sessions.txt"
            session_file.write_text("", encoding="utf-8")
            runner = SimpleNamespace(discover=lambda: [object()])
            registry = SimpleNamespace(get=lambda name: runner)
            discovered = [SimpleNamespace(active=False)]
            with patch("session_manager.perftest.get_registry", return_value=registry):
                with patch("session_manager.perftest.discover_recent", return_value=discovered):
                    with patch("session_manager.perftest.process.refresh_active"):
                        with patch("session_manager.perftest.refresh_last_used"):
                            report = run_perftest(session_file, ("fake",))

        self.assertIn("load session document:", report)
        self.assertIn("fake discovery:", report)
        self.assertIn("global discovery:", report)
        self.assertIn("global discovery (repeat):", report)
        self.assertIn("active-session refresh:", report)
        self.assertIn("last-used refresh:", report)
        self.assertNotIn("NOTICE: limit breached", report)

    def test_cli_perftest_without_file_does_not_start_tui(self) -> None:
        import session_manager.__main__ as main_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_file = root / "sessions.txt"
            config_file = root / "config"
            session_file.write_text("", encoding="utf-8")
            with patch.object(main_module, "available_harnesses", return_value=()):
                with patch.object(main_module, "run_perftest", return_value="report\n"):
                    with patch.object(main_module, "run_tui") as run_tui:
                        with patch.object(
                            sys,
                            "argv",
                            [
                                "aisema",
                                "--file",
                                str(session_file),
                                "--config",
                                str(config_file),
                                "--perftest",
                            ],
                        ):
                            output = io.StringIO()
                            with redirect_stdout(output):
                                main_module.main()

        self.assertEqual(output.getvalue(), "report\n")
        run_tui.assert_not_called()

    def test_cli_perftest_file_saves_report_and_starts_tui(self) -> None:
        import session_manager.__main__ as main_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_file = root / "sessions.txt"
            config_file = root / "config"
            report_file = root / "performance.txt"
            session_file.write_text("", encoding="utf-8")
            with patch.object(main_module, "available_harnesses", return_value=()):
                with patch.object(main_module, "run_perftest", return_value="report\n"):
                    with patch.object(main_module, "discover_recent", return_value=[]):
                        with patch.object(main_module.process, "refresh_active"):
                            with patch.object(main_module, "run_tui") as run_tui:
                                with patch.object(
                                    sys,
                                    "argv",
                                    [
                                        "aisema",
                                        "--file",
                                        str(session_file),
                                        "--config",
                                        str(config_file),
                                        "--perftest",
                                        str(report_file),
                                    ],
                                ):
                                    output = io.StringIO()
                                    with redirect_stdout(output):
                                        main_module.main()

            self.assertEqual(report_file.read_text(encoding="utf-8"), "report\n")

        self.assertEqual(output.getvalue(), "report\n")
        run_tui.assert_called_once()


if __name__ == "__main__":
    unittest.main()
