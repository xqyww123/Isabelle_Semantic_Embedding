"""The reranker on a ChatGPT model, reached through the user's Codex and its login
(ai-artifacts/CODEX_RERANKER_PLAN.md).

All searches of this host share one `codex app-server` process, each in a thread of its
own.  The process speaks JSON over stdin and stdout, one message a line.  Whatever goes
wrong, the search that met it keeps the order of the embeddings and the reranker pauses.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from typing import Any, ClassVar

from .interpretation_driver import agent_cwd, codex_home
from .semantic_embedding import _MAX_ERROR_BODY, Reranker, settings_file_path

_log = logging.getLogger(__name__)

#: A search is answered within this time, a start of the process included, or it failed.
ANSWER_S = 15.0
#: How long the reranker pauses after a failure.
PAUSE_S = 600.0
#: The process ends after this time without a search.
IDLE_S = 600.0
#: How many searches run at once; more wait.
AT_ONCE = 8

#: In the home and not given with the thread: the process reads it at its start, where
#: it would otherwise fetch plugins and unpack skills.  Codex ignores a feature that it
#: does not know, with a warning (0.179.0).  Each of these was measured to add text to
#: the request, traffic or a process; shell_snapshot runs the user's login shell.
CONFIG = """\
web_search = "disabled"
project_doc_max_bytes = 0
thread_unload_delay_secs = 0

[skills]
include_instructions = false
bundled.enabled = false

[agents]
enabled = false

[analytics]
enabled = false

