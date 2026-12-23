"""Which conversation a command runs in, from what the harness that runs it says in the environment.

A harness gives the shells of its agent the id of their conversation, under a name of its own (``RUNNERS``). That is
known before anything of the conversation is captured, and a conversation's reference is made of nothing else, so it
can be tagged at once.

An agent that was sent out by another has the conversation that sent it here, not its own. That is the one a person is
in and means by "this one"; and Claude Code's agents are told no other.

Environments are inherited: where one harness was started from another's shell, a command has the variables of both,
and so it has where a terminal was opened from an agent's shell long ago. The inner one is the one that began last,
which is seen by going up through the processes that started this one, to the first that has not all it says yet.
Where they cannot be seen that far, nobody guesses: a tag on another conversation would look like any other tag.

One thing nothing shows: a harness that says the same each time (Gemini CLI, and Pi to a command typed after ``!``),
when it was started from inside itself. What the outer one said is then all there is.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePath

from harnesslog.decoders import HARNESSES

from siftd.ids import canonical_sid, session_ref

Environ = Mapping[str, str]
_LOG_KEYS = {harness.name: harness.key for harness in HARNESSES}


@dataclass(frozen=True)
class Runner:
    """A harness that runs commands: ``names_it`` is the variable that says which conversation they are in, None when
    it says that nowhere. By any of its ``marks`` it is known to be there all the same. ``by_log``: the variable holds
    the path of the conversation's log, not its id."""

    harness: str
    title: str
    names_it: str | None
    marks: tuple[str, ...]
    by_log: bool = False

    @property
    def variables(self) -> tuple[str, ...]:
        return (self.names_it, *self.marks) if self.names_it else self.marks

    def said(self, environ: Environ) -> tuple[str, ...]:
        """What it says in ``environ``, each empty where it does not run."""
        return tuple(environ.get(name, "") for name in self.variables)

    def reference(self, environ: Environ) -> str | None:
        """The conversation it names in ``environ``, None when it names none."""
        if not (said := environ.get(self.names_it or "")):
            return None
        log = _LOG_KEYS[self.harness](PurePath(said)) if self.by_log else None
        return session_ref(self.harness, canonical_sid(self.harness, said, path_key=log))


# Each seen in the harness itself or in its own documentation. Codex and Antigravity give an agent's own id under
# another name (CODEX_THREAD_ID, ANTIGRAVITY_CONVERSATION_ID). Pi's id is not always what its log goes by, and a
# conversation it keeps no log of has no file.
RUNNERS = (
    Runner("claude_code", "Claude Code", "CLAUDE_CODE_SESSION_ID", ("CLAUDECODE",)),
    Runner("codex_cli", "Codex", "CODEX_SESSION_ID", ("CODEX_THREAD_ID",)),
    Runner("pi_agent", "Pi", "PI_SESSION_FILE", ("PI_SESSION_ID", "PI_CODING_AGENT"), by_log=True),
    Runner(
        "antigravity_cli",
        "Antigravity",
        "ANTIGRAVITY_ROOT_CONVERSATION_ID",
        ("ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_AGENT"),
    ),
    Runner("copilot_cli", "Copilot CLI", "COPILOT_AGENT_SESSION_ID", ("COPILOT_CLI",)),
    Runner("opencode", "OpenCode", None, ("OPENCODE_PID", "OPENCODE")),
    Runner("gemini_cli", "Gemini CLI", None, ("GEMINI_CLI",)),
)
_INSTEAD = "Name the conversation by its ID instead"


def current_session(environs: Iterable[Environ]) -> str:
    """The reference of the conversation a command runs in. ``environs`` is its environment, then that of each process
    that started it, as far up as they can be seen.

    LookupError when no harness says which it is, ValueError when several do and the inner one cannot be told.
    """
    going_up = iter(environs)
    environ = next(going_up)
    there = [runner for runner in RUNNERS if any(runner.said(environ))]
    if not there:
        names = ", ".join(f"{runner.names_it} ({runner.title})" for runner in RUNNERS if runner.names_it)
        raise LookupError(f"no harness says which conversation this is: none of {names} is set. {_INSTEAD}")
    runner = there[0] if len(there) == 1 else _inner(there, environ, going_up)
    if (ref := runner.reference(environ)) is None:
        unsaid = f"{runner.names_it} is not set" if runner.names_it else "it gives its commands no id"
        raise LookupError(f"this runs in {runner.title}, which does not say which conversation: {unsaid}. {_INSTEAD}")
    return ref


def _inner(there: list[Runner], environ: Environ, going_up: Iterable[Environ]) -> Runner:
    for outer in going_up:
        if began := [runner for runner in there if runner.said(outer) != runner.said(environ)]:
            if len(began) == 1:
                return began[0]
            break
    several = " and ".join(
        f"{runner.title} ({runner.reference(environ) or 'which conversation, it does not say'}, by "
        f"{', '.join(name for name in runner.variables if environ.get(name))})"
        for runner in there
    )
    raise ValueError(
        f"one harness was started from another here, and which of them runs this command cannot be told: {several}. "
        "Take away what the outer one set (env -u NAME, for each of its names), or name the conversation by its ID"
    )


__all__ = ["RUNNERS", "Environ", "Runner", "current_session"]
