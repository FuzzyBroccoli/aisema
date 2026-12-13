from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shutil
from typing import TYPE_CHECKING
from ..runner_api import DiscoveredSession, NativeFork, Runner, SessionContent, SummaryCommand
from ..runner_helpers import generic_json_session, make_session
from ..runner_commands import context_instruction

RUNNER_API_VERSION = 1

import re
from ..runner_helpers import clean_text

if TYPE_CHECKING:
    from ..process import ProcessMatch, ProcessSnapshot

def clean_prompt(prompt: str) -> str:
    prompt = re.sub(r"<timestamp>.*?</timestamp>", "", prompt, flags=re.DOTALL)
    prompt = re.sub(r"<user_query>(.*?)</user_query>", r"\1", prompt, flags=re.DOTALL)
    return clean_text(prompt)

class CursorAgentRunner(Runner):
    name = 'cursor-agent'
    command_names = ('cursor-agent', 'agent')
    order = 2
    new_session_key = "c"
    display_symbol = "⌖"

    def is_available(self) -> bool:
        return any(shutil.which(name) is not None for name in self.command_names)

    def new_session_command(self) -> str:
        return next(
            (name for name in self.command_names if shutil.which(name) is not None),
            self.command_names[0],
        )

    def resume_command(self, session_id: str) -> str:
        return f"{self.new_session_command()} --resume={session_id}"

    def session_content(self, session_id: str) -> SessionContent:
        from ..session_context import content_from_text

        content = super().session_content(session_id)
        if content.cwd is not None:
            return content
        root = Path.home() / ".cursor" / "chats"
        for project in sorted(root.glob("*")):
            metadata = project / session_id / "meta.json"
            try:
                cwd = content_from_text(metadata.read_text(encoding="utf-8")).cwd
            except (OSError, UnicodeError, ValueError):
                continue
            if cwd is not None:
                return SessionContent(content.text, cwd)
        return content

    def native_fork(self, session_id: str) -> NativeFork:
        return NativeFork(
            (self.new_session_command(), "--resume", session_id), instruction="/fork",
        )

    def context_command(self, context_file: Path) -> tuple[str, ...]:
        return (self.new_session_command(), context_instruction(context_file))

    def summary_command(self, output_file: Path) -> SummaryCommand:
        return SummaryCommand(
            (self.new_session_command(), "--print", "--mode=ask", "--output-format", "text")
        )

    _CREATION_GRACE_NS = 60 * 1_000_000_000

    def _chat_session_creation_times(self) -> dict[str, int]:
        root = Path.home() / ".cursor" / "chats"
        result: dict[str, int] = {}
        try:
            projects = tuple(root.iterdir())
        except OSError:
            return result
        for project in projects:
            try:
                sessions = tuple(project.iterdir())
            except OSError:
                continue
            for session in sessions:
                if not session.is_dir():
                    continue
                mtimes: list[int] = []
                for path in (
                    session,
                    session / "prompt_history.json",
                    session / "store.db",
                ):
                    try:
                        mtimes.append(path.stat().st_mtime_ns)
                    except OSError:
                        continue
                if mtimes:
                    result[session.name] = min(mtimes)
        return result

    def _interactive_processes(self, snapshot: ProcessSnapshot) -> tuple[ProcessMatch, ...]:
        result: list[ProcessMatch] = []
        seen: set[int] = set()
        for name in self.command_names:
            for process in snapshot.by_runner.get(name, ()):
                if process.pid in seen:
                    continue
                seen.add(process.pid)
                arguments = " ".join(process.argv).casefold()
                if "acp" in arguments or "worker-server" in arguments:
                    continue
                result.append(process)
        return tuple(result)

    def _creation_window_processes(
        self, snapshot: ProcessSnapshot
    ) -> dict[str, ProcessMatch]:
        sessions = self._chat_session_creation_times()
        processes = self._interactive_processes(snapshot)
        return {
            session_id: process
            for session_id, created_ns in sessions.items()
            for process in processes
            if process.start_time_ns
            and process.start_time_ns <= created_ns <= process.start_time_ns + self._CREATION_GRACE_NS
        }

    def find_process(self, session_id: str, snapshot: ProcessSnapshot) -> ProcessMatch | None:
        if not session_id:
            return None
        match = super().find_process(session_id, snapshot)
        if match is not None:
            return match
        if self.name not in snapshot.runner_data:
            snapshot.runner_data[self.name] = self._creation_window_processes(snapshot)
        return snapshot.runner_data[self.name].get(session_id)

    def discover_active(self, snapshot: ProcessSnapshot) -> list[DiscoveredSession]:
        creation_times = self._chat_session_creation_times()
        if self.name not in snapshot.runner_data:
            snapshot.runner_data[self.name] = self._creation_window_processes(snapshot)
        sessions = snapshot.runner_data[self.name]
        discovered = {item.session_id: item for item in self.discover()}
        result: list[DiscoveredSession] = []
        for session_id in sorted(sessions):
            if session_id not in creation_times:
                continue
            result.append(
                discovered.get(
                    session_id,
                    make_session(
                        self,
                        None,
                        session_id,
                        "Cursor Agent session",
                        creation_times[session_id],
                    ),
                )
            )
        return result

    def discover(self) -> list[DiscoveredSession]:
        root = Path.home() / ".cursor" / "projects"
        result: list[DiscoveredSession] = []
        if not root.exists():
            return result
        for project in root.iterdir():
            transcript_root = project / "agent-transcripts"
            if not transcript_root.is_dir():
                continue
            for session in transcript_root.iterdir():
                path = session / f"{session.name}.jsonl"
                if not path.is_file():
                    continue
                item = generic_json_session(self, path, session.name, clean_prompt=clean_prompt)
                if item is None:
                    continue
                child_items: list[tuple[int, str, str]] = []
                child_root = session / "subagents"
                try:
                    child_paths = sorted(child_root.glob("*.jsonl"), key=str)
                except OSError:
                    child_paths = []
                for child_path in child_paths:
                    if not child_path.is_file():
                        continue
                    child = generic_json_session(
                        self,
                        child_path,
                        child_path.stem,
                        clean_prompt=clean_prompt,
                    )
                    if child is None:
                        continue
                    child_items.append(
                        (
                            child.updated_ns,
                            "child",
                            f"subagent {child_path.stem}: {child.description}",
                        )
                    )
                if child_items:
                    item = replace(
                        item,
                        inspection_items=tuple(
                            sorted(
                                (*item.inspection_items, *child_items),
                                key=lambda event: event[0],
                            )
                        ),
                    )
                result.append(item)
        return result

RUNNER = CursorAgentRunner()
