"""The two data packages (ai-artifacts/AFP_VECTORS_PACKAGE_PLAN.md): what ships, which
vectors go where, reading with and without the AFP's vectors, `pull`, and the vectors a
query computes on demand."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
import zipfile

import lmdb
import msgpack
import numpy as np
import pytest
import zstandard

import Isabelle_Semantic_Embedding.semantic_embedding as SE
import Isabelle_Semantic_Embedding.semantics as S
import Isabelle_Semantic_Embedding.snapshot_sync as SS
from Isabelle_RPC_Host.universal_key import EntityKind, xor_theory_prefix
from Isabelle_Semantic_Embedding._vecarith import encode_q15
from Isabelle_Semantic_Embedding.document_text import document_text_of
from layered_db import (STORE, cache, reg, reset_singletons, thm,  # noqa: F401
                        write_user, write_user_registry, write_vectors)

D = 64
MODEL = "test"         # its vectors are in STORE


def H(n: int) -> bytes:
    """A persistent theory hash.  Digests, so that no XOR of two is a third."""
    digest = hashlib.sha256(bytes([n])).digest()[:16]
    return bytes([digest[0] & 0xfe]) + digest[1:]


# One theory of each sort, in two generations: PURE_0 and the hashes last seen with it
# belong to the previous Isabelle release.
PURE_0, PURE = H(0x10), H(0x12)
LIST_0, LIST = H(0x20), H(0x22)         # HOL.List, of the distribution
GONE_0 = H(0x30)                        # Old.Gone, which the new release does not have
AFP = H(0x42)                           # Entry.Thy, of the AFP
NOPOS = H(0x52)                         # Entry.Named, of the AFP, but without positions
BASE = H(0x62)                          # HOL.Typerep, which is never interpreted
WIP = bytes([LIST[0] | 1]) + LIST[1:]   # HOL.List, loaded from source
FINISHED = msgpack.packb({"finished": True})
UNFINISHED = msgpack.packb({"cost_usd": 1.0})

REGISTRY = {
    PURE_0: ("Pure", 10), LIST_0: ("HOL.List", 9), GONE_0: ("Old.Gone", 10),
    PURE: ("Pure", 20), LIST: ("HOL.List", 20), AFP: ("Entry.Thy", 21),
    NOPOS: ("Entry.Named", 21), BASE: ("HOL.Typerep", 20)}
NAME = {h: n for h, (n, _) in REGISTRY.items()}


def const(theory: bytes, name: str) -> bytes:
    return theory + bytes([int(EntityKind.CONSTANT)]) + name.encode().ljust(15, b"\0")


def rec(name: str, position: 'str | None', theories: 'list[bytes] | None' = None,
        kind: EntityKind = EntityKind.CONSTANT, text: 'str | None' = "") -> S.SemanticRecord:
    return S.SemanticRecord(
        kind, name, "e", f"The text of {name}." if text == "" else text,
        position=(position, 1, 1) if position else None,
        theory_constituents=[(NAME[h], h) for h in theories] if theories is not None else None)


def thm_rec(name: str, position: 'str | None', theories: 'list[bytes]') -> S.SemanticRecord:
    return rec(name, position, theories, EntityKind.THEOREM)


C_LIST = const(LIST, "length")
C_AFP = const(AFP, "c")
C_AFP_NOPOS = const(AFP, "generated")
T_LIST = thm([LIST], b"dist")
T_AFP_LEMMA = thm([LIST], b"afp lemma")       # an AFP lemma about lists only
T_NAMES_AFP = thm([AFP, LIST], b"no pos")     # names an AFP theory, has no position
C_NOPOS = const(NOPOS, "n")                   # nothing says that it is the AFP's
T_OLD = thm([LIST, GONE_0], b"old")           # names a theory of the previous release
C_LIST_0, C_GONE = const(LIST_0, "length"), const(GONE_0, "g")
OF_DATA = {C_LIST, T_LIST, C_NOPOS}
OF_AFP = {C_AFP, C_AFP_NOPOS, T_AFP_LEMMA, T_NAMES_AFP}
RECORDS = {
    C_LIST: rec("List.length", "~~/src/HOL/List.thy"),
    C_AFP: rec("Thy.c", "$AFP/Entry/Thy.thy"),
    C_AFP_NOPOS: rec("Thy.generated", None),
    T_LIST: thm_rec("List.length_append", "~~/src/HOL/List.thy", [LIST]),
    T_AFP_LEMMA: thm_rec("Thy.length_twice", "$AFP/Entry/Thy.thy", [LIST]),
    T_NAMES_AFP: thm_rec("Thy.generated_def", None, [AFP, LIST]),
    C_NOPOS: rec("Named.n", None),
    C_LIST_0: rec("List.length", "~~/src/HOL/List.thy"),
    C_GONE: rec("Gone.g", "~~/src/HOL/Gone.thy"),
    T_OLD: thm_rec("Gone.t", "~~/src/HOL/Gone.thy", [LIST, GONE_0]),
}


def vec(text: str) -> np.ndarray:
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "little")
    v = np.random.default_rng(seed).standard_normal(D).astype(np.float32)
    return v / np.linalg.norm(v)


def stored(text: str) -> bytes:
    return encode_q15(vec(text)).tobytes()


@pytest.fixture
def build_store(cache):  # noqa: F811
    """A build store with RECORDS, all interpreted, every one with its vector."""
    write_user_registry({h: reg(*e) for h, e in REGISTRY.items()})
    write_user({h: FINISHED for h in (PURE_0, LIST_0, GONE_0, PURE, LIST, AFP, NOPOS)})
    write_user({k: S.Semantic_DB._encode(r) for k, r in RECORDS.items()})
    write_vectors(cache, {k: stored(document_text_of(r)) for k, r in RECORDS.items()})
    return cache


def contents(path) -> 'dict[bytes, bytes]':
    env = lmdb.open(str(path), readonly=True, lock=False)
    try:
        with env.begin() as txn:
            return {bytes(k): bytes(v) for k, v in txn.cursor()}
    finally:
        env.close()


def exported(tmp_path) -> 'tuple':
    """The two payload directories of an export of the store."""
    SS.export(str(tmp_path / "out"))
    return tmp_path / "out" / SS.DATA_PACKAGE, tmp_path / "out" / SS.AFP_VECTORS_PACKAGE


# --- §3.1: which records ship -------------------------------------------------------

def test_superseded_hashes_stay_behind_everywhere(build_store, tmp_path, capsys):
    data, _ = exported(tmp_path)
    records = contents(data / "semantics.lmdb")
    # own theory (C_LIST_0), a name without a hash in the new release (C_GONE), one
    # constituent among others (T_OLD), and the theory-status keys
    assert {k for k in records if len(k) > 16} == OF_DATA | OF_AFP
    assert {k for k in records if len(k) == 16} == {PURE, LIST, AFP, NOPOS}
    assert set(contents(data / "theory_hash.lmdb")) == {PURE, LIST, AFP, NOPOS, BASE}
    assert "left out 6 superseded keys" in capsys.readouterr().out


def test_a_single_pure_means_no_cut(build_store):
    with S.Semantic_DB._ensure_env().begin(write=True) as txn:
        txn.delete(PURE_0)
    from Isabelle_RPC_Host.theory_hash import open_theory_hash_store
    with open_theory_hash_store().begin(write=True) as txn:
        txn.delete(PURE_0)
    ships = SS._ships_predicate()
    assert ships(C_GONE, b"")                  # the latest hash of its name
    assert not ships(C_LIST_0, b"")


def test_a_newer_wip_hash_changes_nothing(build_store):
    write_user_registry({WIP: reg("HOL.List", 99)})
    withheld = SS._withheld_reason()
    assert withheld(C_LIST, b"") is None
    assert withheld(const(WIP, "x"), b"") == "wip"
    assert withheld(C_LIST_0, b"") == "superseded"
    assert withheld(b"\xf0", b"") == "wip"


def test_a_hash_the_registry_does_not_know_stops_the_export(build_store, tmp_path):
    write_user({const(H(0x72), "x"): S.Semantic_DB._encode(rec("X.x", "~~/src/X.thy"))})
    write_vectors(build_store, {const(H(0x72), "x"): stored("x")})
    with pytest.raises(SS.SnapshotError, match="registry cannot resolve 1 of"):
        exported(tmp_path)


def test_a_record_from_outside_the_two_trees_stops_the_export(build_store, tmp_path):
    write_user({const(LIST, "p"): S.Semantic_DB._encode(rec("P.p", "/home/me/Private.thy"))})
    with pytest.raises(SS.SnapshotError, match="1 file outside .*/home/me/Private.thy"):
        exported(tmp_path)


def outside(cache, name: str, theories: 'list[bytes]',  # noqa: F811
            kind: EntityKind = EntityKind.THEOREM) -> bytes:
    """Write a theorem of a private file, with its vector; its key."""
    key = xor_theory_prefix(theories) + bytes([int(kind)]) + name.encode().ljust(15, b"\0")
    r = rec(name, "/home/me/Private.thy", theories, kind)
    write_user({key: S.Semantic_DB._encode(r)})
    write_vectors(cache, {key: stored(document_text_of(r))})
    return key


def test_a_theorem_from_outside_the_two_trees_stays_behind(build_store, tmp_path, capsys):
    """ai-artifacts/EXPORT_OUTSIDE_THEOREMS_PLAN.md §3: its key names HOL.List only."""
    keys = {outside(build_store, "Private.t", [LIST]),
            outside(build_store, "Private.t", [LIST], EntityKind.INTRODUCTION_RULE),
            outside(build_store, "Private.old", [LIST, GONE_0])}
    data, afp = exported(tmp_path)
    for store in (data / "semantics.lmdb", data / STORE, afp / STORE):
        assert not keys & set(contents(store))
    assert {k for k in contents(data / "semantics.lmdb") if len(k) > 16} == OF_DATA | OF_AFP
    out = capsys.readouterr().out
    assert ("left out 1 theorem declared outside the distribution and the AFP: Private.t\n"
            in out)
    assert "left out 7 superseded keys" in out and "Private.old" not in out


def test_the_log_names_every_theorem_left_out(build_store, tmp_path, capsys):
    outside(build_store, "Private.b", [LIST])
    outside(build_store, "Private.a", [AFP])
    exported(tmp_path)
    assert ("left out 2 theorems declared outside the distribution and the AFP: "
            "Private.a, Private.b\n") in capsys.readouterr().out


def test_an_outside_theorem_beside_an_outside_constant(build_store, tmp_path, capsys):
    """The stop counts the constant's file only, since `remove` works for it."""
    outside(build_store, "Private.t", [LIST])
    write_user({const(LIST, "p"): S.Semantic_DB._encode(rec("P.p", "/home/me/Other.thy"))})
    with pytest.raises(SS.SnapshotError, match="1 file outside .*: /home/me/Other.thy. Remove"):
        exported(tmp_path)
    assert "Private.t" not in capsys.readouterr().out


