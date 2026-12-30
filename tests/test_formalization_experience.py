"""Experiences of two categories (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §12, the
tests of §9 steps 1 and 2): the record's category, the key and the document text,
reading by category, writing through write_experience and its rule, the embedding
service failing, and isabelle-semantics' experiences / remove / orphans.  Declared
experiences (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §16, the engine's part): reading
them, what travels, their records, the duplicate check, prune / remove / the export.
An isolated layered DB, a fake connection and a fake provider; no Isabelle, no API.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_formalization_experience.py
"""
import asyncio
import hashlib
from argparse import Namespace

import diskcache
import lmdb
import msgpack
import numpy as np
import pytest

import Isabelle_Semantic_Embedding.experience_store as ES
import Isabelle_Semantic_Embedding.semantic_embedding as SE
import Isabelle_Semantic_Embedding.semantics as S
import Isabelle_Semantic_Embedding.snapshot_sync as SS
from Isabelle_RPC_Host.universal_key import EntityKind, xor_theory_prefix
from Isabelle_Semantic_Embedding import isabelle_semantics as cli
from Isabelle_Semantic_Embedding.document_text import document_text_of, experience_document_text
from Isabelle_Semantic_Embedding.experience_index import _GLOBAL, Experience_Index
from layered_db import cache, mk_system, reset_singletons  # noqa: F401

D = 64
A_HASH = bytes.fromhex("22" * 16)
B_HASH = bytes.fromhex("44" * 16)


def run(coro):
    return asyncio.run(coro)


def vec(text: str) -> np.ndarray:
    """The fake embedding of a text: a unit vector drawn from its last line, which in
    an experience's document text and in the duplicate check's query is when to use."""
    seed = int.from_bytes(hashlib.sha256(text.splitlines()[-1].encode()).digest()[:8], "little")
    v = np.random.default_rng(seed).standard_normal(D).astype(np.float32)
    return v / np.linalg.norm(v)


def declared_digest(entries: list) -> bytes:
    """The fake Experience.declared_digest of some declarations: empty for none."""
    return hashlib.sha256(b"".join(sorted(e[0] for e in entries))).digest()[:16] if entries else b""


class FakeConnection:
    """Answers Experience.constituents with `constituents` (or every pattern
    containing "BAD" as unreadable), Context.loaded_theory_hashes with `loaded`,
    Context.experiences with hit rate 1 for each candidate, and the three callbacks
    of declared experiences from `declared`, (ctxt, category) -> the records
    Experience.declared_records answers; counts every callback."""

    def __init__(self):
        self.calls: list[str] = []
        self.store_contexts: list = []
        self.read_in: list = []          # the (ctxt, patterns) of Experience.constituents
        self.constituents = [("Tst.A", A_HASH)]
        self.loaded = [A_HASH]
        self.declared: dict = {}
        self.experiences_asked: list = []     # the candidates of Context.experiences
        self.store = None
        self.unconfigured = False         # semantic_vector_store resolves the configuration
        self.warnings: list[str] = []
        self.request_state = {}

    async def callback(self, name, arg):
        self.calls.append(name)
        if name == "Experience.constituents":
            _ctxt, patterns = arg
            self.read_in.append(arg)
            bad = [f"Could not parse pattern \"{p}\"." for p in patterns if "BAD" in p]
            return ([], bad) if bad else (self.constituents, [])
        if name == "Context.loaded_theory_hashes":
            return self.loaded
        if name == "Context.experiences":
            _ctxt, (_pats, available) = arg
            self.experiences_asked.append(available)
            return [(uk, 1.0) for uk, _ in available]
        if name == "Experience.declared_digest":
            return declared_digest(self.declared.get(arg, []))
        if name == "Experience.declared_keys":
            entries = self.declared.get(arg, [])
            return declared_digest(entries), [e[0] for e in entries]
        if name == "Experience.declared_records":
            ctxt, keys = arg
            return [e for (c, _), entries in self.declared.items() if c == ctxt
                    for e in entries if e[0] in keys]
        if name == "Semantic_Store.excluded_theory_names":
            return []
        return [], []

    async def semantic_vector_store(self, *, ctxt=None, warn=True):
        self.store_contexts.append(ctxt)
        if self.unconfigured:
            await S._resolve_embedding_config(self, ctxt=ctxt, warn=warn)
        return self.store

    def new_request(self):
        self.request_state = {}

    async def config_lookup(self, name, ctxt=None):
        return None

    async def tracing(self, msg):
        pass

    async def warning(self, msg):
        self.warnings.append(msg)


@pytest.fixture
def world(cache, tmp_path):  # noqa: F811
    """A store over the test's own DB with the fake provider and connection."""
    class Provider(SE.Embedding_Provider):
        def __init__(self):
            self.canonical_model = "fake-model"
            self.model = "fake-model"
            self.dimension = D
            self.normalize = False
            self.max_request_size = 100
            self.default_score, self.default_local_score = 0.1, 0.3

        async def _embed(self, text):
            return SE.EmbedResult(np.stack([vec(t) for t in text]), len(text))

        async def _log(self, msg):
            pass

    embed_cache = diskcache.Cache(str(tmp_path / "embed_cache"), size_limit=1 << 24)
    SE.Embedding_Provider._cache = embed_cache
    ES._declared_keys.clear()
    conn = FakeConnection()
    conn.store = S.Semantic_Vector_Store(emb_provider=Provider(), connection=conn)
    yield conn
    SE.Embedding_Provider._cache = None
    embed_cache.close()


