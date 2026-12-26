"""Driver abstraction for the semantic-interpretation (deformalization) agent.

A driver's whole job is "send one user prompt and run it until the model stops".
Everything around that -- batching, missing-entry retries, usage-limit waits,
client recycling, the completeness invariant -- stays in the driver-agnostic
``_run_agent`` / ``interpret_file`` of :mod:`..semantic_interpretation`, so a new
driver only has to implement :meth:`InterpretationDriver.run_turn`.

INVARIANT: this module must NEVER import a concrete driver.  Concrete drivers
import ``semantic_interpretation`` (for the failure classes and
``AgentTask``) and ``semantic_interpretation`` imports this module, so
an eager ``from . import claude_code`` here would close the cycle at import
time.  ``make_interpretation_driver`` imports lazily instead, which keeps it
open -- the same shape as ``make_embedding_provider``
(``semantic_embedding.py``), which loads ``drivers/<name>.py`` on demand.

NB this is a DIFFERENT abstraction from the ``drivers/`` subpackage: that one is
the embedding layer's ``Embedding_Provider`` (text -> vector).  This one is the
interpretation layer's agent backend (Isabelle entity -> English).
"""

from __future__ import annotations

import importlib
import os
import re
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import platformdirs

if TYPE_CHECKING:
    from claude_agent_sdk import SdkMcpTool

    from ..semantic_interpretation import AgentTask


def agent_home() -> Path:
    """The user's directory for what the agent CLIs need besides the user's own
    configuration: `cwd/` and Codex's homes.  Not in the semantic DB directory,
    which the snapshot upload publishes whole."""
    return Path(platformdirs.user_state_dir("Isabelle_Semantic_Embedding", "Qiyuan")) / "agent_home"


def agent_cwd() -> Path:
    """The working directory of every agent session: an empty directory outside any
    repository, made anew if it was removed.  The CLIs read instructions (CLAUDE.md,
    AGENTS.md), settings and skills from their working directory and its parents."""
    d = agent_home() / "cwd"
    d.mkdir(parents=True, exist_ok=True)
    return d


_MSG_NO_CODEX_LOGIN = (
    "Codex's login was not found at {path}. Run 'codex login'. If Codex keeps its "
    "login in the system keyring (cli_auth_credentials_store), set that to \"file\" "
    "first: Codex runs here in a home of its own, which is passed this file.")


def codex_home(name: str, config: str | None = None) -> Path:
    """A home of Codex for our sessions, `<agent home>/<name>`: Codex reads its config,
    instructions and skills from its home, and finds only the user's login here, and
    ``config`` as its `config.toml`.  Two versions of Codex must not share a home.
    Raises FileNotFoundError, whose text is for the user, when there is no login.

    The login is a link to the user's `auth.json`, so a re-login is seen.  Codex saves
    auth.json through the link (strace): 0.144.4 with open(O_WRONLY|O_CREAT|O_TRUNC),
    0.179.0 with a rename in the directory that the link points to.  So a save by
    either side updates the one file.  Both files are re-made on every call,
    atomically: no stale link survives, and processes starting at once are safe."""
    user_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    login = (user_home / "auth.json").absolute()
    if not login.is_file():
        raise FileNotFoundError(_MSG_NO_CODEX_LOGIN.format(path=login))
    home = agent_home() / name
    home.mkdir(parents=True, exist_ok=True)
    suffix = uuid.uuid4().hex
    link = home / f"auth.json.{suffix}"
    link.symlink_to(login)
    os.replace(link, home / "auth.json")
    if config is not None:
        written = home / f"config.toml.{suffix}"
        written.write_text(config, encoding="utf-8")
        os.replace(written, home / "config.toml")
    return home


#: The MCP server name, and hence the flat tool names the model sees
#: (`mcp__isabelle_semantics__answer`).  One string for every backend: the
#: system prompt, the batch prompts and the answer tool's own replies address
#: the tools by those names, and the Claude Code driver derives its permission
#: set from them (`mcp__<SERVER_NAME>__<tool>` for each tool it serves).
SERVER_NAME = "isabelle_semantics"

