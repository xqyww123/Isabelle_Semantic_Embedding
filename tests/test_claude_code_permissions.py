"""The Claude Code driver's sessions, per role: the semantic change gate's judge
has the `verdict` tool and no built-in, the interpretation agent its own tools
and the CLI's; the CLI alone enforces that (`dontAsk`).  Every session starts in
the agent home's empty working directory, loads nothing from disk, has no skills
and runs with the CLI's two switches.
No Isabelle, no model, no store.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_claude_code_permissions.py
"""
from pathlib import Path

import pytest
from claude_agent_sdk import tool

from Isabelle_Semantic_Embedding._paths import semantic_DB_dir
from Isabelle_Semantic_Embedding.interpretation_driver import agent_home
from Isabelle_Semantic_Embedding.interpretation_driver.claude_code import (
    _CLI_BUILTINS, SERVER_NAME, ClaudeCodeDriver)


@tool("verdict", "the judge's tool", {"same": bool, "why": str})
async def _verdict(args):
    return {"content": []}


@tool("answer", "an interpretation tool", {"text": str})
async def _answer(args):
    return {"content": []}


VERDICT, ANSWER = f"mcp__{SERVER_NAME}__verdict", f"mcp__{SERVER_NAME}__answer"

#: role -> (cli_tools, the tools the driver serves, the CLI built-ins it has)
ROLES = {"interpreter": (True, [_answer], _CLI_BUILTINS),
         "judge": (False, [_verdict], frozenset())}


@pytest.fixture(autouse=True)
def _state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _options(role: str):
    cli_tools, tools, _ = ROLES[role]
    driver = ClaudeCodeDriver(model="", system_prompt="", tools=tools, task=None,  # type: ignore[arg-type]
                              on_context_reset=lambda: None, cli_tools=cli_tools)
    return driver._options()  # type: ignore[attr-defined]


@pytest.mark.parametrize("role", ROLES)
def test_a_session_has_exactly_its_role_s_tools(role):
    _, tools, builtins = ROLES[role]
    options = _options(role)
    assert options.tools == sorted(builtins)
    assert options.allowed_tools == sorted(builtins | {f"mcp__{SERVER_NAME}__{t.name}" for t in tools})
    assert options.permission_mode == "dontAsk"
    assert set(options.hooks) == {"PreCompact"}


def test_the_judge_has_no_built_in_and_no_session_has_skills():
    assert _options("judge").tools == []
    assert _options("judge").allowed_tools == [VERDICT]
    assert ANSWER in _options("interpreter").allowed_tools
    assert VERDICT not in _options("interpreter").allowed_tools
    assert all("Skill" not in _options(role).tools for role in ROLES)


@pytest.mark.parametrize("role", ROLES)
def test_a_session_runs_with_the_cli_switches(role):
    env = _options(role).env
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert env["ENABLE_TOOL_SEARCH"] == "false"
    assert env["MAX_MCP_OUTPUT_TOKENS"] == "100000"


@pytest.mark.parametrize("role", ROLES)
def test_a_session_starts_in_the_agent_home_s_empty_directory(role, tmp_path):
    options = _options(role)
    cwd = Path(options.cwd)
    assert cwd == agent_home() / "cwd" and cwd.is_relative_to(tmp_path)
    assert cwd.is_dir() and not any(cwd.iterdir())
    assert options.setting_sources == []


def test_a_removed_working_directory_is_back_at_the_next_session():
    cwd = Path(_options("interpreter").cwd)
    cwd.rmdir()
    assert Path(_options("judge").cwd) == cwd and cwd.is_dir()


@pytest.mark.parametrize("db_dir", [None, "/var/tmp/some-semantic-db"])
def test_the_agent_home_is_not_in_the_semantic_db_directory(db_dir, monkeypatch):
    for var in ("XDG_STATE_HOME", "XDG_CACHE_HOME", "SEMANTIC_DB_DIR"):
        monkeypatch.delenv(var, raising=False)
    if db_dir:
        monkeypatch.setenv("SEMANTIC_DB_DIR", db_dir)
    assert not agent_home().is_relative_to(semantic_DB_dir())