def write(conn, category, name, when, experience="Do this.", patterns=None,
          created=None, pending=None, ctxt="ctxt"):
    """write_experience, its state given or fresh; returns (outcome, pending, created)."""
    created = {} if created is None else created
    if category == "proof" and patterns is None:
        patterns = ["f ?x"]
    outcome, pending = run(ES.write_experience(conn, ctxt, category, name, when,
                                               experience, patterns, created, pending))
    return outcome, pending, created


def exp_record(category, name="e", when="When.", patterns=None, consts=()):
    return S.SemanticRecord(
        EntityKind.EXPERIENCE, name, None, when, None, list(consts), "Do this.",
        (patterns or ["f ?x"]) if category == "proof" else None,
        experience_category=None if category == "proof" else category)


def stored_names(category):
    keys = sorted(Experience_Index.all_keys())
    return sorted(r.name for r in S.Semantic_DB.get_many(keys)
                  if r is not None and S.experience_category_of(r) == category)


# --- §3.1: the record ---------------------------------------------------------

def test_a_record_of_sixteen_fields_reads_as_a_proof_experience():
    rec = exp_record("proof")
    raw = S.pack_fields(msgpack.unpackb(S.Semantic_DB._encode(rec))[:16])
    old = S.Semantic_DB._decode(raw)
    assert old.experience_category is None and S.experience_category_of(old) == "proof"
    assert old == rec


def test_a_record_of_seventeen_fields_reads_as_an_agents():
    rec = exp_record("formalization")
    raw = S.pack_fields(msgpack.unpackb(S.Semantic_DB._encode(rec))[:17])
    assert S.Semantic_DB._decode(raw) == rec and rec.declared is None


@pytest.mark.parametrize("category", ["proof", "formalization"])
def test_each_category_decodes_to_what_was_encoded(category):
    rec = exp_record(category)
    raw = S.Semantic_DB._encode(rec)
    assert len(msgpack.unpackb(raw)) == S.RECORD_FIELD_COUNT == 20
    assert S.Semantic_DB._decode(raw) == rec
    assert S.experience_category_of(S.Semantic_DB._decode(raw)) == category


def test_the_category_is_a_field_of_the_embedded_document():
    with pytest.raises(AssertionError):
        S.Semantic_DB._check_raw_put_grant("test", ["experience_category"])


# --- §3.3 item 3: the document text -----------------------------------------------

def test_the_document_text_of_each_category():
    proof = exp_record("proof", when="Proving a derivative.", patterns=["DERIV ?f ?x :> ?D"])
    assert document_text_of(proof) == experience_document_text(
        ["DERIV ?f ?x :> ?D"], "Proving a derivative.")
    assert document_text_of(proof._replace(goal_patterns=None)) is None
    assert document_text_of(exp_record("formalization", when="Stating a property of `card A`.")) == (
        "This is an experience that aims to help formalize mathematics in Isabelle.\n"
        "The experience should be used in the following situation:\n"
        "Stating a property of `card A`.")


# --- §3.2: the key ------------------------------------------------------------------

def test_the_key_of_a_formalization_experience(cache):  # noqa: F811
    key = ES.experience_key("formalization", [], "n", "When.", "Do this.", [])
    assert key[:16] == bytes(16) and key[16] == int(EntityKind.EXPERIENCE)
    assert key != ES.experience_key("proof", [], "n", "When.", "Do this.", [])
    # whitespace is normalised, as in AoA's key
    assert key == ES.experience_key("formalization", [], " n ", "When.\n", "Do  this.", [])
    assert SS._ships_predicate()(key, S.Semantic_DB._encode(exp_record("formalization")))


# --- §3.3 item 1: reading by category --------------------------------------------

def store_both(conn):
    """One proof experience of theory A, one global proof experience, one
    formalization experience; returns their keys."""
    p = ES.experience_key("proof", [("Tst.A", A_HASH)], "p", "When p.", "Do this.", ["f ?x"])
    g = ES.experience_key("proof", [], "g", "When g.", "Do this.", ["?P"])
    f = ES.experience_key("formalization", [], "f", "When f.", "Do this.", [])
    for key, rec in ((p, exp_record("proof", "p", "When p.", consts=[("Tst.A", A_HASH)])),
                     (g, exp_record("proof", "g", "When g.", patterns=["?P"])),
                     (f, exp_record("formalization", "f", "When f."))):
        run(ES.put_experience(conn.store, key, rec))
    return p, g, f


def test_each_category_reads_its_own_experiences(world):
    p, g, f = store_both(world)
    world.calls.clear()
    assert run(world.store._experience_hits(["g ?y", "h ?z"], "ctxt", "formalization")) == {f: 1.0}
    assert world.calls == ["Experience.declared_digest"]     # the one round trip: the declarations
    assert run(world.store._experience_hits([], "ctxt", "proof")) == {p: 1.0, g: 1.0}