@pytest.mark.parametrize("by, line", [
    ({C_LIST: "Mine.A"}, "1 interpretation was declared in theory Mine.A\n"),
    ({C_LIST: "Mine.A", T_LIST: "Mine.A"}, "2 interpretations were declared in theory Mine.A\n"),
    ({C_LIST: "Mine.B", T_LIST: "Mine.A", C_AFP: "Mine.B"},
     "3 interpretations were declared in 2 theories: Mine.A, Mine.B\n"),
    ({}, None),
])
def test_the_log_names_the_theories_that_declared_a_shipped_text(
        build_store, tmp_path, capsys, by, line):
    write_user({k: S.Semantic_DB._encode(RECORDS[k]._replace(
        declaring_theory=theory, replaced_interpretation=("The library's own text.", None)))
        for k, theory in by.items()})
    data, _ = exported(tmp_path)
    out = capsys.readouterr().out
    assert (line in out) if line else ("declared in" not in out)
    shipped = contents(data / "semantics.lmdb")
    for k, theory in by.items():        # the shown text and whose it is, not the replaced one
        rec_ = S.Semantic_DB._decode(shipped[k])
        assert rec_ == RECORDS[k]._replace(declaring_theory=theory)


# --- §3.1: the refusal --------------------------------------------------------------

