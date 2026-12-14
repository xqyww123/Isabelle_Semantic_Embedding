"""An isolated layered DB for tests: every test using `cache` gets a fresh
``SEMANTIC_DB_DIR`` (and a fake ``sys.prefix``, so a real conda payload on the
dev machine can never leak in), with all the package's singleton LMDB
environments closed before and after -- py-lmdb allows sequential
close-and-reopen of one path, just never two concurrent opens.  Also the
records, keys and store snapshots the tests build their worlds from.

A plain module, not a conftest.py: pytest would load a conftest beside
test_vecarith.py, which CI runs against a --no-deps install.
"""
from __future__ import annotations

import json
import pathlib
import sys

import lmdb
import msgpack
import pytest

import Isabelle_Semantic_Embedding.semantic_embedding as SE
import Isabelle_Semantic_Embedding.semantics as S
import Isabelle_Semantic_Embedding.snapshot_sync as SS
from Isabelle_RPC_Host.universal_key import EntityKind, xor_theory_prefix

STORE = "vector_test.lmdb"


def reset_singletons() -> None:
    S._Semantic_DB._close()
    from Isabelle_Semantic_Embedding.experience_index import _Experience_Index
    _Experience_Index._close()
    SE._close_all_lmdb_envs()
    SS._system_db_cache = SS._SYSTEM_DB_UNSET
    # The theory-hash registry: its user layer is the lower package's singleton
    # (pinned to the SEMANTIC_DB_DIR seen at first open), its system layer this
    # package's -- both must drop for the next test's fresh dirs to take.
    from Isabelle_RPC_Host.theory_hash import _close_theory_hash_store
    _close_theory_hash_store()
    import Isabelle_Semantic_Embedding.theory_hash_registry as THR
    THR._close()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """Fresh user-DB dir; fake sys.prefix; all singletons reset around the test."""
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("SEMANTIC_DB_DIR", str(cache))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "prefix"))
    reset_singletons()
    yield cache
    reset_singletons()


def mk_system(cache, records=None):
    """A system DB at ``<cache>/system`` (the `pulled` location) holding `records`."""
    sysdir = cache / "system"
    sysdir.mkdir(exist_ok=True)
    (sysdir / SS.MANIFEST_NAME).write_text(json.dumps(
        {"schema_version": SS.SCHEMA_VERSION, "vector_format": SS.VECTOR_FORMAT}))
    env = lmdb.open(str(sysdir / "semantics.lmdb"), map_size=1 << 24)
    with env.begin(write=True) as txn:
        for k, v in (records or {}).items():
            txn.put(k, v)
    env.close()
    return sysdir


def write_user(records: dict[bytes, bytes]) -> None:
    with S.Semantic_DB._ensure_env().begin(write=True) as txn:
        for k, v in records.items():
            txn.put(k, v)


def reg(name: str, ts: int) -> bytes:
    """A registry value: msgpack [theory long name, last-seen unix seconds]."""
    return msgpack.packb([name, ts])  # type: ignore


def write_user_registry(entries: dict[bytes, bytes]) -> None:
    from Isabelle_RPC_Host.theory_hash import open_theory_hash_store
    with open_theory_hash_store().begin(write=True) as txn:
        for k, v in entries.items():
            txn.put(k, v)


def thm(hashes: list[bytes], suffix: bytes) -> bytes:
    return xor_theory_prefix(hashes) + bytes([int(EntityKind.THEOREM)]) + suffix.ljust(15, b"\0")


def record(name: str, consts: 'list | None', template: 'bytes | None' = None,
           locale: 'bytes | None' = None, kind: EntityKind = EntityKind.THEOREM,
           qualifier: 'str | None' = None, deps: 'list | None' = None) -> bytes:
    prov = (None if template is None and locale is None
            else S.Provenance(template, locale, qualifier))
    return S.Semantic_DB._encode(S.SemanticRecord(
        kind, name, "P", "meaning", locale_provenance=prov, theory_constituents=consts,
        deps=deps))


def run_script(main, tmp_path, *args: str) -> dict:
    """A one-off script's `main`, as from the command line, in a process that has
    not opened the store (backup_store's precondition); its JSON report.  Refuses
    unless the store is the test's own: such a script writes for real."""
    from Isabelle_Semantic_Embedding._paths import semantic_DB_dir
    assert pathlib.Path(semantic_DB_dir()).resolve().is_relative_to(tmp_path.resolve())
    reset_singletons()
    report = tmp_path / "report.json"
    main([*args, "--report", str(report)])
    reset_singletons()
    return json.loads(report.read_text())


class Stopped(Exception):
    """A run stopped mid-write (Ctrl-C, a lost session), as a test raises it."""


class StopAtPut:
    """`env` whose write transactions raise `exc` at the put of `key` and abort, as
    a stopped process's would."""

    def __init__(self, env, key: bytes, exc: type[BaseException] = Stopped):
        self._env, self._key, self._exc = env, key, exc

    def begin(self, **kw):
        return _StopAtPutTxn(self._env.begin(**kw), self._key, self._exc)

    def __getattr__(self, name: str):
        return getattr(self._env, name)


class _StopAtPutTxn:
    def __init__(self, txn, key: bytes, exc: type[BaseException]):
        self._txn, self._key, self._exc = txn, key, exc

    def __enter__(self):
        self._txn.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._txn.__exit__(*exc_info)

    def put(self, key, *args, **kw):
        if bytes(key) == self._key:
            raise self._exc(f"stopped at the put of {self._key.hex()}")
        return self._txn.put(key, *args, **kw)

    def __getattr__(self, name: str):
        return getattr(self._txn, name)


def write_vectors(cache, vectors: dict[bytes, bytes]) -> None:
    """Put `vectors` into the store `STORE`."""
    with SE._get_lmdb_env(str(cache / STORE)).begin(write=True) as txn:
        for k, v in vectors.items():
            txn.put(k, v)


def backup_records(cache, report: dict) -> dict:
    """Every record of the one backup a script's run took, which its report names."""
    backups = list(cache.glob("semantics.lmdb.bak-*"))
    assert len(backups) == 1 and report["backup"] == str(backups[0])
    env = lmdb.open(str(backups[0]), readonly=True, lock=False)
    try:
        with env.begin() as txn:
            return {bytes(k): bytes(v) for k, v in txn.cursor()}
    finally:
        env.close()


def state(cache) -> dict:
    """Every record of the user layer and every vector of the store `STORE`."""
    with S.Semantic_DB._ensure_env().begin() as txn:
        records = {bytes(k): bytes(v) for k, v in txn.cursor()}
    with SE._get_lmdb_env(str(cache / STORE)).begin() as txn:
        vectors = {bytes(k): bytes(v) for k, v in txn.cursor()}
    return {"records": records, "vectors": vectors}