def test_lookup_returns_the_experiences_of_the_hosts_category(world):
    p, g, f = store_both(world)
    kinds = [EntityKind.EXPERIENCE]

    def found(**kw):
        results, _, _ = run(world.store.lookup("When f.", 10, kinds, interpret_in_auto_embed=False,
                                               ctxt="ctxt", **kw))
        return sorted(r.name for _, r in results)
    assert found() == []                                         # no category: none
    world.calls.clear()
    assert found(experience_category="formalization", term_patterns=["g ?y", "h ?z"]) == ["f"]
    assert "Context.loaded_theory_hashes" not in world.calls
    assert "Context.experiences" not in world.calls
    assert found(experience_category="proof") == ["g", "p"]


def test_the_reranker_is_told_of_the_experiences(world, monkeypatch):
    p, g, f = store_both(world)
    asked = []

    class Rerank(SE.Reranker_Provider):
        async def rerank(self, query, docs, k, kinds):
            asked.append(kinds)
            return [1, 0]

    async def get_reranker(ctxt):
        return Rerank("", "")

    kinds = [EntityKind.EXPERIENCE, EntityKind.THEOREM]

    def found():
        results, _, _ = run(world.store.lookup("When g.", 10, kinds,
                                               S.Semantic_Vector_Store.Restricted([]),
                                               interpret_in_auto_embed=False,
                                               ctxt="ctxt", experience_category="proof"))
        return [(r.name, score) for score, r in results]
    unranked = found()
    assert [name for name, _ in unranked] == ["g", "p"]
    monkeypatch.setattr(world.store, "_get_reranker", get_reranker)
    assert found() == unranked[::-1]            # the reranker's order, the same scores
    assert asked == ["experiences and theorems"]


# --- §4.2 and §4.3: writing -------------------------------------------------------

@pytest.mark.parametrize("field", ["name", "when_to_use", "experience"])
def test_an_empty_field_is_refused(world, field):
    args = {"name": "n", "when_to_use": "When.", "experience": "Do this."} | {field: "  "}
    outcome, pending, _ = write(world, "formalization", args["name"], args["when_to_use"],
                                args["experience"])
    assert outcome == ES.Empty_Field(field) and pending is None
    assert stored_names("formalization") == []


def test_a_proof_experience_needs_a_pattern(world):
    assert write(world, "proof", "n", "When.", patterns=[])[0] == ES.Empty_Field("patterns")
    assert write(world, "proof", "n", "When.", patterns=[" "])[0] == ES.Empty_Field("patterns")


def test_an_unreadable_pattern_is_refused_with_isabelles_lines(world):
    shown = ES.Pending_Refusal("other", {})
    outcome, pending, _ = write(world, "proof", "n", "When.", patterns=["f ?x", "BAD(", "BAD)"],
                                pending=shown)
    assert outcome == ES.Unreadable_Patterns(['Could not parse pattern "BAD(".',
                                              'Could not parse pattern "BAD)".'])
    assert pending is shown
    assert stored_names("proof") == []


def test_a_proof_experience_takes_its_theories_from_isabelle(world):
    outcome, _, _ = write(world, "proof", "deriv", "Proving a derivative.",
                          patterns=["DERIV ?f ?x :> ?D"])
    assert isinstance(outcome, ES.Saved)
    assert world.store_contexts == ["ctxt"]
    assert world.read_in == [("ctxt", ["DERIV ?f ?x :> ?D"])]
    assert outcome.key[:16] == xor_theory_prefix([A_HASH])
    assert S.Semantic_DB[outcome.key].theory_constituents == [("Tst.A", A_HASH)]
    assert outcome.key in Experience_Index.user_bucket(A_HASH)


def test_a_formalization_experience_needs_no_constituents(world):
    world.calls.clear()
    outcome, _, created = write(world, "formalization", "card", "Stating a property of `card A`.",
                                ctxt="theory_slot")
    assert world.store_contexts == ["theory_slot"]
    assert isinstance(outcome, ES.Saved) and created == {"card": outcome.key}
    assert world.calls == ["Experience.declared_digest"]     # for the duplicate check
    rec = S.Semantic_DB[outcome.key]
    assert rec.theory_constituents == [] and rec.goal_patterns is None
    assert rec.experience_category == "formalization"
    assert outcome.key in Experience_Index.user_bucket(_GLOBAL)


def test_the_identical_call_twice_updates_and_leaves_one_record(world):
    first, _, created = write(world, "formalization", "card", "When.")
    second, pending, _ = write(world, "formalization", "card", "When.", created=created)
    assert isinstance(first, ES.Saved) and second == ES.Updated(first.key) and pending is None
    assert stored_names("formalization") == ["card"]


def test_a_name_this_agent_created_is_replaced(world):
    first, _, created = write(world, "formalization", "card", "When.", "First.")
    second, _, _ = write(world, "formalization", "card", "When.", "Second.", created=created)
    assert isinstance(second, ES.Updated) and second.key != first.key
    assert S.Semantic_DB[first.key] is None and S.Semantic_DB[second.key].experience == "Second."
    assert created == {"card": second.key}