def refusal() -> str:
    """The message of the refusal, "" when there is none."""
    try:
        SS._ships_predicate()
    except SS.SnapshotError as e:
        return str(e)
    return ""


def test_a_stray_hash_is_refused(build_store):
    assert not refusal()                   # also with HOL.Typerep, never interpreted
    stray = H(0x24)
    write_user_registry({stray: reg("HOL.List", 30)})
    assert "1 theory is not fully interpreted" in refusal() and "HOL.List" in refusal()
    # cut off after its first record
    write_user({const(stray, "x"): S.Semantic_DB._encode(rec("List.x", None)),
                stray: UNFINISHED})
    assert "HOL.List" in refusal()
    write_user({stray: FINISHED})
    assert not refusal()


def test_a_stray_hash_is_refused_when_the_older_one_has_only_theorems(build_store):
    """As for Pure, whose records are all theorems: their key begins with its hash."""
    assert xor_theory_prefix([PURE]) == PURE
    write_user({thm([PURE], b"t"): S.Semantic_DB._encode(thm_rec("Pure.t", None, [PURE]))})
    stray = H(0x14)
    # seen at the same time as the rest of the release, so that the cut stays
    write_user_registry({stray: reg("Pure", 20), PURE: reg("Pure", 10), PURE_0: reg("Pure", 9)})
    assert "Pure" in refusal()