DRIVERS: dict[str, type["InterpretationDriver"]] = {}


def register_interpretation_driver(name: str):
    """Register a driver class under its user-facing name.

    The name is what the Isabelle config option / env var carries and what is
    stored alongside the interpretation cost, so it is CamelCase (``ClaudeCode``,
    ``Codex``) rather than the module basename."""
    def deco(cls: type[InterpretationDriver]) -> type[InterpretationDriver]:
        cls.NAME = name
        DRIVERS[name] = cls
        return cls
    return deco


def _module_basename(name: str) -> str:
    """``ClaudeCode`` -> ``claude_code``.

    The user-facing driver name is CamelCase while Python module files are
    snake_case, so the lazy import derives one from the other instead of keeping
    a second table that could drift from the ``@register_interpretation_driver``
    decorators."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def resolve_interpretation_driver_class(name: str) -> type[InterpretationDriver] | None:
    """The driver class for `name`, importing its module on first use.

    Returns None when there is no such driver, so a caller can report the names
    there are.  A driver that EXISTS but cannot be imported raises instead --
    that is a backend whose optional dependency is not installed, and reporting
    it as an unknown name would send the user looking for a typo."""
    cls = DRIVERS.get(name)
    if cls is not None:
        return cls
    module = _module_basename(name)
    if not (Path(__file__).parent / f"{module}.py").exists():
        return None
    importlib.import_module(f".{module}", __package__)
    return DRIVERS.get(name)


def available_interpretation_drivers() -> list[str]:
    """Every driver name this package can serve.

    For REPORTING an unknown name only -- it imports every module in the package
    to find out, whereas the happy path imports exactly one.  A module that
    cannot be imported (an optional dependency of some other backend) is skipped:
    it must not stop us naming the backends that do work.  Modules that are not
    drivers at all simply register nothing, which is why there is no second list
    of driver names here to drift from the decorators."""
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.stem.startswith("_"):
            continue
        try:
            importlib.import_module(f".{path.stem}", __package__)
        except Exception:
            continue
    return sorted(DRIVERS)


def make_interpretation_driver(
    name: str,
    *,
    model: str,
    system_prompt: str,
    tools: list["SdkMcpTool[Any]"],
    task: "AgentTask",
    on_context_reset: Callable[[], None],
    cli_tools: bool = True,
) -> InterpretationDriver:
    cls = resolve_interpretation_driver_class(name)
    if cls is None:
        raise ValueError(
            f"unknown interpretation driver {name!r}; "
            f"known drivers: {available_interpretation_drivers()}")
    return cls(model=model, system_prompt=system_prompt, tools=tools,
               task=task, on_context_reset=on_context_reset, cli_tools=cli_tools)


class InterpretationDriver(ABC):
    """One agent backend for the interpretation loop.

    Constructed once per attempt: ``_run_agent`` builds a FRESH instance for
    every recycle, so a driver may keep per-session state (a client, a thread, a
    subprocess) in ``__aenter__`` without having to reset it."""

    #: user-facing name, set by @register_interpretation_driver
    NAME: str = ""

    #: model used when the driver spec names none (`Codex` rather than
    #: `Codex.gpt-5.6`).  Which model is sensible is the backend's own business,
    #: so a shared default would be a model name from one backend handed to
    #: another.  A backend that has its own default-model setting may keep this
    #: empty, meaning "pass no model and let the backend pick" (ClaudeCode: the
    #: CLI's configured default) -- such a driver must backfill task.model with
    #: the model that actually ran, so provenance never records an empty name.
    DEFAULT_MODEL: str = ""

    #: whether this backend tells us when it compacts the conversation, i.e.
    #: whether `on_context_reset` is ever called.  The desugar tool spends
    #: tokens once per constant only while someone can clear its record of what
    #: it has already explained; a backend that compacts silently must have it
    #: explain every time (see `mk_desugar_and_explain_tool`'s `dedup`).
    REPORTS_CONTEXT_RESET: bool = False

    @classmethod
    def canonical_model(cls, model: str) -> str:
        """The model name to run AND to record: what keeps task.model, the
        priced name and the name sent to the API one string.

        Applied at BOTH doors -- `interpret_file` before it builds the task,
        and `__init__` for every other way a driver is constructed -- so it
        MUST be idempotent; an override that is not would make the two doors
        disagree again.  The base rule is the whitespace-and-default one; a
        driver with user-facing shorthands expands them on top of it."""
        return (model or "").strip() or cls.DEFAULT_MODEL

    def __init__(self, *, model: str, system_prompt: str,
                 tools: list["SdkMcpTool[Any]"],
                 task: "AgentTask",
                 on_context_reset: Callable[[], None],
                 cli_tools: bool = True) -> None:
        # The spec may name only the backend ("Codex"), leaving the model to
        # it.  Same normalisation as interpret_file's, by construction.
        self.model = self.canonical_model(model)
        self.system_prompt = system_prompt
        self.tools = tools
        self.task = task
        # Whether the agent may use the backend's own built-in tools (reading
        # files, shell, web) besides `tools`: the interpretation agent may,
        # the judge -- one pair of texts, one `verdict` tool -- may not.
        # Without it, Claude Code and DeepSeek define no built-in (`tools`);
        # Codex keeps its built-ins in every role, limited to reading by its
        # read-only sandbox (a recorded deviation, SEMANTIC_CHANGE_GATE_PLAN §5.5).
        self.cli_tools = cli_tools
        # Called just BEFORE the backend compacts the conversation.  It is the
        # fifth channel because what it resets -- the desugar tool's
        # already-annotated-constant set -- is a bare local of `interpret_file`,
        # reachable through neither `task` nor the tool objects.
        self.on_context_reset = on_context_reset

    async def __aenter__(self) -> "InterpretationDriver":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    @abstractmethod
    async def run_turn(self, prompt: str) -> None:
        """Send one user prompt and run it until the model stops.

        Must accumulate this turn's usage into ``self.task`` and flush it with
        ``write_cost()`` (see `accumulate_usage`) -- the gates write answers as
        they arrive, so their cost has to be just as eagerly persisted.  On
        failure it must raise one of ``semantic_interpretation``'s five failure
        classes; anything else falls into ``_run_agent``'s bounded catch-all."""
        raise NotImplementedError