def test_a_possible_duplicate_is_refused_then_confirmed_by_its_name(world):
    a, _, _ = write(world, "formalization", "a", "Same situation.")
    created: dict = {}
    refused, pending, _ = write(world, "formalization", "b", "Same situation.", "Other.",
                                created=created)
    assert isinstance(refused, ES.Possible_Duplicate)
    assert [(k, r.name) for k, r in refused.overlap] == [(a.key, "a")]
    assert pending == ES.Pending_Refusal("b", {"a": {a.key}})
    assert stored_names("formalization") == ["a"]
    # Under the rule, another name right after the refusal is checked (§4.3, the
    # first difference from AoA's adjacency) ...
    other, still, _ = write(world, "formalization", "c", "Same situation.", "Third.",
                            created=created, pending=pending)
    assert isinstance(other, ES.Possible_Duplicate)
    assert still == ES.Pending_Refusal("c", {"a": {a.key}})
    # ... and the refused name confirms that its experience is new.
    confirmed, cleared, _ = write(world, "formalization", "c", "Same situation.", "Third.",
                                  created=created, pending=still)
    assert isinstance(confirmed, ES.Saved) and cleared is None
    assert stored_names("formalization") == ["a", "c"]


def test_a_name_the_refusal_showed_is_replaced_at_once(world):
    a, _, _ = write(world, "formalization", "a", "Same situation.", "Old.")   # another agent's
    _, pending, created = write(world, "formalization", "b", "Same situation.")
    improved, cleared, _ = write(world, "formalization", "a", "Same situation.", "Improved.",
                                 created=created, pending=pending)
    assert isinstance(improved, ES.Updated) and cleared is None
    assert S.Semantic_DB[a.key] is None
    assert stored_names("formalization") == ["a"]
    assert S.Semantic_DB[improved.key].experience == "Improved."


def test_a_target_no_longer_stored_does_not_update(world):
    """§4.3's fourth difference: another agent replaced the experience this one
    created; the write is checked, and the refusal shows what took its place."""
    mine, _, created = write(world, "formalization", "a", "Same situation.", "Mine.")
    theirs, _, _ = write(world, "formalization", "a", "Same situation.", "Theirs.",
                         created={"a": mine.key})
    outcome, pending, _ = write(world, "formalization", "a", "Same situation.", "Mine again.",
                                created=created)
    assert isinstance(outcome, ES.Possible_Duplicate)
    assert [k for k, _ in outcome.overlap] == [theirs.key]
    assert pending == ES.Pending_Refusal("a", {"a": {theirs.key}})


def test_an_experience_of_the_other_category_is_no_overlap(world):
    write(world, "proof", "p", "Same situation.")
    outcome, _, _ = write(world, "formalization", "f", "Same situation.")
    assert isinstance(outcome, ES.Saved)
    outcome, _, _ = write(world, "proof", "q", "Same situation.", "Other.")
    assert isinstance(outcome, ES.Possible_Duplicate)
    assert [r.name for _, r in outcome.overlap] == ["p"]


def test_an_identical_stored_experience_is_not_its_own_overlap(world):
    first, _, _ = write(world, "formalization", "card", "When.")
    again, pending, _ = write(world, "formalization", "card", "When.")    # state cleared
    assert again == ES.Saved(first.key) and pending is None
    assert stored_names("formalization") == ["card"]


# --- §4.4: the embedding service failing ------------------------------------------

def test_the_embedding_service_gives_up_with_its_own_class(world, monkeypatch):
    async def fail(text):
        raise ConnectionError("down")

    async def no_wait(_):
        pass
    monkeypatch.setattr(world.store.emb_provider, "_embed", fail)
    monkeypatch.setattr(SE.asyncio, "sleep", no_wait)
    monkeypatch.setattr(SE.Embedding_Provider, "_warn", lambda self, msg: no_wait(msg),
                        raising=False)
    with pytest.raises(SE.EmbeddingServiceFailed) as failed:
        run(world.store.emb_provider.embed(["text"]))
    assert isinstance(failed.value, RuntimeError)
    assert str(failed.value) == "Embedding chunk 1/1 failed after 10 retries"


def failing(exc):
    async def embed(*args, **kw):
        raise exc
    return embed


def test_a_failure_in_the_duplicate_check_writes_nothing(world, monkeypatch):
    write(world, "formalization", "a", "When a.")
    monkeypatch.setattr(world.store.emb_provider, "embed",
                        failing(SE.EmbeddingServiceFailed("gave up")))
    shown = ES.Pending_Refusal("x", {})
    outcome, pending, created = write(world, "formalization", "b", "When b.", pending=shown)
    assert outcome == ES.Embedding_Failed() and pending is shown and created == {}
    assert stored_names("formalization") == ["a"]


def test_a_failure_in_put_experience_still_updates(world, monkeypatch):
    first, _, created = write(world, "formalization", "card", "When.", "First.")
    monkeypatch.setattr(world.store, "embed_records", failing(SE.EmbeddingServiceFailed("gave up")))
    second, _, _ = write(world, "formalization", "card", "When.", "Second.", created=created)
    assert isinstance(second, ES.Updated)
    assert stored_names("formalization") == ["card"]
    assert S.Semantic_DB[second.key].experience == "Second."


@pytest.fixture
def no_embedding_service(monkeypatch):
    """An environment that configures no embedding service."""
    for var in ("EMBEDDING_DRIVER", "EMBEDDING_BASE_URL", "EMBEDDING_MODEL",
                *S.resolve_embedding_driver_class(S._DEFAULT_EMBEDDING_DRIVER).API_KEY_ENV_VARS):
        monkeypatch.delenv(var, raising=False)


def test_no_embedding_service_configured_is_its_own_class(no_embedding_service):
    with pytest.raises(S.EmbeddingNotConfigured) as missing:
        run(S._resolve_embedding_config(None))
    assert isinstance(missing.value, RuntimeError)