def test_one_constituent_among_several_is_not_a_record_of_the_theory(build_store):
    """HOL.Typerep gets an older hash, finished, that a record names beside another
    theory."""
    base_0 = H(0x60)
    NAME[base_0] = "HOL.Typerep"
    write_user_registry({base_0: reg("HOL.Typerep", 9)})
    write_user({base_0: FINISHED})
    write_user({thm([base_0, LIST_0], b"t"):
                S.Semantic_DB._encode(thm_rec("X.t", None, [base_0, LIST_0]))})
    assert not refusal()
    # With a record of its own under the older hash, and the current one named by none:
    write_user({const(base_0, "c"): S.Semantic_DB._encode(rec("Typerep.c", None))})
    assert "HOL.Typerep" in refusal()
    # A record that names the current hash shows that the corpus uses it.
    write_user({thm([BASE, LIST], b"u"):
                S.Semantic_DB._encode(thm_rec("X.u", None, [BASE, LIST]))})
    assert not refusal()


# --- §3.2: which vectors go where ---------------------------------------------------

def test_the_vectors_of_the_afp_go_to_the_add_on(build_store, tmp_path):
    data, afp = exported(tmp_path)
    assert set(contents(data / STORE)) == OF_DATA
    assert set(contents(afp / STORE)) == OF_AFP
    assert sorted(p.name for p in afp.iterdir()) == [SS.MANIFEST_NAME, STORE]
    of_data, of_afp = (json.loads((p / SS.MANIFEST_NAME).read_text()) for p in (data, afp))
    assert of_data["created_at"] == of_afp["created_at"]
    assert of_data["schema_version"] == of_afp["schema_version"] == SS.SCHEMA_VERSION
    assert [m["stores"][STORE]["entries"] for m in (of_data, of_afp)] == [3, 4]


def test_an_afp_vector_in_the_data_payload_is_refused(build_store, tmp_path, monkeypatch):
    close = SS._Store_Writer.close

    def close_with_planted(writer):
        if writer._path == str(tmp_path / "out" / SS.DATA_PACKAGE / STORE):
            for k in OF_AFP:
                writer.put(k, stored("planted"))
        return close(writer)
    monkeypatch.setattr(SS._Store_Writer, "close", close_with_planted)
    with pytest.raises(SS.SnapshotError, match="holds 4 of the AFP's vectors"):
        exported(tmp_path)


def test_no_embed_status_key_ships(build_store, tmp_path):
    write_vectors(build_store, {LIST: FINISHED, AFP: FINISHED})
    data, afp = exported(tmp_path)
    assert not {LIST, AFP} & (set(contents(data / STORE)) | set(contents(afp / STORE)))


@pytest.mark.parametrize("key", [C_LIST, C_AFP])
def test_a_record_without_a_vector_stops_the_export(build_store, tmp_path, key):
    write_vectors(build_store, {key: S.TOMBSTONE})
    with pytest.raises(SS.SnapshotError, match="1 record has a text but no vector") as e:
        exported(tmp_path)
    assert key.hex() in str(e.value)


def test_a_record_without_a_text_needs_no_vector(build_store, tmp_path):
    write_user({const(LIST, "t"): S.Semantic_DB._encode(rec("L.t", "~~/src/L.thy", text=None))})
    data, _ = exported(tmp_path)
    assert const(LIST, "t") in contents(data / "semantics.lmdb")


# --- §3.4: reading, and §3.5: vectors computed on demand ------------------------------

class Connection:
    def __init__(self):
        self.request_state = {}

    async def tracing(self, msg):
        pass

    async def warning(self, msg):
        pass


