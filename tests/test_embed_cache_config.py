"""The embedding text cache under LINK_LAYER_PLAN.md D26: the size cap comes from
EMBEDDING_CACHE_SIZE_GIB (default 6 GiB, unparsable values refused) and a text
can be cached with its own expiry (DERIVED_VECTOR_TTL for derived vectors); and
the settings of the reranker (README §5.6), its requests and its advice on errors.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_embed_cache_config.py
"""
import asyncio
import json
import os

import diskcache
import httpx
import numpy as np
import pytest

from Isabelle_Semantic_Embedding import embedding_config as cfg
from Isabelle_Semantic_Embedding import semantic_embedding as se
from Isabelle_Semantic_Embedding._user_config import User_Config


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
                    "Semantic_Embedding.reranker_model": f"rank-{ctxt}",
                    "Semantic_Embedding.reranker_base_url": f"http://{ctxt}/v1"}[name]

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
            reranker = await store._get_reranker(slot)
            assert (reranker.model, reranker.base_url) == (f"rank-{slot}", f"http://{slot}/v1")
            assert sorted(reads) == [(f"Semantic_Embedding.{name}", slot) for name in
                                     ("embedding_base_url", "embedding_driver",
                                      "embedding_model", "reranker_base_url",
                                      "reranker_model")]

    asyncio.run(run())


# --- the reranker: README §5.6 ------------------------------------------------

FIREWORKS = "https://api.fireworks.ai/inference/v1"
RERANKER = "Qwen/Qwen3-Reranker-8B"


@pytest.fixture
def reranker_env(monkeypatch):
    for name in ("MODEL", "BASE_URL", "API_KEY"):
        monkeypatch.delenv(f"RERANKER_{name}", raising=False)
    # the bundled template, not the copy of this machine's user
    monkeypatch.setattr(cfg, "_CONFIG", User_Config(
        "embedding_config_template.yaml", "EMBEDDING_CONFIG_PATH", lambda: None))
    monkeypatch.delenv("EMBEDDING_CONFIG_PATH", raising=False)
    return monkeypatch


def the_reranker(options=None, embedding_url=FIREWORKS, embedding_key="emb-key"):
    """The reranker a search uses under these Isabelle options; None for no connection."""
    from types import SimpleNamespace
    from Isabelle_Semantic_Embedding.semantics import Semantic_Vector_Store

    async def config_lookup(name, ctxt=None):
        assert ctxt == "slot"
        return options.get(name.removeprefix("Semantic_Embedding."), "")
    store = SimpleNamespace(
        connection=None if options is None else SimpleNamespace(config_lookup=config_lookup),
        emb_provider=SimpleNamespace(base_url=embedding_url, api_key=embedding_key))
    return asyncio.run(Semantic_Vector_Store._get_reranker(store, "slot"))


def answered(monkeypatch, answer):
    client = httpx.AsyncClient
    monkeypatch.setattr(se.httpx, "AsyncClient",
                        lambda: client(transport=httpx.MockTransport(answer)))


def test_reranker_is_off_by_default(reranker_env):
    assert the_reranker() is None and the_reranker({}) is None
    reranker_env.setenv("RERANKER_MODEL", "")
    reranker_env.setenv("RERANKER_BASE_URL", "https://env.invalid/v1")
    reranker_env.setenv("RERANKER_API_KEY", "key")
    assert the_reranker({"reranker_base_url": "https://option.invalid/v1"}) is None


def test_reranker_settings_option_before_variable_before_default(reranker_env):
    reranker_env.setenv("RERANKER_MODEL", "env-model")
    for options in (None, {}):
        r = the_reranker(options)
        assert (r.model, r.base_url) == ("env-model", FIREWORKS)
    reranker_env.setenv("RERANKER_BASE_URL", "https://env.invalid/v1")
    assert the_reranker({}).base_url == "https://env.invalid/v1"
    r = the_reranker({"reranker_model": "option-model",
                      "reranker_base_url": "https://option.invalid/v1"})
    assert (r.model, r.base_url) == ("option-model", "https://option.invalid/v1")


@pytest.mark.parametrize("url, embedding_url, shared", [
    (FIREWORKS, FIREWORKS, True),
    ("https://API.fireworks.ai:443/other/v1", FIREWORKS, True),
    ("http://localhost:8000/v1", "http://localhost:8000", True),
    ("http://localhost:8001/v1", "http://localhost:8000/v1", False),
    ("http://api.fireworks.ai/inference/v1", FIREWORKS, False),       # not over plain HTTP
    ("https://api.jina.ai/v1", FIREWORKS, False),
    (FIREWORKS, "https://api.openai.com/v1", False),
])
def test_the_embedding_key_goes_to_its_own_service_only(reranker_env, url, embedding_url, shared):
    reranker_env.setenv("RERANKER_MODEL", RERANKER)
    reranker_env.setenv("RERANKER_BASE_URL", url)
    assert the_reranker(None, embedding_url).api_key == ("emb-key" if shared else None)
    reranker_env.setenv("RERANKER_API_KEY", "own-key")
    assert the_reranker(None, embedding_url).api_key == "own-key"


