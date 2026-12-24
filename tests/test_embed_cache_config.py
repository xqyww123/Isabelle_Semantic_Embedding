"""The embedding text cache under LINK_LAYER_PLAN.md D26: the size cap comes from
EMBEDDING_CACHE_SIZE_GIB (default 6 GiB, unparsable values refused) and a text
can be cached with its own expiry (DERIVED_VECTOR_TTL for derived vectors).
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_embed_cache_config.py
"""
import asyncio
import os

import diskcache
import httpx
import numpy as np
import pytest

from Isabelle_Semantic_Embedding import semantic_embedding as se


def test_cache_size_default_is_6_gib(monkeypatch):
    monkeypatch.delenv(se.EMBED_CACHE_SIZE_ENV, raising=False)
    assert se.embed_cache_size_bytes() == 6 * 1024 ** 3
    monkeypatch.setenv(se.EMBED_CACHE_SIZE_ENV, "")
    assert se.embed_cache_size_bytes() == 6 * 1024 ** 3


def test_cache_size_reads_decimal_gib(monkeypatch):
    monkeypatch.setenv(se.EMBED_CACHE_SIZE_ENV, "0.5")
    assert se.embed_cache_size_bytes() == 512 * 1024 ** 2
    monkeypatch.setenv(se.EMBED_CACHE_SIZE_ENV, " 12 ")
    assert se.embed_cache_size_bytes() == 12 * 1024 ** 3


@pytest.mark.parametrize("raw", ["six", "6GiB", "-1", "0"])
def test_cache_size_refuses_bad_values(monkeypatch, raw):
    monkeypatch.setenv(se.EMBED_CACHE_SIZE_ENV, raw)
    with pytest.raises(ValueError, match=se.EMBED_CACHE_SIZE_ENV):
        se.embed_cache_size_bytes()


class _Fake(se.Embedding_Provider):
    """A provider whose backend counts its calls; the YAML lookups are bypassed."""

    def __init__(self):
        self.canonical_model = "fake-model"
        self.model = "fake-model"
        self.dimension = 4
        self.normalize = False
        self.max_request_size = 100
        self.calls = 0

    async def _embed(self, text):
        self.calls += 1
        return se.EmbedResult(np.ones((len(text), 4), dtype=np.float32), len(text))

    async def _log(self, msg):
        pass


def test_expiry_is_per_call(tmp_path, monkeypatch):
    cache = diskcache.Cache(str(tmp_path / "embed_cache"), size_limit=1 << 20)
    monkeypatch.setattr(se.Embedding_Provider, "_cache", cache, raising=False)
    p = _Fake()
    try:
        asyncio.run(p.embed(["entity text"]))
        asyncio.run(p.embed(["derived text"], expire=se.DERIVED_VECTOR_TTL))
        assert p.calls == 2
        _, t_entity = cache.get(("fake-model", "entity text"), expire_time=True)
        _, t_derived = cache.get(("fake-model", "derived text"), expire_time=True)
        assert t_derived - t_entity == pytest.approx(
            se.DERIVED_VECTOR_TTL - se._EMBED_CACHE_TTL, abs=5)
        # A second embedding of either text is a cache hit.
        asyncio.run(p.embed(["entity text", "derived text"]))
        assert p.calls == 2
    finally:
        cache.close()


def test_vector_store_context_and_provider_cache(tmp_path, monkeypatch):
    from Isabelle_Semantic_Embedding import semantics as sem

    class Driver(_Fake):
        API_KEY_ENV_VARS = ()

        def __init__(self, base_url, model):
            super().__init__()
            self.base_url = base_url.rstrip("/")
            self.canonical_model = self.model = model

    class OtherDriver(Driver):
        pass

    drivers = {"fake": Driver, "other": OtherDriver}
    for name, cls in drivers.items():
        monkeypatch.setitem(se.Embedding_Provider.DRIVERS, name, cls)
    monkeypatch.setenv("SEMANTIC_DB_DIR", str(tmp_path))
    monkeypatch.setattr(sem, "reranker_provider", lambda name: name)
    configs = {"a": ("fake", "first/"), "b": ("fake", "second"),
               "c": ("other", "first/"), None: ("fake", "first/")}
    reads = []

    class Connection:
        semantic_vector_store = sem.Connection.semantic_vector_store

        async def config_lookup(self, name, ctxt=None):
            reads.append((name, ctxt))
            driver, url = configs[ctxt]
            return {"Semantic_Embedding.embedding_driver": driver,
                    "Semantic_Embedding.embedding_base_url": url,
                    "Semantic_Embedding.embedding_model": "fake-model",
                    "Semantic_Embedding.reranker_model": f"rank-{ctxt}"}[name]

    async def run():
        conn = Connection()
        stores = {}
        for slot in ("a", "b", "c", "a", None):
            reads.clear()
            store = (await conn.semantic_vector_store() if slot is None
                     else await conn.semantic_vector_store(ctxt=slot))
            driver, url = configs[slot]
            assert type(store.emb_provider) is drivers[driver]
            assert store.emb_provider.base_url == url.rstrip("/")
            assert store.model_name == "fake-model"
            assert stores.setdefault((driver, url), store) is store
            assert await store._get_reranker(slot) == f"rank-{slot}"
            assert sorted(reads) == [(f"Semantic_Embedding.{name}", slot) for name in
                                     ("embedding_base_url", "embedding_driver",
                                      "embedding_model", "reranker_model")]

    asyncio.run(run())


@pytest.mark.parametrize("field", ["data", "results"])     # Fireworks; Cohere, vLLM, ...
def test_reranker_reads_the_scored_documents(monkeypatch, field):
    scored = [{"index": 0, "relevance_score": 0.2}, {"index": 1, "relevance_score": 0.1},
              {"index": 2, "relevance_score": 0.9}]

    def answer(request):
        assert str(request.url).endswith("/v1/rerank")
        return httpx.Response(200, json={"object": "list", "model": "m", field: scored})

    client = httpx.AsyncClient
    monkeypatch.setattr(se.httpx, "AsyncClient",
                        lambda: client(transport=httpx.MockTransport(answer)))
    provider = se.Qwen3_Reranker_8B()
    monkeypatch.setattr(provider, "base_url", "https://rerank.invalid/v1")
    assert asyncio.run(provider.rerank("q", ["a", "b", "c"], 2)) == ([2, 0], [0.9, 0.2])


def test_query_retries_a_short_name_at_the_same_context(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from Isabelle_Semantic_Embedding import semantics as sem

    asked = []

    async def query(connection, kind, name, with_pretty=True, ctxt=None):
        asked.append(("query", name, ctxt))
        if "." in name:
            raise sem.UndefinedEntity(kind, name, "")
        return "text", b"key"

    async def append(text, connection, kind, name, log, ctxt=None):
        asked.append(("definition", name, ctxt))
        return text

    monkeypatch.setattr(sem, "resolve_context_at", lambda at, path, log: (at, None))
    monkeypatch.setattr(sem, "query_by_name_raw", query)
    monkeypatch.setattr(sem, "_append_definition", append)
    tool = sem.mk_query_by_name_tool(SimpleNamespace(server=MagicMock()))
    asyncio.run(tool.handler({"type": "constant", "name": "Foo.bar",
                              "context_at": "here", "show_defs": True}))
    assert asked == [("query", "Foo.bar", "here"), ("query", "bar", "here"),
                     ("definition", "bar", "here")]
