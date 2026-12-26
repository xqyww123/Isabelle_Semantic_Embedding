"""The reranker through Codex (ai-artifacts/CODEX_RERANKER_PLAN.md): its settings, its
prompt, the one process that all searches share, and the pause after a failure.  The
`codex` on the PATH is a stand-in, which does what the search text says: no Codex, no
network.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_codex_reranker.py
"""
import asyncio
import json
import logging
import os
import sys
import time
from types import SimpleNamespace

import pytest

from Isabelle_RPC_Host.universal_key import EntityKind
from Isabelle_Semantic_Embedding import codex_reranker as cr
from Isabelle_Semantic_Embedding import semantic_embedding as se
from Isabelle_Semantic_Embedding.interpretation_driver import agent_cwd, agent_home
from test_link_layer import isolated_db, world  # noqa: F401

FAKE = r'''#!{python}
import json, os, sys, threading, time
log = open({log!r}, "a", buffering=1)
def send(m): sys.stdout.write(json.dumps(m) + "\n"); sys.stdout.flush()
def note(method, **p): send({{"method": method, "params": p}})
log.write(json.dumps({{"start": sys.argv[1:], "home": os.environ["CODEX_HOME"], "cwd": os.getcwd(),
                      "pid": os.getpid()}}) + "\n")
if os.path.exists({log!r} + ".slow_start"): time.sleep(0.5)
if os.path.exists({log!r} + ".bad_start"): sys.exit("error: unknown command")
def end_turn(t, error=None):
    note("turn/completed", threadId=t, turn={{"id": "1", "status": "failed" if error else "completed", "error": error}})
def turn(t, text):
    word, _, rest = text.removeprefix("SEARCH: ").split("\n")[0].partition(" ")
    if word == "die": sys.stderr.write("out of luck\n"); sys.stderr.flush(); os._exit(3)
    if word == "retry":
        note("error", threadId=t, willRetry=True, turnId="1",
             error={{"message": "Reconnecting... 2/5", "additionalDetails": "403 Forbidden", "codexErrorInfo": "other"}})
    if word in ("hang", "retry"): return
    if word == "fail":
        return end_turn(t, {{"message": "It is " + rest, "additionalDetails": None, "codexErrorInfo": json.loads(rest)}})
    if word == "slow": time.sleep(0.4)
    note("item/completed", threadId=t, turnId="1", item={{"type": "userMessage", "id": "0"}})
    note("item/completed", threadId=t, turnId="1", item={{"type": "agentMessage", "id": "1", "text": rest or "2, 1"}})
    end_turn(t)
threads = 0
for line in sys.stdin:
    m = json.loads(line); log.write(line)
    if "method" not in m or "id" not in m: continue
    p, result = m["params"], {{}}
    if m["method"] == "thread/start":
        threads += 1
        if p["model"] == "refused": send({{"id": m["id"], "error": {{"code": -32600, "message": "no such model"}}}}); continue
        result = {{"thread": {{"id": f"t{{threads}}"}}}}
    send({{"id": m["id"], "result": result}})
    if m["method"] == "turn/start":
        threading.Thread(target=turn, args=(p["threadId"], p["input"][0]["text"]), daemon=True).start()
log.write(json.dumps({{"end": os.getpid()}}) + "\n")
'''


class Fake:
    """The stand-in: what its processes were started with and were sent."""

    def __init__(self, tmp_path):
        self.program = tmp_path / "bin" / "codex"
        self.log = tmp_path / "log"
        self.login = tmp_path / "user_codex" / "auth.json"
        for file in (self.program, self.login):
            file.parent.mkdir()
        self.login.write_text("{}")
        self.install()

    def install(self):
        self.program.write_text(FAKE.format(python=sys.executable, log=str(self.log)))
        self.program.chmod(0o755)

    def behave(self, how, on=True):
        file = self.log.with_name(f"log.{how}")
        file.touch() if on else file.unlink()

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def starts(self):
        return [r for r in self.records() if "start" in r]

    def sent(self, method):
        return [r["params"] for r in self.records() if r.get("method") == method]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    fake = Fake(tmp_path)
    monkeypatch.setenv("PATH", str(fake.program.parent), prepend=os.pathsep)
    monkeypatch.setenv("CODEX_HOME", str(fake.login.parent))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(cr, "_client", cr._Client())
    monkeypatch.setattr(cr, "ANSWER_S", 5.0)
    monkeypatch.setattr(cr, "settings_file_path", lambda: "/the/settings")
    return fake


TEXTS = ["lemma a: A\nIt says a.", "lemma b: B\n  It   says b.", "lemma c: C\nIt says c."]


