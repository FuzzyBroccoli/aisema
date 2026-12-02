from __future__ import annotations

from pathlib import Path
import unittest
from session_manager.config import Config, DEFAULTS
from session_manager.model import SessionEntry, parse_line
from session_manager.tui import SessionApp, _sort_entries


class WaitingMarkerTests(unittest.TestCase):
    def entry(self, description: str) -> SessionEntry:
        entry = parse_line(f"omp --resume id {description}", 1)
        assert entry is not None
        return entry

    def test_waiting_replaces_done_or_throwaway_and_is_removed_when_added(self) -> None:
        entry = self.entry("Session")
        entry.toggle_waiting()
        self.assertEqual(entry.description, "Session Waiting.")
        self.assertTrue(entry.waiting)

        entry.toggle_done()
        self.assertEqual(entry.description, "Session Done.")
        self.assertFalse(entry.waiting)

        entry.toggle_waiting()
        entry.toggle_throwaway()
        self.assertEqual(entry.description, "Session Throwaway.")
        self.assertFalse(entry.waiting)

        entry.toggle_waiting()
        entry.toggle_waiting()
        self.assertEqual(entry.description, "Session")

    def test_waiting_rows_sort_above_done_rows(self) -> None:
        entries = [
            self.entry("Done Done."),
            self.entry("Waiting Waiting."),
            self.entry("Normal"),
            self.entry("Throwaway Throwaway."),
        ]

        ordered = _sort_entries(entries, "status", False)

        self.assertEqual(
            [entry.description for entry in ordered],
            ["Normal", "Waiting Waiting.", "Done Done.", "Throwaway Throwaway."],
        )

    def test_tui_waiting_toggle_saves_and_rebuilds(self) -> None:
        entry = self.entry("Session Done.")
        app = object.__new__(SessionApp)
        app.visible = [entry]
        app.selected = 0
        app.message = ""
        app._save = lambda entry, **kwargs: True
        app._set_message = lambda message, error=False: setattr(app, "message", message)

        app._toggle_waiting()

        self.assertEqual(entry.description, "Session Waiting.")
        self.assertEqual(app.message, "waiting marker toggled")

    def test_waiting_color_default_is_yellow(self) -> None:
        self.assertEqual(DEFAULTS["color_description_waiting"], "yellow")
        self.assertEqual(Config(DEFAULTS, Path("config")).get("color_description_waiting"), "yellow")


if __name__ == "__main__":
    unittest.main()
