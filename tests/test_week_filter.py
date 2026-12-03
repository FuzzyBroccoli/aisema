from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from session_manager.config import Config, DEFAULTS, load_config
from session_manager.model import SessionEntry, parse_line
from session_manager.storage import SessionDocument
from session_manager.tui import SessionApp
from session_manager.week_filter import timestamp_in_week, week_bounds


class WeekFilterTests(unittest.TestCase):
    def test_week_bounds_respect_first_day_and_week_count(self) -> None:
        current = date(2026, 3, 11)  # Wednesday

        self.assertEqual(
            week_bounds("monday", 1, current),
            (date(2026, 3, 9), current),
        )
        self.assertEqual(
            week_bounds("sunday", 2, current),
            (date(2026, 3, 1), current),
        )
        self.assertIsNone(week_bounds("monday", 0, current))

    def test_timestamp_filter_includes_boundaries_and_excludes_old_sessions(self) -> None:
        current = date(2026, 3, 11)

        def timestamp(day: date) -> int:
            return int(datetime.combine(day, datetime.min.time()).timestamp() * 1_000_000_000)

        self.assertTrue(timestamp_in_week(timestamp(date(2026, 3, 9)), "monday", 1, current))
        self.assertTrue(timestamp_in_week(timestamp(current), "monday", 1, current))
        self.assertFalse(timestamp_in_week(timestamp(date(2026, 3, 8)), "monday", 1, current))
        self.assertFalse(timestamp_in_week(0, "monday", 1, current))

    def test_config_normalizes_week_settings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            path.write_text("first_day_of_week=SUNDAY\nweek_limit=3\n", encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.first_day_of_week, "sunday")
            self.assertEqual(config.week_limit, 3)

            path.write_text("first_day_of_week=holiday\nweek_limit=-1\n", encoding="utf-8")
            config = load_config(path)
            self.assertEqual(config.first_day_of_week, "monday")
            self.assertEqual(config.week_limit, 0)

    def test_week_discovery_is_cached_until_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            document = SessionDocument(path, [], True)
            timestamp = int(
                datetime.combine(date.today(), datetime.min.time()).timestamp()
                * 1_000_000_000
            )
            item = parse_line("omp --resume cached Cached session", 1)
            assert item is not None
            item.last_used_ns = timestamp
            app = object.__new__(SessionApp)
            app.document = document
            app.config = Config(DEFAULTS, path)
            app.week_limit = 1
            app.discovery_cache = None
            with patch("session_manager.tui.discover_recent", return_value=[item]) as discover:
                with patch("session_manager.tui.available_harnesses", return_value=("omp",)):
                    app._ensure_week_data()
                    app._ensure_week_data()

        discover.assert_called_once_with("all", runners=("omp",))
        self.assertEqual(len(document.entries), 1)

    def test_week_filter_applies_to_inactive_new_sessions(self) -> None:
        def timestamp(day: date) -> int:
            return int(datetime.combine(day, datetime.min.time()).timestamp() * 1_000_000_000)

        current = SessionEntry(
            raw="omp --resume id Current",
            command="omp --resume id",
            separator=" ",
            description="Current",
            line_number=1,
            source="discovered",
            last_used_ns=timestamp(date.today()),
        )
        old = SessionEntry(
            raw="omp --resume old Old",
            command="omp --resume old",
            separator=" ",
            description="Old",
            line_number=2,
            source="discovered",
            last_used_ns=timestamp(date.today() - timedelta(days=14)),
        )
        app = object.__new__(SessionApp)
        app.week_limit = 1
        app.week_include_new = True
        app.config = Config(DEFAULTS, Path("config"))

        self.assertTrue(app._week_visible(current))
        self.assertFalse(app._week_visible(old))
        app.week_include_new = False
        self.assertFalse(app._week_visible(current))
        current.active = True
        old.active = True
        self.assertTrue(app._week_visible(current))
        self.assertTrue(app._week_visible(old))

    def test_rebuild_selects_new_session_in_current_week(self) -> None:
        entry = SessionEntry(
            raw="omp New session",
            command="omp",
            separator=" ",
            description="New session",
            line_number=0,
            source="temporary",
            last_used_ns=time.time_ns(),
        )
        app = object.__new__(SessionApp)
        app.document = SessionDocument(Path("sessions"), [], True)
        app.document.add_temporary(entry)
        app.config = Config(DEFAULTS, Path("config"))
        app.week_limit = 1
        app.week_include_new = False
        app.query = ""
        app.visible = []
        app.selected = 0
        app.scroll_top = 0
        app.throwaway_visible = set()
        app.first_sort_mode = "status"
        app.sort_mode = "date"
        app.sort_descending = False
        app.stdscr = type("Window", (), {"getmaxyx": lambda self: (24, 80)})()
        app.rebuild(entry)

        self.assertEqual(app.visible, [entry])
        self.assertEqual(app.selected, 0)

    def test_shortcut_sets_week_limit(self) -> None:
        entry = SessionEntry(
            raw="omp --resume id Session",
            command="omp --resume id",
            separator=" ",
            description="Session",
            line_number=1,
        )
        app = object.__new__(SessionApp)
        app.week_limit = 0
        app.week_include_new = True
        app.discovery_cache = []
        app.config = Config(DEFAULTS, Path("config"))
        app.visible = [entry]
        app.selected = 0
        app._ensure_week_data = lambda: None
        app.rebuild = lambda selected=None: None
        app._set_message = lambda message: setattr(app, "message", message)

        app._set_week_limit(4)

        self.assertEqual(app.week_limit, 4)
        self.assertEqual(app.message, "showing 4 weeks (N sessions hidden)")
        self.assertFalse(app.week_include_new)
        app._set_week_limit(4)
        self.assertTrue(app.week_include_new)
        self.assertEqual(app.message, "showing 4 weeks")
        app._set_week_limit(0)
        self.assertEqual(app.week_limit, 0)
        self.assertTrue(app.week_include_new)
        self.assertEqual(app.message, "showing 0 weeks")


if __name__ == "__main__":
    unittest.main()