def test_with_no_embedding_service_a_write_is_stored_unembedded_and_unchecked(
        world, no_embedding_service):
    """§4.4, the owner 2026-12-29: no error, no warning, no duplicate check, no
    embedding; a later search with a configured service embeds the experience."""
    write(world, "formalization", "card", "When.")             # what the check would show
    world.unconfigured = True
    world.calls.clear()
    outcome, pending, created = write(world, "formalization", "card_lemmas", "When.")
    assert isinstance(outcome, ES.Saved) and pending is None
    assert created == {"card_lemmas": outcome.key} and world.calls == []
    assert stored_names("formalization") == ["card", "card_lemmas"]
    assert outcome.key in Experience_Index.user_bucket(_GLOBAL)
    with SE._get_lmdb_env(world.store.path).begin() as txn:
        assert not txn.get(outcome.key)
    again, _, _ = write(world, "formalization", "card_lemmas", "When.", "Again.", created=created)
    assert isinstance(again, ES.Updated)                        # rule 1 needs no embedding
    assert stored_names("formalization") == ["card", "card_lemmas"]
    proof, _, _ = write(world, "proof", "p", "When.")
    assert isinstance(proof, ES.Saved) and world.calls == ["Experience.constituents"]
    assert world.warnings == []
    world.unconfigured = False
    results, _, _ = run(world.store.lookup("When.", 10, [EntityKind.EXPERIENCE],
                                           interpret_in_auto_embed=False, ctxt="ctxt",
                                           experience_category="formalization"))
    assert sorted(r.name for _, r in results) == ["card", "card_lemmas"]


def test_any_other_failure_escapes(world, monkeypatch):
    write(world, "formalization", "a", "When a.")
    monkeypatch.setattr(world.store.emb_provider, "embed", failing(RuntimeError("no API key")))
    with pytest.raises(RuntimeError, match="no API key"):
        write(world, "formalization", "b", "When b.")


# --- removing an experience removes its older records (the owner, 2026-12-15) -------

def moved_chain(conn, name="moved", when="Same situation."):
    """A proof experience moved twice by the cross-version move: its records under
    three generations' keys, each later one naming the one before in migrated_from."""
    keys, previous = [], None
    for gen in (b"\x31", b"\x32", b"\x33"):
        key = bytes(gen * 16) + bytes([int(EntityKind.EXPERIENCE)]) + bytes(15)
        rec = exp_record("proof", name, when, consts=[("Tst.A", bytes(gen * 16))])
        run(ES.put_experience(conn.store, key, rec._replace(migrated_from=previous)))
        keys.append(key)
        previous = key
    return keys


def test_delete_experience_removes_its_older_records(world):
    k1, k2, k3 = moved_chain(world)
    p, g, f = store_both(world)
    ES.delete_experience(k3)
    assert S.Semantic_DB.contains([k1, k2, k3, p, g, f]) == [False, False, False, True, True, True]
    assert not {k1, k2, k3} & Experience_Index.all_keys()
    with SE._get_lmdb_env(world.store.path).begin() as txn:
        assert [txn.get(k) for k in (k1, k2, k3)] == [b"", b"", b""]


def test_delete_experience_goes_from_the_oldest_record(world, monkeypatch):
    k1, k2, k3 = moved_chain(world)
    S.Semantic_DB.delete(k2)                       # a record of the chain already gone
    order: list = []
    monkeypatch.setattr(ES, "_delete_one", order.append)
    ES.delete_experience(k3)
    assert order == [k3]                           # the walk stops at the missing record
    k0 = moved_chain(world, "other", "Other situation.")
    order.clear()
    ES.delete_experience(k0[2])
    assert order == k0                             # the oldest first, the named key last


def test_an_identical_rewrite_of_a_moved_experience_keeps_its_chain(world):
    """A write that lands on the key of a moved copy (the same content) keeps the
    copy's migrated_from, so the older record stays unlisted and removable."""
    old = bytes(b"\x31" * 16) + bytes([int(EntityKind.EXPERIENCE)]) + bytes(15)
    run(ES.put_experience(world.store, old, exp_record("proof", "moved", "Same situation.")))
    copy = ES.experience_key("proof", [("Tst.A", A_HASH)], "moved", "Same situation.",
                             "Do this.", ["f ?x"])
    rec = exp_record("proof", "moved", "Same situation.", consts=[("Tst.A", A_HASH)])
    run(ES.put_experience(world.store, copy, rec._replace(migrated_from=old)))
    Experience_Index.remove(old, [])               # as the move unlists the old record
    outcome, _, _ = write(world, "proof", "moved", "Same situation.")
    assert outcome == ES.Saved(copy)
    assert S.Semantic_DB[copy].migrated_from == old
    ES.delete_experience(copy)
    assert S.Semantic_DB.contains([old, copy]) == [False, False]


def test_replacing_a_moved_experience_removes_its_older_records(world):
    k1, k2, k3 = moved_chain(world, "moved", "Same situation.")
    outcome, _, _ = write(world, "proof", "moved", "Same situation.", "Better.",
                          created={"moved": k3})
    assert isinstance(outcome, ES.Updated)
    assert S.Semantic_DB.contains([k1, k2, k3, outcome.key]) == [False, False, False, True]


# --- §3.6: removing by hand ----------------------------------------------------------