def accumulate_usage(task: "AgentTask", *,
                     input_tokens: int = 0,
                     cache_creation_tokens: int = 0,
                     cache_read_tokens: int = 0,
                     output_tokens: int = 0,
                     cost_usd: float = 0.0,
                     **raw: Any) -> None:
    """Add one turn's usage to `task` and flush it to the theory record.

    `raw` is backend-specific detail of the turn (a session id, a running
    total, a per-model breakdown), written to the `turn` event only (§3.12).

    Two accumulators, deliberately: ``total_*`` is the pending delta that
    ``write_cost`` folds into LMDB and then zeroes, ``run_*`` is the whole
    invocation's cost and is never reset (it is what ``interpret_file`` reports
    as ``current_cost``).

    Flushing every turn -- rather than once at the end -- is what makes an
    interrupt safe: the parallel scheduler kills the run by design, and answers
    already written to LMDB become free cache hits on resume, so the cost that
    produced them must already be recorded."""
    task.total_input_tokens += input_tokens
    task.total_cache_creation_tokens += cache_creation_tokens
    task.total_cache_read_tokens += cache_read_tokens
    task.total_output_tokens += output_tokens
    task.total_cost_usd += cost_usd
    task.run_input_tokens += input_tokens
    task.run_cache_creation_tokens += cache_creation_tokens
    task.run_cache_read_tokens += cache_read_tokens
    task.run_output_tokens += output_tokens
    task.run_cost_usd += cost_usd
    task.write_cost()
    task.log_turn(input_tokens=input_tokens, cache_creation_tokens=cache_creation_tokens,
                  cache_read_tokens=cache_read_tokens, output_tokens=output_tokens,
                  cost_usd=cost_usd, **raw)