[features]
apps = false
goals = false
image_generation = false
plugins = false
shell_snapshot = false
shell_tool = false
sleep_tool = false
view_image = false
"""

INSTRUCTION = (
    "The message holds a search that a proof author wrote, and numbered candidate "
    "Isabelle/HOL {kinds}. Pick the {k} candidates that are most relevant to the search. "
    "The more relevant a candidate is, the earlier it comes. Answer with the {k} numbers "
    "only, separated by commas, and nothing else. Do not deliberate: write the numbers "
    "at once.")


# --- user-facing failure text -----------------------------------------------

_MSG_NO_CODEX = (
    "Isabelle does not find `codex` on its PATH. If your terminal finds it, add the line\n"
    "  PATH=\"$PATH:<directory of codex>\"\n"
    "to {settings}. If it does not, install Codex and run 'codex login'. Then restart "
    "Isabelle.")

_MSG_PAUSE = "\nSearches are not reranked for the next {minutes:g} minutes."

_ADVICE = "If this lasts, try `codex` in a terminal: it uses the same login."

#: What to do about an error of a turn, by its codexErrorInfo.
_ADVICE_FOR = {
    "unauthorized": "Run 'codex login'.",
    "usageLimitExceeded": "Reranking works again when the limit of your plan is reset.",
    **dict.fromkeys(("modelNotFound", "badRequest"),
                    "Check the model in RERANKER_MODEL: a new one may need a newer Codex."),
}


class _Failure(Exception):
    """Why a search was not reranked: the cause and what to do, in words for the user.
    Two failures of the same ``kind`` have the same cause."""
    def __init__(self, kind: Any, text: str) -> None:
        super().__init__(text)
        self.kind = kind


class _Untold(Exception):
    """A search was not reranked, and the user knows the cause already."""


def _in_words(error: dict[str, Any]) -> str:
    """What Codex says about an error of a turn."""
    details = error.get("additionalDetails")
    text = error["message"] + (f" ({details})" if details else "")
    return text if len(text) <= _MAX_ERROR_BODY else text[:_MAX_ERROR_BODY] + " ...(truncated)"


# --- the client ---------------------------------------------------------------

def _retrieved(f: asyncio.Future[Any]) -> None:
    """A done callback for what may fail with nobody waiting: keeps asyncio quiet."""
    if not f.cancelled():
        f.exception()


class _App_Server:
    """One `codex app-server` process."""

    def __init__(self) -> None:
        #: until the process ends or is closed, or its start fails
        self.alive = True
        self._process: asyncio.subprocess.Process | None = None
        self._closing: asyncio.Task[None] | None = None
        self._requests = 0
        self._answers: dict[int, asyncio.Future[Any]] = {}     # request -> its answer
        self._events: dict[str, asyncio.Queue[Any]] = {}       # thread -> its notifications
        self._last_words = ""
        # A task of its own: a search that is cancelled stops waiting, the others go on.
        self._started = asyncio.create_task(self._start())
        self._started.add_done_callback(_retrieved)

    async def _start(self) -> None:
        try:
            program = shutil.which("codex")
            if program is None:
                raise _Failure("no codex", _MSG_NO_CODEX.format(settings=settings_file_path() or (
                    "etc/settings in the directory `isabelle getenv ISABELLE_HOME_USER` prints")))
            try:
                home = codex_home("codex_reranker", CONFIG)
            except FileNotFoundError as e:
                raise _Failure("no login", str(e)) from e
            # Without its log, stderr holds only why it ended.
            self._stderr = tempfile.TemporaryFile()
            self._process = await asyncio.create_subprocess_exec(
                program, "app-server", cwd=agent_cwd(),
                env={**os.environ, "CODEX_HOME": str(home), "RUST_LOG": "off"},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=self._stderr, limit=1 << 26)         # a message can be a long line
            self._reader = asyncio.create_task(self._read())
            await self._request("initialize", clientInfo={
                "name": "isabelle_semantic_embedding", "title": "Isabelle Semantic Embedding",
                "version": "0"})
            self._send({"method": "initialized"})
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        """End the process; what still waits for it fails."""
        self.alive = False
        for answer in self._answers.values():
            if not answer.done():
                answer.set_exception(self._ended())
        for events in self._events.values():
            events.put_nowait(None)
        if self._process is not None and self._closing is None:
            assert self._process.stdin is not None
            self._process.stdin.close()
            self._closing = asyncio.create_task(self._wait_for_the_end())

    async def _wait_for_the_end(self) -> None:
        assert self._process is not None
        try:
            await asyncio.wait_for(self._process.wait(), 5)
        except TimeoutError:
            self._process.terminate()

    def _ended(self) -> _Failure:
        return _Failure("ended", f"Codex ended unexpectedly{self._last_words}. If this happens "
                                 "again, update Codex.")

    def _send(self, message: dict[str, Any]) -> None:
        assert self._process is not None and self._process.stdin is not None
        self._process.stdin.write((json.dumps(message) + "\n").encode())

    def _request(self, method: str, **params: Any) -> asyncio.Future[Any]:
        """Send a request; the future is its result, or fails."""
        if not self.alive:
            raise self._ended()
        self._requests += 1
        answer = self._answers[self._requests] = asyncio.get_running_loop().create_future()
        self._send({"id": self._requests, "method": method, "params": params})
        return answer

    async def _read(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        try:
            async for line in self._process.stdout:
                message = json.loads(line)
                if "method" not in message:
                    answer = self._answers.pop(message["id"])
                    if answer.done():                       # the search was cancelled
                        pass
                    elif "error" in message:
                        error = message["error"]
                        answer.set_exception(_Failure(
                            ("request", error["code"]),
                            f"Codex answered with an error: {_in_words(error)}\n{_ADVICE}"))
                    else:
                        answer.set_result(message["result"])
                elif "id" in message:                       # a request to us
                    self._send({"id": message["id"],
                                "error": {"code": -32601, "message": "not supported"}})
                else:
                    events = self._events.get(message.get("params", {}).get("threadId"))
                    if events is not None:
                        events.put_nowait(message)
            if self.alive:
                self._stderr.seek(0)
                words = self._stderr.read().decode(errors="replace").strip()[-_MAX_ERROR_BODY:]
                self._last_words = f" ({words})" if words else ""
        finally:
            self.close()

    async def ask(self, model: str, instruction: str, message: str) -> str:
        """The model's answer to ``message``, in a thread of its own."""
        error: dict[str, Any] | None = None                 # the last one it reported
        try:
            async with asyncio.timeout(ANSWER_S):
                # asyncio.wait never cancels what it waits for.  asyncio.shield neither, but
                # Python 3.14 logs its failure once the search is cancelled.
                await asyncio.wait([self._started])
                self._started.result()
                started = self._request(
                    "thread/start", model=model, baseInstructions=instruction,
                    ephemeral=True, sandbox="read-only", approvalPolicy="never",
                    cwd=str(agent_cwd()))
                try:
                    await asyncio.wait([started])
                    thread = started.result()["thread"]["id"]
                    events = self._events[thread] = asyncio.Queue()
                    await self._request("turn/start", threadId=thread, effort="low",
                                        input=[{"type": "text", "text": message}])
                    text = ""
                    while (event := await events.get()) is not None:
                        params = event["params"]
                        match event["method"]:
                            case "error":
                                error = params["error"]
                            case "item/completed" if params["item"]["type"] == "agentMessage":
                                text = params["item"]["text"]
                            case "turn/completed":
                                if params["turn"]["status"] == "completed":
                                    return text
                                raise self._turn_failure(
                                    params["turn"]["error"] or {"message": "the turn was interrupted"})
                    raise self._ended()
                finally:
                    # Also when the search is cancelled before its thread is there.
                    started.add_done_callback(self._leave)
        except TimeoutError:
            raise _Failure("no answer", f"Codex gave no answer within {ANSWER_S:g} s."
                           + (f" Its last error: {_in_words(error)}" if error else "")
                           + "\n" + _ADVICE) from None

    def _leave(self, started: asyncio.Future[Any]) -> None:
        """Unsubscribe from the thread, which Codex then unloads when its turn is over."""
        if started.exception() is None:
            thread = started.result()["thread"]["id"]
            self._events.pop(thread, None)
            if self.alive:
                self._request("thread/unsubscribe", threadId=thread).add_done_callback(_retrieved)

    @staticmethod
    def _turn_failure(error: dict[str, Any]) -> _Failure:
        info = error.get("codexErrorInfo")
        advice = _ADVICE_FOR.get(info, _ADVICE) if isinstance(info, str) else _ADVICE
        return _Failure(("turn", info), f"Codex reported an error: {_in_words(error)}\n{advice}")


