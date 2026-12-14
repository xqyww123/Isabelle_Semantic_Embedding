"""Deterministic driver doubles for live interpretation tests."""
import asyncio
import logging
from types import SimpleNamespace

import numpy as np

import Isabelle_Semantic_Embedding.semantic_interpretation as SI
from Isabelle_Semantic_Embedding.interpretation_driver import InterpretationDriver, accumulate_usage


class _Agent(InterpretationDriver):
    """Answers every entry of the turn with "new <name>"; each turn bills the same."""

    def __init__(self, *, after=None, **kwargs):
        super().__init__(**kwargs)
        self.after = after

    async def run_turn(self, prompt: str) -> None:
        for i in self.task.unanswered_in_batch():
            self.task.on_answer(i, "new " + self.task.entries[i].name)
            if self.after is not None:
                await self.after(self.task, i)
        accumulate_usage(self.task, input_tokens=100, cache_creation_tokens=10,
                         cache_read_tokens=20, output_tokens=30, cost_usd=0.5)


class _Judge(InterpretationDriver):
    """Returns the fixture's per-entity verdict."""

    def __init__(self, *, changed, hold, **kwargs):
        super().__init__(**kwargs)
        self.changed = changed
        self.hold = hold

    async def run_turn(self, prompt: str) -> None:
        name = self.task.entries[0].name
        if self.hold is not None:
            await self.hold(name)
        await self.tools[0].handler({"same": name not in self.changed, "why": f"judged {name}"})
        accumulate_usage(self.task, input_tokens=5, output_tokens=1, cost_usd=0.25)


class _LiveConnection:
    """What interpret_file's live path touches: the host logger, and the prefilter's
    embedding service, whose every pair has the cosine 0.95 (the judge decides)."""

    class server:
        logger = logging.getLogger("semantic_embedding.tests.live_run")
        logger.propagate = False

    async def semantic_vector_store(self, *, warn: bool = True):
        async def embed(docs, *, role):
            return SimpleNamespace(vectors=np.array([[1.0, 0.0], [0.95, (1 - 0.95**2) ** 0.5]]))
        return SimpleNamespace(emb_provider=SimpleNamespace(embed=embed))


def interpret_live(monkeypatch, tmp_path, theory_key, ctx, entries, *,
                   changed=("Tst.c",), batch_size=None, after=None, hold=None):
    monkeypatch.setattr(SI, "interpretation_driver_override", "")
    monkeypatch.delenv("INTERPRETATION_DRIVER", raising=False)
    monkeypatch.setattr(SI, "_JUDGE_SESSIONS", asyncio.Semaphore(4))

    def make(name, *, task, **kw):
        if isinstance(task, SI.JudgeTask):
            return _Judge(task=task, **kw, changed=changed, hold=hold)
        if batch_size is not None:
            task.batch_size = batch_size
        return _Agent(task=task, **kw, after=after)
    monkeypatch.setattr(SI, "make_interpretation_driver", make)
    thy = tmp_path / "T.thy"
    thy.write_text("theory T imports Main begin\nend\n")
    async def run():
        return await asyncio.wait_for(
            SI.interpret_file(_LiveConnection(), str(thy), "Tst.T",  # type: ignore[arg-type]
                              theory_key, entries, migration=ctx), timeout=5)

    return asyncio.run(run())


async def until_written(task, i):
    """Wait until entry `i`'s gate has written it."""
    while task.state[i] != SI._DONE:
        await task.wait_for_progress()


def dry_scan(theory_key, entries, ctx=None) -> int:
    """The scan's seed count, through `interpret_file(..., dry_run=True)`."""
    n = asyncio.run(SI.interpret_file(_LiveConnection(), "/tmp/T.thy", "Tst.T",  # type: ignore[arg-type]
                                      theory_key, entries, dry_run=True, migration=ctx))
    assert isinstance(n, int)
    return n