async def search(query, k=2, model=""):
    return await cr.Codex_Reranker(model).rerank(query, TEXTS, k, "theorems")


async def told(query, **kw):
    """What the user is told about a search that fails."""
    with pytest.raises(Exception) as error:
        await search(query, **kw)
    return cr.Codex_Reranker().failure_message(error.value)


def run(main):
    """Run a test's searches, and end the process before the event loop ends."""
    async def ending():
        try:
            return await main
        finally:
            await end_the_process()
    return asyncio.run(ending())


async def end_the_process():
    server = cr._client._server
    if server is not None:
        server.close()
        if server._closing is not None:
            await server._closing


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


# --- the settings and the prompt ------------------------------------------------

@pytest.mark.parametrize("value, model", [
    ("Codex", "gpt-6-luna"), ("Codex.gpt-6-luna", "gpt-6-luna"), ("Codex.gpt-6.3-astra", "gpt-6.3-astra"),
    ("Qwen/Qwen3-Reranker-8B", None), ("Codex-reranker.v1", None), ("jina-reranker-v2.5", None),
    ("codex.gpt-6-luna", None),
])
def test_which_values_mean_codex(world, fake, monkeypatch, value, model):  # noqa: F811
    monkeypatch.setenv("RERANKER_MODEL", value)
    reranker = asyncio.run(world[0]._get_reranker())
    assert isinstance(reranker, cr.Codex_Reranker) == (model is not None)
    if model is not None:
        assert reranker.model == model


@pytest.mark.parametrize("k, n", [(1, 4), (5, 20), (15, 60), (25, 100), (50, 100), (100, 100), (150, 150)])
def test_number_of_candidates(k, n):
    assert cr.Codex_Reranker().candidates(k) == n


def test_the_thread_and_the_prompt(fake):
    assert run(search("x 2, 1")) == [1, 0]
    [start] = fake.starts()
    assert start["start"] == ["app-server"]
    assert start["home"] == str(agent_home() / "codex_reranker") and start["cwd"] == str(agent_cwd())
    home = agent_home() / "codex_reranker"
    assert (home / "auth.json").resolve() == fake.login.resolve()
    assert (home / "config.toml").read_text() == cr.CONFIG
    [thread] = fake.sent("thread/start")
    assert thread == {
        "model": "gpt-6-luna", "ephemeral": True, "sandbox": "read-only", "approvalPolicy": "never",
        "cwd": str(agent_cwd()), "baseInstructions":
            "The message holds a search that a proof author wrote, and numbered candidate Isabelle/HOL "
            "theorems. Pick the 2 candidates that are most relevant to the search. The more relevant a "
            "candidate is, the earlier it comes. Answer with the 2 numbers only, separated by commas, and "
            "nothing else. Do not deliberate: write the numbers at once."}
    [turn] = fake.sent("turn/start")
    assert turn == {"threadId": "t1", "effort": "low", "input": [{"type": "text", "text":
        "SEARCH: x 2, 1\n\n[1] lemma a: A It says a.\n\n[2] lemma b: B It says b.\n\n"
        "[3] lemma c: C It says c.\n\nSEARCH again: x 2, 1\n\nThe 2 numbers, most relevant first:"}]}


@pytest.mark.parametrize("answer, k, order", [
    ("[3], [1]", 2, [2, 0]), ("3, 3, 9, 0", 3, [2, 0, 1]), ("I cannot tell.", 2, [0, 1]), ("1, 2, 3", 1, [0]),
])
def test_numbers_are_checked_and_missing_ones_filled_up(fake, answer, k, order):
    assert run(search("x " + answer, k)) == order


# --- the process ------------------------------------------------------------------

def test_one_process_for_all_searches_each_in_its_own_thread(fake, monkeypatch):
    monkeypatch.setattr(cr, "AT_ONCE", 4)
    monkeypatch.setattr(cr, "_client", cr._Client())

    async def main():
        assert await search("x 1") == [0, 1]
        start = time.monotonic()
        assert await asyncio.gather(*(search(f"slow {i % 3 + 1}", 1) for i in range(8))) == [
            [i % 3] for i in range(8)]
        assert 0.8 <= time.monotonic() - start < 2.4            # 4 at once, not 8 and not 1
        await until(lambda: len(fake.sent("thread/unsubscribe")) == 9)
    run(main())
    assert len(fake.starts()) == 1
    threads = {f"t{i}" for i in range(1, 10)}
    assert {t["threadId"] for t in fake.sent("turn/start")} == threads
    assert {t["threadId"] for t in fake.sent("thread/unsubscribe")} == threads