class _Client:
    """The searches of this host: their process, their places, and the pause."""

    def __init__(self) -> None:
        self._places = asyncio.Semaphore(AT_ONCE)
        self._server: _App_Server | None = None
        self._idle: asyncio.TimerHandle | None = None
        self._paused_until = 0.0
        #: the kinds of failures that the user was told since a search was last reranked
        self._told: list[Any] = []

    @property
    def paused(self) -> bool:
        return time.monotonic() < self._paused_until

    async def ask(self, model: str, instruction: str, message: str) -> str:
        async with self._places:
            if self.paused:
                raise _Untold
            if self._server is None or not self._server.alive:
                self._server = _App_Server()
            if self._idle is not None:
                self._idle.cancel()
            self._idle = asyncio.get_running_loop().call_later(IDLE_S, self._server.close)
            try:
                answer = await self._server.ask(model, instruction, message)
            except Exception as e:
                raise self._pause(e) from e
            self._told.clear()
            return answer

    def _pause(self, e: Exception) -> Exception:
        """What the search that failed with ``e`` raises.  The first failure begins the
        pause; those of the searches beside it follow from the end of the process."""
        if self.paused:
            return _Untold()
        self._paused_until = time.monotonic() + PAUSE_S
        assert self._server is not None
        self._server.close()
        if not isinstance(e, _Failure):
            e = _Failure(type(e).__name__, f"{type(e).__name__}: {e}\n{_ADVICE}")
        if e.kind in self._told:
            _log.warning("Codex reranker, the same failure again: %s", e)
            return _Untold()
        self._told.append(e.kind)
        return _Failure(e.kind, str(e) + _MSG_PAUSE.format(minutes=PAUSE_S / 60))


_client = _Client()


class Codex_Reranker(Reranker):
    """A model that the user's Codex reaches with their ChatGPT login."""
    CANDIDATES_PER_RESULT: ClassVar[int] = 4
    DEFAULT_MODEL = "gpt-6-luna"

    def __init__(self, model: str = "") -> None:
        self.model = model or self.DEFAULT_MODEL

    @staticmethod
    def paused() -> bool:
        """Whether searches go on without the reranker, after a failure."""
        return _client.paused

    async def rerank(self, query: str, texts: list[str], k: int, kinds: str) -> list[int]:
        candidates = [f"[{i}] {' '.join(text.split())}" for i, text in enumerate(texts, 1)]
        answer = await _client.ask(
            self.model, INSTRUCTION.format(kinds=kinds, k=k),
            "\n\n".join([f"SEARCH: {query}", *candidates, f"SEARCH again: {query}",
                         f"The {k} numbers, most relevant first:"]))
        picked = [i for n in re.findall(r"\d+", answer) if 0 <= (i := int(n) - 1) < len(texts)]
        # Repeated numbers count once, and the best of the embeddings fill missing places.
        return list(dict.fromkeys(picked + list(range(len(texts)))))[:k]

    def failure_message(self, e: Exception) -> str | None:
        return None if isinstance(e, _Untold) else str(e)