@pytest.fixture
def provider(monkeypatch):
    """A provider whose vectors are `vec`'s; `failures` requests fail before it answers."""
    class P(SE.Embedding_Provider):
        def __init__(self):
            self.canonical_model = self.model = MODEL
            self.dimension, self.normalize, self.max_request_size = D, False, 2
            self.asked: 'list[str]' = []       # before the text cache
            self.sent: 'list[str]' = []        # to the service
            self.failures = 0

        async def embed(self, text, *args, **kw):
            self.asked += text
            return await super().embed(text, *args, **kw)

        async def _embed(self, text):
            await asyncio.sleep(0)
            if self.failures:
                self.failures -= 1
                raise RuntimeError("down")
            self.sent += text
            return SE.EmbedResult(np.stack([vec(t) for t in text]), len(text))

        async def _log(self, msg):
            pass

    async def no_sleep(_s, _sleep=asyncio.sleep):
        await _sleep(0)
    monkeypatch.setattr(SE.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(S, "_auto_embed_lock", asyncio.Lock())
    monkeypatch.setattr(SE.Embedding_Provider, "_cache", None)
    yield P()
    if SE.Embedding_Provider._cache is not None:
        SE.Embedding_Provider._cache.close()


def open_store(provider, connection=None) -> S.Semantic_Vector_Store:
    return S.Semantic_Vector_Store(emb_provider=provider, connection=connection or Connection())


def search(store):
    return store.topk(vec("query"), sorted(OF_DATA | OF_AFP), 7, interpret_in_auto_embed=False)


@pytest.fixture
def installed(build_store, tmp_path, monkeypatch):
    """The exported payloads as the system layer of a new, empty user DB; returns a
    function that adds (True) or takes away (False) the AFP's vectors."""
    data, afp = exported(tmp_path)
    reset_singletons()
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("SEMANTIC_DB_DIR", str(user))
    data.rename(user / "system")

    def with_afp(there: bool) -> None:
        reset_singletons()
        source, target = afp, user / "system" / SS.AFP_VECTORS_DIR
        if target.exists() != there:
            (source if there else target).rename(target if there else source)
    with_afp.user = user
    return with_afp


def test_a_search_finds_the_same_with_and_without_the_add_on(installed, provider):
    installed(True)
    complete = asyncio.run(search(open_store(provider)))
    assert len(complete) == 7 and provider.sent == []
    installed(False)
    assert asyncio.run(search(open_store(provider))) == complete
    assert sorted(provider.sent) == sorted(document_text_of(RECORDS[k]) for k in OF_AFP)
    provider.sent.clear()
    assert asyncio.run(search(open_store(provider))) == complete
    assert provider.sent == []


def test_presence_and_status_see_the_add_on(installed, provider, capsys):
    installed(True)
    assert all(open_store(provider).contains(sorted(OF_AFP)))
    SS.status()
    assert "vectors of the AFP: 4\n" in capsys.readouterr().out
    installed(False)
    assert not any(open_store(provider).contains(sorted(OF_AFP)))
    SS.status()
    assert "vectors of the AFP: not installed" in capsys.readouterr().out


def test_an_add_on_that_appears_later_waits_for_a_restart(installed, provider, tmp_path):
    """It may still be being copied, and a read past the end of the file kills the process."""
    installed(False)
    store = open_store(provider)
    assert not any(store.contains(sorted(OF_AFP)))
    (tmp_path / "out" / SS.AFP_VECTORS_PACKAGE).rename(
        installed.user / "system" / SS.AFP_VECTORS_DIR)
    assert not any(store.contains(sorted(OF_AFP)))
    reset_singletons()
    assert all(store.contains(sorted(OF_AFP)))


def test_the_users_own_vector_and_tombstone_go_before_the_add_on(installed, provider):
    installed(True)
    store = open_store(provider)
    with store._env.begin(write=True) as txn:
        txn.put(C_AFP, stored("mine"))
        txn.put(T_AFP_LEMMA, S.TOMBSTONE)
    own = store[C_AFP]
    assert own is not None and np.allclose(own / np.linalg.norm(own), vec("mine"), atol=1e-3)
    assert store.contains([C_AFP, T_AFP_LEMMA, T_NAMES_AFP]) == [True, False, True]


@pytest.mark.parametrize("connections", [1, 4])
def test_searches_at_the_same_time_send_each_text_once(installed, provider, connections):
    installed(False)
    stores = [open_store(provider) for _ in range(connections)]

    async def four():
        return await asyncio.gather(*(search(stores[i % connections]) for i in range(4)))
    hits = asyncio.run(four())
    texts = sorted(document_text_of(RECORDS[k]) for k in OF_AFP)
    assert sorted(provider.sent) == texts and sorted(provider.asked) == texts
    assert len(hits[0]) == 7 and all(h == hits[0] for h in hits)


def test_a_search_after_a_failed_service_sends_only_the_rest(installed, provider, monkeypatch):
    installed(False)
    answer = provider._embed

    async def then_down(text):
        result = await answer(text)
        provider.failures = 10                 # every retry of the second request
        return result
    monkeypatch.setattr(provider, "_embed", then_down)
    with pytest.raises(SE.EmbeddingServiceFailed):
        asyncio.run(search(open_store(provider)))
    assert len(provider.sent) == 2             # one request of two texts was answered
    monkeypatch.setattr(provider, "_embed", answer)
    provider.failures = 0
    assert len(asyncio.run(search(open_store(provider)))) == 7
    assert sorted(provider.sent) == sorted(document_text_of(RECORDS[k]) for k in OF_AFP)


def test_the_purge_keeps_only_what_the_user_interpreted(installed, provider):
    installed(False)
    S.Semantic_DB[C_AFP] = RECORDS[C_AFP]._replace(interpretation="The user's own text.")
    store = open_store(provider)
    asyncio.run(search(store))
    assert all(store.contains(sorted(OF_AFP)))
    assert S.purge_vectors_without_a_user_record() == 3
    assert [k for k in OF_AFP if k in store] == [C_AFP]


def test_the_embed_phase_completes_the_users_records_only(installed, provider):
    """run_semantic_interpretation's: not the AFP's, which the data package leaves out."""
    installed(False)
    mine = const(LIST, "mine")
    S.Semantic_DB[mine] = rec("List.mine", None, text="A new entity.")
    S.Semantic_DB[C_AFP] = RECORDS[C_AFP]._replace(interpretation="The user's own text.")
    store = open_store(provider)

    class Caller(Connection):
        async def semantic_vector_store(self):
            return store

        async def config_lookup(self, name, ctxt=None):
            return None

        async def writeln(self, msg):
            pass
    asyncio.run(S._embed_all_missing(None, Caller()))
    own = {mine, C_AFP}
    assert sorted(provider.sent) == sorted(document_text_of(S.Semantic_DB[k]) for k in own)
    assert S.purge_vectors_without_a_user_record() == 0
    provider.sent.clear()
    asyncio.run(S._embed_all_missing(None, Caller()))
    assert provider.sent == []
    assert set(S._collect_embed_candidates()) == OF_DATA | OF_AFP | {mine}    # the command line's


def test_the_hint_for_a_request_that_is_too_large(provider):
    class Response:
        status_code = 413
    error = RuntimeError("413")
    error.response = Response()
    hint = provider._http_error_hint(error)
    assert "max_request_size" in hint and "(now 2)" in hint and "embedding_config" in hint


# --- §3.6: pull -----------------------------------------------------------------------

def conda_file(files: 'dict[str, bytes]') -> bytes:
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w") as t:
        for name, data in files.items():
            info = tarfile.TarInfo(f"share/isabelle-semantic-data/{name}")
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("pkg-x.tar.zst", zstandard.ZstdCompressor().compress(tar.getvalue()))
    return out.getvalue()


class Channel:
    """A channel whose files are made here; `fetched` lists what was downloaded."""

    def __init__(self, monkeypatch):
        self.files: 'dict[str, tuple[dict, bytes]]' = {}
        self.fetched: 'list[str]' = []
        monkeypatch.setattr(SS, "_http", self.http)

    def publish(self, day: int, *, vectors: bool = True) -> None:
        created, version = f"2026-12-{day}T08:30:00Z", f"2026.12.{day}.0830"
        manifest = json.dumps({"schema_version": SS.SCHEMA_VERSION, "created_at": created,
                               "stores": {STORE: {"entries": 1}}}).encode()
        self.add(SS.DATA_PACKAGE, version,
                 {"MANIFEST.json": manifest, "semantics.lmdb/data.mdb": b""})
        if vectors:
            self.add(SS.AFP_VECTORS_PACKAGE, version,
                     {"vec-afp/MANIFEST.json": manifest, f"vec-afp/{STORE}/data.mdb": b"%d" % day})

    def add(self, name, version, files) -> None:
        data = conda_file(files)
        self.files[f"{name}-{version}-h0_0.conda"] = (
            {"name": name, "version": version, "build_number": 0, "size": len(data),
             "sha256": hashlib.sha256(data).hexdigest()}, data)

    def http(self, url, method):
        file = url.rsplit("/", 1)[1]
        if file == "repodata.json":
            return io.BytesIO(json.dumps(
                {"packages.conda": {f: meta for f, (meta, _) in self.files.items()}}).encode())
        self.fetched.append(file.split("-2026")[0])
        return io.BytesIO(self.files[file][1])


@pytest.fixture
def channel(cache, monkeypatch):  # noqa: F811
    channel = Channel(monkeypatch)
    channel.publish(13)
    return channel


def installed_copy(cache) -> 'tuple[str, str | None]':  # noqa: F811
    """The day of the installed data, and of the installed vectors of the AFP."""
    system = cache / "system"
    version, _ = SS._installed_snapshot(str(system))
    vectors = system / "vec-afp" / STORE / "data.mdb"
    return version.split(".")[2], vectors.read_text() if vectors.exists() else None


def test_pull_leaves_out_the_afp_vectors_and_says_so(channel, cache, capsys):  # noqa: F811
    SS.install_system_db()
    assert installed_copy(cache) == ("13", None) and channel.fetched == [SS.DATA_PACKAGE]
    assert "isabelle-semantics pull --afp-vectors" in capsys.readouterr().out
    SS.install_system_db()
    assert "Already current" in capsys.readouterr().out and len(channel.fetched) == 1


def test_pull_with_the_afp_vectors(channel, cache, capsys):  # noqa: F811
    SS.install_system_db(afp_vectors=True)
    assert installed_copy(cache) == ("13", "13")
    assert channel.fetched == [SS.DATA_PACKAGE, SS.AFP_VECTORS_PACKAGE]
    assert "--afp-vectors" not in capsys.readouterr().out
    SS.install_system_db()
    SS.install_system_db(afp_vectors=True)
    assert len(channel.fetched) == 2           # both already current
    channel.publish(15)
    SS.install_system_db()                     # an installed add-on is updated without the flag
    assert installed_copy(cache) == ("15", "15")


def test_pull_adds_the_vectors_to_a_current_copy(channel, cache):  # noqa: F811
    SS.install_system_db()
    assert SS.validated_system_db().afp_vectors is None
    SS.install_system_db(afp_vectors=True)
    assert SS.validated_system_db().afp_vectors is not None
    assert installed_copy(cache) == ("13", "13")
    assert channel.fetched == [SS.DATA_PACKAGE, SS.AFP_VECTORS_PACKAGE]


def test_a_failed_download_of_the_vectors_leaves_the_old_copy(channel, cache):  # noqa: F811
    SS.install_system_db(afp_vectors=True)
    channel.publish(15)
    name = f"{SS.AFP_VECTORS_PACKAGE}-2026.12.15.0830-h0_0.conda"
    meta, data = channel.files[name]
    channel.files[name] = (meta, data[:-1] + b"?")
    with pytest.raises(SS.SnapshotError, match="sha256 mismatch"):
        SS.install_system_db()
    assert installed_copy(cache) == ("13", "13")
    assert [p.name for p in cache.iterdir() if p.name.startswith(".system_install_")] == []


def test_pull_takes_the_vectors_of_the_datas_version_only(channel, cache):  # noqa: F811
    channel.publish(15, vectors=False)
    with pytest.raises(SS.SnapshotError, match=f"no {SS.AFP_VECTORS_PACKAGE} 2026.12.15.0830"):
        SS.install_system_db(afp_vectors=True)


def test_pull_beside_conda_names_the_package_asked_for(channel, tmp_path):
    payload = tmp_path / "prefix" / "share" / "isabelle-semantic-data"
    payload.mkdir(parents=True)
    (payload / SS.MANIFEST_NAME).write_text("{}")
    with pytest.raises(SS.SnapshotError, match="isabelle-semantic-data$"):
        SS.install_system_db()
    with pytest.raises(SS.SnapshotError, match="isabelle-semantic-data-vec-afp$"):
        SS.install_system_db(afp_vectors=True)