def ended(fake):
    return sum("end" in r for r in fake.records())


def test_the_process_ends_when_idle_and_the_next_search_starts_one(fake, monkeypatch):
    monkeypatch.setattr(cr, "IDLE_S", 1.5)

    async def main():
        for _ in range(3):                                       # each search begins the time anew
            await search("x")
            await asyncio.sleep(0.6)
        assert len(fake.starts()) == 1 and ended(fake) == 0
        await until(lambda: ended(fake) == 1)
        assert await search("x") == [1, 0]
    run(main())
    assert len(fake.starts()) == 2


def test_a_death_between_searches_costs_nothing(fake):
    async def main():
        await search("x")
        os.kill(fake.starts()[0]["pid"], 9)
        await until(lambda: not cr._client._server.alive)
        assert await search("x") == [1, 0]
    run(main())
    assert len(fake.starts()) == 2


def test_the_first_search_is_cancelled_during_the_start(fake):
    fake.behave("slow_start")

    async def main():
        first = asyncio.create_task(search("x"))
        await until(fake.starts)
        second = asyncio.create_task(search("x"))
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert await second == [1, 0]
    run(main())
    assert len(fake.starts()) == len(fake.sent("thread/start")) == 1


def test_a_cancelled_search_unsubscribes_and_one_beside_it_is_answered(fake):
    async def main():
        await search("x")
        beside = asyncio.create_task(search("slow"))
        running = asyncio.create_task(search("hang"))
        await until(lambda: len(fake.sent("turn/start")) == 3)
        server = cr._client._server
        requests = server._requests
        early = asyncio.create_task(search("hang"))              # cancelled before its thread is there
        while server._requests == requests:
            await asyncio.sleep(0)
        for task in (running, early):
            task.cancel()
        assert await beside == [1, 0]
        await asyncio.wait([running, early])
        assert running.cancelled() and early.cancelled()
        await until(lambda: len(fake.sent("thread/unsubscribe")) == len(fake.sent("thread/start")) == 4)
        assert not cr.Codex_Reranker.paused()
    run(main())
    assert len(fake.sent("turn/start")) == 3 and len(fake.starts()) == 1


# --- when it does not work --------------------------------------------------------

PAUSE = "\nSearches are not reranked for the next 10 minutes."
LASTS = "\nIf this lasts, try `codex` in a terminal: it uses the same login."
CAUSES = {
    "no codex": ("x", {}, 'Isabelle does not find `codex` on its PATH. If your terminal finds it, add the line\n'
                          '  PATH="$PATH:<directory of codex>"\nto /the/settings. If it does not, install Codex '
                          "and run 'codex login'. Then restart Isabelle."),
    "no login": ("x", {}, "Codex's login was not found at {login}. Run 'codex login'. If Codex keeps its login in "
                          'the system keyring (cli_auth_credentials_store), set that to "file" first: Codex runs '
                          "here in a home of its own, which is passed this file."),
    "bad start": ("x", {}, "Codex ended unexpectedly (error: unknown command). If this happens again, update Codex."),
    "refused": ("x", {"model": "refused"}, "Codex answered with an error: no such model" + LASTS),
    "limit": ('fail "usageLimitExceeded"', {},
              'Codex reported an error: It is "usageLimitExceeded"\nReranking works again when the limit of your '
              "plan is reset."),
    "model": ('fail "badRequest"', {}, 'Codex reported an error: It is "badRequest"\nCheck the model in '
              "RERANKER_MODEL: a new one may need a newer Codex."),
    "login": ('fail "unauthorized"', {}, "Codex reported an error: It is \"unauthorized\"\nRun 'codex login'."),
    "other": ('fail {"httpConnectionFailed": {"httpStatusCode": 502}}', {},
              'Codex reported an error: It is {"httpConnectionFailed": {"httpStatusCode": 502}}' + LASTS),
    "silent": ("hang", {}, "Codex gave no answer within 0.7 s." + LASTS),
    "retrying": ("retry", {}, "Codex gave no answer within 0.7 s. Its last error: Reconnecting... 2/5 "
                              "(403 Forbidden)" + LASTS),
    "death": ("die", {}, "Codex ended unexpectedly (out of luck). If this happens again, update Codex."),
}