def test_the_keys_are_stripped(reranker_env):
    from Isabelle_Semantic_Embedding.semantics import _resolve_embedding_config
    reranker_env.setenv("RERANKER_MODEL", RERANKER)
    reranker_env.setenv("RERANKER_API_KEY", "own-key\r")
    assert the_reranker().api_key == "own-key"
    reranker_env.setenv("RERANKER_API_KEY", " ")
    assert the_reranker().api_key == "emb-key"
    reranker_env.setenv("EMBEDDING_API_KEY", "emb-key ")
    assert asyncio.run(_resolve_embedding_config(None))[3] == "emb-key"


def test_the_gemini_key_is_not_for_the_default_reranker(reranker_env):
    reranker_env.setenv("RERANKER_MODEL", RERANKER)
    gemini = se.Gemini_Embedding(FIREWORKS, "gemini-embedding-2-preview", "google-key")
    assert gemini.base_url == se._GEMINI_DEFAULT_ENDPOINT
    assert the_reranker(None, gemini.base_url, gemini.api_key).api_key is None


def test_canonical_name_is_mapped_with_an_old_config_copy(reranker_env, tmp_path):
    template = cfg._CONFIG.template_path().read_text(encoding="utf-8")
    line = f"      {RERANKER}: fireworks/qwen3-reranker-8b\n"
    assert template.count(line) == 1
    copy = tmp_path / "embedding_config"
    copy.write_text(template.replace(line, ""), encoding="utf-8")
    reranker_env.setenv("EMBEDDING_CONFIG_PATH", str(copy))
    assert RERANKER not in cfg.load_embedding_config()["providers"]["api.fireworks.ai"]["normalization"]
    assert se.Reranker_Provider(FIREWORKS, RERANKER).model == "fireworks/qwen3-reranker-8b"
    assert se.Reranker_Provider("https://vllm.invalid/v1", RERANKER).model == RERANKER
    # the user's own entry comes first
    copy.write_text(template.replace(line, f"      {RERANKER}: mine\n"), encoding="utf-8")
    cfg.load_embedding_config(force_reload=True)
    assert se.Reranker_Provider(FIREWORKS, RERANKER).model == "mine"


@pytest.mark.parametrize("url, field, extra", [
    (FIREWORKS, "data", {"task": "the task", "return_documents": False}),
    ("https://rerank.invalid/v1/", "results", {}),
])
def test_reranker_request_and_answer(reranker_env, url, field, extra):
    scored = [{"index": 0, "relevance_score": 0.2}, {"index": 1, "relevance_score": 0.1},
              {"index": 2, "relevance_score": 0.9}]
    sent = []

    def answer(request):
        sent.append((str(request.url), request.headers["Authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"object": "list", "model": "m", field: scored})

    answered(reranker_env, answer)
    provider = se.Reranker_Provider(url, "m", "key")
    assert asyncio.run(provider.rerank("q", ["a", "b", "c"], 2, "the task")) == ([2, 0], [0.9, 0.2])
    assert sent == [(url.rstrip("/") + "/rerank", "Bearer key",
                     {"model": "m", "query": "q", "documents": ["a", "b", "c"], "top_n": 2} | extra)]


@pytest.mark.parametrize("k, n", [(1, 2), (5, 10), (15, 30), (50, 100), (99, 100), (100, 100), (150, 150)])
def test_number_of_reranked_candidates(k, n):
    from Isabelle_Semantic_Embedding.semantics import _rerank_candidates
    assert _rerank_candidates(k) == n


@pytest.mark.parametrize("status", [401, 404, 429])
def test_reranker_advice_names_its_own_settings(reranker_env, status):
    answered(reranker_env, lambda request: httpx.Response(status))
    provider = se.Reranker_Provider(FIREWORKS, "m")
    with pytest.raises(httpx.HTTPStatusError) as error:
        asyncio.run(provider.rerank("q", ["a"], 1, "t"))
    hint = provider._http_error_hint(error.value)
    assert not any(w in hint for w in ("embedding_", "EMBEDDING_", "retry"))
    assert {401: "RERANKER_API_KEY=", 404: "Semantic_Embedding.reranker_model / reranker_base_url",
            429: "check your account balance"}[status] in hint
    embedding = se.OpenAI_Embedding_Provider(FIREWORKS, "Qwen/Qwen3-Embedding-8B", "")
    hint = embedding._http_error_hint(error.value)
    assert {401: "EMBEDDING_API_KEY=", 404: "Semantic_Embedding.embedding_model / embedding_base_url",
            429: "will wait several seconds and retry"}[status] in hint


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
