import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from session_manager import process
from session_manager.model import parse_line
from session_manager.runner_registry import load_registry
from session_manager.runners.cursor_agent import RUNNER


class CursorAgentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="aisema-cursor-")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.enterContext(patch("session_manager.runners.cursor_agent.Path.home", return_value=self.home))
        registry = load_registry(self.home / "plugins")
        self.enterContext(patch("session_manager.runner_registry._registry", registry))

    def start_process(self, executable, files):
        path = self.home / executable
        path.symlink_to(sys.executable)
        child = subprocess.Popen(
            [str(path), "-c", "import json, os, sys; "
             "files = [open(path) for path in json.loads(os.environ['CURSOR_OPEN_FILES'])]; "
             "print('ready', flush=True); sys.stdin.readline()"],
            env=dict(os.environ, CURSOR_OPEN_FILES=json.dumps([str(path) for path in files])),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        def cleanup():
            if child.poll() is None:
                child.terminate()
            child.communicate(timeout=5)
        self.addCleanup(cleanup)
        self.assertEqual(child.stdout.readline(), "ready\n")
        return child

    def store(self, session_id, filename="store.db", root=None):
        path = (root or self.home / ".cursor" / "chats") / "project" / session_id / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        return path

    def test_alias_only_installation_is_available_with_usable_commands(self):
        alias = self.home / "agent"
        alias.symlink_to(sys.executable)
        with patch.dict(os.environ, PATH=str(self.home)):
            self.assertTrue(RUNNER.is_available())
            self.assertEqual(RUNNER.new_session_command(), "agent")
            self.assertEqual(RUNNER.resume_command("chat"), "agent --resume=chat")
            (self.home / "cursor-agent").symlink_to(sys.executable)
            self.assertEqual(RUNNER.new_session_command(), "cursor-agent")
            self.assertEqual(RUNNER.resume_command("chat"), "cursor-agent --resume=chat")
        with patch.dict(os.environ, PATH=str(self.home / "missing")):
            self.assertFalse(RUNNER.is_available())

    def test_agent_argv_session_id_marks_entry_active(self):
        running = process.ProcessMatch(101, ("agent", "--resume=chat-123"), 1_000_000_000)
        snapshot = process.ProcessSnapshot(
            processes=(running,),
            by_runner={"agent": (running,)},
            command_lines={running.pid: "agent --resume=chat-123"},
        )
        entry = parse_line("agent --resume=chat-123 Alias", 1)
        assert entry is not None

        process.refresh_active([entry], snapshot)

        self.assertTrue(entry.active)

    def test_creation_window_pairs_agent_with_new_chat_store(self):
        store = self.store("chat-123")
        created_ns = store.stat().st_mtime_ns
        os.utime(store.parent, ns=(created_ns, created_ns))
        transcript = self.home / ".cursor" / "projects" / "project" / "agent-transcripts" / "chat-123"
        transcript.mkdir(parents=True)
        (transcript / "chat-123.jsonl").write_text(
            json.dumps({"id": "chat-123", "messages": [{"role": "user", "content": "Build the feature"}]})
            + "\n",
            encoding="utf-8",
        )
        running = process.ProcessMatch(
            101,
            ("agent",),
            created_ns - 30 * 1_000_000_000,
        )
        snapshot = process.ProcessSnapshot(
            processes=(running,),
            by_runner={"agent": (running,)},
            command_lines={running.pid: "agent"},
        )

        match = RUNNER.find_process("chat-123", snapshot)

        self.assertEqual(match, running)
        active = RUNNER.discover_active(snapshot)
        self.assertEqual([item.session_id for item in active], ["chat-123"])
        self.assertEqual(active[0].description, "Build the feature")

    def test_creation_window_rejects_old_store_and_worker_processes(self):
        store = self.store("old-chat")
        created_ns = store.stat().st_mtime_ns
        os.utime(store.parent, ns=(created_ns, created_ns))
        old = process.ProcessMatch(
            101,
            ("agent",),
            created_ns - 61 * 1_000_000_000,
        )
        worker = process.ProcessMatch(
            102,
            ("agent", "worker-server"),
            created_ns - 30 * 1_000_000_000,
        )
        snapshot = process.ProcessSnapshot(
            processes=(old, worker),
            by_runner={"agent": (old, worker)},
            command_lines={
                old.pid: "agent",
                worker.pid: "agent worker-server",
            },
        )

        self.assertIsNone(RUNNER.find_process("old-chat", snapshot))

    def test_creation_window_keeps_concurrent_interactive_sessions_active(self):
        first = self.store("first-chat")
        first_ns = first.stat().st_mtime_ns
        os.utime(first.parent, ns=(first_ns, first_ns))
        second = self.store("second-chat")
        second_ns = second.stat().st_mtime_ns
        os.utime(second.parent, ns=(second_ns, second_ns))
        first_process = process.ProcessMatch(101, ("agent",), first_ns - 30_000_000_000)
        second_process = process.ProcessMatch(102, ("cursor-agent",), second_ns - 30_000_000_000)
        snapshot = process.ProcessSnapshot(
            processes=(first_process, second_process),
            by_runner={"agent": (first_process,), "cursor-agent": (second_process,)},
            command_lines={101: "agent", 102: "cursor-agent"},
        )

        self.assertIsNotNone(RUNNER.find_process("first-chat", snapshot))
        self.assertIsNotNone(RUNNER.find_process("second-chat", snapshot))



    def test_subagents_are_attached_to_parent_session(self):
        root = self.home / ".cursor" / "projects" / "project" / "agent-transcripts"
        parent_dir = root / "session-1"
        parent_dir.mkdir(parents=True)
        (parent_dir / "session-1.jsonl").write_text(
            json.dumps({"id": "session-1", "messages": [
                {"role": "user", "content": "Parent prompt"},
            ]}) + "\n",
            encoding="utf-8",
        )
        child_dir = parent_dir / "subagents"
        child_dir.mkdir()
        (child_dir / "child-1.jsonl").write_text(
            json.dumps({"id": "child-1", "messages": [
                {"role": "user", "content": "Child prompt"},
            ]}) + "\n",
            encoding="utf-8",
        )

        entries = RUNNER.discover()

        self.assertEqual([entry.session_id for entry in entries], ["session-1"])
        self.assertEqual(
            [item[2] for item in entries[0].inspection_items if item[1] == "child"],
            ["subagent child-1: Child prompt"],
        )

if __name__ == "__main__":
    unittest.main()