def use_cli_paths(monkeypatch, cache):  # noqa: F811
    reset_singletons()          # the CLI opens the store with a plain lmdb.open
    monkeypatch.setattr(cli, "CACHE_DIR", str(cache))
    monkeypatch.setattr(cli, "SEMANTICS_DB_PATH", str(cache / "semantics.lmdb"))


def system_world(cache):  # noqa: F811
    """A system DB holding one formalization experience, listed in its index."""
    key = ES.experience_key("formalization", [], "sys", "When sys.", "Do this.", [])
    sysdir = mk_system(cache, {key: S.Semantic_DB._encode(exp_record("formalization", "sys", "When sys."))})
    env = lmdb.open(str(sysdir / "experience_index.lmdb"), map_size=1 << 20)
    with env.begin(write=True) as txn:
        txn.put(_GLOBAL, msgpack.packb([key]))
    env.close()
    reset_singletons()
    return key


def test_the_listing_shows_both_categories_and_both_layers(world, cache, monkeypatch, capsys):  # noqa: F811
    sys_key = system_world(cache)
    p, g, f = store_both(world)
    use_cli_paths(monkeypatch, cache)
    cli.cmd_experiences(Namespace())
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"{'KEY':<64}  CATEGORY       LAYER        NAME"
    assert lines[1:] == [f"{f.hex()}  formalization  user         f",
                         f"{sys_key.hex()}  formalization  system       sys",
                         f"{g.hex()}  proof          user         g",
                         f"{p.hex()}  proof          user         p"]


def test_the_listing_of_an_empty_database(cache, monkeypatch, capsys):  # noqa: F811
    S.Semantic_DB[bytes(17)] = S.SemanticRecord(EntityKind.CONSTANT, "c", "t", "C.")
    use_cli_paths(monkeypatch, cache)
    cli.cmd_experiences(Namespace())
    assert capsys.readouterr().out == "No experiences in the database.\n"


def test_remove_by_the_full_key(world, cache, monkeypatch, capsys):  # noqa: F811
    _, _, f = store_both(world)
    path = world.store.path
    with SE._get_lmdb_env(path).begin() as txn:
        assert txn.get(f)                                       # its vector
    use_cli_paths(monkeypatch, cache)
    cli.cmd_remove(Namespace(identifiers=[f.hex().upper()], force=True))
    out = capsys.readouterr().out
    assert f"  experience f  (formalization)  [{f.hex()}]" in out
    assert "installed semantic database" not in out
    assert out.endswith("Removed 1 experience (with its vector and index entry).\n")
    reset_singletons()
    assert S.Semantic_DB[f] is None
    with SE._get_lmdb_env(path).begin() as txn:
        assert txn.get(f) == b""                                # tombstoned
    assert f not in Experience_Index.user_bucket(_GLOBAL)
    assert run(world.store._experience_hits([], "ctxt", "formalization")) == {}


def test_remove_a_theory_and_experiences_together(world, cache, monkeypatch, capsys):  # noqa: F811
    from layered_db import reg, write_user_registry
    p, g, f = store_both(world)
    write_user_registry({A_HASH: reg("Tst.A", 1)})
    use_cli_paths(monkeypatch, cache)
    cli.cmd_remove(Namespace(identifiers=["Tst.A", f.hex(), g.hex()], force=True))
    out = capsys.readouterr().out
    assert out.endswith("Removed 1 theory and 2 experiences "
                        "(3 records, with their vectors and index entries).\n")
    reset_singletons()
    assert [S.Semantic_DB[k] for k in (p, g, f)] == [None, None, None]


def test_remove_an_experience_of_the_system_layer(world, cache, monkeypatch, capsys):  # noqa: F811
    sys_key = system_world(cache)
    assert run(world.store._experience_hits([], "ctxt", "formalization")) == {sys_key: 1.0}
    use_cli_paths(monkeypatch, cache)
    cli.cmd_remove(Namespace(identifiers=[sys_key.hex()], force=True))
    out = capsys.readouterr().out
    assert "Some of these records come from the installed semantic database.\n" in out
    reset_singletons()
    assert run(world.store._experience_hits([], "ctxt", "formalization")) == {}


def test_remove_masks_an_older_record_of_the_system_layer(world, cache, monkeypatch, capsys):  # noqa: F811
    """A copy in the user layer moved from a record of the system layer: removing the
    copy masks that record too, and says that the installed database is touched."""
    sys_key = system_world(cache)
    copy = ES.experience_key("formalization", [], "copy", "When sys.", "Do this.", [])
    rec = exp_record("formalization", "copy", "When sys.")._replace(migrated_from=sys_key)
    run(ES.put_experience(world.store, copy, rec))
    use_cli_paths(monkeypatch, cache)
    cli.cmd_remove(Namespace(identifiers=[copy.hex()], force=True))
    out = capsys.readouterr().out
    assert "Some of these records come from the installed semantic database.\n" in out
    assert out.endswith("Removed 1 experience (with its vector and index entry).\n")
    reset_singletons()
    assert S.Semantic_DB.contains([sys_key, copy]) == [False, False]


def test_a_full_key_of_no_experience_is_refused(world, cache, monkeypatch, capsys):  # noqa: F811
    p, _, _ = store_both(world)
    use_cli_paths(monkeypatch, cache)
    missing = "ab" * 32
    with pytest.raises(SystemExit):
        cli.cmd_remove(Namespace(identifiers=[missing], force=True))
    assert capsys.readouterr().err == (
        f"Error: '{missing}' does not match any experience in the database.\n")
    reset_singletons()
    assert S.Semantic_DB[p] is not None