@pytest.mark.parametrize("cause", CAUSES)
def test_every_failure_is_told_once_and_begins_the_pause(fake, monkeypatch, cause):
    query, kw, message = CAUSES[cause]
    match cause:
        case "no codex":
            fake.program.unlink()
            monkeypatch.setenv("PATH", str(fake.program.parent))
        case "no login": fake.login.unlink()
        case "bad start": fake.behave("bad_start")
        case "silent" | "retrying": monkeypatch.setattr(cr, "ANSWER_S", 0.7)
    monkeypatch.setattr(cr, "AT_ONCE", 3)
    monkeypatch.setattr(cr, "_client", cr._Client())

    async def main():
        # three at once, and two that wait for a place
        started = time.monotonic()
        messages = await asyncio.gather(told(query, **kw), *(told("hang") for _ in range(4)))
        assert [m for m in messages if m is not None] == [message.replace("{login}", str(fake.login)) + PAUSE]
        assert time.monotonic() - started < 2
        assert cr.Codex_Reranker.paused()
        # no delay in the next search, whether it looks before or after
        started = time.monotonic()
        assert await told("hang") is None
        assert time.monotonic() - started < 0.1
        if cause not in ("no codex", "no login", "bad start", "death"):
            await until(lambda: ended(fake) == 1)
    run(main())
    assert len(fake.starts()) == (0 if cause in ("no codex", "no login") else 1)


def test_the_same_failure_is_not_told_again_until_a_search_is_reranked(fake, monkeypatch):
    monkeypatch.setattr(cr, "PAUSE_S", 0.0)
    limit, other = 'fail "usageLimitExceeded"', 'fail "serverOverloaded"'

    async def main():
        assert await told(limit) is not None
        assert await told(limit) is None
        assert await told(other) is not None
        assert await told(limit) is None and await told(other) is None
        assert len(fake.starts()) == 5                          # a new process after every pause
        assert await search("x") == [1, 0]
        assert await told(limit) is not None
    run(main())


def test_waiting_for_a_place_is_no_failure(fake, monkeypatch):
    monkeypatch.setattr(cr, "ANSWER_S", 1.5)
    monkeypatch.setattr(cr, "AT_ONCE", 1)
    monkeypatch.setattr(cr, "_client", cr._Client())

    async def main():
        started = time.monotonic()
        assert await asyncio.gather(*(search("slow") for _ in range(5))) == [[1, 0]] * 5
        assert time.monotonic() - started > cr.ANSWER_S
    run(main())


# --- lookup -----------------------------------------------------------------------

def test_lookup_takes_the_order_and_keeps_the_similarities(world, fake, monkeypatch):  # noqa: F811
    store, conn, _, _ = world
    warnings = []

    async def warning(message):
        warnings.append(message)
    monkeypatch.setattr(conn, "warning", warning, raising=False)
    monkeypatch.setattr(conn, "server", SimpleNamespace(logger=logging.getLogger("test")), raising=False)

    async def found(k, query):
        conn.new_request()
        results, _, _ = await store.lookup(query, k, [EntityKind.THEOREM], interpret_in_auto_embed=False)
        return [(rec.name, score) for score, rec in results]

    async def main():
        query = "x 3, 1"
        unranked = await found(7, query)
        # those without a vector are not reranked, and follow
        texts = [r for r in unranked if r[0] not in ("local.bare", "local.prems")]
        monkeypatch.setenv("RERANKER_MODEL", "Codex")
        assert await found(5, query) == [texts[i] for i in (2, 0, 1, 3, 4)]
        assert "[5] " in fake.sent("turn/start")[-1]["input"][0]["text"]
        assert "theorems. Pick the 5 candidates" in fake.sent("thread/start")[-1]["baseInstructions"]
        assert warnings == []
        # it fails: the order of the embeddings, one warning, and then no reranker at all
        fake.login.unlink()
        await end_the_process()
        assert await found(5, query) == unranked[:5] and await found(5, query) == unranked[:5]
        assert warnings == ["[Semantic_Embedding] Reranker failed, falling back to embedding scores: "
                            + CAUSES["no login"][2].replace("{login}", str(fake.login)) + PAUSE]
        assert await store._get_reranker() is None
    run(main())


def test_the_endpoint_s_failure_is_told_as_before(monkeypatch):
    import httpx
    provider = se.Reranker_Provider("https://rerank.invalid/v1", "m")
    assert provider.failure_message(ValueError("odd")) == "ValueError: odd"
    e = httpx.HTTPStatusError("", request=httpx.Request("POST", "https://rerank.invalid/v1/rerank"),
                              response=(r := httpx.Response(429, text="slow down")))
    r.request = e.request
    assert provider.failure_message(e) == (
        "HTTP 429 from https://rerank.invalid/v1/rerank: slow down" + provider._http_error_hint(e))
