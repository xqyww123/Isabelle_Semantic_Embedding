"""The Codex driver's sessions: the driver starts Codex in a home of its own in the
agent home, holding a link to the user's login, re-made at every start; a missing
login fails before anything starts; the thread pins the effort and loads no skill
listing and no AGENTS.md; the session runs in the agent home's working directory.
No Codex process, no model, no store.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_codex_session.py
"""
import asyncio
from pathlib import Path

import pytest

pytest.importorskip("openai_codex")

from Isabelle_Semantic_Embedding.interpretation_driver import agent_cwd, agent_home, codex_home
from Isabelle_Semantic_Embedding.interpretation_driver import codex
from Isabelle_Semantic_Embedding.interpretation_driver.config import Pricing
from Isabelle_Semantic_Embedding.semantic_interpretation import FatalAgentError


@pytest.fixture
def user_login(tmp_path, monkeypatch):
    """The user's Codex login, in a Codex home of the test's; the agent home too."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "user_codex"))
    monkeypatch.setattr(codex, "pricing_of", lambda model: Pricing(0.0, 0.0, 0.0))
    login = tmp_path / "user_codex" / "auth.json"
    login.parent.mkdir()
    login.write_text("{}")
    return login


def _driver():
    return codex.CodexDriver(model="", system_prompt="", tools=[], task=None,  # type: ignore[arg-type]
                             on_context_reset=lambda: None)


class _Started(Exception):
    pass


@pytest.fixture
def started(monkeypatch):
    """What entering a driver started: stand-ins record the MCP server's start and
    the Codex client's config, and entering stops at the client's start."""
    log = []

    class Server:
        @staticmethod
        async def get_or_create():
            log.append("server")
            return Server()

        def allocate_session_id(self):
            return "s"

        async def register_session(self, *args):
            return "http://127.0.0.1:1/mcp/s"

        async def unregister_session(self, session_id):
            pass

    class Codex:
        def __init__(self, config=None):
            log.append(config)

        async def __aenter__(self):
            raise _Started

    monkeypatch.setattr(codex, "InterpretationMCPServer", Server)
    monkeypatch.setattr(codex, "AsyncCodex", Codex)
    return log


def test_the_driver_starts_codex_in_its_own_home_and_working_directory(user_login, started):
    with pytest.raises(_Started):
        asyncio.run(_driver().__aenter__())
    config = started[-1]
    assert config.env == {"CODEX_HOME": str(agent_home() / "codex")}
    assert config.cwd == str(agent_cwd())


def test_codex_s_home_holds_a_link_to_the_user_s_login(user_login):
    home = codex_home("codex")
    assert home == agent_home() / "codex"
    assert (home / "auth.json").is_symlink()
    assert (home / "auth.json").resolve() == user_login.resolve()
    assert sorted(p.name for p in home.iterdir()) == ["auth.json"]
    # another home beside it, with a configuration
    home = codex_home("other", "a = 1\n")
    assert home == agent_home() / "other"
    assert sorted(p.name for p in home.iterdir()) == ["auth.json", "config.toml"]
    assert (home / "config.toml").read_text() == "a = 1\n"


def test_the_link_is_re_made_at_every_start(user_login, tmp_path):
    home = codex_home("codex")
    (home / "auth.json").unlink()
    (home / "auth.json").symlink_to(tmp_path / "elsewhere.json")
    codex_home("codex")
    assert (home / "auth.json").resolve() == user_login.resolve()


def test_a_missing_login_fails_before_anything_starts(user_login, started):
    user_login.unlink()
    with pytest.raises(FatalAgentError, match="Semantic interpretation failed: Codex's login was not "
                                              f"found at {user_login}. Run 'codex login'."):
        asyncio.run(_driver().__aenter__())
    assert started == []


def test_the_thread_pins_the_effort_and_loads_no_skills_and_no_agents_md(user_login):
    options = _driver()._thread_options("http://127.0.0.1:1/mcp/s")  # type: ignore[attr-defined]
    config = options["config"]
    assert config["model_reasoning_effort"] == codex.CodexDriver.EFFORT == "high"  # type: ignore[attr-defined]
    assert config["skills"] == {"include_instructions": False}
    assert config["project_doc_max_bytes"] == 0
    assert Path(options["cwd"]) == agent_cwd()