def test_orphans_skips_a_global_experience(world, cache, monkeypatch, capsys):  # noqa: F811
    store_both(world)
    from layered_db import reg, write_user_registry
    write_user_registry({A_HASH: reg("Tst.A", 1)})
    use_cli_paths(monkeypatch, cache)
    cli.cmd_orphans(Namespace(system=False, limit=10))
    assert "No orphans" in capsys.readouterr().out


# --- declared experiences (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §16) -----------

def declared(category, name, when="When d.", experience="Do d.", patterns=None,
             thy=("Tst.B", B_HASH)):
    """A declaration as Experience.declared_records answers it: key, name, the two
    texts, the patterns as written, (recorded theory, its hash)."""
    patterns = (patterns or ["d ?x"]) if category == "proof" else []
    digest = hashlib.sha256(f"{category}|{name}|{when}|{experience}|{patterns}".encode()).digest()
    return (thy[1] + bytes([int(EntityKind.EXPERIENCE)]) + digest[:15],
            name, when, experience, patterns, thy)


def declare(conn, ctxt, category, *entries):
    conn.declared[(ctxt, category)] = list(entries)


def hits(conn, category, ctxt="ctxt", patterns=()):
    return run(conn.store._experience_hits(list(patterns), ctxt, category))


def test_a_search_finds_the_declared_experiences_of_its_category(world):
    f = declared("formalization", "df", "When df.")
    p = declared("proof", "dp", "When dp.")
    declare(world, "ctxt", "formalization", f)
    declare(world, "ctxt", "proof", p)
    assert hits(world, "formalization") == {f[0]: 1.0}
    assert hits(world, "proof") == {p[0]: 1.0}
    assert hits(world, "proof", patterns=["d ?y"]) == {p[0]: 1.0}
    assert world.experiences_asked[-1] == [(p[0], ["d ?x"])]
    rec = S.Semantic_DB[f[0]]
    assert rec.declared is True and rec.theory_constituents == [("Tst.B", B_HASH)]
    assert rec.goal_patterns is None and S.experience_category_of(rec) == "formalization"
    assert S.Semantic_DB[p[0]].goal_patterns == ["d ?x"]
    assert not {f[0], p[0]} & Experience_Index.all_keys()
    S.Semantic_DB.rebuild_experience_index()                     # the scan skips them
    assert not {f[0], p[0]} & Experience_Index.all_keys()


def test_beside_the_agents_experiences(world):
    p, g, f = store_both(world)
    d = declared("formalization", "df", "When df.")
    declare(world, "ctxt", "formalization", d)
    assert hits(world, "formalization") == {f: 1.0, d[0]: 1.0}


def test_what_travels(world):
    f = declared("formalization", "df", "When df.")
    world.calls.clear()
    assert hits(world, "formalization") == {}
    assert world.calls == ["Experience.declared_digest"]          # nothing declared
    declare(world, "ctxt", "formalization", f)
    world.calls.clear()
    hits(world, "formalization")
    assert world.calls == ["Experience.declared_digest", "Experience.declared_keys",
                           "Experience.declared_records"]
    world.calls.clear()
    assert hits(world, "formalization") == {f[0]: 1.0}
    assert world.calls == ["Experience.declared_digest"]          # the same context again
    declare(world, "other", "formalization", f)
    world.calls.clear()
    assert hits(world, "formalization", ctxt="other") == {f[0]: 1.0}
    assert world.calls == ["Experience.declared_digest"]          # the same declarations
    ES._declared_keys.clear()                                     # another host process
    world.calls.clear()
    hits(world, "formalization")
    assert world.calls == ["Experience.declared_digest", "Experience.declared_keys"]


def test_a_changed_declaration_is_a_new_key(world):
    old = declared("formalization", "df", "When df.")
    declare(world, "ctxt", "formalization", old)
    hits(world, "formalization")
    new = declared("formalization", "df", "When df, changed.")
    declare(world, "ctxt", "formalization", new)
    assert hits(world, "formalization") == {new[0]: 1.0}


def test_the_texts_are_stored_in_unicode_as_a_block(world):
    f = declared("formalization", "df", "When \\<forall>x.", "First line.\n      Second line.")
    declare(world, "ctxt", "formalization", f)
    hits(world, "formalization")
    rec = S.Semantic_DB[f[0]]
    assert rec.interpretation == "When ∀x." and rec.experience == "First line.\nSecond line."


def test_lookup_embeds_a_declared_experience_it_stored(world):
    f = declared("formalization", "df", "When df.")
    declare(world, "ctxt", "formalization", f)
    results, _, _ = run(world.store.lookup("When df.", 10, [EntityKind.EXPERIENCE],
                                           interpret_in_auto_embed=False, ctxt="ctxt",
                                           experience_category="formalization"))
    assert [r.name for _, r in results] == ["df"]
    with SE._get_lmdb_env(world.store.path).begin() as txn:
        assert txn.get(f[0])                                     # its vector


