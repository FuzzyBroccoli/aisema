import curses
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from session_manager.config import Config, DEFAULTS, load_config
from session_manager.config_editor import ConfigEditor
from session_manager.discovery import discover_recent
from session_manager.runner_helpers import generic_json_session
from session_manager.runner_registry import load_registry
from session_manager.runners.copilot import RUNNER as COPILOT_RUNNER
from session_manager.runners.codex import RUNNER as CODEX_RUNNER
from session_manager.runners.cursor_agent import RUNNER as CURSOR_RUNNER, clean_prompt
from session_manager.model import SessionEntry, parse_line
from session_manager.process import ProcessMatch, _read_start_time_ns, find_process, iter_processes, refresh_active
from session_manager.runner_api import DiscoveredSession
from session_manager.storage import load_document
from session_manager import tmux
from session_manager.tui import (
    SessionApp,
    _color_value,
    _inspection_query_index,
    _read_line,
    _sort_entries,
    _start_directory,
    _status_marker,
    _word_left,
    _word_right,
    run_tui,
)



class SessionManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        plugin_dir = self.enterContext(tempfile.TemporaryDirectory())
        registry = load_registry(plugin_dir=Path(plugin_dir))
        self.enterContext(patch("session_manager.runner_registry._registry", registry))

    def test_tui_startup_reaches_main_screen(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.drawn_text: list[str] = []

            def keypad(self, enabled: bool) -> None:
                pass

            def timeout(self, milliseconds: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def erase(self) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                self.drawn_text.append(text[:width])

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return ord("q")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text("omp --resume startup-id Startup session\n", encoding="utf-8")
            screen = Screen()
            document = load_document(path)
            config = Config(DEFAULTS, path)
            with patch("session_manager.tui.curses.wrapper", lambda callback: callback(screen)):
                with patch("session_manager.tui.process.refresh_active"):
                    run_tui(document, config)
        self.assertTrue(any(text.startswith(" sessions: ") for text in screen.drawn_text))
    def test_m_opens_query_popup_repeated_m_moves_down_and_closes(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.keys = iter([ord("m"), ord("q")])

            def keypad(self, enabled: bool) -> None:
                pass

            def timeout(self, milliseconds: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def erase(self) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                pass

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return next(self.keys)

        class Popup(Screen):
            def __init__(self) -> None:
                super().__init__()
                self.keys = iter([ord("m"), ord("m"), ord("m"), ord("m"), ord("m")])
                self.drawn: list[str] = []

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                self.drawn.append(text[:width])

            def box(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            document = load_document(path)
            entry = parse_line("omp --resume inspect Inspect this session", 1)
            assert entry is not None
            entry.inspection_items = [
                (1, "query", "First question"),
                (2, "recap", "Middle recap"),
                (3, "recap", "Latest recap"),
                (4, "child", "advisor"),
            ]
            document.lines.append(entry)
            screen = Screen()
            popup = Popup()
            with patch("session_manager.tui.curses.wrapper", lambda callback: callback(screen)):
                with patch("session_manager.tui.curses.newwin", return_value=popup):
                    with patch("session_manager.tui.process.refresh_active"):
                        run_tui(document, Config(DEFAULTS, path))
            self.assertIn("Inspect this session", popup.drawn)
            self.assertIn("Middle recap", popup.drawn)
            self.assertIn("Latest recap", popup.drawn)
            self.assertTrue(any(text.startswith("Child session") for text in popup.drawn))
    def test_m_closes_empty_popup(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.keys = iter([ord("m"), ord("q")])

            def keypad(self, enabled: bool) -> None:
                pass

            def timeout(self, milliseconds: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def erase(self) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                pass

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return next(self.keys)

        class Popup(Screen):
            def __init__(self) -> None:
                super().__init__()
                self.drawn: list[str] = []

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                self.drawn.append(text[:width])

            def box(self) -> None:
                pass

            def getch(self) -> int:
                return ord("m")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            document = load_document(path)
            entry = parse_line("omp --resume empty Empty session", 1)
            assert entry is not None
            document.lines.append(entry)
            screen = Screen()
            popup = Popup()
            with patch("session_manager.tui.curses.wrapper", lambda callback: callback(screen)):
                with patch("session_manager.tui.curses.newwin", return_value=popup):
                    with patch("session_manager.tui.process.refresh_active"):
                        run_tui(document, Config(DEFAULTS, path))
        self.assertTrue(any(text.startswith("No recaps, user queries") for text in popup.drawn))

    def test_description_editor_cut_paste_shortcuts(self) -> None:
        class Screen:
            def __init__(self, keys: list[int]) -> None:
                self.keys = iter(keys)

            def keypad(self, enabled: bool) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def move(self, y: int, x: int) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                pass

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return next(self.keys)

        def read(
            keys: list[int],
            initial: str = "Long description",
            enable_clipboard: bool = True,
        ) -> str | None:
            with patch("session_manager.tui.curses.curs_set"):
                return _read_line(
                    Screen(keys),
                    "edit> ",
                    initial,
                    enable_clipboard=enable_clipboard,
                )

        enter = 10
        self.assertEqual(read([ord("d"), ord("d"), 21, enter]), "Long description")
        self.assertEqual(read([11, 21, enter]), "Long description")
        self.assertEqual(read([11, enter]), "")
        self.assertEqual(read([21, enter], "New text"), "New text")

        d = ord("d")
        cases = [
            ("opening cut", "dd", "Long description", True, ""),
            ("later dd", "add", "Long description", True, "Long descriptionadd"),
            ("address", "address", "Long description", True, "Long descriptionaddress"),
            ("single d", "d", "Long description", True, "Long descriptiond"),
            ("consumed prefix", "dxdd", "Long description", True, "Long descriptiondxdd"),
            ("no rearming after cut", "dddd", "Long description", True, "dd"),
            ("navigation", [curses.KEY_HOME, d, d], "Long description", True, "ddLong description"),
            ("control cut paste", [11, d, d, 21], "Long description", True, "ddLong description"),
            ("idle polls", [-1, d, -1, d, 21], "Long description", True, "Long description"),
            ("empty initial", "add", "", True, "add"),
            ("clipboard disabled", "dd", "Long description", False, "Long descriptiondd"),
        ]
        for name, keys, initial, enable_clipboard, expected in cases:
            with self.subTest(name=name):
                input_keys = [ord(key) for key in keys] if isinstance(keys, str) else keys
                self.assertEqual(read(input_keys + [enter], initial, enable_clipboard), expected)

    def test_t_alias_toggles_throwaway_marker(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.keys = iter([ord("t"), ord("q")])

            def keypad(self, enabled: bool) -> None:
                pass

            def timeout(self, milliseconds: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def erase(self) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                pass

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return next(self.keys)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text("omp --resume throwaway Throwaway candidate\n", encoding="utf-8")
            document = load_document(path)
            entry = document.entries[0]
            screen = Screen()
            with patch("session_manager.tui.curses.wrapper", lambda callback: callback(screen)):
                with patch("session_manager.tui.process.refresh_active"):
                    run_tui(document, Config(DEFAULTS, path))
            self.assertTrue(entry.throwaway)


    def test_r_refresh_discovers_once_then_reveals_batches(self) -> None:
        class Screen:
            def __init__(self) -> None:
                self.keys = iter([ord("r"), ord("r"), ord("q")])

            def keypad(self, enabled: bool) -> None:
                pass

            def timeout(self, milliseconds: int) -> None:
                pass

            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

            def erase(self) -> None:
                pass

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                pass

            def refresh(self) -> None:
                pass

            def getch(self) -> int:
                return next(self.keys)

        discovered = [
            parse_line(f"omp --resume id-{index} Session {index}", index)
            for index in range(14)
        ]
        assert all(entry is not None for entry in discovered)
        entries = [entry for entry in discovered if entry is not None]
        calls: list[tuple[object, tuple[str, ...]]] = []

        def discover(selector, runners):
            calls.append((selector, runners))
            return entries

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text(
                "omp --resume existing-1 Existing one\n"
                "omp --resume existing-2 Existing two\n",
                encoding="utf-8",
            )
            document = load_document(path)
            screen = Screen()
            with patch("session_manager.tui.curses.wrapper", lambda callback: callback(screen)):
                with patch("session_manager.tui.discover_recent", side_effect=discover):
                    with patch("session_manager.tui.available_harnesses", return_value=("omp",)):
                        with patch("session_manager.tui.process.refresh_active"):
                            run_tui(document, Config(DEFAULTS, path))
            self.assertEqual(calls, [("all", ("omp",))])
            self.assertEqual(len(document.entries), 12)
    def test_r_refreshes_metadata_only_on_first_discovery(self) -> None:
        discovered = [
            parse_line(f"omp --resume id-{index} Session {index}", index)
            for index in range(10)
        ]
        entries = [entry for entry in discovered if entry is not None]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            app = object.__new__(SessionApp)
            app.document = load_document(path)
            app.config = Config(DEFAULTS, path)
            app.refresh_discovery_cache = None
            app.week_limit = 0
            app.show_last_used_date = True
            app.visible = []
            app.selected = 0
            app._refresh_new_sessions = lambda: None
            app._selected_entry = lambda: None
            app._refresh_active = lambda: None
            app.rebuild = lambda selected=None: None
            app._set_message = lambda message: None
            with patch("session_manager.tui.discover_recent", return_value=entries), patch(
                "session_manager.tui.available_harnesses", return_value=()
            ), patch("session_manager.tui.process.scan_processes", return_value=object()), patch(
                "session_manager.tui.get_registry", return_value=SimpleNamespace(all=lambda: ())
            ), patch("session_manager.tui.refresh_last_used") as refresh:
                app._refresh_sessions()
                app._refresh_sessions()
            self.assertEqual(refresh.call_count, 1)
            self.assertEqual(len(refresh.call_args.args[0]), 5)


    def test_refresh_materializes_active_discovery_before_storage(self) -> None:
        metadata = DiscoveredSession(
            path=None,
            session_id="cursor-1",
            description="Cursor session",
            updated_ns=1,
            runner="cursor-agent",
            resume_command="agent --resume=cursor-1",
        )
        runner = SimpleNamespace(discover_active=lambda snapshot: [metadata])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            app = object.__new__(SessionApp)
            app.document = load_document(path)
            app.config = Config(DEFAULTS, path)
            app.discovery_cache = None
            app.refresh_discovery_cache = None
            app.week_limit = 0
            app.show_last_used_date = False
            app.new_session_baselines = {}
            app.new_session_description_edits = set()
            app._refresh_new_sessions = lambda: None
            app._selected_entry = lambda: None
            app._refresh_active = lambda: None
            app.rebuild = lambda selected=None: None
            app._set_message = lambda message: setattr(app, "message", message)
            registry = SimpleNamespace(all=lambda: (runner,))
            with patch("session_manager.tui.discover_recent", return_value=[]), patch(
                "session_manager.tui.available_harnesses", return_value=()
            ), patch("session_manager.tui.process.scan_processes", return_value=object()), patch(
                "session_manager.tui.get_registry", return_value=registry
            ):
                app._refresh_sessions()

            self.assertEqual(len(app.document.entries), 1)
            self.assertEqual(app.document.entries[0].source, "discovered")
            self.assertEqual(app.document.entries[0].command, "agent --resume=cursor-1")

    def test_parse_done_and_throwaway_markers(self) -> None:
        entry = parse_line("omp --resume abc-123 Work in progress", 1)
        self.assertIsNotNone(entry)
        assert entry is not None
        self.assertEqual(entry.command, "omp --resume abc-123")
        self.assertEqual(entry.description, "Work in progress")
        self.assertEqual(entry.session_id, "abc-123")
        self.assertEqual(entry.short_session_id, "123")
        self.assertEqual(entry.short_command, "omp 123")
        entry.last_used_ns = 1_700_000_000_000_000_000
        self.assertRegex(entry.last_used_text(), r"^\d{2}\.\d{2}\.\d{4}$")
        self.assertEqual(entry.last_used_text("%Y"), "2023")
        self.assertFalse(entry.done)
        self.assertFalse(entry.throwaway)

        entry.toggle_done()
        self.assertEqual(entry.description, "Work in progress Done.")
        self.assertTrue(entry.done)
        entry.toggle_done()
        self.assertEqual(entry.description, "Work in progress")

        throwaway = parse_line("omp --resume def456 Temporary Throwaway.", 2)
        assert throwaway is not None
        self.assertTrue(throwaway.throwaway)
        self.assertFalse(throwaway.done)
        throwaway.toggle_done()
        self.assertEqual(throwaway.description, "Temporary Done. Throwaway.")
        self.assertTrue(throwaway.done)
        self.assertTrue(throwaway.throwaway)
        throwaway.toggle_done()
        self.assertEqual(throwaway.description, "Temporary Throwaway.")

    def test_status_marker_keeps_fixed_status_columns(self) -> None:
        entry = parse_line("omp --resume marker Session Done. Throwaway.", 1)
        assert entry is not None
        entry.active = False
        self.assertEqual(_status_marker(entry), " DX ")
        entry.active = True
        self.assertEqual(_status_marker(entry), "ADX ")
        entry.source = "temporary"
        self.assertEqual(_status_marker(entry), "ADXN")
        entry.source = "discovered"
        self.assertEqual(_status_marker(entry), "ADXN")

    def test_new_session_adds_temporary_entry_in_list_order(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text(
                "goose session resume --name old Goose session\n"
                "omp --resume newer OMP session\n",
                encoding="utf-8",
            )
            document = load_document(path)
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.document = document
            app.config = Config(DEFAULTS, path)
            app.startdir = Path(directory).resolve()
            app.sort_mode = "status"
            app.sort_descending = False
            app.query = ""
            app.visible = document.entries.copy()
            app.selected = 0
            app.scroll_top = 0
            app.throwaway_visible = set()
            app.message = ""
            app.message_is_error = False

            with patch(
                "session_manager.tui.available_harnesses",
                return_value=("omp", "goose", "copilot"),
            ):
                self.assertEqual(app._new_session_harnesses(), ["goose", "omp", "copilot"])
                with patch.object(app, "_choose_harness", return_value="goose"):
                    with patch.object(app, "_choose_workdir", return_value=app.startdir):
                        with patch.object(app, "_launch_selected"):
                            app._new_session()

            entry = document.entries[-1]
            self.assertTrue(entry.temporary)
            self.assertEqual(entry.command, "goose")
            self.assertEqual(entry.description, f"{app.startdir.name}: New goose session")
            self.assertEqual(path.read_text(encoding="utf-8"), "goose session resume --name old Goose session\nomp --resume newer OMP session\n")

    def test_new_session_uses_cursor_identity_and_preserves_agent_commands(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text(
                "agent --resume stored Stored cursor session\n",
                encoding="utf-8",
            )
            document = load_document(path)
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.document = document
            app.config = Config(DEFAULTS, path)
            app.startdir = Path(directory).resolve()
            app.sort_mode = "status"
            app.first_sort_mode = "date"
            app.sort_descending = False
            app.query = ""
            app.visible = document.entries.copy()
            app.selected = 0
            app.scroll_top = 0
            app.throwaway_visible = set()
            app.message = ""
            app.message_is_error = False
            app.new_session_baselines = {}
            app.new_session_description_edits = set()
            app.new_session_panes = {}

            with patch(
                "session_manager.tui.available_harnesses",
                return_value=("cursor-agent",),
            ), patch("session_manager.runners.cursor_agent.shutil.which", return_value="/fixture/cursor-agent"):
                self.assertEqual(app._new_session_harnesses(), ["cursor-agent"])
                with patch.object(app, "_choose_harness", return_value="cursor-agent"):
                    with patch.object(app, "_choose_workdir", return_value=app.startdir):
                        with patch.object(app, "_launch_selected"):
                            app._new_session()

            self.assertEqual(document.entries[0].runner, "cursor-agent")
            self.assertEqual(document.entries[0].session_id, "stored")
            self.assertEqual(document.entries[0].command, "agent --resume stored")
            self.assertEqual(document.entries[-1].command, "cursor-agent")
            self.assertEqual(document.entries[-1].runner, "cursor-agent")
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "agent --resume stored Stored cursor session\n",
            )



    def test_new_session_shortcuts_are_unique_and_follow_suggestions_then_executable(self) -> None:
        app = object.__new__(SessionApp)
        runners = {
            "omp": SimpleNamespace(
                new_session_key="o", new_session_command=lambda: "omp", name="omp",
            ),
            "cursor-agent": SimpleNamespace(
                new_session_key="c", new_session_command=lambda: "cursor-agent", name="cursor-agent",
            ),
            "codex": SimpleNamespace(
                new_session_key="o", new_session_command=lambda: "codex", name="codex",
            ),
        }
        registry = SimpleNamespace(get=runners.get)
        with patch("session_manager.tui.get_registry", return_value=registry), patch.object(
            app, "_choose_option", return_value=2
        ) as choose:
            self.assertEqual(app._choose_harness(["omp", "cursor-agent", "codex"]), "codex")

        self.assertEqual(
            choose.call_args.args[1],
            ["[o] omp", "[c] cursor-agent", "[d] codex"],
        )
        self.assertEqual(choose.call_args.kwargs["shortcuts"], {"o": 0, "c": 1, "d": 2})

    def test_runner_picker_colors_shortcut_with_date_and_runner_with_runner_color(self) -> None:
        class Screen:
            def getmaxyx(self):
                return (24, 80)

            def touchwin(self):
                pass

            def refresh(self):
                pass

        class Popup:
            def __init__(self):
                self.drawn = []

            def keypad(self, enabled):
                pass

            def erase(self):
                pass

            def box(self):
                pass

            def addnstr(self, y, x, text, width, attr=0):
                self.drawn.append((y, x, text, attr))

            def refresh(self):
                pass

            def getch(self):
                return 10

        app = object.__new__(SessionApp)
        app.stdscr = Screen()
        app.color_pairs = {"description": 20, "runner": 30}
        popup = Popup()
        with patch("session_manager.tui.curses.newwin", return_value=popup):
            self.assertEqual(
                app._choose_option(
                    "New session",
                    ["[o] omp"],
                    shortcuts={"o": 0},
                    option_colors={0: ((0, 3, "description"), (3, 4, None), (4, 7, "runner"))},
                ),
                0,
            )

        colored = {(x, text): attr for _, x, text, attr in popup.drawn}
        self.assertEqual(colored[(2, "[o]")], 20 | curses.A_REVERSE)
        self.assertEqual(colored[(6, "omp")], 30 | curses.A_REVERSE)
        self.assertEqual(colored[(5, " ")], 0)

    def test_option_picker_shortcut_selects_immediately_and_keeps_navigation(self) -> None:
        class Screen:
            def getmaxyx(self):
                return (24, 80)

            def touchwin(self):
                pass

            def refresh(self):
                pass

        class Popup:
            def __init__(self, key):
                self.key = key

            def keypad(self, enabled):
                pass

            def erase(self):
                pass

            def box(self):
                pass

            def refresh(self):
                pass

            def addnstr(self, y, x, text, width, attr=0):
                pass

            def getch(self):
                return self.key

        app = object.__new__(SessionApp)
        app.stdscr = Screen()
        with patch("session_manager.tui.curses.newwin", return_value=Popup(ord("D"))):
            self.assertEqual(
                app._choose_option("New session", ["[d] codex"], shortcuts={"d": 0}),
                0,
            )

        with patch("session_manager.tui.curses.newwin", return_value=Popup(curses.KEY_DOWN)):
            # Navigation remains a non-selecting move until Enter.
            popup = Popup(curses.KEY_DOWN)
            with patch("session_manager.tui.curses.newwin", return_value=popup):
                keys = iter((curses.KEY_DOWN, 10))
                popup.getch = lambda: next(keys)
                self.assertEqual(
                    app._choose_option("New session", ["first", "second"]),
                    1,
                )
    def test_custom_workdir_is_created_and_used_by_new_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = object.__new__(SessionApp)
            app.startdir = root
            app.stdscr = SimpleNamespace()
            app.message = ""
            app.message_is_error = False
            option_count = len(app._workdir_choices())
            with patch.object(app, "_choose_option", return_value=option_count), patch(
                "session_manager.tui._read_line", return_value="nested/new-workdir"
            ):
                chosen = app._choose_workdir()

            self.assertEqual(chosen, root / "nested" / "new-workdir")
            self.assertTrue(app._prepare_workdir(chosen))
            self.assertTrue(chosen.is_dir())

    def test_custom_workdir_cancels_empty_and_rejects_escape_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as outside:
            root = Path(directory).resolve()
            outside_path = Path(outside).resolve()
            (root / "escape").symlink_to(outside_path, target_is_directory=True)
            app = object.__new__(SessionApp)
            app.startdir = root
            app.stdscr = SimpleNamespace()
            app.message = ""
            app.message_is_error = False
            option_count = len(app._workdir_choices())

            for value in ("", None):
                with self.subTest(value=value), patch.object(
                    app, "_choose_option", return_value=option_count
                ), patch("session_manager.tui._read_line", return_value=value):
                    self.assertIsNone(app._choose_workdir())

            for value in ("/tmp/absolute", "../outside", "escape/new"):
                with self.subTest(value=value), patch.object(
                    app, "_choose_option", return_value=option_count
                ), patch("session_manager.tui._read_line", return_value=value):
                    self.assertIsNone(app._choose_workdir())
                    self.assertTrue(app.message_is_error)
            self.assertEqual(list(outside_path.iterdir()), [])

    def test_custom_workdir_existing_directory_and_prepare_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            existing = root / "existing"
            existing.mkdir()
            app = object.__new__(SessionApp)
            app.startdir = root
            app.stdscr = SimpleNamespace()
            app.message = ""
            app.message_is_error = False
            option_count = len(app._workdir_choices())
            with patch.object(app, "_choose_option", return_value=option_count), patch(
                "session_manager.tui._read_line", return_value="existing"
            ):
                self.assertEqual(app._choose_workdir(), existing)
            self.assertTrue(app._prepare_workdir(existing))

            file_path = root / "file"
            file_path.write_text("not a directory", encoding="utf-8")
            self.assertFalse(app._prepare_workdir(file_path))
            self.assertTrue(app.message_is_error)

            inaccessible = root / "inaccessible"
            inaccessible.mkdir()
            with patch("session_manager.tui.os.access", return_value=False):
                self.assertFalse(app._prepare_workdir(inaccessible))
            self.assertIn("workdir unavailable", app.message)
            with patch.object(Path, "mkdir", side_effect=PermissionError("creation denied")):
                self.assertFalse(app._prepare_workdir(root / "cannot-create"))
            self.assertIn("creation denied", app.message)

    def test_start_directory_prefers_launcher_start_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            expected = Path(directory).resolve()
            with patch.dict(
                os.environ,
                {"AISEMA_START_DIR": str(expected), "PWD": "/repository"},
            ), patch("session_manager.tui.Path.cwd", return_value=Path("/repository")):
                self.assertEqual(_start_directory(), expected)

    def test_workdir_choices_keep_fixed_order_and_hide_unavailable_children(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "zeta").mkdir()
            (root / "alpha").mkdir()
            (root / ".hidden").mkdir()
            (root / "not-a-directory").write_text("", encoding="utf-8")
            app = object.__new__(SessionApp)
            app.startdir = root

            choices = app._workdir_choices()

        paths = [path for _, path in choices]
        self.assertEqual(paths[:3], [
            root,
            root / "internet_search",
            root / "temp_dir",
        ])
        self.assertEqual(paths[3:], [root / "alpha", root / "zeta"])
        self.assertNotIn(root / ".hidden", paths)
        self.assertNotIn(root / "not-a-directory", paths)

    def test_workdir_choices_add_checkout_once_and_omit_external_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            checkout = root / "nested" / "checkout"
            (checkout / "session_manager").mkdir(parents=True)
            (checkout / ".git").mkdir()
            fake_file = checkout / "session_manager" / "tui.py"
            with patch("session_manager.tui.__file__", str(fake_file)):
                app = object.__new__(SessionApp)
                app.startdir = root
                choices = app._workdir_choices()
                self.assertIn(("aisema program dir", checkout), choices)

                app.startdir = checkout
                duplicate_choices = app._workdir_choices()
                self.assertEqual(
                    [path for _, path in duplicate_choices].count(checkout),
                    1,
                )

                app.startdir = root / "outside"
                app.startdir.mkdir()
                external_choices = app._workdir_choices()

        self.assertNotIn(checkout, [path for _, path in external_choices])

    def test_fixed_workdirs_are_created_when_prepared(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = object.__new__(SessionApp)
            app.startdir = root
            app.message = ""
            app.message_is_error = False

            self.assertTrue(app._prepare_workdir(root / "internet_search"))
            self.assertTrue(app._prepare_workdir(root / "temp_dir"))
            self.assertTrue((root / "internet_search").is_dir())
            self.assertTrue((root / "temp_dir").is_dir())

    def test_new_session_picks_workdir_after_runner_and_cancellation_has_no_effect(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            document = load_document(root / "sessions.txt")
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.document = document
            app.config = Config(DEFAULTS, root / "config")
            app.startdir = root
            app.visible = []
            app.selected = 0
            app.scroll_top = 0
            app.first_sort_mode = "status"
            app.sort_mode = "date"
            app.sort_descending = False
            app.query = ""
            app.throwaway_visible = set()
            app.message = ""
            app.message_is_error = False
            chosen = root / "nested" / "new-workdir"
            order: list[str] = []

            with patch("session_manager.tui.available_harnesses", return_value=("omp",)):
                with patch.object(
                    app, "_choose_harness",
                    side_effect=lambda harnesses: order.append("runner") or "omp",
                ), patch.object(
                    app, "_choose_workdir",
                    side_effect=lambda: order.append("workdir") or chosen,
                ), patch.object(
                    app, "_launch_selected",
                    side_effect=lambda: order.append("launch"),
                ):
                    app._new_session()

            self.assertEqual(order, ["runner", "workdir", "launch"])
            self.assertEqual(len(document.entries), 1)
            self.assertEqual(app.new_session_workdirs[id(document.entries[0])], chosen)
            self.assertTrue(chosen.is_dir())
            self.assertEqual(
                document.entries[0].description,
                "new-workdir: New omp session",
            )

            document.ephemeral.clear()
            order.clear()
            with patch("session_manager.tui.available_harnesses", return_value=("omp",)):
                with patch.object(app, "_choose_harness", return_value="omp"), patch.object(
                    app, "_choose_workdir", return_value=None
                ), patch.object(app, "_remember_new_session") as remember, patch.object(
                    document, "add_temporary"
                ) as add_temporary, patch.object(app, "_launch_selected") as launch:
                    app._new_session()

            self.assertEqual(order, [])
            remember.assert_not_called()
            add_temporary.assert_not_called()
            launch.assert_not_called()
            self.assertEqual(document.entries, [])

    def test_non_tmux_launch_passes_selected_workdir_as_cwd(self) -> None:
        entry = parse_line("omp New session", 0)
        assert entry is not None
        entry.source = "temporary"
        with tempfile.TemporaryDirectory() as directory:
            cwd = Path(directory).resolve()
            app = object.__new__(SessionApp)
            app.startdir = cwd
            app.stdscr = SimpleNamespace(clear=lambda: None, refresh=lambda: None)
            app.message = ""
            app.message_is_error = False
            with patch("session_manager.tui.tmux.inside", return_value=False), patch(
                "session_manager.tui.curses.def_prog_mode"
            ), patch("session_manager.tui.curses.endwin"), patch(
                "session_manager.tui.curses.reset_prog_mode"
            ), patch.object(app, "_draw"), patch.object(
                app, "_refresh_new_sessions"
            ), patch("session_manager.tui.subprocess.call") as launch:
                app._run_session_command(entry, "omp --new", cwd)

        launch.assert_called_once_with(
            "omp --new",
            shell=True,
            executable="/bin/sh",
            cwd=str(cwd),
        )

    def test_new_session_id_stays_temporary_until_description_edit(self) -> None:
        discovered = parse_line("codex resume generated New session", 0)
        assert discovered is not None
        discovered.last_used_ns = 2
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            document = load_document(path)
            entry = parse_line("codex New codex session", 0)
            assert entry is not None
            entry.parsed = True
            entry.command = "codex"
            entry.separator = " "
            document.add_temporary(entry)
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.document = document
            app.config = Config(DEFAULTS, path)
            app.sort_mode = "date"
            app.first_sort_mode = "status"
            app.sort_descending = False
            app.query = ""
            app.visible = [entry]
            app.selected = 0
            app.scroll_top = 0
            app.throwaway_visible = set()
            app.message = ""
            app.message_is_error = False
            app.new_session_baselines = {id(entry): {"existing"}}
            app.new_session_description_edits = set()
            with patch(
                "session_manager.tui.discover_recent",
                side_effect=[[], [], [discovered]],
            ):
                app._refresh_new_sessions()
                self.assertEqual(entry.command, "codex")
                self.assertEqual(entry.session_id, "")
                self.assertTrue(entry.temporary)
                self.assertEqual(path.read_text(encoding="utf-8"), "")

                with patch("session_manager.tui._read_line", return_value="Edited session"):
                    app._edit()
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "codex resume generated Edited session",
            )
            self.assertFalse(entry.temporary)

    def test_enter_focuses_tmux_pane_created_for_new_session(self) -> None:
        entry = parse_line("omp New omp session", 0)
        assert entry is not None
        entry.parsed = True
        entry.command = "omp"
        entry.separator = " "
        entry.source = "temporary"
        discovered = parse_line("omp --resume generated New session", 0)
        assert discovered is not None
        class Document:
            entries = [entry]

        pane = tmux.Pane("%3", 123, "@4", "main")
        app = object.__new__(SessionApp)
        app.document = Document()
        app.visible = [entry]
        app.selected = 0
        app.new_session_panes = {id(entry): pane}
        app.new_session_baselines = {id(entry): {"existing"}}
        app.new_session_description_edits = set()
        app.message = ""
        app.message_is_error = False
        with patch("session_manager.tui.discover_recent", return_value=[discovered]):
            with patch("session_manager.tui.tmux.focus", return_value=True) as focus:
                with patch("session_manager.tui.process.find_process") as find_process:
                    app._launch_selected()
        focus.assert_called_once_with(pane)
        find_process.assert_not_called()
        self.assertEqual(entry.session_id, "generated")
        self.assertTrue(entry.active)

    def test_word_navigation_skips_whitespace_and_words(self) -> None:
        buffer = list("one two three")
        self.assertEqual(_word_left(buffer, len(buffer)), 8)
        self.assertEqual(_word_left(buffer, 8), 4)
        self.assertEqual(_word_right(buffer, 0), 3)
        self.assertEqual(_word_right(buffer, 4), 7)

    def test_session_list_page_and_home_end_navigation(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (8, 80)

        app = object.__new__(SessionApp)
        app.stdscr = Window()
        app.visible = list(range(12))
        app.selected = 5
        app.scroll_top = 1

        app._move_selection(app.selected - 5)
        self.assertEqual((app.selected, app.scroll_top), (0, 0))
        app._move_selection(app.selected + 5)
        self.assertEqual((app.selected, app.scroll_top), (5, 1))
        app._move_selection(len(app.visible) - 1)
        self.assertEqual((app.selected, app.scroll_top), (11, 7))
        app._move_selection(0)
        self.assertEqual((app.selected, app.scroll_top), (0, 0))


    def test_named_colors_use_terminal_aliases(self) -> None:
        self.assertEqual(_color_value("pink")[0], curses.COLOR_MAGENTA)
        self.assertEqual(_color_value("light_gray")[0], curses.COLOR_BLACK)
        self.assertEqual(_color_value("dark_gray")[0], curses.COLOR_BLACK)
    def test_color_setup_exercises_every_tui_color_role(self) -> None:
        app = object.__new__(SessionApp)
        app.config = Config(DEFAULTS, Path("config"))
        app.color_pairs = {}
        roles = (
            "active",
            "runner",
            "hash",
            "command",
            "description",
            "waiting",
            "done",
            "throwaway",
            "selected",
            "prompt",
            "error",
        )
        with patch("session_manager.tui.curses.start_color"):
            with patch("session_manager.tui.curses.use_default_colors"):
                with patch("session_manager.tui.curses.init_pair"):
                    with patch(
                        "session_manager.tui.curses.color_pair",
                        side_effect=lambda number: number,
                    ):
                        app._setup_colors()
        self.assertEqual(set(app.color_pairs), set(roles))


    def test_tmux_window_name_uses_description_prefix(self) -> None:
        self.assertEqual(tmux._window_name("Short description"), "Short")
        self.assertEqual(tmux._window_name("12345678901234567890"), "1234567890123456")
        self.assertEqual(tmux._window_name(""), "session")
        with patch("session_manager.tmux.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "%3\t123\t@4\tmain\n"
            pane = tmux.launch("omp --resume abc", "A description")
            self.assertEqual(pane, tmux.Pane("%3", 123, "@4", "main"))
            self.assertEqual(
                run.call_args.args[0],
                [
                    "tmux",
                    "new-window",
                    "-d",
                    "-P",
                    "-F",
                    "#{pane_id}\t#{pane_pid}\t#{window_id}\t#{session_id}",
                    "-n",
                    "A",
                    "omp --resume abc",
                ],
            )


    def test_tmux_launch_adds_selected_workdir_before_exact_command(self) -> None:
        cwd = Path("/tmp/selected-workdir")
        with patch("session_manager.tmux.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "%3\t123\t@4\tmain\n"
            tmux.launch("omp --resume abc --flag", "A description", cwd)

        self.assertEqual(
            run.call_args.args[0][-5:-1],
            ["-n", "A", "-c", str(cwd)],
        )
        self.assertEqual(run.call_args.args[0][-1], "omp --resume abc --flag")
    def test_terminal_session_metadata_marks_process_active(self) -> None:
        session_id = "abc-123"
        entry = parse_line(f"omp --resume {session_id} Active", 1)
        assert entry is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            markers = root / "terminal-sessions"
            markers.mkdir()
            (markers / "pts-7").write_text(
                f"/tmp\n/tmp/session_{session_id}.jsonl\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                with patch(
                    "session_manager.process.iter_processes",
                    return_value=[ProcessMatch(42, ("omp",))],
                ):
                    with patch("session_manager.process._process_tty", return_value="/dev/pts/7"):
                        self.assertEqual(find_process(entry), ProcessMatch(42, ("omp",)))

    def test_read_process_start_time_uses_proc_stat_ticks(self) -> None:
        stat = "123 (agent) " + " ".join(["S", *("0" for _ in range(18)), "42"])
        with patch("session_manager.process.Path.read_text", return_value=stat), patch(
            "session_manager.process.os.sysconf", return_value=100
        ), patch("session_manager.process.time.time_ns", return_value=2_000_000_000_000), patch(
            "session_manager.process.time.clock_gettime_ns", return_value=1_000_000_000_000
        ):
            self.assertEqual(_read_start_time_ns(123), 1_000_420_000_000)

    def test_process_scan_limits_to_current_user(self) -> None:
        class ProcDir:
            def __init__(self, name: str, uid: int) -> None:
                self.name = name
                self.uid = uid

            def stat(self) -> SimpleNamespace:
                return SimpleNamespace(st_uid=self.uid)

        current = ProcDir("101", 1000)
        foreign = ProcDir("202", 2000)
        with patch("session_manager.process.Path.iterdir", return_value=[current, foreign]):
            with patch("session_manager.process.os.getuid", return_value=1000):
                with patch(
                    "session_manager.process._read_argv",
                    side_effect=lambda pid: ("omp", str(pid)),
                ):
                    with patch("session_manager.process._read_start_time_ns", return_value=123):
                        self.assertEqual(
                            list(iter_processes()),
                            [ProcessMatch(101, ("omp", "101"), 123)],
                        )

    def test_refresh_active_reuses_one_process_snapshot(self) -> None:
        first = parse_line("omp --resume first First", 1)
        second = parse_line("omp --resume second Second", 2)
        assert first is not None
        assert second is not None
        with patch(
            "session_manager.process.iter_processes",
            return_value=[ProcessMatch(42, ("omp", "--resume", "first"))],
        ) as scan:
            with patch("session_manager.runners.omp._terminal_session_markers", return_value=()):
                refresh_active([first, second])
        self.assertTrue(first.active)
        self.assertFalse(second.active)
        scan.assert_called_once_with()


    def test_codex_process_matching_reuses_snapshot(self) -> None:
        session_id = "019e029c-b1e9-7e31-992e-df4638cf8ee8"
        first = parse_line(f"codex resume {session_id} First", 1)
        second = parse_line("codex resume other Second", 2)
        assert first is not None
        assert second is not None
        with patch(
            "session_manager.process.iter_processes",
            return_value=[ProcessMatch(42, ("codex", "resume", session_id))],
        ) as scan:
            refresh_active([first, second])
        self.assertTrue(first.active)
        self.assertFalse(second.active)
        scan.assert_called_once_with()
    def test_storage_preserves_blank_lines_and_separator(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text(
                "omp --resume abc  First\n\nomp --resume def Second\n",
                encoding="utf-8",
            )
            document = load_document(path)
            document.entries[0].set_description("Changed")
            document.save()
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "omp --resume abc  Changed\n\nomp --resume def Second\n",
            )

    def test_discovered_description_is_materialized_on_save(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text("omp --resume abc Existing\n", encoding="utf-8")
            document = load_document(path)
            discovered = parse_line("omp --resume def Discovered", 0)
            assert discovered is not None
            document.add_discovered([discovered])
            discovered.set_description("Edited discovered")
            document.persist_entry(discovered)
            document.save()
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "omp --resume abc Existing\nomp --resume def Edited discovered\n",
            )

    def test_temporary_description_is_materialized_on_save(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            document = load_document(path)
            temporary = parse_line("omp --resume new New session", 0)
            assert temporary is not None
            document.add_temporary(temporary)
            temporary.set_description("Edited new session")
            document.persist_entry(temporary)
            document.save()
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "omp --resume new Edited new session",
            )

    def test_done_entries_sort_before_throwaway_entries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text(
                "omp --resume z Zebra\n"
                "omp --resume a Alpha Done.\n"
                "omp --resume b Beta\n"
                "omp --resume t Temporary Throwaway.\n",
                encoding="utf-8",
            )
            entries = load_document(path).entries
            self.assertEqual(
                [entry.session_id for entry in _sort_entries(entries, "status", False)],
                ["z", "b", "a", "t"],
            )
            self.assertEqual(
                [entry.session_id for entry in _sort_entries(entries, "id", False)],
                ["b", "z", "a", "t"],
            )

    def test_status_sort_uses_newest_last_used_date_within_groups(self) -> None:
        entries = []
        for line_number, line in enumerate(
            (
                "omp --resume old Current",
                "omp --resume done-old Archived Done.",
                "omp --resume newest Current",
                "omp --resume done-new Archived Done.",
                "omp --resume throwaway Temporary Throwaway.",
            ),
            start=1,
        ):
            entry = parse_line(line, line_number)
            assert entry is not None
            entries.append(entry)
        entries[0].last_used_ns = 1
        entries[1].last_used_ns = 2
        entries[2].last_used_ns = 4
        entries[3].last_used_ns = 3
        entries[4].active = True

        self.assertEqual(
            [entry.session_id for entry in _sort_entries(entries, "status", False)],
            ["throwaway", "newest", "old", "done-new", "done-old"],
        )

    def test_sort_first_layer_groups_by_command_and_none(self) -> None:
        entries = []
        for line_number, line in enumerate(
            (
                "omp --resume z OMP later",
                "goose session resume --name g Goose first",
                "omp --resume a OMP first",
            ),
            start=1,
        ):
            entry = parse_line(line, line_number)
            assert entry is not None
            entries.append(entry)

        self.assertEqual(
            [entry.session_id for entry in _sort_entries(entries, "id", False, "command")],
            ["g", "a", "z"],
        )
        self.assertEqual(
            [entry.session_id for entry in _sort_entries(entries, "id", False, "none")],
            ["a", "g", "z"],
        )

    def test_throwaway_toggle_stays_visible_until_reload(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text("omp --resume throwaway Temporary\n", encoding="utf-8")
            document = load_document(path)
            config = Config({**DEFAULTS, "show_throwaway": "false"}, path)
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.document = document
            app.config = config
            app.sort_mode = "status"
            app.sort_descending = False
            app.query = ""
            app.visible = [document.entries[0]]
            app.selected = 0
            app.scroll_top = 0
            app.throwaway_visible = set()
            app.message = ""
            app.message_is_error = False

            app._toggle_throwaway()
            entry = document.entries[0]
            self.assertTrue(entry.throwaway)
            self.assertEqual(app.visible, [entry])
            self.assertIn(id(entry), app.throwaway_visible)
            app.rebuild(entry)
            self.assertEqual(app.visible, [entry])

            app._toggle_throwaway()
            self.assertFalse(entry.throwaway)
            self.assertNotIn(id(entry), app.throwaway_visible)
            self.assertEqual(app.visible, [entry])

    def test_config_mode_c_exits_like_q(self) -> None:
        for key in (ord("c"), ord("C")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                config_path = Path(directory) / "config"
                config_path.write_text("# config\n", encoding="utf-8")
                app = object.__new__(SessionApp)
                app.config_editor = ConfigEditor(config_path)
                app.message = ""
                app.message_is_error = False
                app.visible = []
                rebuild_calls: list[object] = []
                reload_calls: list[bool] = []
                app.config_metadata_refresh_pending = True
                app.rebuild = lambda selected=None: rebuild_calls.append(selected)
                app._reload_config = lambda refresh_metadata=True: reload_calls.append(refresh_metadata)

                app._handle_config_key(key)

                self.assertIsNone(app.config_editor)
                self.assertEqual(rebuild_calls, [None])
                self.assertEqual(reload_calls, [True])

                self.assertIsNone(app.config_editor)
                self.assertEqual(app.message, "config mode off")
                self.assertFalse(app.message_is_error)

    def test_config_creates_and_appends_commented_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            config = load_config(path)
            self.assertEqual(config.values, DEFAULTS)
            self.assertEqual(
                {key: config.get(key) for key in (
                    "color_letters",
                    "color_runner",
                    "color_runner_sessionid",
                    "color_runner_parameters",
                    "color_description",
                    "color_description_done",
                    "color_description_throwaway",
                    "color_selected",
                    "color_statusline",
                    "color_error",
                )},
                {
                    "color_letters": "yellow",
                    "color_runner": "pink",
                    "color_runner_sessionid": "light_gray",
                    "color_runner_parameters": "blue",
                    "color_description": "white",
                    "color_description_done": "green",
                    "color_description_throwaway": "blue",
                    "color_selected": "cyan",
                    "color_statusline": "bright_cyan",
                    "color_error": "red",
                },
            )
            self.assertFalse(config.show_last_used_date)
            self.assertEqual(config.session_list_update_interval, 2.0)
            self.assertEqual(config.get("date_format"), "%d.%m.%Y")
            self.assertEqual(
                config.sessions_file,
                Path.home() / ".config" / "aisema" / "sessions.txt",
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn("# sessions_file=", text)
            self.assertIn("# show_throwaway=false", text)
            self.assertIn("# show_done=true", text)
            self.assertIn("# show_last_used_date=false", text)
            self.assertIn("# session_list_update_interval=2", text)
            path.write_text(
                "display_command=short\nshow_throwaway=true\nshow_done=false\nshow_last_used_date=true\n"
                "date_format=%Y-%m-%d\n",
                encoding="utf-8",
            )
            config = load_config(path)
            self.assertTrue(config.short_commands)
            self.assertTrue(config.show_throwaway)
            self.assertFalse(config.show_done)
            self.assertTrue(config.show_last_used_date)
            self.assertEqual(config.get("date_format"), "%Y-%m-%d")
            path.write_text("display_command=single-char\n", encoding="utf-8")
            config = load_config(path)
            self.assertTrue(config.single_char_commands)
            self.assertFalse(config.emoji_commands)
            path.write_text("display_command=emoji\n", encoding="utf-8")
            config = load_config(path)
            self.assertTrue(config.emoji_commands)
            self.assertFalse(config.single_char_commands)
            path.write_text("display_command=none\n", encoding="utf-8")
            config = load_config(path)
            self.assertTrue(config.hide_commands)
            self.assertIn("# color_runner_parameters=blue", path.read_text(encoding="utf-8"))

    def test_compact_command_modes_hide_session_identity(self) -> None:
        entry = SessionEntry(
            raw="omp --resume abc123 Session",
            command="omp --resume abc123",
            separator=" ",
            description="Session",
            line_number=1,
        )
        app = object.__new__(SessionApp)
        app.config = Config({**DEFAULTS, "display_command": "single-char"}, Path("config"))
        self.assertEqual(app._command_text(entry), "o")
        app.config = Config({**DEFAULTS, "display_command": "emoji"}, Path("config"))
        self.assertEqual(app._command_text(entry), "π")
    def test_session_list_update_interval_accepts_bounded_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            for value in ("0.001", "600"):
                path.write_text(f"session_list_update_interval={value}\n", encoding="utf-8")
                config = load_config(path)
                self.assertEqual(config.session_list_update_interval, float(value))
            for value in ("0", "0.0009", "600.001", "nan", "inf", "invalid"):
                path.write_text(f"session_list_update_interval={value}\n", encoding="utf-8")
                config = load_config(path)
                self.assertEqual(config.session_list_update_interval, 2.0)

    def test_show_done_false_filters_done_sessions(self) -> None:
        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (24, 80)

        done = parse_line("omp --resume done Finished Done.", 1)
        current = parse_line("omp --resume current Current", 2)
        assert done is not None
        assert current is not None

        class Document:
            entries = [done, current]

        app = object.__new__(SessionApp)
        app.stdscr = Window()
        app.document = Document()
        app.config = Config({**DEFAULTS, "show_done": "false"}, Path("config"))
        app.first_sort_mode = "status"
        app.sort_mode = "date"
        app.sort_descending = False
        app.query = ""
        app.visible = []
        app.selected = 0
        app.scroll_top = 0
        app.throwaway_visible = set()
        app.rebuild()
        self.assertEqual(app.visible, [current])


    def test_boolean_config_reload_skips_metadata_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            path.write_text(
                "show_done=false\nshow_throwaway=false\nweek_limit=1\nshow_last_used_date=true\n",
                encoding="utf-8",
            )
            app = object.__new__(SessionApp)
            app.config = Config(DEFAULTS, path)
            app.document = SimpleNamespace(entries=[])
            app._setup_colors = lambda: None
            rebuild_calls: list[object] = []
            app.rebuild = lambda selected=None: rebuild_calls.append(selected)
            app._selected_entry = lambda: None
            app._ensure_week_data = lambda: (_ for _ in ()).throw(AssertionError())
            with patch("session_manager.tui.refresh_last_used") as refresh:
                app._reload_config(refresh_metadata=False)
            refresh.assert_not_called()
            self.assertEqual(rebuild_calls, [])
    def test_config_toggle_defers_metadata_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            editor = ConfigEditor(Path(directory) / "config")
            app = object.__new__(SessionApp)
            app.config_editor = editor
            app.config_selected = next(
                index for index, item in enumerate(editor.lines) if item.key == "show_throwaway"
            )
            refresh_values: list[bool] = []
            app._save_config_editor = lambda refresh_metadata=False: (
                refresh_values.append(refresh_metadata) or True
            )
            app._set_message = lambda message, error=False: None
            app._handle_config_key(ord(" "))
            app.config_selected = next(
                index for index, item in enumerate(editor.lines) if item.key == "show_last_used_date"
            )
            app._handle_config_key(ord(" "))
            self.assertEqual(refresh_values, [False, False])


    def test_show_throwaway_false_keeps_active_throwaway_visible(self) -> None:
        active = parse_line("omp --resume active Active Throwaway.", 1)
        inactive = parse_line("omp --resume inactive Inactive Throwaway.", 2)
        assert active is not None
        assert inactive is not None
        active.active = True

        class Document:
            entries = [active, inactive]

        app = object.__new__(SessionApp)
        app.document = Document()
        app.config = Config({**DEFAULTS, "show_throwaway": "false"}, Path("config"))
        app.visible = []
        app.selected = 0
        app.scroll_top = 0
        app.query = ""
        app.throwaway_visible = set()
        app.first_sort_mode = "status"
        app.sort_mode = "date"
        app.sort_descending = False
        app.stdscr = type("Window", (), {"getmaxyx": lambda self: (24, 80)})()

        app.rebuild()

        self.assertEqual(app.visible, [active])

    def test_date_command_toggles_live_display(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.txt"
            path.write_text("omp --resume date Session\n", encoding="utf-8")
            app = object.__new__(SessionApp)
            app.document = load_document(path)
            app.visible = []
            app.show_last_used_date = False
            app.message = ""
            app.message_is_error = False
            app.rebuild = lambda selected=None: None
            with patch("session_manager.tui.refresh_last_used") as refresh:
                app._run_command(":date")
                self.assertTrue(app.show_last_used_date)
                refresh.assert_called_once_with(app.document.entries)
                app._run_command(":date off")
                self.assertFalse(app.show_last_used_date)

    def test_config_preview_includes_selected_line(self) -> None:
        markers: list[str] = []
        texts: list[str] = []

        class Window:
            def getmaxyx(self) -> tuple[int, int]:
                return (30, 100)

            def addnstr(self, y: int, x: int, text: str, width: int, attr: int = 0) -> None:
                if x == 0 and width == 4:
                    markers.append(text)
                texts.append(text)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            editor = ConfigEditor(path)
            app = object.__new__(SessionApp)
            app.stdscr = Window()
            app.config_editor = editor
            app.config_selected = 0
            app.config = Config(
                {
                    **DEFAULTS,
                    "display_command": "none",
                    "show_last_used_date": "true",
                    "date_format": "%Y",
                },
                path,
            )
            app.color_pairs = {}
            app.message = ""
            app.message_is_error = False
            command_widths: list[int] = []
            drawn: list[tuple[str, bool]] = []
            def draw_command(y: int, x: int, entry, width: int, selected: bool) -> None:
                command_widths.append(width)
                drawn.append((entry.description, selected))

            app._draw_command = draw_command

            app._draw_config(30, 100)

            self.assertIn(("Selected session", True), drawn)
            self.assertIn(("Completed task Done.", False), drawn)
            self.assertIn("2023", texts)
            self.assertTrue(command_widths)
            self.assertTrue(all(width == 0 for width in command_widths))
            self.assertIn("A   ", markers)
            self.assertIn("   N", markers)


    def test_config_editor_changes_values_and_uncomments_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            path.write_text("# display_command=full\n# show_throwaway=false\n", encoding="utf-8")
            editor = ConfigEditor(path)
            show_index = next(index for index, item in enumerate(editor.lines) if item.key == "show_throwaway")
            display_index = next(index for index, item in enumerate(editor.lines) if item.key == "display_command")
            editor.set_value(display_index, "short")
            self.assertTrue(editor.lines[display_index].active)
            self.assertTrue(editor.toggle_value(show_index))
            editor.save()
            text = path.read_text(encoding="utf-8")
            self.assertIn("show_throwaway=true", text)
            self.assertNotIn("# show_throwaway=true", text)
            self.assertIn("display_command=short", text)
            self.assertNotIn("# display_command=short", text)
            self.assertNotIn("show_throwaway=truex", text)
    def test_config_editor_removes_duplicate_known_keys_on_save(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            path.write_text(
                "display_command=short\n"
                "# display_command=full\n"
                "# show_throwaway=false\n"
                "# show_throwaway=false\n"
                "show_last_used_date=true\n"
                "# show_last_used_date=false\n",
                encoding="utf-8",
            )
            editor = ConfigEditor(path)
            editor.save()
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(sum(line.lstrip("# ").startswith("display_command=") for line in lines), 1)
            self.assertEqual(sum(line.lstrip("# ").startswith("show_throwaway=") for line in lines), 1)
            self.assertEqual(sum(line.lstrip("# ").startswith("show_last_used_date=") for line in lines), 1)


    def test_config_loader_does_not_duplicate_commented_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config"
            path.write_text("# display_command=full\n# show_throwaway=false\n", encoding="utf-8")
            load_config(path)
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text.count("# display_command=full"), 1)
            self.assertEqual(text.count("# show_throwaway=false"), 1)

    def test_codex_discovery_reads_home_and_rollout_messages(self) -> None:
        thread_id = "019e029c-b1e9-7e31-992e-df4638cf8ee8"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "sessions" / "2026" / "11" / "17" / (
                f"rollout-2026-11-17T12-00-00-{thread_id}.jsonl"
            )
            path.parent.mkdir(parents=True)
            records = [
                {
                    "timestamp": "2026-11-17T12:00:01Z",
                    "type": "session_meta",
                    "payload": {"meta": {"session_id": thread_id}},
                },
                {
                    "timestamp": "2026-11-17T12:00:02Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": " First prompt "},
                },
                {
                    "timestamp": "2026-11-17T12:00:02Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "First prompt"}],
                    },
                },
                {
                    "timestamp": "2026-11-17T12:00:03Z",
                    "type": "event_msg",
                    "payload": {
                        "type": "item_completed",
                        "item": {"type": "user_message", "message": "Latest prompt"},
                    },
                },
                "{partial",
                {"type": "unknown", "payload": {"role": "assistant", "content": "ignore"}},
            ]
            path.write_text(
                "\n".join(json.dumps(record) for record in records) + "\n",
                encoding="utf-8",
            )
            os.utime(path, (11, 11))
            with patch.dict(os.environ, {"CODEX_HOME": str(root)}):
                entries = discover_recent("codex", 1)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].session_id, thread_id)
        self.assertEqual(entries[0].command, f"codex resume {thread_id}")
        self.assertEqual(entries[0].description, "Latest prompt")
        self.assertEqual(entries[0].user_queries, ["First prompt", "Latest prompt"])
        self.assertEqual(
            entries[0].inspection_items,
            [
                (1_794_916_802_000_000_000, "query", "First prompt"),
                (1_794_916_803_000_000_000, "query", "Latest prompt"),
            ],
        )
        self.assertEqual(entries[0].last_used_ns, 11_000_000_000)

    def test_codex_default_home_and_filename_fallbacks(self) -> None:
        thread_id = "019e029c-b1e9-7e31-992e-df4638cf8ee8"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / ".codex" / "sessions" / "2026" / "11" / "17" / (
                f"rollout-2026-11-17T12-00-00-{thread_id}_"
                "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl"
            )
            duplicate = path.parent / f"rollout-2026-11-17T12-00-01-{thread_id}.jsonl"
            compressed = root / ".codex" / "sessions" / "2026" / "11" / "17" / (
                "rollout-2026-11-17T12-01-00-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl.zst"
            )
            archived = root / ".codex" / "sessions" / "archived_sessions" / path.name
            unrelated = path.parent / "rollout-not-a-uuid.jsonl"
            path.parent.mkdir(parents=True)
            path.write_text("{malformed\n", encoding="utf-8")
            compressed.write_bytes(b"not decoded")
            duplicate.write_text("{}", encoding="utf-8")
            archived.parent.mkdir(parents=True)
            archived.write_text("{}", encoding="utf-8")
            unrelated.write_text("{}", encoding="utf-8")
            os.utime(path, (3, 3))
            os.utime(duplicate, (5, 5))
            os.utime(compressed, (4, 4))
            with patch.dict(os.environ, {}, clear=True):
                with patch("session_manager.runners.codex.Path.home", return_value=root):
                    sessions = CODEX_RUNNER.discover()
        self.assertEqual(
            {item.session_id for item in sessions},
            {thread_id, "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
        )
        fallback = next(item for item in sessions if item.session_id == thread_id)
        self.assertEqual(fallback.description, "Codex session")
        self.assertEqual(fallback.updated_ns, 5_000_000_000)
        compressed_item = next(
            item for item in sessions if item.session_id == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        )
        self.assertEqual(compressed_item.description, "Codex session")

    def test_cursor_prompt_cleanup_is_runner_specific(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cursor.jsonl"
            path.write_text(
                json.dumps(
                    {
                        "role": "user",
                        "content": "<timestamp>2026-11-16T12:00:00Z</timestamp>"
                        "<user_query> Fix the cursor prompt </user_query>",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            cursor = generic_json_session(
                CURSOR_RUNNER, path, "cursor-id", clean_prompt=clean_prompt
            )
            other = generic_json_session(COPILOT_RUNNER, path, "copilot-id")
        assert cursor is not None
        assert other is not None
        self.assertEqual(cursor.description, "Fix the cursor prompt")
        self.assertIn("<timestamp>", other.description)
        self.assertIn("<user_query>", other.description)
    def test_discovery_preserves_all_user_queries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "copilot.json"
            path.write_text(
                json.dumps(
                    {
                        "sessionId": "copilot-id",
                        "messages": [
                            {"role": "user", "content": "First question"},
                            {"role": "assistant", "content": "Answer"},
                            {"role": "user", "content": "Latest question"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            session = generic_json_session(COPILOT_RUNNER, path)
        assert session is not None
        self.assertEqual(session.user_queries, ("First question", "Latest question"))
    def test_omp_skips_internal_agent_wrapper_prompts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_path = root / "sessions" / "project" / "session.jsonl"
            session_path.parent.mkdir(parents=True)
            records = [
                {"type": "session", "id": "omp-id"},
                {
                    "type": "message",
                    "message": {"role": "user", "content": "Original request"},
                },
                {
                    "type": "message",
                    "synthetic": True,
                    "attribution": "agent",
                    "message": {
                        "role": "user",
                        "content": "**agent**: _thinking:_ internal reasoning",
                    },
                },
                {
                    "type": "message",
                    "synthetic": True,
                    "attribution": "agent",
                    "message": {
                        "role": "user",
                        "content": "**user**: Follow-up request",
                    },
                },
            ]
            session_path.write_text(
                "".join(json.dumps(record) + "\n" for record in records),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                entries = discover_recent("all", runners=("omp",))

        self.assertEqual(entries[0].description, "Follow-up request")
        self.assertEqual(entries[0].user_queries, ["Original request", "Follow-up request"])
        self.assertTrue(all("**agent**" not in text for _, _, text in entries[0].inspection_items))

    def test_omp_discovery_merges_recaps_with_queries(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_path = root / "sessions" / "project" / "session.jsonl"
            session_path.parent.mkdir(parents=True)
            session_path.write_text(
                json.dumps({"type": "session", "id": "omp-id"}) + "\n"
                + json.dumps(
                    {
                        "type": "message",
                        "timestamp": "1970-01-01T00:00:03Z",
                        "message": {"role": "user", "content": "Question"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            database = sqlite3.connect(root / "history.db")
            database.execute(
                "CREATE TABLE session_recaps ("
                "id INTEGER PRIMARY KEY, session_id TEXT, cwd TEXT, "
                "recap TEXT, created_at INTEGER)"
            )
            database.executemany(
                "INSERT INTO session_recaps(session_id, cwd, recap, created_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    ("omp-id", "/", "First recap", 2),
                    ("omp-id", "/", "Latest recap", 4),
                ],
            )
            database.commit()
            database.close()
            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                entries = discover_recent("all", runners=("omp",))
        self.assertEqual(
            entries[0].inspection_items,
            [
                (2_000_000_000, "recap", "First recap"),
                (3_000_000_000, "query", "Question"),
                (4_000_000_000, "recap", "Latest recap"),
            ],
        )
    def test_omp_child_sessions_are_hidden_and_recorded_on_parent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root / "sessions" / "project" / "parent.jsonl"
            child_dir = parent.with_suffix("")
            child_dir.mkdir(parents=True)
            parent.write_text(
                json.dumps({"type": "session", "id": "parent-id"}) + "\n",
                encoding="utf-8",
            )
            (child_dir / "__advisor.jsonl").write_text(
                json.dumps({"type": "session", "id": "advisor-id"}) + "\n",
                encoding="utf-8",
            )
            (child_dir / "Worker.jsonl").write_text(
                json.dumps({"type": "title", "title": "Worker title"}) + "\n"
                + json.dumps({"type": "session", "id": "worker-id"}) + "\n",
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                entries = discover_recent("all", runners=("omp",))

        self.assertEqual([entry.session_id for entry in entries], ["parent-id"])
        children = [
            item[2] for item in entries[0].inspection_items if item[1] == "child"
        ]
        self.assertEqual(len(children), 2)
        self.assertIn("advisor", children)
        self.assertIn("worker Worker: Worker title", children)
    def test_omp_acp_workers_attach_by_parent_session(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = root / "sessions" / "project" / "parent.jsonl"
            parent.parent.mkdir(parents=True)
            parent.write_text(
                json.dumps({"type": "session", "id": "parent-id"}) + "\n",
                encoding="utf-8",
            )
            for folder, child_id in (
                ("-acp-work-worker", "acp-worker"),
                ("-tmp-acp-live-worker", "acp-live"),
            ):
                path = root / "sessions" / folder / f"{child_id}.jsonl"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps({
                        "type": "session",
                        "id": child_id,
                        "parentSession": str(parent),
                    }) + "\n",
                    encoding="utf-8",
                )

            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                entries = discover_recent("all", runners=("omp",))

        self.assertEqual([entry.session_id for entry in entries], ["parent-id"])
        children = [
            item[2] for item in entries[0].inspection_items if item[1] == "child"
        ]
        self.assertEqual(len(children), 2)
        self.assertTrue(any("ACP worker acp-worker" in child for child in children))
        self.assertTrue(any("ACP worker acp-live" in child for child in children))



    def test_inspection_query_navigation(self) -> None:
        self.assertEqual(_inspection_query_index(None, 3, curses.KEY_UP, 2), 2)
        self.assertEqual(_inspection_query_index(2, 3, curses.KEY_UP, 2), 1)
        self.assertEqual(_inspection_query_index(1, 3, curses.KEY_DOWN, 2), 2)
        self.assertEqual(_inspection_query_index(2, 3, curses.KEY_PPAGE, 2), 0)
        self.assertEqual(_inspection_query_index(0, 3, curses.KEY_NPAGE, 2), 2)
        self.assertEqual(_inspection_query_index(4, 20, curses.KEY_NPAGE, 5), 9)
        self.assertEqual(_inspection_query_index(9, 20, curses.KEY_PPAGE, 5), 4)
        self.assertEqual(_inspection_query_index(2, 3, curses.KEY_HOME, 2), 0)
        self.assertEqual(_inspection_query_index(0, 3, curses.KEY_END, 2), 2)


    def test_codex_absent_and_unreadable_roots_are_nonfatal(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(os.environ, {"CODEX_HOME": str(root / "missing")}):
                self.assertEqual(CODEX_RUNNER.discover(), [])
            path = root / "sessions" / "2026" / "11" / "17" / (
                "rollout-2026-11-17T12-00-00-019e029c-b1e9-7e31-992e-df4638cf8ee8.jsonl"
            )
            path.parent.mkdir(parents=True)
            path.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"CODEX_HOME": str(root)}):
                with patch.object(Path, "open", side_effect=PermissionError):
                    self.assertEqual(CODEX_RUNNER.discover(), [])

    def test_discover_recent_merges_harnesses_by_update_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copilot = root / ".copilot" / "history-session-state" / "copilot-id.json"
            omp = root / ".omp" / "sessions" / "-project" / "2026-11-12T00:00:00Z_omp-id.jsonl"
            copilot.parent.mkdir(parents=True)
            omp.parent.mkdir(parents=True)
            copilot.write_text(
                json.dumps(
                    {
                        "sessionId": "copilot-id",
                        "messages": [{"role": "user", "content": "Copilot prompt"}],
                    }
                ),
                encoding="utf-8",
            )
            omp.write_text(
                json.dumps({"type": "session", "id": "omp-id"})
                + "\n"
                + json.dumps(
                    {
                        "type": "message",
                        "message": {"role": "user", "content": "OMP prompt"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(copilot, (1, 1))
            os.utime(omp, (2, 2))
            with patch.object(Path, "home", return_value=root):
                with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root / ".omp")}):
                    entries = discover_recent("all", runners=("copilot", "omp"))
                    newest = discover_recent(1, runners=("copilot", "omp"))
            self.assertEqual([entry.session_id for entry in entries], ["omp-id", "copilot-id"])
            self.assertEqual(newest[0].command, "omp --resume omp-id")

    def test_codex_participates_in_global_order_and_limit(self) -> None:
        thread_id = "019e029c-b1e9-7e31-992e-df4638cf8ee8"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            copilot = root / ".copilot" / "history-session-state" / "copilot-id.json"
            codex = root / ".codex" / "sessions" / "2026" / "11" / "17" / (
                f"rollout-2026-11-17T12-00-00-{thread_id}.jsonl"
            )
            copilot.parent.mkdir(parents=True)
            codex.parent.mkdir(parents=True)
            copilot.write_text(json.dumps({"sessionId": "copilot-id"}), encoding="utf-8")
            codex.write_text(
                json.dumps(
                    {
                        "type": "session_meta",
                        "payload": {"meta": {"id": thread_id}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(copilot, (2, 2))
            os.utime(codex, (3, 3))
            with patch.object(Path, "home", return_value=root):
                with patch.dict(os.environ, {}, clear=True):
                    entries = discover_recent("all", runners=("copilot", "codex"))
                    newest = discover_recent(1, runners=("copilot", "codex"))
        self.assertEqual([entry.runner for entry in entries], ["codex", "copilot"])
        self.assertEqual(len(newest), 1)
        self.assertEqual(newest[0].command, f"codex resume {thread_id}")

    def test_parse_supported_resume_command_shapes(self) -> None:
        for command in (
            "cursor-agent --resume=cursor_1",
            "agent --resume=cursor_1",
            "agent --resume cursor_1",
        ):
            with self.subTest(command=command):
                entry = parse_line(f"{command} Cursor", 1)
                assert entry is not None
                self.assertEqual(entry.runner, "cursor-agent")
                self.assertEqual(entry.session_id, "cursor_1")
                self.assertEqual(entry.command, command)
        self.assertEqual(parse_line("opencode --session ses_1 OpenCode", 1).session_id, "ses_1")
        self.assertEqual(
            parse_line("goose session resume --name goose_1 Goose", 1).session_id,
            "goose_1",
        )

    def test_parse_codex_resume_command_shape(self) -> None:
        entry = parse_line("codex resume codex-id Codex session", 1)
        assert entry is not None
        self.assertTrue(entry.parsed)
        self.assertEqual(entry.runner, "codex")
        self.assertEqual(entry.session_id, "codex-id")
        self.assertEqual(entry.command, "codex resume codex-id")
        self.assertEqual(entry.description, "Codex session")
        self.assertIsNotNone(parse_line("codex", 2))
        self.assertFalse(parse_line("codex", 2).parsed)
        self.assertFalse(parse_line("codex --last", 3).parsed)
        self.assertFalse(parse_line("codex resume --last", 4).parsed)
    def test_parse_resume_commands_with_option_flags(self) -> None:
        before = parse_line("omp --yolo --resume abc --verbose Before and after", 1)
        assert before is not None
        self.assertEqual(before.command, "omp --yolo --resume abc --verbose")
        self.assertEqual(before.description, "Before and after")

        after = parse_line("opencode --fast --session ses_1 --json OpenCode", 2)
        assert after is not None
        self.assertEqual(after.command, "opencode --fast --session ses_1 --json")
        self.assertEqual(after.description, "OpenCode")

    def test_cli_without_selector_uses_only_sessions_file(self) -> None:
        import session_manager.__main__ as main_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_file = root / "sessions.txt"
            config_file = root / "config"
            session_file.write_text("omp --resume local-id Local session\n", encoding="utf-8")
            with patch.object(main_module, "available_harnesses", return_value=("omp",)):
                with patch.object(main_module, "discover_recent", return_value=[]):
                    with patch.object(main_module, "run_tui") as run_tui:
                        with patch.object(main_module.process, "refresh_active"):
                            with patch.object(
                                sys,
                                "argv",
                                [
                                    "aisema",
                                    "--file",
                                    str(session_file),
                                    "--config",
                                    str(config_file),
                                ],
                            ):
                                main_module.main()
            document = run_tui.call_args.args[0]
            self.assertEqual(len(document.ephemeral), 0)
            self.assertEqual(len(document.entries), 1)
    def test_cli_uses_configured_sessions_file_without_file_override(self) -> None:
        import session_manager.__main__ as main_module

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_file = root / "configured-sessions.txt"
            config_file = root / "config"
            session_file.write_text("omp --resume configured Configured session\n", encoding="utf-8")
            config_file.write_text(f"sessions_file={session_file}\n", encoding="utf-8")
            with patch.object(main_module, "available_harnesses", return_value=("omp",)):
                with patch.object(main_module, "discover_recent", return_value=[]):
                    with patch.object(main_module.process, "refresh_active"):
                        with patch.object(main_module, "run_tui") as run_tui:
                            with patch.object(
                                sys,
                                "argv",
                                ["aisema", "--config", str(config_file)],
                            ):
                                main_module.main()
            document = run_tui.call_args.args[0]
            self.assertEqual([entry.session_id for entry in document.entries], ["configured"])


    def test_cli_without_selector_adds_active_sessions(self) -> None:
        import session_manager.__main__ as main_module

        active = parse_line("omp --resume active Active session", 0)
        assert active is not None

        def mark_active(entries) -> None:
            entries[0].active = True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session_file = root / "sessions.txt"
            config_file = root / "config"
            session_file.write_text("", encoding="utf-8")
            with patch.object(main_module, "available_harnesses", return_value=("omp",)):
                with patch.object(main_module, "discover_recent", return_value=[active]):
                    with patch.object(main_module.process, "refresh_active", side_effect=mark_active):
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
                                ],
                            ):
                                main_module.main()
            document = run_tui.call_args.args[0]
            self.assertEqual([entry.session_id for entry in document.ephemeral], ["active"])
            self.assertTrue(document.ephemeral[0].active)

    def test_discover_recent_omp_sessions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "sessions" / "-project" / "2026-11-12T00:00:00Z_abc.jsonl"
            second = root / "sessions" / "-project" / "2026-11-12T00:01:00Z_def.jsonl"
            first.parent.mkdir(parents=True)
            first.write_text(
                json.dumps({"type": "title", "title": "Older"}) + "\n"
                + json.dumps({"type": "session", "id": "abc"}) + "\n",
                encoding="utf-8",
            )
            second.write_text(
                json.dumps({"type": "title", "title": "Newest"}) + "\n"
                + json.dumps({"type": "session", "id": "def"}) + "\n"
                + json.dumps(
                    {
                        "type": "message",
                        "message": {
                            "role": "user",
                            "content": [{"type": "text", "text": "Find this session"}],
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(first, (1, 1))
            os.utime(second, (2, 2))
            with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(root)}):
                entries = discover_recent("omp", 1)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].session_id, "def")
            self.assertEqual(entries[0].description, "Find this session")
            self.assertEqual(entries[0].last_used_ns, 2_000_000_000)


if __name__ == "__main__":
    unittest.main()