def test_a_write_is_compared_with_the_declarations_of_its_context(world):
    d = declared("formalization", "card_of_infinite_set", "Same situation.")
    declare(world, "theory_slot", "formalization", d)
    a, _, _ = write(world, "formalization", "a", "Same situation.", ctxt="elsewhere")
    assert isinstance(a, ES.Saved)                               # not declared there
    refused, pending, created = write(world, "formalization", "card_lemmas", "Same situation.",
                                      "Other.", ctxt="theory_slot")
    assert isinstance(refused, ES.Possible_Duplicate)
    assert sorted((r.name, r.declared) for _, r in refused.overlap) == [
        ("a", None), ("card_of_infinite_set", True)]
    assert pending == ES.Pending_Refusal("card_lemmas", {"a": {a.key}})   # no declared one
    confirmed, cleared, _ = write(world, "formalization", "card_lemmas", "Same situation.",
                                  "Other.", created=created, pending=pending, ctxt="theory_slot")
    assert isinstance(confirmed, ES.Saved) and cleared is None


def test_a_write_under_a_declared_name_never_replaces_it(world):
    d = declared("formalization", "card", "Same situation.")
    declare(world, "theory_slot", "formalization", d)
    refused, pending, created = write(world, "formalization", "card", "Same situation.", "Mine.",
                                      ctxt="theory_slot")
    assert isinstance(refused, ES.Possible_Duplicate)
    assert pending == ES.Pending_Refusal("card", {})
    saved, _, _ = write(world, "formalization", "card", "Same situation.", "Mine.",
                        created=created, pending=pending, ctxt="theory_slot")
    assert isinstance(saved, ES.Saved)
    again, _, _ = write(world, "formalization", "card", "Same situation.", "Mine, better.",
                        created=created, ctxt="theory_slot")
    assert again == ES.Updated(again.key)                        # the agent's own one
    assert S.Semantic_DB[d[0]] is not None and S.Semantic_DB[d[0]].experience == "Do d."


def test_prune_takes_the_declared_experiences_of_a_pruned_generation(world, cache, monkeypatch):  # noqa: F811
    from layered_db import reg, write_user_registry
    old, new = bytes.fromhex("46" * 16), B_HASH
    write_user_registry({old: reg("Tst.B", 1), new: reg("Tst.B", 2)})
    for h in (old, new):
        S.Semantic_DB[h + bytes([int(EntityKind.CONSTANT)]) + b"Tst.c"] = S.SemanticRecord(
            EntityKind.CONSTANT, "Tst.c", "t", "C.")
    d_old = declared("formalization", "df", "When df.", thy=("Tst.B", old))
    d_new = declared("formalization", "df", "When df.", thy=("Tst.B", new))
    declare(world, "ctxt", "formalization", d_old, d_new)
    hits(world, "formalization")
    agents = ES.experience_key("proof", [("Tst.B", old)], "p", "When p.", "Do this.", ["f ?x"])
    run(ES.put_experience(world.store, agents,
                          exp_record("proof", "p", "When p.", consts=[("Tst.B", old)])))
    use_cli_paths(monkeypatch, cache)
    cli.cmd_prune(Namespace(all=False, identifiers=["Tst.B"], keep=1, apply=True, yes=True,
                            no_backup=True, current_from="store"))
    reset_singletons()
    assert S.Semantic_DB.contains([d_old[0], d_new[0], agents]) == [False, True, True]


def test_remove_a_theory_takes_its_declared_experiences(world, cache, monkeypatch, capsys):  # noqa: F811
    from layered_db import reg, write_user_registry
    d = declared("formalization", "df", "When df.")
    declare(world, "ctxt", "formalization", d)
    hits(world, "formalization")
    write_user_registry({B_HASH: reg("Tst.B", 1)})
    use_cli_paths(monkeypatch, cache)
    cli.cmd_remove(Namespace(identifiers=["Tst.B"], force=True))
    reset_singletons()
    assert S.Semantic_DB[d[0]] is None
    ES._declared_keys.clear()
    assert hits(world, "formalization") == {d[0]: 1.0}           # stored again


def test_the_export_withholds_a_declared_experience(world):
    d = declared("formalization", "df", "When df.")
    declare(world, "ctxt", "formalization", d)
    hits(world, "formalization")
    rec = S.Semantic_DB[d[0]]
    assert SS._withheld_reason()(d[0], S.Semantic_DB._encode(rec)) == "declared"
    assert SS._ships_predicate()(d[0], S.Semantic_DB._encode(rec._replace(declared=None)))


def test_a_declared_record_does_not_sway_the_generation_check(world):
    old, new = bytes.fromhex("46" * 16), B_HASH
    generations = {"Tst.B": [(new, 2), (old, 1)]}
    # of an old generation: no refusal
    declare(world, "ctxt", "formalization",
            declared("formalization", "df", "When df.", thy=("Tst.B", old)))
    hits(world, "formalization")
    SS._check_current_interpreted(generations, {new})
    # under the new hash, beside an older record: the refusal still comes
    S.Semantic_DB[old + bytes([int(EntityKind.CONSTANT)]) + b"Tst.c"] = S.SemanticRecord(
        EntityKind.CONSTANT, "Tst.c", "t", "C.")
    declare(world, "ctxt", "formalization",
            declared("formalization", "dg", "When dg.", thy=("Tst.B", new)))
    hits(world, "formalization")
    with pytest.raises(SS.SnapshotError, match="1 theory is not fully interpreted"):
        SS._check_current_interpreted(generations, {new})
