"""Semantic query tools for looking up interpretations from parent theories."""

import asyncio
import json
import os
import re
import threading
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from typing import Any, Literal, NamedTuple

import lmdb
import msgpack
import numpy as np
from ._paths import semantic_DB_dir
from Isabelle_RPC_Host import Connection, isabelle_remote_procedure
from Isabelle_RPC_Host.rpc import IsabelleError, IsabelleInterrupt
from Isabelle_RPC_Host.position import IsabellePosition
from Isabelle_RPC_Host.unicode import pretty_unicode, ascii_of_unicode
from Isabelle_RPC_Host.universal_key import EntityKind, UndefinedEntity, universal_key, universal_key_of, universal_key_and_name_of, destruct_key, is_WIP, RULE_ONLY_TAG_BYTES, RULE_ONLY_KINDS
from claude_agent_sdk import SdkMcpTool, tool

from .semantic_embedding import (Vector_Store, Embedding_Provider, make_embedding_provider,
                                 resolve_embedding_driver_class,
                                 sanitize_model, unsanitize_model,
                                 Reranker, Reranker_Provider, same_service, key,
                                 settings_file_path,
                                 _embed_tracing_gated,
                                 invalidate_vectors, user_vector_store_envs,
                                 vector_store_names)
from ._vecarith import library_path as _vector_library_path, encode_q15, top_k_q15_rows

from .codex_reranker import Codex_Reranker
from .base import ToolCall_ret, mk_ret as _mk_ret, logger_of as _logger_of
from .hover import resolve_context_at
from .embedding_config import _DEFAULT_KINDS_PHRASE
from .document_text import document_text_of, entity_document_text


# Map an EntityKind to the plural noun phrase used in a query instruction's
# {kinds} slot (e.g. [CONSTANT, THEOREM] -> "constants and theorems"). Keyed on
# the real EntityKind members; do NOT pluralize EntityKind.label (those are
# singular display strings, e.g. "lemma"/"named theorem bundles"). The four rule
# kinds are intentionally absent -> they collapse to "inference rules" below.
_KIND_PHRASE = {
    EntityKind.CONSTANT:           "constants",
    EntityKind.THEOREM:            "theorems",
    EntityKind.TYPE:               "types",
    EntityKind.CLASS:              "type classes",
    EntityKind.LOCALE:             "locales",
    EntityKind.THEOREM_COLLECTION: "theorem collections",
    EntityKind.METHOD:             "proof methods",
    EntityKind.EXPERIENCE:         "experiences",
}


def render_kinds(kinds: list) -> str:
    """Render an EntityKind filter into the noun phrase for a query instruction's
    {kinds} slot. One kind -> its phrase; several -> an Oxford-style join; the
    four rule kinds (INTRODUCTION/ELIMINATION/INDUCTION/CASE_SPLIT) collapse to a
    single "inference rules"; empty or unknown -> the shared default phrase.
    Total over every EntityKind value (uses .get, never raises KeyError)."""
    if not kinds:
        return _DEFAULT_KINDS_PHRASE
    phrases: list[str] = []
    for k in kinds:
        p = _KIND_PHRASE.get(k)
        if p is None:
            p = "inference rules" if k in RULE_ONLY_KINDS else _DEFAULT_KINDS_PHRASE
        if p not in phrases:
            phrases.append(p)
    if len(phrases) == 1:
        return phrases[0]
    return ", ".join(phrases[:-1]) + " and " + phrases[-1]


# The deletion marker of the layered semantic DB (plan L8): a deletion -- of any
# record kind, resident in either layer -- writes an EMPTY value at the key in
# the (writable) user layer.  The read facade treats it as "absent, do NOT fall
# through to the system layer".  b"" cannot collide with valid data: entity
# records are msgpack tuples and theory-status records are msgpack maps, both
# non-empty when packed (and ``msgpack.unpackb(b"")`` raises).
TOMBSTONE: bytes = b""


def is_tombstone(raw) -> bool:
    """True when a stored value is the L8 deletion marker (works on bytes and
    on the memoryviews a ``buffers=True`` transaction yields)."""
    return len(raw) == 0


def unpack_thy_status(raw: bytes) -> dict:
    """Unpack a 16-byte theory-status record, normalizing every key to ``bytes``.

    Theory-status records (cost / token counts / ``finished`` / ``model`` / embed
    ``total_tokens``) are keyed by ``bytes`` (``d[b"cost_usd"]``) throughout this
    module.  Historically some were written with str keys (``packb`` of
    str-literal dicts) and some read-modify-write paths injected bytes keys into
    str-keyed dicts, leaving str-only or mixed records on disk.  Decode through
    this helper and index by bytes everywhere: str keys are encoded to bytes so
    legacy str/mixed records still read correctly, and re-packing the normalized
    dict rewrites the record with clean bytes keys on its next write.

    NOTE: entity/interpretation records are positional msgpack tuples, NOT keyed
    dicts, so they are unaffected by the key type and never pass through here.

    A TOMBSTONE (``b""``) reads as absent -- the empty dict -- so a status
    consumer that reaches this without the facade's guard still sees "no status"
    rather than a msgpack crash."""
    if is_tombstone(raw):
        return {}
    d = msgpack.unpackb(raw)
    return {(k.encode() if isinstance(k, str) else k): v for k, v in d.items()}


def record_constituent_hashes(raw: bytes) -> 'set[bytes] | None':
    """Constituent theory hashes of a stored theorem/rule/experience record.

    The theory_constituents field is the 6th tuple element (index 5); the layout
    mirrors _Semantic_DB._decode.  Such keys carry an XOR pseudo-theory prefix,
    so membership in a theory is decided by this list and never by the prefix.
    None for legacy records, which predate the field."""
    vals = msgpack.unpackb(raw)
    if len(vals) <= 5 or vals[5] is None:
        return None
    return {bytes(h) for _, h in vals[5]}


def record_is_declared(key: bytes, raw: bytes) -> bool:
    """Whether a stored record is a declared experience's
    (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §4.2)."""
    return (len(key) == 32 and key[16] == int(EntityKind.EXPERIENCE)
            and bool(unpack_fields(raw)[F_DECLARED]))


async def excluded_theory_names(connection: Connection) -> list[str]:
    """Long names of the theories excluded from interpretation and from entity
    enumeration.  ML owns the list (`base_theories` in semantic_store.ML); callers
    match FULL long names against it -- a base name is not an identity
    (archive/plans/INFRA_FILTER_REWORK_PLAN.md D3).  Cached per CONNECTION, not module-level:
    one RPC host serves a whole fleet of Isabelle processes
    (tools/aoa_putnam_eval/run_fleet_eval.sh)."""
    cached = getattr(connection, "_excluded_theory_names", None)
    if cached is None:
        cached = tuple(await connection.callback("Semantic_Store.excluded_theory_names", None))
        connection._excluded_theory_names = cached  # type: ignore[attr-defined]
    return list(cached)  # tuple in the slot, fresh list out: no caller can edit the authority


# Write ceiling for semantics.lmdb.  LMDB does not preallocate: this only
# reserves virtual address space, and the value passed at open() is the hard
# limit for *writes* by that process (exceeding it raises MapFullError).
# Read-only openers are unaffected — lmdb adopts the file's actual size.
# Keep every writer of semantics.lmdb on this one constant.  Raised from 1<<30
# because `snapshot_sync` merges a remote snapshot into this store, and 1 GiB was the
# lowest ceiling anywhere in the tree (isabelle_semantics's `remove` used 1<<33).
# Raised from 1<<32: a migrating release build holds two or three generations of
# records at once (~3 GB each; ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §8).
SEMANTICS_MAP_SIZE: int = 1 << 34   # 16 GiB

# Keys per write transaction of a whole-store field backfill (backfill_field).
# The unit is KEYS.  Deliberately separate from snapshot_sync._EXPORT_BATCH,
# which also counts keys: the dirty-page cost per key differs by more than an
# order of magnitude between the two loops, so folding them into one number
# would couple two tunables (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §3).
_WRITE_BATCH: int = 10_000


# --- the positional record codec's shared ritual (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §3) ---
# `unpack_fields` is _decode's own first stage.  Index its result by the F_*
# names, never by a bare number (a second copy of a position is how index
# drift happens).  NOT for arity-deciding readers:
# `unpack_fields`' padding destroys exactly the tuple-length signal
# migrate_entity_positions._scan and the reached/not-reached audits exist to
# read -- those keep reading len(msgpack.unpackb(raw)) raw.
RECORD_FIELD_COUNT = 20   # keep equal to _encode's field count below
F_KIND, F_NAME, F_INTERPRETATION, F_POSITION, F_FROM_COLLECTION = 0, 1, 3, 12, 13
F_DECLARED = 17


# An experience's category (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3): how to
# prove a class of goals, or how a kind of notion is best written in Isabelle.
ExperienceCategory = Literal["proof", "formalization"]


def experience_category_of(rec: 'SemanticRecord') -> ExperienceCategory:
    """The category of the experience ``rec``.  A proof experience stores None, so
    every record written before the field reads as one."""
    return "formalization" if rec.experience_category == "formalization" else "proof"


def unpack_fields(raw: bytes) -> list:
    """The stored tuple as a list, padded to RECORD_FIELD_COUNT with None."""
    vals = list(msgpack.unpackb(raw))
    vals += [None] * (RECORD_FIELD_COUNT - len(vals))
    return vals


def pack_fields(vals: list) -> bytes:
    """The inverse: emit the fields exactly as given (no truncation, no pad)."""
    return msgpack.packb(tuple(vals))  # type: ignore[return-value]


def backup_store(path: str) -> str:
    """Timestamped compacting backup of ONE lmdb store directory; returns the
    backup path.  THE owner of the tree's ``.bak-%Y%m%d-%H%M%S`` suffix
    convention -- future spellings point here instead of inlining strftime.

    Does the free-space check archive/plans/ENTITY_POSITION_PLAN.md (h) sizes by hand: a
    compacted copy needs at most the store's used bytes free beside it, and
    aborting with both numbers beats ENOSPC halfway through a copy.

    HARD PRECONDITION: call BEFORE this process opens `path` through the
    ``Semantic_DB`` / vector-store singletons -- py-lmdb refuses to open a path
    the process already holds (the refusal does not depend on flags;
    migrate_entity_positions.py:72-76 documents the same constraint on the
    private precedent this extracts).  A caller that takes a pre-count first
    gets an ``lmdb.Error``; the fix is to reorder, never to skip the backup."""
    import shutil
    import time
    env = lmdb.open(path, readonly=True)   # readonly adopts the file's size
    try:
        used = (env.info()["last_pgno"] + 1) * env.stat()["psize"]
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free
        if free < used:
            raise RuntimeError(
                f"backup_store: only {free:,} bytes free beside {path}, but the "
                f"store holds {used:,} bytes -- make room before backing up")
        stem = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        backup, n = stem, 1
        while os.path.exists(backup):    # two backups in one second
            n += 1
            backup = f"{stem}-{n}"
        os.makedirs(backup)
        env.copy(backup, compact=True)
    finally:
        env.close()
    return backup

# The one enumerator over vector stores now lives in semantic_embedding, next to
# the opener, and unions the user cache with the system DB (plan §3.1/§3.2).
# Imported under the old name so the call sites here read unchanged.
_iter_vector_store_envs = user_vector_store_envs


class Provenance(NamedTuple):
    """Locale-interpretation provenance of an instance fact.

    Serialized in the semantic DB as a msgpack map (None fields omitted);
    None as a whole for ordinary entries."""
    template_uk: 'bytes | None' = None
    locale_uk: 'bytes | None' = None
    qualifier: 'str | None' = None

EXPR_DISPLAY_LIMIT = 500

def trunc_expr(s: str, limit: int = EXPR_DISPLAY_LIMIT) -> str:
    """Truncate an expression string to the given limit (default EXPR_DISPLAY_LIMIT)."""
    return s[:limit] + "…" if len(s) > limit else s


class _Semantic_DB:
    """Process-wide LMDB-backed store of semantic interpretations.

    CONCURRENCY INVARIANT — keep write methods synchronous (no ``await`` inside a
    ``with env.begin(write=True)`` block). LMDB allows only one open write
    transaction per environment. Under ``-o threads>1`` the Isabelle scheduler runs
    several ``interpret_file`` coroutines concurrently on this host's single event
    loop; they remain safe ONLY because every write-txn body here runs to completion
    without yielding, so the loop cannot interleave two write transactions. Inserting
    an ``await`` between ``begin(write=True)`` and the block exit would let a second
    coroutine open a concurrent write txn and raise ``lmdb.Error`` — which, under the
    scheduler's hard-crash policy, aborts the whole run. (``_lock`` below only guards
    env *creation*, not write transactions.) No async lock is needed while these
    methods stay synchronous; if a writer ever must become async, add an
    ``asyncio.Lock`` around the write path instead of relying on this property.
    """
    _env: lmdb.Environment | None = None
    # The read-only system layer (plan §2/§3.1): probed once per process from
    # snapshot_sync.validated_system_db().  None both before the probe and when
    # no system DB exists; _system_env_checked tells the two states apart.
    _system_env: lmdb.Environment | None = None
    _system_env_checked: bool = False
    _lock = threading.Lock()

    class Record(NamedTuple):
        # NB (EXPERIENCE kind): an AoA "experience memory" (a reusable proof
        # strategy for a general class of goals; see AoA/docs/EXPERIENCE_MEMORY.md)
        # is stored as a Record of kind EXPERIENCE, REUSING the entity fields:
        #   name                -> agent-provided experience name (short, stable id)
        #   goal_patterns       -> the term patterns the strategy applies to (ASCII).
        #                          A REAL list field: they used to be JSON-packed into
        #                          `expr` (the entity single-expression field), which
        #                          forced every reader to json.loads it, each with its
        #                          own try/except and its own divergent failure policy,
        #                          and made "corrupt expr" a failure class that existed
        #                          only because of the packing.  `expr` is None for
        #                          experiences now (so pretty_print no longer renders
        #                          raw JSON).  Legacy records are unpacked in _decode --
        #                          the storage boundary, where format evolution belongs.
        #   interpretation      -> goal_description (the WHEN-to-use text; this is
        #                          what gets embedded for semantic retrieval)
        #   theory_constituents -> minimal antichain of constituent theories of the
        #                          patterns (drives availability), same
        #                          XOR-prefix convention as thm/rule keys
        #   experience          -> the how-to-prove payload (NOT embedded)
        #   experience_category -> None for a proof experience, "formalization" for
        #                          one that says how a kind of notion is best written
        #                          in Isabelle (no goal_patterns, constituents []).
        # locale_provenance is always None for experiences.
        kind: EntityKind
        name: str
        expr: str | None
        interpretation: str | None
        # locale-interpretation provenance; None for entries that are not
        # locale-generated facts
        locale_provenance: 'Provenance | None' = None
        # constituent theories of theorem/rule (and experience) entities, as a
        # sorted (theory long name, 16-byte theory hash) list: the key's theory
        # prefix is the XOR of these hashes.  Used to find the records
        # belonging to / affected by a theory (deletion, migration).
        # None for non-theorem kinds and for legacy records.
        theory_constituents: 'list[tuple[str, bytes]] | None' = None
        # EXPERIENCE-only: the how-to-prove payload (natural language).  Not
        # embedded (only interpretation is).  None for all other kinds.
        experience: 'str | None' = None
        # EXPERIENCE-only: the goal patterns the strategy applies to, in Isabelle's
        # ASCII notation (the form the inner lexer re-parses).  None for every other
        # kind, and None for a legacy experience record that _decode could not unpack.
        goal_patterns: 'list[str] | None' = None
        # --- incremental invalidation (CHECK_OUTDATE_PLAN.md §3.1) ---
        # The four fields are set only on records whose entry went through the ML
        # digest step: WIP theories, and persistent theories under the migration
        # switch (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.2).  Otherwise all
        # four stay None (a persistent key is content-addressed, so the key
        # itself is the change signal).  Among digested records:
        #   * the four name-addressed kinds (constant/type/class/locale) carry
        #     all four;
        #   * theorem-alike records carry deps/version/interpreted_at but no
        #     semantic_digest (their key's thm128 is the digest);
        #   * collections and methods never expire: all four None.
        # 16-byte digest of the entity's own semantic content (ML-side
        # Semantic_Digest).
        semantic_digest: 'bytes | None' = None
        # Dependency edge targets as their full universal keys, resolved at
        # scan time -- the uk doubles as the edge's moment-in-time imprint for
        # the unified dep criterion (§4.3).
        deps: 'list[bytes] | None' = None
        # Global-counter value assigned when the digest last changed (§4.1);
        # the ε-epoch baseline (a positive counter snapshot) on first write.
        # A literal 0 must never be stored (§4.4: None/0 read as "unknown,
        # re-judge").
        version: 'int | None' = None
        # eff*(E) snapshot taken at this entity's own write, after its own
        # mint, and raised if it is stale later in the same run: a dependency
        # mints, or the closing scan finds it stale (write-back discipline 4;
        # SEMANTIC_CHANGE_GATE_PLAN.md §5.3.1, §5.3.3).
        interpreted_at: 'int | None' = None
        # Where this entity is declared in Isabelle source, as
        # (portable symbolic file path, line, byte column) -- archive/plans/ENTITY_POSITION_PLAN.md §1.
        #
        # NB TWO COLUMN CONVENTIONS COEXIST IN THIS PACKAGE.  This column counts
        # UTF-8 BYTES from the start of the line.  hover.py renders entity locations
        # through IsabellePosition.to_ascii_position(), whose column counts SOURCE
        # CHARACTERS -- a different number on any line containing literal non-ASCII
        # bytes (1,501 of 10,297 AFP and 665 of 2,266 Isabelle .thy files contain
        # some).  Never feed this column to a position.py API without converting.
        #
        # ADVISORY, not authoritative (archive/plans/ENTITY_POSITION_PLAN.md §11.1): recorded on
        # the publisher's AFP snapshot; a consumer's sources may differ, and a
        # content-preserving edit moves the line without changing the key.
        #
        # None when the entity has no source position (§10), and on every record
        # written before this field existed.
        position: 'tuple[str, int, int] | None' = None
        # Full name of the dynamic collection this record's NAME was invented
        # from (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2): set iff the enumeration
        # adopted no static name for the member and therefore invented its name
        # as coll(i).  It records the provenance of the *name*, not the origin
        # of the *entity* -- a member that carries a real name is
        # indistinguishable in the data from a static fact.
        #
        # A decoded None carries THREE readings: "not invented from a
        # collection", "written before the field existed", and
        # "migrate_from_collection.py has not reached this record"; the three
        # collapse to the first only after that pass has completed and been
        # verified (that plan's §3).
        from_collection: 'str | None' = None
        # --- semantic change gate (ai-artifacts/SEMANTIC_CHANGE_GATE_PLAN.md §6) ---
        # The interpretation text at this entity's last mint (or first write):
        # what the gate compares a fresh interpretation against.  A separate
        # field, not `interpretation`: an answer is persisted before its gate
        # runs, so the stored interpretation may be ungated text (§6.2).
        # Tracked kinds of digested records only (see the incremental fields
        # above); None everywhere else and on every record written before this
        # field existed (read as CHANGED, §3).
        baseline_interpretation: 'str | None' = None
        # --- cross-version migration (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.7) ---
        # The key of the predecessor record (an older generation's) whose meaning
        # this record still has.  None once this record's meaning was minted in
        # its own generation, on every record without a predecessor, on every
        # record written with the switch off, and on every record written before
        # this field existed.
        migrated_from: 'bytes | None' = None
        # EXPERIENCE-only: None for a proof experience, "formalization" for a
        # formalization experience (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.1).
        # None for every other kind and on every record written before this field
        # existed.  Read it through experience_category_of.
        experience_category: 'str | None' = None
        # EXPERIENCE-only: True for a declared experience, the cache of a declaration
        # in a theory (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §4.2); None for one an
        # agent wrote, for every other kind, and on every record written before this
        # field existed.  No index lists a declared record.
        declared: 'bool | None' = None
        # --- declared interpretations (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §6) ---
        # The long name of the theory whose run wrote `interpretation` from a
        # declaration in its text; None when the LLM wrote it.
        declaring_theory: 'str | None' = None
        # The interpretation and declaring theory this record held before another
        # theory's declaration was shown in their place (that plan's §5.7); None when
        # none is.  The run of the entity's own theory reads and writes this pair in
        # the place of the shown one (`own`).  Kept on the build store only.
        replaced_interpretation: 'tuple[str | None, str | None] | None' = None
        # A display record's entities block (ai-artifacts/LINK_LAYER_PLAN.md §2, D50):
        # document_text_of appends it and no renderer prints it -- the mirror image
        # of `experience`.  None on every stored record: a display record is built
        # per query and never stored, so _encode refuses a record that carries one.
        entities_block: 'str | None' = None

        @property
        def pretty_print(self) -> str:
            pp = f"{self.kind.label} {self.name}"
            if self.expr:
                pp += f": {trunc_expr(self.expr)}"
            return pp

        @property
        def own(self) -> '_Semantic_DB.Record':
            """The record as the run of the entity's own theory reads it: with the
            replaced text and its declaring theory in the place of the shown ones."""
            if self.replaced_interpretation is None:
                return self
            text, declaring_theory = self.replaced_interpretation
            return self._replace(interpretation=text, declaring_theory=declaring_theory,
                                 replaced_interpretation=None)

    def _ensure_env(self) -> lmdb.Environment:
        if self._env is None:
            with self._lock:
                if self._env is None:
                    import atexit
                    cache_dir = semantic_DB_dir()
                    os.makedirs(cache_dir, exist_ok=True)
                    _Semantic_DB._env = lmdb.open(os.path.join(cache_dir, "semantics.lmdb"),
                                                  map_size=SEMANTICS_MAP_SIZE)
                    try:
                        # Attached RPC hosts die by os._exit/SIGKILL by design, each
                        # leaving stale reader-table slots (default 126); reap dead
                        # readers at every open or the table eventually fills up
                        # (MDB_READERS_FULL).  See RPC_EPHEMERAL_HOST_PLAN.md, H0.
                        _Semantic_DB._env.reader_check()
                    except lmdb.Error:
                        pass
                    atexit.register(_Semantic_DB._close)
        return self._env  # type: ignore

    def _ensure_system_env(self) -> 'lmdb.Environment | None':
        """The system layer's ``semantics.lmdb``, or None when no (valid) system
        DB is installed.  ``readonly=True, lock=False``: the store is immutable
        for its whole installed life (updates replace the directory wholesale),
        so no reader table and no writer coordination exist for it."""
        if not self._system_env_checked:
            with self._lock:
                if not _Semantic_DB._system_env_checked:
                    from .snapshot_sync import validated_system_db
                    sysdb = validated_system_db()
                    if sysdb is not None:
                        try:
                            import atexit
                            _Semantic_DB._system_env = lmdb.open(
                                os.path.join(sysdb.path, "semantics.lmdb"),
                                readonly=True, lock=False)
                            atexit.register(_Semantic_DB._close)
                        except lmdb.Error as e:
                            import sys
                            print(f"[Semantic_Embedding] WARNING: cannot open the "
                                  f"system DB at {sysdb.path}: {e}",
                                  file=sys.stderr, flush=True)
                    _Semantic_DB._system_env_checked = True
        return self._system_env

    @staticmethod
    def _close() -> None:
        with _Semantic_DB._lock:
            if _Semantic_DB._env is not None:
                _Semantic_DB._env.close()
                _Semantic_DB._env = None
            if _Semantic_DB._system_env is not None:
                _Semantic_DB._system_env.close()
                _Semantic_DB._system_env = None
            _Semantic_DB._system_env_checked = False

    @staticmethod
    def _dec(v: Any) -> str:
        return v.decode() if isinstance(v, bytes) else v

    _KIND_VALUES = frozenset(int(k) for k in EntityKind)

    @staticmethod
    def _interpreted_kind(raw: bytes) -> 'int | None':
        """F_KIND of a stored value on which `unpack_fields` (`_decode`'s first
        stage) succeeds, with a non-None F_INTERPRETATION and a kind `EntityKind`
        accepts; None otherwise.  No Record is built.

        Never None where `_decode` succeeds with an interpretation.  Not
        conversely: `_decode` may still reject such a value
        (archive/plans/EMBED_COMPLETION_SCAN_PLAN.md §6.1, D1)."""
        try:
            vals = unpack_fields(raw)
            kind = vals[F_KIND]
            return (kind if vals[F_INTERPRETATION] is not None
                    and kind in _Semantic_DB._KIND_VALUES else None)
        except (ValueError, TypeError):
            # Unpacking, and the membership test on an unhashable kind, raise
            # only these on a value that is not a record; anything else is a
            # programming error and surfaces.
            return None

    @staticmethod
    def _decode(raw: bytes) -> 'Record':
        """Decode a stored record.  Records with fewer than 20 fields read with the
        missing trailing fields (locale_provenance, theory_constituents, experience,
        goal_patterns, semantic_digest, deps, version, interpreted_at, position,
        from_collection, baseline_interpretation, migrated_from,
        experience_category, declared, declaring_theory, replaced_interpretation) = None.

        The codec is positional tail-append (8 -> 12 with the incremental
        invalidation fields, CHECK_OUTDATE_PLAN.md §3.1; 12 -> 13 with the entity
        position, archive/plans/ENTITY_POSITION_PLAN.md §4; 13 -> 14 with from_collection,
        archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2; 14 -> 15 with
        baseline_interpretation, ai-artifacts/SEMANTIC_CHANGE_GATE_PLAN.md §6.1;
        15 -> 16 with migrated_from, ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §8;
        16 -> 17 with experience_category,
        ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.1; 17 -> 18 with declared,
        ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §4.2; 18 -> 20 with declaring_theory
        and replaced_interpretation, ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §6).
        NB code from before the 12-field
        codec truncates at [:8] and would DROP the four incremental fields on its
        next write of the record, and code from before the 13- to 20-field
        codecs drops `position` / `from_collection` / `baseline_interpretation` /
        `migrated_from` / `experience_category` / `declared` / `declaring_theory` /
        `replaced_interpretation` the same way -- do not
        run an older build against a store that has them.  (A build from before the
        17-field codec also reads a formalization experience as a proof one, and one
        from before the 18-field codec reads a declared experience as one an agent
        wrote: its index rebuild would list it.)

        LEGACY (experiences written before goal_patterns became a real field): their
        patterns are a JSON list packed into ``expr``.  Unpack them HERE, at the storage
        boundary, so no consumer ever parses a record again -- format evolution belongs
        in the codec, not in every reader.  Once every store is migrated
        (migrate_experience_patterns.py) this branch is dead and can be deleted."""
        vals = unpack_fields(raw)
        (kind, name, expr, sem, prov_raw, consts_raw, experience, pats_raw,
         digest_raw, deps_raw, version, interpreted_at, position_raw,
         from_coll_raw, baseline_raw, migrated_raw, category_raw,
         declared, declaring_raw, replaced_raw) = vals[:RECORD_FIELD_COUNT]
        d = _Semantic_DB._dec
        pats = [d(p) for p in pats_raw] if pats_raw is not None else None
        if pats is None and kind == int(EntityKind.EXPERIENCE) and expr is not None:
            try:
                parsed = json.loads(d(expr))
                if isinstance(parsed, list):
                    pats = [d(p) for p in parsed]
                    expr = None      # NORMALIZE: the patterns now live in goal_patterns
                                     # and expr must be empty for an experience. Leaving
                                     # the JSON in expr would hand every caller a record
                                     # with the same data twice -- and _migrate_constituent_
                                     # records (_decode -> _replace -> _encode) would write
                                     # that back to disk, so pretty_print would go on
                                     # rendering `experience foo: ["\<forall>x. ...", ...]`.
                                     # Normalizing HERE makes every _encode canonical.
            except (json.JSONDecodeError, TypeError, ValueError):
                pats = None          # genuinely corrupt: leave None, callers skip it
        prov = None
        if isinstance(prov_raw, dict):
            def g(k: str):
                return prov_raw.get(k, prov_raw.get(k.encode()))
            tuk, luk, qual = g("template_uk"), g("locale_uk"), g("qualifier")
            prov = Provenance(
                bytes(tuk) if tuk is not None else None,
                bytes(luk) if luk is not None else None,
                d(qual) if qual is not None else None)
        consts = None
        if consts_raw is not None:
            consts = [(d(n), bytes(h)) for n, h in consts_raw]
        position = None
        if position_raw is not None:
            # msgpack hands back a list; the field is a tuple everywhere else.
            pfile, pline, pcol = position_raw
            position = (d(pfile), pline, pcol)
        return _Semantic_DB.Record(EntityKind(kind), d(name), d(expr), d(sem), prov,
                                   consts, d(experience) if experience is not None else None,
                                   pats,
                                   bytes(digest_raw) if digest_raw is not None else None,
                                   [bytes(u) for u in deps_raw] if deps_raw is not None else None,
                                   version, interpreted_at, position,
                                   d(from_coll_raw) if from_coll_raw is not None else None,
                                   d(baseline_raw) if baseline_raw is not None else None,
                                   bytes(migrated_raw) if migrated_raw is not None else None,
                                   d(category_raw) if category_raw is not None else None,
                                   declared, d(declaring_raw),
                                   (d(replaced_raw[0]), d(replaced_raw[1]))
                                   if replaced_raw is not None else None)

    @staticmethod
    def _encode(record: 'Record') -> bytes:
        if record.entities_block is not None:
            raise AssertionError(f"the display record {record.name!r} is never stored")
        prov_map = None
        if record.locale_provenance is not None:
            prov_map = {}
            if record.locale_provenance.template_uk is not None:
                prov_map["template_uk"] = record.locale_provenance.template_uk
            if record.locale_provenance.locale_uk is not None:
                prov_map["locale_uk"] = record.locale_provenance.locale_uk
            if record.locale_provenance.qualifier is not None:
                prov_map["qualifier"] = record.locale_provenance.qualifier
        return msgpack.packb((int(record.kind), record.name, record.expr,
                              record.interpretation, prov_map,
                              record.theory_constituents,
                              record.experience,
                              record.goal_patterns,
                              record.semantic_digest,
                              record.deps,
                              record.version,
                              record.interpreted_at,
                              record.position,
                              record.from_collection,
                              record.baseline_interpretation,
                              record.migrated_from,
                              record.experience_category,
                              record.declared,
                              record.declaring_theory,
                              record.replaced_interpretation))  # type: ignore[return-value]

    # --- the global version counter (CHECK_OUTDATE_PLAN.md §3.3) ---
    # One single-byte key, NOT a Record.  Length keeps it apart from everything
    # else in the store (entity keys are >= 17 bytes, theory-status keys are
    # exactly 16); the CI export filter drops it, and full-store cursor walks
    # skip it by `len(key) < 16`.
    #
    # READS AND WRITES GO TO THE USER ENV DIRECTLY, NEVER THROUGH THE LAYERED
    # FACADE (§9, defence in depth): even if a historical system snapshot were
    # to contain a 0xF0 key, the publishing machine's counter value must never
    # be read on a consumer machine -- version numbers are meaningful only
    # within the domain that minted them.

    COUNTER_KEY = b"\xf0"

    @staticmethod
    def _unpack_counter(raw: 'bytes | None') -> int:
        """A fresh store (no counter, or a tombstoned one) reads 1: the counter
        snapshot is the ε-epoch baseline of first-written records (§4.4), and a
        literal 0 is forbidden as a stored version/interpreted_at value."""
        return 1 if raw is None or is_tombstone(raw) else msgpack.unpackb(raw)

    def counter_value(self, txn) -> int:
        """Current counter value, inside the caller's USER-env transaction; a
        write transaction persists the 1 a fresh store reads."""
        raw = txn.get(self.COUNTER_KEY)
        if raw is None or is_tombstone(raw):
            txn.put(self.COUNTER_KEY, msgpack.packb(1))
        return self._unpack_counter(raw)

    def counter_snapshot(self) -> int:
        """The counter as it stands, from a read transaction: what a scan that
        writes nothing (a dry run) may read as ε.  User env only (§9 facade)."""
        with self._ensure_env().begin() as txn:
            return self._unpack_counter(txn.get(self.COUNTER_KEY))

    def counter_next(self, txn) -> int:
        """Increment the counter and return the new value.

        MUST run inside the SAME write transaction as the Record put that
        stores the returned value as a version (§3.3: the same-transaction
        rule is what makes monotonicity crash-safe -- a bump that commits
        without its record, or vice versa, would break I1)."""
        nxt = self.counter_value(txn) + 1
        txn.put(self.COUNTER_KEY, msgpack.packb(nxt))
        return nxt

    def _system_get(self, key: universal_key) -> 'bytes | None':
        """Raw value of ``key`` in the system layer, or None.  Safe to call while
        holding a user-env write transaction: the two environments are distinct,
        and the system one takes no locks at all."""
        env = self._ensure_system_env()
        if env is None:
            return None
        with env.begin() as txn:
            raw = txn.get(key)
        return bytes(raw) if raw is not None else None

    def _get_raw(self, key: universal_key) -> 'bytes | None':
        """THE layered point read (plan §3.1): user first -- where a TOMBSTONE
        reports absent without falling through -- then the system layer."""
        with self._ensure_env().begin() as txn:
            raw = txn.get(key)
        if raw is not None:
            return None if is_tombstone(raw) else bytes(raw)
        return self._system_get(key)

    def _raw_getter(self, stack: ExitStack) -> 'Callable[[universal_key], bytes | None]':
        """Batch counterpart of ``_get_raw``: the same layered point read as a
        per-key closure over ONE read transaction per layer, both entered on
        ``stack`` so the caller's ``with`` bounds them (the shape of
        ``Vector_Store._raw_getter``; see get_many for why per-key transactions
        are ruinous)."""
        sys_env = self._ensure_system_env()
        utxn = stack.enter_context(self._ensure_env().begin())
        if sys_env is None:
            def get_user_only(k: universal_key) -> 'bytes | None':
                raw = utxn.get(k)
                return None if raw is None or is_tombstone(raw) else bytes(raw)
            return get_user_only
        stxn = stack.enter_context(sys_env.begin())

        def get(k: universal_key) -> 'bytes | None':
            raw = utxn.get(k)
            if raw is None:
                raw = stxn.get(k)
            elif is_tombstone(raw):
                raw = None
            return bytes(raw) if raw is not None else None
        return get

    def __getitem__(self, key: universal_key) -> 'Record | None':
        raw = self._get_raw(key)
        if raw is None:
            return None
        return self._decode(raw)

    def __contains__(self, key: universal_key) -> bool:
        return self._get_raw(key) is not None

    def contains(self, keys: list[universal_key]) -> list[bool]:
        """Check existence for a batch of keys in a single transaction per layer."""
        with ExitStack() as stack:
            get = self._raw_getter(stack)
            return [get(k) is not None for k in keys]

    _RAISE = object()

    def get_many(self, keys: list[universal_key], *,
                 undecodable: Any = _RAISE) -> 'list[Record | None]':
        """Fetch a batch of records in a SINGLE read transaction per layer -- the
        batch counterpart of ``__getitem__``, mirroring ``contains``.  Result is
        positionally aligned with ``keys``; a key with no record yields None.

        ``undecodable``: when given, a value ``_decode`` rejects yields this object
        instead of raising -- for a caller that must tell it from a missing record.

        ``[self[k] for k in keys]`` would open (and commit) one txn PER key.  Callers
        like ``_auto_embed`` run on the event loop with a ``missing`` list that can be
        10^5 long when a library has not been embedded for the active model yet, so the
        per-key form turns one cheap scan into 10^5 synchronous begin/commit pairs.

        Each value is decoded as it is read: all the raw values are never held at
        once (1.3 GB when every record of a 1.45M-record store is fetched)."""
        out: 'list[Any]' = []
        with ExitStack() as stack:
            get = self._raw_getter(stack)
            for k in keys:
                raw = get(k)
                if raw is None:
                    out.append(None)
                    continue
                try:
                    out.append(self._decode(raw))
                except Exception:
                    if undecodable is self._RAISE:
                        raise
                    out.append(undecodable)
        return out

    @staticmethod
    def _bounded_cursor(txn: Any, prefix: bytes) -> 'Iterator[tuple[bytes, bytes]]':
        """Sorted ``(key, value)`` walk of one transaction, restricted to keys
        starting with ``prefix`` (b"" walks everything)."""
        cur = txn.cursor()
        ok = cur.set_range(prefix)
        while ok:
            k = bytes(cur.key())
            if prefix and not k.startswith(prefix):
                return
            yield k, bytes(cur.value())
            ok = cur.next()

    def iter_items(self, prefix: bytes = b"", *, include_system: bool = True,
                   ) -> 'Iterator[tuple[bytes, bytes]]':
        """THE merged layered iteration (plan §3.1): a two-way sorted merge of the
        user and system layers, in key order.  On equal keys the user value wins,
        and a user TOMBSTONE emits nothing -- shadowing and deletion ride the same
        merge.  Raw values; callers decode.  Both read transactions stay open for
        the whole walk, so the usual iter_entity_records caveat applies: build
        what you need from the yielded values, do not re-enter the store.
        ``include_system=False`` walks the user layer alone."""
        sys_env = self._ensure_system_env() if include_system else None
        with self._ensure_env().begin() as utxn:
            if sys_env is None:
                for k, v in self._bounded_cursor(utxn, prefix):
                    if not is_tombstone(v):
                        yield k, v
                return
            with sys_env.begin() as stxn:
                uiter = self._bounded_cursor(utxn, prefix)
                siter = self._bounded_cursor(stxn, prefix)
                u = next(uiter, None)
                s = next(siter, None)
                while u is not None or s is not None:
                    if u is not None and (s is None or u[0] <= s[0]):
                        if s is not None and u[0] == s[0]:   # shadowed system entry
                            s = next(siter, None)
                        if not is_tombstone(u[1]):
                            yield u
                        u = next(uiter, None)
                    elif s is not None:
                        yield s
                        s = next(siter, None)

    def _iter_entity_items(self, include_system: bool = True) -> 'Iterator[tuple[bytes, bytes]]':
        """``iter_items()`` restricted to entity keys (longer than 16 bytes): no
        theory-status key, no COUNTER_KEY."""
        for k, v in self.iter_items(include_system=include_system):
            if len(k) > 16:
                yield k, v

    def iter_entity_records(self) -> 'Iterator[tuple[universal_key, Record]]':
        """Yield ``(key, Record)`` for every non-status record visible in the
        LAYERED store (user shadows system; tombstones yield nothing), in ONE
        read txn per layer.

        Decodes each value inline so the caller never has to re-open the env — the
        env's default per-thread read slot allows only one live read txn, so opening
        a second (e.g. via ``query``/``__getitem__``) while iterating would fail.
        Build any text you need from the yielded Record, not by re-querying.

        Skips the keys that are not entity keys (theory status, the counter) and any
        value that does not decode as a Record (legacy / non-entity) — using the
        singleton envs, NEVER a second ``lmdb.open`` of semantics.lmdb (which py-lmdb
        refuses in-process)."""
        for k, v in self._iter_entity_items():
            try:
                rec = self._decode(v)
            except Exception:
                continue
            yield k, rec

    def iter_interpreted_keys(self, kinds: 'set | None' = None, *,
                              include_system: bool = True) -> 'Iterator[universal_key]':
        """Yield the key of every record that has an interpretation, as visible in
        the LAYERED store (user shadows system; tombstones yield nothing), in ONE
        read txn per layer and in key order.  ``kinds`` restricts to those
        EntityKinds, ``include_system=False`` to the user layer.

        No Record is built (``_interpreted_kind``): this is the whole-DB
        enumeration the vector completion drives off, and decoding 1.45M records
        to keep their keys cost 15 of its 18 seconds."""
        wanted = None if kinds is None else {int(k) for k in kinds}
        for k, v in self._iter_entity_items(include_system):
            kind = self._interpreted_kind(v)
            if kind is not None and (wanted is None or kind in wanted):
                yield k

    def __setitem__(self, key: universal_key, record: 'Record') -> None:
        """Write a record, invalidating its vectors FIRST.

        The invalidation lives here so it cannot be forgotten: this is the write
        that changes the embedding document text, and under the vector-layer
        self-sufficiency invariant nothing downstream will ever notice a vector
        that went stale.  Unconditional -- a "did the text really change?" test
        would have to reconstruct the old document text, and getting that test
        wrong is precisely the failure being fixed.

        VECTORS FIRST, then the record (ordering rule 1).  A crash between the
        two leaves the vector tombstoned and the record still old: the next pass
        re-embeds from the old text, which is wasted work that heals itself.  The
        reverse order would leave a new record with an old vector, permanently.

        Writers that do NOT come through here must invalidate explicitly; the
        enumerated set is `delete`, `update_expr`, `declare_interpretation`,
        `declare_for_others`, `Gate_Writer.put_interpretation`, `create_records`, `repair_xor_prefixes`,
        `clean_wip` and isabelle_semantics._execute_removal.  The record is encoded before
        anything is written, so a record _encode refuses changes nothing."""
        raw = self._encode(record)
        invalidate_vectors([key])
        with self._ensure_env().begin(write=True) as txn:
            txn.put(key, raw)

    def delete(self, key: universal_key) -> bool:
        """Delete a record by key: write a TOMBSTONE (plan L8) -- uniform, with no
        residency check, so a system-resident record is masked and a user-resident
        one stops being visible, through the same single mechanism.  Returns True
        if a record was visible in the layered store beforehand.

        The key's vectors are tombstoned too, and first (ordering rule 1).  A
        tombstone, NOT a real deletion: under the vector-layer self-sufficiency
        invariant a really-deleted user vector would let the system layer's copy
        show through, so a deleted record would keep scoring in `topk` -- the
        candidate lists come from live ML enumeration, which knows nothing about
        this store.

        Dropping the user-index entries is still the caller's half (see
        experience_store.delete_experience, which owns the tri-store order).
        Used e.g. to overwrite an experience memory (see write_memory)."""
        invalidate_vectors([key])
        with self._ensure_env().begin(write=True) as txn:
            raw = txn.get(key)
            if raw is not None:
                existed = not is_tombstone(raw)
            else:
                existed = self._system_get(key) is not None
            txn.put(key, TOMBSTONE)
        return existed

    def update_expr(self, key: universal_key, new_expr: str) -> None:
        """Update the expr field of an existing record, leaving all other fields
        intact.

        Read-modify-write, so it follows the copy-up-then-modify rule (plan §3.1):
        the read half is layered (user first, tombstone = absent, then system);
        the write half lands in the user env carrying every untouched field with
        it.  On a system-resident record that means the FULL record is copied up
        with the new expr -- the old silent early-return on a user-env miss would
        drop the update.  A tombstoned key reads as absent: no-op.

        THIS CHANGES THE EMBEDDING DOCUMENT TEXT -- expr feeds pretty_print feeds
        entity_document_text -- and it writes with a raw txn.put rather than
        through __setitem__, so it invalidates for itself.  Placed after the two
        early returns, so a no-op update leaves the vectors alone, and before the
        put, per ordering rule 1."""
        with self._ensure_env().begin(write=True) as txn:
            raw = txn.get(key)
            if raw is not None and is_tombstone(raw):
                return
            if raw is None:
                raw = self._system_get(key)
                if raw is None:
                    return
            vals = list(msgpack.unpackb(raw))
            vals[2] = new_expr
            invalidate_vectors([key])
            txn.put(key, msgpack.packb(vals))  # type: ignore

    def declare_interpretation(self, key: universal_key, text: str) -> bool:
        """Write the interpretation a theory declares for a proof method (AoA's
        `AoA_tactics` declaration; docs/TACTIC_DESIGN.md in Isa-Mini): the
        record under `key` gets its kind and name from the key, `expr` None and
        `interpretation` the normalized text.  A record already carrying that
        text is left alone, vectors included; otherwise the vectors are
        invalidated first (ordering rule 1) and the record is written
        copy-up-then-modify through `_put_fields` with `create`, so an existing
        record keeps its other fields -- except `migrated_from`: a new text is a
        meaning of this generation's own (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md
        §3.8).  Returns whether it wrote.

        METHOD keys only: every other kind takes a declared text in the
        interpretation run (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §2), which
        does not index the methods of Main."""
        entity = destruct_key(key)
        if entity.kind != EntityKind.METHOD:
            raise ValueError(
                f"declare_interpretation: not a proof-method key: {entity.kind.label} {entity.name!r}")
        text = normalize_interpretation(text)
        with self._ensure_env().begin(write=True) as txn:
            raw = self._raw_for_update(txn, key)
            if raw is not None and self._decode(raw).interpretation == text:
                return False
            invalidate_vectors([key])
            self._put_fields(txn, key, {"kind": EntityKind.METHOD, "name": entity.name,
                                        "expr": None, "interpretation": text,
                                        "migrated_from": None}, create=True)
            return True

    def query(self, key: universal_key, with_pretty: bool = False,
              live_name: 'str | None' = None) -> str | None:
        """Look up a semantic interpretation by universal key.

        `live_name`: the context-resolved name the caller already holds, or
        None (the default -- existing callers keep today's behaviour).  It is
        applied TO THE RECORD, through apply_live_name_if_member, never to a
        rendering: the string built below is the same entity convention the
        embedding document uses, and rewriting it downstream would be exactly
        the stale-vector trap §2.1's fourth site exists to prevent."""
        rec = self[key]
        if rec is None:
            return None
        if rec.interpretation is None:
            return None
        rec = apply_live_name_if_member(rec, live_name)
        if with_pretty:
            # Display/reranker path. entity_document_text is the single definition of
            # the entity convention (pretty_print + "\n" + interpretation); applied to
            # any kind here it reproduces today's kind-blind string byte-for-byte, so
            # this is a pure de-duplication (no behavior change). The embed path no
            # longer routes through query -- it uses document_text_of directly.
            return entity_document_text(rec)
        return rec.interpretation

    def _raw_for_update(self, txn: Any, key: universal_key) -> 'bytes | None':
        """The layered point read (plan §3.1) done INSIDE a write transaction:
        user layer first -- where a TOMBSTONE reports absent without falling
        through -- then the system layer.  ``_get_raw`` cannot be used here: it
        opens a read transaction of its own, and these reads must see (and share)
        the write transaction they belong to."""
        raw = txn.get(key)
        if raw is not None:
            return None if is_tombstone(raw) else bytes(raw)
        return self._system_get(key)

    def _put_fields(self, txn: Any, key: universal_key, fields: dict,
                    *, create: bool = False) -> 'Record':
        """Copy-up-then-modify (plan §3.1) of `fields` on `key`'s record, inside
        the caller's write transaction; returns the record as written.  An
        absent or tombstoned key becomes a fresh ``Record(**fields)`` under
        `create`, and raises LookupError otherwise.  Every field-disjoint
        writer goes through here (SEMANTIC_CHANGE_GATE_PLAN.md §6.4); the
        caller owns the vector invalidation the fields may require."""
        raw = self._raw_for_update(txn, key)
        if raw is not None:
            rec = self._decode(raw)._replace(**fields)
        elif create:
            rec = self.Record(**fields)
        else:
            raise LookupError(f"no record to update under key {key.hex()}")
        txn.put(key, self._encode(rec))
        return rec

    def create_records(self, records: 'dict[universal_key, Record]'
                       ) -> 'dict[universal_key, tuple[Record, bool]]':
        """Create-only batch write in ONE transaction
        (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.7): a key is written only
        where it reads as absent (`_raw_for_update`: no record, or a tombstone); a
        live record is left alone.  Returns, per key, the record the store holds
        afterwards and whether this call created it.

        Vectors FIRST (ordering rule 1, see __setitem__), for every key: one that
        turns out to hold a live record costs only a re-embed."""
        invalidate_vectors(list(records))
        out: 'dict[universal_key, tuple[_Semantic_DB.Record, bool]]' = {}
        with self._ensure_env().begin(write=True) as txn:
            for key, rec in records.items():
                raw = self._raw_for_update(txn, key)
                if raw is None:
                    txn.put(key, self._encode(rec))
                    out[key] = (rec, True)
                else:
                    out[key] = (self._decode(raw), False)
        return out

    def _status_for_update(self, txn: Any, key: universal_key) -> dict:
        """A theory-status record ready for read-modify-write inside ``txn``:
        copy-up-then-modify, so a system-resident status is continued (its
        cost/token/model fields carry forward) rather than restarted from the
        zeroed template."""
        raw = self._raw_for_update(txn, key)
        return unpack_thy_status(raw) if raw else {
            b"input_tokens": 0, b"cache_creation_tokens": 0,
            b"cache_read_tokens": 0, b"output_tokens": 0,
            b"cost_usd": 0.0, b"model": "",
        }

    def is_thy_interpreted(self, key: universal_key,
                           process_id: 'str | None' = None,
                           serial: 'int | None' = None) -> bool:
        """Check whether a theory has been fully interpreted (layered read: a
        theory finished in the system layer counts, unless tombstoned).

        A PERSISTENT key answers via the `finished` flag, as ever.  A WIP key
        answers via the skip criterion of CHECK_OUTDATE_PLAN.md §3.4: the
        stored (process id, theory serial) pair must equal the current loaded
        theory's values -- a theory value is immutable, so a matching pair
        proves the very content this process scanned was interpreted; a serial
        alone is a process-local counter and may only be trusted alongside the
        process that minted it.  A caller with no pair in hand reads False:
        the cost of that is one re-scan, never a false skip."""
        raw = self._get_raw(key)
        if not raw:
            return False
        st = unpack_thy_status(raw)
        if is_WIP(key):
            if process_id is None or serial is None:
                return False
            return (st.get(b"process_id") == process_id
                    and st.get(b"serial") == serial)
        return st.get(b"finished", False)

    def mark_interpreted(self, key: universal_key,
                         process_id: 'str | None' = None,
                         serial: 'int | None' = None) -> None:
        """Mark a theory as interpreted in the semantic store.

        Persistent key: sets `finished`.  WIP key: stores the (process id,
        theory serial) pair, and NO `finished` field -- the field does not
        exist on WIP status records (§3.4: `finished` means "this key's
        interpretations are complete and forever trustworthy", which only a
        content-addressed key can promise; a lingering field would invite
        future readers).  A legacy `finished` is dropped on this rewrite.
        A WIP mark with no pair in hand is ignored: the pair may only come
        from the pipeline that just completed the entity-level scan and
        interpretation of that very theory value (write-back discipline 2).

        Read-modify-write: copy-up-then-modify (plan §3.1).  The status is read
        through the layers so a system-resident status is continued (its
        cost/token/model fields carry forward into the user copy) rather than
        restarted from the zeroed template; a tombstoned status starts fresh."""
        wip = is_WIP(key)
        if wip and (process_id is None or serial is None):
            return
        with self._ensure_env().begin(write=True) as txn:
            data = self._status_for_update(txn, key)
            if wip:
                data.pop(b"finished", None)
                data[b"process_id"] = process_id
                data[b"serial"] = serial
            else:
                data[b"finished"] = True
            txn.put(key, msgpack.packb(data))  # type: ignore

    # The fields document_text_of builds the embedded document from.  A field
    # in this set may NEVER take the raw-put path below: changing it changes
    # what the record's vector should be, with no invalidation to notice.
    _EMBEDDED_DOC_FIELDS = frozenset(
        {"kind", "name", "expr", "interpretation", "goal_patterns", "entities_block",
         "experience_category"})

    @staticmethod
    def _check_raw_put_grant(who: str, fields: 'Iterable[str]') -> None:
        """The raw-put grant's condition (backfill_field): every field is a
        record field the embedded document is NOT built from."""
        for field in fields:
            if field in _Semantic_DB._EMBEDDED_DOC_FIELDS:
                raise AssertionError(
                    f"{who}({field!r}): the embedded document is built "
                    "from this field; writing it without vector invalidation would "
                    "leave permanently stale vectors.  Use Semantic_DB[key] = rec.")
            if field not in _Semantic_DB.Record._fields:
                raise AssertionError(f"{who}: no such record field {field!r}")

    class Gate_Writer:
        """One entity's gate writes inside the single transaction `gate_write`
        opened: the mint and the record put commit together or not at all."""
        __slots__ = ("_db", "_txn")

        def __init__(self, db: '_Semantic_DB', txn: Any) -> None:
            self._db, self._txn = db, txn

        def counter_value(self) -> int:
            """The ε-epoch baseline of a first-written record (CHECK_OUTDATE_PLAN.md §4.4)."""
            return self._db.counter_value(self._txn)

        def mint(self) -> int:
            """A new version, minted in THIS transaction (§6.3)."""
            return self._db.counter_next(self._txn)

        def stored(self, key: universal_key) -> 'Record | None':
            """`key`'s record as it is stored now, seen from this transaction."""
            raw = self._db._raw_for_update(self._txn, key)
            return None if raw is None else self._db._decode(raw)

        def put_interpretation(self, key: universal_key, *, kind: EntityKind, name: str,
                               expr: 'str | None', interpretation: str,
                               locale_provenance: 'Provenance | None',
                               theory_constituents: 'list[tuple[str, bytes]] | None',
                               position: 'tuple[str, int, int] | None',
                               from_collection: 'str | None',
                               semantic_digest: 'bytes | None', deps: 'list[bytes] | None',
                               version: 'int | None', interpreted_at: 'int | None',
                               baseline_interpretation: 'str | None',
                               migrated_from: 'bytes | None',
                               declaring_theory: 'str | None') -> '_Semantic_DB.Record':
            """The one write of an interpreted entity (plan §5.4 step 5): the
            text, the other wire fields and the gate fields together, with
            `migrated_from` (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.8) and
            `declaring_theory`, the theory whose declaration the text is.  Where
            another theory's declaration is shown, text and declaring theory go into
            the replaced pair (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7).
            Where the embedded document changes, the vectors are invalidated
            before this transaction commits (ordering rule 1, see __setitem__).
            Creates the record when absent and resurrects a tombstoned key.
            Returns the record as written."""
            stored = self.stored(key)
            texts = (dict(interpretation=interpretation, declaring_theory=declaring_theory)
                     if stored is None or stored.replaced_interpretation is None
                     else dict(replaced_interpretation=(interpretation, declaring_theory)))
            written = self._db._put_fields(self._txn, key, dict(
                kind=kind, name=name, expr=expr, **texts,
                locale_provenance=locale_provenance,
                theory_constituents=theory_constituents, position=position,
                from_collection=from_collection, semantic_digest=semantic_digest,
                deps=deps, version=version, interpreted_at=interpreted_at,
                baseline_interpretation=baseline_interpretation,
                migrated_from=migrated_from), create=True)
            if stored is None or document_text_of(stored) != document_text_of(written):
                invalidate_vectors([key])
            return written

        def update_gate_fields(self, key: universal_key, *,
                               semantic_digest: 'bytes | None', deps: 'list[bytes] | None',
                               version: 'int | None', interpreted_at: 'int | None',
                               baseline_interpretation: 'str | None') -> '_Semantic_DB.Record':
            """Overwrite the gate fields of `key`'s record -- a raw put under
            the grant above, no vector invalidated -- and return the record as
            written (the caller's rec_cache must equal the store, §5.4).  The
            record exists: this is the snapshot raise of an entity already
            written this run; a missing one raises LookupError."""
            fields = dict(semantic_digest=semantic_digest, deps=deps, version=version,
                          interpreted_at=interpreted_at,
                          baseline_interpretation=baseline_interpretation)
            self._db._check_raw_put_grant("update_gate_fields", fields)
            return self._db._put_fields(self._txn, key, fields)

    @contextmanager
    def gate_write(self) -> 'Iterator[Gate_Writer]':
        """The semantic change gate's write transaction for one entity
        (ai-artifacts/SEMANTIC_CHANGE_GATE_PLAN.md §5.4 step 5, §6.4): the mint
        and the puts commit together or not at all.  The body is synchronous
        and must not open a second write transaction on this environment."""
        with self._ensure_env().begin(write=True) as txn:
            yield self.Gate_Writer(self, txn)

    def declared_keys(self, theory_key: universal_key) -> 'set[universal_key]':
        """The keys of other theories' entities whose record shows a text this theory
        declared, as its status lists them
        (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §6)."""
        raw = self._get_raw(theory_key)
        return set(unpack_thy_status(raw).get(b"declared_keys", ())) if raw else set()

    class Texts_For_Others(NamedTuple):
        """What `declare_for_others` changes: the records, one per entity, that take
        the theory's text and that lose it, and the number of entities it writes."""
        given: 'list[_Semantic_DB.Record]'
        withdrawn: 'list[_Semantic_DB.Record]'
        count: int

    def declare_for_others(self, theory: str, theory_key: universal_key,
                           texts: 'dict[universal_key, str]',
                           inherited: 'set[universal_key]', *,
                           theory_finished: bool, dry_run: bool) -> Texts_For_Others:
        """Show the texts `theory` declares for entities of other theories, and put
        back what they replaced where a declaration is gone
        (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7), in ONE transaction; a dry
        run only reads.  `texts` lists every such declaration; the keys in the theory's
        status and in `inherited` (its predecessor's, under the migration switch) tell
        which entities it declared before.  A declaration counts as gone only when the
        whole theory was read (`theory_finished`).  An entity is a key without its theory
        hash, which changes while the entity stays the same."""
        listed = {key[16:] for key in texts}
        given: 'dict[bytes, _Semantic_DB.Record]' = {}
        withdrawn: 'dict[bytes, _Semantic_DB.Record]' = {}
        writes: 'dict[universal_key, dict]' = {}
        invalid: 'list[universal_key]' = []
        keys: 'set[universal_key]' = set()       # the status list afterwards
        with self._ensure_env().begin(write=not dry_run) as txn:
            raw = self._raw_for_update(txn, theory_key)
            old = set(unpack_thy_status(raw).get(b"declared_keys", ())) if raw else set()
            for key in texts.keys() | old | inherited:
                raw = self._raw_for_update(txn, key)
                if raw is None:
                    continue
                rec = self._decode(raw)
                shown = (rec.interpretation, rec.declaring_theory)
                if key in texts:
                    keys.add(key)
                    new = (texts[key], theory)
                    if shown == new:
                        continue
                    given[key[16:]] = rec
                    replaced = rec.replaced_interpretation or shown
                elif rec.declaring_theory != theory:
                    continue
                elif key[16:] in listed or not theory_finished:
                    keys.add(key)
                    continue
                elif rec.replaced_interpretation is not None:
                    withdrawn[key[16:]] = rec
                    new, replaced = rec.replaced_interpretation, None
                else:
                    continue
                writes[key] = dict(interpretation=new[0], declaring_theory=new[1],
                                   replaced_interpretation=replaced)
                if new[0] != shown[0]:
                    invalid.append(key)
            if not dry_run:
                invalidate_vectors(invalid)
                for key, fields in writes.items():
                    self._put_fields(txn, key, fields)
                if keys != old:
                    status = self._status_for_update(txn, theory_key)
                    status[b"declared_keys"] = sorted(keys)
                    txn.put(theory_key, msgpack.packb(status))  # type: ignore
        return self.Texts_For_Others(
            list(given.values()), list(withdrawn.values()),
            len({key[16:] for key in writes.keys() | (keys - old)}))

    def backfill_field(
            self,
            field: str,
            entries: 'list[tuple[universal_key, Any]]',
            batch: int = _WRITE_BATCH,
    ) -> tuple[int, int]:
        """Write each value into `field` of the record that already holds that
        key, by RAW PUT, committing every `batch` keys.

        Returns (hit, missing): records found and updated, and keys with no
        record.  A miss is legitimate -- that entity was simply never
        interpreted.

        NO BOOKKEEPING (plan L9).  No theory-status record is written or
        created, so nothing here can disagree with the data, and an interrupted
        sweep is resumed by running it again: re-encoding a record whose field
        already holds the value being written produces the same bytes.

        Explicitly untouched: every OTHER record field, every theory-status
        record, the global counter, and every vector store.

        THE RAW-PUT GRANT -- why this does not go through
        ``Semantic_DB[key] = rec``.  __setitem__ opens with an unconditional
        invalidate_vectors([key]), which tombstones the key in every vector
        store.  Routing a whole-store backfill through it would tombstone every
        vector accumulated so far, and nothing refills them incrementally
        (contains reads a tombstone as absent, and
        embed_all_entities_in_theories skips a theory already marked embedded),
        so recovery would mean re-running the whole embedding pass.  The
        exception to the vector-layer self-sufficiency invariant is therefore
        stated as a PER-FIELD condition and ENFORCED here rather than
        documented on a caller: only a field the embedded document is NOT
        built from may take this path (`_check_raw_put_grant`).  Grants recorded so
        far: `position` (archive/plans/ENTITY_POSITION_PLAN.md L6, approved explicitly for
        the entity-position migration); `from_collection`
        (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §4 open item 1, approved explicitly
        for migrate_from_collection.py on 2026-08-19); `locale_provenance`
        (ai-artifacts/TEMPLATE_UK_MIGRATION_PLAN.md E6, approved 2026-10-30, for the
        migration's pointer rewrites and the one-off repair; repair_xor_prefixes's
        pointer rewrites use it too); `theory_constituents` (2026-12-14, for
        migrate_class_constituents.py: sort classes became constituents).

        BATCHED, not one transaction: a single write transaction rewriting the
        whole store overruns LMDB's dirty-page list and rolls everything back
        after however long it ran, while holding the store's only write lock
        throughout (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §3).  `_WRITE_BATCH` counts
        keys; see its comment for why it is not snapshot_sync._EXPORT_BATCH."""
        self._check_raw_put_grant("backfill_field", (field,))
        hit = missing = 0
        env = self._ensure_env()
        it = iter(entries)
        done = False
        while not done:
            with env.begin(write=True) as txn:
                n = 0
                while n < batch:
                    try:
                        uk, value = next(it)
                    except StopIteration:
                        done = True
                        break
                    try:
                        self._put_fields(txn, uk, {field: value})
                    except LookupError:
                        missing += 1
                        continue
                    hit += 1
                    n += 1
        return hit, missing

    def backfill_positions(
            self,
            entries: 'list[tuple[universal_key, tuple[str, int, int] | None]]',
    ) -> tuple[int, int]:
        """The ML position wire's one-liner over `backfill_field` (§8.3); the
        raw-put grant and all other reasoning live there."""
        return self.backfill_field("position", entries)

    def clean_wip(self) -> int:
        """Remove all entries with non-persistent theory hashes."""
        from Isabelle_RPC_Host.theory_hash import is_persistent
        to_delete: list[bytes] = []
        with self._ensure_env().begin(write=True) as txn:
            for key, _ in txn.cursor():
                if not is_persistent(key):
                    to_delete.append(bytes(key))
            for key in to_delete:
                txn.delete(key)
        return len(to_delete)

    @staticmethod
    def _scan_experiences(items: 'Iterable[tuple[bytes, bytes]]',
                          ) -> 'list[tuple[universal_key, list[bytes]]]':
        """``(key, constituent theory hashes)`` for every EXPERIENCE record among
        the raw ``(key, value)`` items that an index lists: all but a record whose
        copy in a later generation is among them too (the copy's ``migrated_from``
        names it; the copy is listed in its place, `MigrationContext.move_experiences`),
        and a declared one, which a search takes from its context
        (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §4.2).
        The caller chooses the items: a layer's cursor, or what an export ships.

        Experience keys are XOR-prefixed (32 bytes, kind tag at byte 16), so they
        are recognized from the key alone; only the matches are decoded.
        Tombstones are skipped before decoding -- which also correctly drops a
        tombstoned uk from the rebuilt user index."""
        from Isabelle_RPC_Host.universal_key import is_xor_prefixed_key
        tag = int(EntityKind.EXPERIENCE)
        entries: list[tuple[bytes, list[bytes]]] = []
        moved: set[bytes] = set()
        for key, val in items:
            key = bytes(key)
            if not is_xor_prefixed_key(key) or key[16] != tag:
                continue
            if is_tombstone(val):
                continue
            rec = _Semantic_DB._decode(bytes(val))
            if rec.declared:
                continue
            entries.append((key, [h for _, h in (rec.theory_constituents or [])]))
            if rec.migrated_from is not None:
                moved.add(rec.migrated_from)
        return [e for e in entries if e[0] not in moved]

    def experience_entries(self) -> 'list[tuple[universal_key, list[bytes]]]':
        """``(key, constituent theory hashes)`` for every EXPERIENCE record the
        user index lists (`_scan_experiences`)."""
        with self._ensure_env().begin() as txn:
            return self._scan_experiences(txn.cursor())

    def rebuild_experience_index(self) -> int:
        """Rebuild experience_index.lmdb from the EXPERIENCE records stored here.

        The index is a derived view of these records (see Experience_Index.rebuild),
        and the three stores an experience lives in are written without cross-store
        atomicity, so it can drift.  Call this after any bulk mutation of
        semantics.lmdb that bypasses Experience_Index (e.g. merging in another
        machine's snapshot).  Returns the number of experiences indexed.

        The scan and the index rebuild both run inside ONE semantics write
        transaction.  That is load-bearing, not incidental: without it, an
        experience written between the scan and the wipe has its bucket erased and
        becomes silently unretrievable — exactly the drift this method repairs.
        Holding the write transaction excludes every writer of semantics.lmdb
        (``Semantic_DB[key] = ...``) for the whole span, so the scan cannot go
        stale.  Readers are untouched; LMDB is MVCC.

        Lock order is semantics -> experience_index, matching every other writer:
        mcp_http_server commits the record (closing that transaction) before
        calling Experience_Index.add.  Nothing ever
        holds the index lock while wanting the semantics one, so no deadlock."""
        from .experience_index import Experience_Index
        with self._ensure_env().begin(write=True) as txn:
            return Experience_Index.rebuild(self._scan_experiences(txn.cursor()))

    class Consistency(NamedTuple):
        """What a whole-store consistency scan found.  See isabelle_semantics fsck."""
        n_records: int                       # entity records (theory status excluded)
        experience_keys: set[bytes]
        legacy_xor: int                      # XOR-prefixed records with no constituent list
        # (wrong_key, correct_key) for records whose XOR prefix disagrees with
        # xor_theory_prefix(their constituent list)
        xor_mismatches: 'list[tuple[bytes, bytes]]'

    def check_consistency(self, env: 'lmdb.Environment | None' = None) -> 'Consistency':
        """Scan the store once and report the invariants that can break silently.

        Only genuine invariants: a *missing vector* is NOT one of them.  Vectors are
        a lazily-filled derived cache — topk hands unknown keys to _auto_embed, which
        embeds anything whose interpretation is already stored.  Reporting a cold
        cache as damage would be noise.

        ``env`` overrides the scanned environment (default: the user layer);
        `fsck --system` passes the read-only system env for its report."""
        from Isabelle_RPC_Host.universal_key import is_xor_prefixed_key, xor_theory_prefix
        tag = int(EntityKind.EXPERIENCE)
        n_records = 0
        experience_keys: set[bytes] = set()
        legacy_xor = 0
        xor_mismatches: list[tuple[bytes, bytes]] = []
        with (env if env is not None else self._ensure_env()).begin() as txn:
            for key, val in txn.cursor():
                key = bytes(key)
                if len(key) < 16:
                    continue                      # 0xF0 global counter, not an entity
                if len(key) == 16:
                    continue                      # theory status record, not an entity
                if is_tombstone(val):
                    continue                      # deletion marker, not an entity
                n_records += 1
                if not is_xor_prefixed_key(key):
                    continue
                if key[16] == tag:
                    experience_keys.add(key)
                rec = self._decode(bytes(val))
                if rec.theory_constituents is None:
                    legacy_xor += 1
                    continue
                expect = xor_theory_prefix([h for _, h in rec.theory_constituents])
                if expect != key[:16]:
                    xor_mismatches.append((key, expect + key[16:]))
        return _Semantic_DB.Consistency(n_records, experience_keys, legacy_xor, xor_mismatches)

    class Xor_Repair(NamedTuple):
        """What `repair_xor_prefixes` will write (`plan_xor_repair`)."""
        moves: dict[bytes, bytes]                    # wrong key -> correct key
        conflicts: list[bytes]                       # wrong keys whose correct key is taken
                                                     # (or given to an earlier move)
        pointers: 'list[tuple[bytes, Provenance]]'   # holder -> provenance naming a new key

    @staticmethod
    def _live(txn: Any, key: bytes) -> 'bytes | None':
        """`key`'s record; None when absent or tombstoned."""
        raw = txn.get(key)
        return None if raw is None or is_tombstone(raw) else bytes(raw)

    @staticmethod
    def _lands(txn: Any, good: bytes, val: bytes) -> bool:
        """`val` may sit at `good`: nothing there (a tombstone is something), or
        `val` already."""
        existing = txn.get(good)
        return existing is None or bytes(existing) == val

    def plan_xor_repair(self,
                        mismatches: 'Iterable[tuple[bytes, bytes]]') -> 'Xor_Repair':
        """What `repair_xor_prefixes(mismatches)` will write, read under one
        transaction and written nowhere: the records that move, the conflicts, and
        every user-layer `locale_provenance.template_uk` naming a record that moves,
        rewritten to its new key.  A record vanished since the scan is in neither.
        A conflict's correct key holds a different record, or this plan already
        gives it to one: the first in key order wins, whatever order the caller
        passes."""
        moves: dict[bytes, bytes] = {}
        conflicts: list[bytes] = []
        pointers: list[tuple[bytes, Provenance]] = []
        claimed: dict[bytes, bytes] = {}            # new key -> the record moving there
        with self._ensure_env().begin() as txn:
            for bad, good in sorted(mismatches):
                val = self._live(txn, bad)
                if val is None:
                    continue                      # vanished (or deleted) since the scan
                held = claimed.get(good)
                if self._lands(txn, good, val) if held is None else held == val:
                    moves[bad] = good
                    claimed[good] = val
                else:
                    conflicts.append(bad)
            if moves:
                for k, v in txn.cursor():
                    if len(k) <= 16 or is_tombstone(v):
                        continue
                    prov = self._decode(bytes(v)).locale_provenance
                    if prov is not None and prov.template_uk is not None:
                        good = moves.get(bytes(prov.template_uk))
                        if good is not None:
                            pointers.append((bytes(k), prov._replace(template_uk=good)))
        return _Semantic_DB.Xor_Repair(moves, conflicts, pointers)

    def repair_xor_prefixes(self,
                            mismatches: 'Iterable[tuple[bytes, bytes]]',
                            batch: int = _WRITE_BATCH,
                            ) -> 'tuple[list[tuple[bytes, bytes]], list[bytes], int]':
        """Re-key records whose XOR prefix disagrees with their constituent list.

        The prefix is *derived* (xor_theory_prefix of the constituents), the
        constituent list is stored primary data, so the list wins and the record
        moves to the recomputed key.  A record already sitting at the correct key
        with different content is a real conflict: refuse it rather than guess.

        Writes `plan_xor_repair`'s plan, everything a move needs before the move,
        so that a rerun finishes an interrupted run.  First the `template_uk`
        pointers; then, `batch` keys per write transaction (one transaction over a
        whole-store re-key overruns LMDB's dirty-page list; see backfill_field),
        each chunk's vectors are copied to the new keys, its records move, and the
        old keys' vectors are tombstoned.  The record move is the commit point: a
        run stopped before it leaves records a rerun moves, one stopped after it a
        dead vector at a tombstoned key.  A vector copy that fails raises before
        its chunk moves.  Nothing else may write the store meanwhile; the moves
        assert it.  Callers must rebuild the experience index afterwards: an
        EXPERIENCE record that moved is still indexed under its old key.

        Returns (moved, conflicts, the number of pointers rewritten)."""
        from itertools import batched
        from .semantic_embedding import copy_vectors

        plan = self.plan_xor_repair(mismatches)
        rewritten, _ = self.backfill_field("locale_provenance", plan.pointers, batch)
        env = self._ensure_env()
        moved: list[tuple[bytes, bytes]] = []
        for chunk in batched(plan.moves.items(), batch):
            copy_vectors(chunk, strict=True)
            with env.begin(write=True) as txn:
                for bad, good in chunk:
                    val = self._live(txn, bad)     # again: the pointers may have changed it
                    assert val is not None and self._lands(txn, good, val), \
                        f"{bad.hex()} changed under the repair"
                    txn.put(good, val)
                    # TOMBSTONE, not txn.delete (L8: every deletion, re-keying
                    # included, writes b"").  A raw delete would UNMASK a system
                    # copy sitting at the bad key -- the record would then be
                    # visible under both keys, undetectably (fsck scans the user
                    # layer, which looks clean).
                    txn.put(bad, TOMBSTONE)
            # The old keys' vectors are TOMBSTONED, not deleted, for the same
            # reason: a real deletion would unmask the SYSTEM layer's vector at the
            # bad key, and under the vector-layer self-sufficiency invariant nothing
            # behind this would ever notice.  Through the one helper, so that no
            # vector store is written with a bare put(b"") anywhere but there.
            invalidate_vectors([bad for bad, _ in chunk])
            moved += chunk
        return moved, plan.conflicts, rewritten

    def keys_belonging_to(self, theory_hashes: 'set[bytes]') -> list[bytes]:
        """All semantic-DB keys belonging to the given theories.

        Keys whose 16-byte prefix is one of the hashes (theory records and
        namespace entities), plus XOR-prefixed keys (theorem/rule AND experience
        keys) — whose prefix is an XOR pseudo-theory — whose stored constituent
        list mentions one of them (mention-based membership).  Legacy thm/rule
        records without a constituent list are never matched.

        A merged-layer read (iter_items): system-resident records belong to their
        theories just as user-resident ones do — deletion (§4) must reach them."""
        from Isabelle_RPC_Host.universal_key import is_xor_prefixed_key
        result: list[bytes] = []
        for key, val in self.iter_items():
            if is_xor_prefixed_key(key):
                consts = self._decode(val).theory_constituents
                if consts is not None and any(h in theory_hashes for _, h in consts):
                    result.append(key)
            elif key[:16] in theory_hashes:
                result.append(key)
        return result

    @staticmethod
    def _moved_constituents(consts: 'list[tuple[str, bytes]]', moves: 'dict[bytes, bytes]'
                            ) -> 'tuple[list[tuple[str, bytes]], bytes] | None':
        """`consts` with every hash in `moves` replaced by its image, and their XOR
        prefix; None when no hash of `consts` is in `moves`.  The cross-version
        migration's one prefix computation: the predecessor map and the experience
        move (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.4, §3.8) both come
        from here."""
        from Isabelle_RPC_Host.universal_key import xor_theory_prefix
        if not any(h in moves for _, h in consts):
            return None
        new_consts = [(n, moves.get(h, h)) for n, h in consts]
        return new_consts, xor_theory_prefix([h for _, h in new_consts])



Semantic_DB = _Semantic_DB()
SemanticRecord = _Semantic_DB.Record


def normalize_interpretation(text: str) -> str:
    """The stored and shown form of a declared interpretation: Isabelle's
    `\\<...>` symbols as Unicode, every run of whitespace (newlines included)
    one space.  Idempotent, so the DB record and the agent's prompt, each
    normalizing on its own, are byte-identical."""
    return " ".join(pretty_unicode(text).split())


# --- the two live-name substitution rules (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.1) ---
# Two rules, so two named functions -- the name at the call site IS the policy.
# There is no single substitution: some callers must take the live name
# unconditionally, others only for members; a flag parameter would put a
# polarity decision at every call site.  Which caller takes which function is
# §2.1's table; flipping a conditional caller to unconditional is forbidden
# until someone measures that the stored name resolves in the querying context
# across the non-member population.

_LIVE_NAME_INDEX = re.compile(r"\(\d+\)$")


def _carries_index(live: str) -> bool:
    """Does the LIVE name ML handed over end in an index, `(digits)`?  Tests
    the live string only, never the stored one."""
    return _LIVE_NAME_INDEX.search(live) is not None


def apply_live_name(rec: SemanticRecord, live: 'str | None') -> SemanticRecord:
    """Unconditionally prefer the live, context-resolved name.  For callers
    whose records come from this query's own live enumeration: the name is a
    handle the agent will cite back, and the live one is the one guaranteed to
    resolve in the querying context."""
    return rec._replace(name=live) if live is not None else rec


def apply_live_name_if_member(rec: SemanticRecord,
                              live: 'str | None') -> SemanticRecord:
    """Substitute only when the stored name is an invented member form
    (§2.2's `from_collection` field decides) AND the live name carries an
    index.  An index-free live name is the bare collection name -- the one
    thing §2.3 rules out showing (a collection holding exactly one member
    resolves from the agent's bare `C` with no index).  Everything else keeps
    its stored name: without the condition, the 4,524 records that already
    carry real names (§5) would be shown to a model as `tendsto_intros(37)` --
    the unstable string §1 calls the defect."""
    if rec.from_collection is not None and live is not None and _carries_index(live):
        return apply_live_name(rec, live)
    return rec


def clean_wip() -> int:
    """Remove all WIP (non-persistent) entries from the semantic DB and all vector stores.

    Returns:
        Number of entries deleted from the semantic DB.
    """
    deleted = Semantic_DB.clean_wip()
    Semantic_Vector_Store.clean_all_wip_in_created_dbs()
    return deleted


def purge_vectors_without_a_user_record() -> int:
    """The system-upgrade purge (VECTOR_INVALIDATION_PLAN §7).  Returns the count.

    THE CASE this exists for: the system DB is replaced -- by a conda upgrade or
    by ``isabelle-semantics pull`` -- and it ships no vector for some of its records:
    the AFP's, whose vectors are an add-on, or all of them for a model it has no store
    for (the L14 stand-in arrangement).  The user layer is then holding vectors it
    computed from the OLD system text.  The vector-layer
    self-sufficiency invariant cannot help and neither can tombstones: a
    legitimate stand-in fill and a stale one are both ordinary positive values,
    and telling them apart needs exactly the record layer §2 decoupled from.
    Nothing local was written, so no write site ever fires.  Hence a purge,
    triggered when the payload changes -- which is the only moment at which the
    question even arises.

    THE RULE: delete every REAL (non-tombstone) user-layer vector whose key has
    NO non-tombstone user-layer record, over entity keys only.  A key the user
    interpreted locally has a user record and is untouched, so no user-authored
    embedding is ever discarded.

    Four details that are easy to get backwards:

    - **Delete, do not tombstone.**  The one place in this plan that really
      deletes.  A tombstone would mask the vector the NEW system DB ships.  The
      key's record is system-resident, so there is nothing to mask: after
      deletion the key reads "absent" and resolves to the new system vector, or
      is re-embedded from the visible system record.
    - **Skip vector tombstones.**  Deleting one would unmask a system vector for
      a deliberately suppressed key.
    - **Skip keys whose RECORD is a tombstone.**  "No non-tombstone user record"
      is literally satisfied by a tombstoned record, and deleting a real vector
      under one has the same unmasking effect.
    - **Entity keys only.**  Vector stores also hold 16-byte theory embed-status
      records; losing them makes ``is_thy_embedded`` false across the board and
      discards the accumulated ``total_tokens`` ledger.

    The scan writes with a bare ``txn.delete`` rather than through
    ``invalidate_vectors``, and it is the one place that may: the predicate is
    per-store (the "skip a vector tombstone" clause reads that store's own
    value), whereas the helper applies one decision to every store at once.

    NOT COVERED, and accepted (ai-artifacts/AFP_VECTORS_PACKAGE_PLAN.md §3.5): a process
    that still runs on the replaced system DB writes such vectors after the purge, so
    does a second environment with another data version over the same cache, and pixi runs
    no link script.  Restarting, and running this again, removes them.

    Idempotent: a second run finds nothing left to delete."""
    from .semantic_embedding import user_vector_store_envs
    renv = Semantic_DB._ensure_env()
    purged = 0
    for venv in user_vector_store_envs():
        doomed: list[bytes] = []
        with venv.begin() as vtxn, renv.begin() as rtxn:
            for k, v in vtxn.cursor():
                k = bytes(k)
                if len(k) == 16 or is_tombstone(v):
                    continue
                # ANY user-layer entry means keep, and the two reasons differ: a
                # real record means the user interpreted this key locally and the
                # vector is theirs; a record TOMBSTONE means the key is
                # deliberately suppressed, and dropping its vector would unmask
                # the system one.  So the test is presence, not content.
                if rtxn.get(k) is not None:
                    continue
                doomed.append(k)
        if doomed:
            with venv.begin(write=True) as vtxn:
                for k in doomed:
                    vtxn.delete(k)
            purged += len(doomed)
    return purged


# --- MCP tool factories ---

_NAME_DESCRIPTION_BASE = (
    "The short or full name of the entity to look up. "
    "For type='constant', a notation token (e.g. an operator, infix, or binder "
    "symbol such as '⊑') is also accepted and resolved to its underlying constant.")
_NAME_DESCRIPTION_INTERP = (
    _NAME_DESCRIPTION_BASE +
    " For multi-variant theorems, include a '(idx)' suffix (e.g. 'conjI(2)').")

def _mk_query_by_name_schema(interpreting: bool) -> dict:
    return {
        "type": "object",
        "properties": {
            "type": {
                "type": "string",
                "enum": ["constant", "lemma", "type", "typeclass", "locale",
                        "named theorem bundles", "proof method",
                        "introduction rule", "elimination rule",
                        "induction rule", "case-split rule"],
                "description": "The kind of entity to query.",
            },
            "name": {
                "type": "string",
                "description": _NAME_DESCRIPTION_INTERP if interpreting else _NAME_DESCRIPTION_BASE,
            },
            "show_defs": {
                "type": "boolean",
                "description": "If true, include the Isabelle source code of the command defining the entity.",
                "default": False,
            },
            "context_at": {
                "type": "object",
                "description": "Resolve the name under the proof context at this source position. "
                               "Omit to use the theory's global context.",
                "properties": {
                    "file": {
                        "type": "string",
                        "description": "Path to the theory file. Defaults to the current theory file.",
                    },
                    "line": {
                        "type": "integer",
                        "description": "1-based line number.",
                    },
                    "symbol": {
                        "type": "string",
                        "description": "A token on that line to pin the context to "
                                       "(ASCII or Unicode). If omitted, uses the end of the line.",
                    },
                },
                "required": ["line"],
                "additionalProperties": False,
            },
        },
        "required": ["type", "name"],
    }


async def _definition_of_name(
    connection: Connection, kind: EntityKind, name: str,
    ctxt: Any = None,
) -> tuple[str, IsabellePosition] | None:
    """The source of the command declaring *name* of *kind* and the position of
    its start (symbol offset), or ``None`` when the name or its command is
    unknown.  One call: `Semantic_Store.declaring_commands` resolves the name
    and cuts its command in the same context, so an entity of a PIDE node
    (whose position carries only a command id) is found too.  A non-None
    *ctxt* resolves the name under that (file, offset) context."""
    [answer] = await connection.callback(
        "Semantic_Store.declaring_commands", (ctxt, [(int(kind), name)]))
    if answer is None:
        return None
    source, file, start_offset = answer
    return (pretty_unicode(source), IsabellePosition(0, start_offset, file))


async def _get_definition_source(
    connection: Connection, kind: EntityKind, name: str,
    ctxt: Any = None,
) -> str | None:
    """The source of the command defining *name* of *kind*
    (`_definition_of_name` without the position)."""
    result = await _definition_of_name(connection, kind, name, ctxt=ctxt)
    return result[0] if result is not None else None


async def query_by_name_raw(
    connection: Connection,
    kind: EntityKind,
    name: str,
    with_pretty: bool = True,
    ctxt: Any = None,
) -> tuple[str, universal_key]:
    """Look up entity by kind and name, returning ``(semantic_text, universal_key)``.

    Raises `UndefinedEntity`, `IsabelleError`, or `LookupError` (not yet interpreted).
    """
    # The two-value form: the qualified live name used to be computed and
    # thrown away on this very call (§2.1's third site); it now reaches the
    # record through Semantic_DB.query's conditional substitution.
    uk, live_name = await universal_key_and_name_of(connection, kind, name, ctxt=ctxt)
    sem = Semantic_DB.query(uk, with_pretty=with_pretty, live_name=live_name)
    if sem is None:
        raise LookupError(
            f'{kind.label} "{name}" has not been interpreted yet. '
            'Try using `mcp__proof__search_isabelle` to find what you need.')
    return (sem, uk)


async def _append_definition(
    sem: str, connection: Connection, kind: EntityKind,
    name: str, log: Any, ctxt: Any = None,
) -> str:
    """Append the source of the command defining *name* to *sem* (best-effort)."""
    try:
        src = await _get_definition_source(connection, kind, name, ctxt=ctxt)
    except Exception:
        log.debug("show_defs failed for %r", name, exc_info=True)
        return sem
    if src is None:
        return sem
    return sem + f"\n\nDefinition:\n{src}"


async def _try_resolve_syntax_token(
    connection: Connection, name: str, ctxt: Any,
    with_pretty: bool, show_defs: bool, log: Any,
    hidden_keys: 'Collection[bytes]' = frozenset(),
) -> str | None:
    """Try to resolve a name as a syntax/notation token via resolve_notation.

    Returns a formatted result string if the token resolves to a known constant,
    otherwise None. When *show_defs* is set, the defining command of the
    underlying constant is appended.
    """
    _LHS = "syntax_probe_x"
    _RHS = "syntax_probe_y"
    syntax_patterns = [
        (f"({name})", f"({name})"),                   # operator section, e.g. (≤)
        (f"{_LHS} {name} {_RHS}", f"_ {name} _"),    # infix
        (f"{name} {_LHS}", f"{name} _"),              # prefix
        (f"{_LHS} {name}", f"_ {name}"),              # postfix
        (f"{name} {_LHS}. {_RHS}", f"{name} _. _"),  # binder
    ]
    for pattern, display in syntax_patterns:
        try:
            resolved = await connection.callback(
                "explain_term.resolve_notation", (ctxt, pattern))
        except Exception:
            continue
        if resolved is None:
            continue
        const_name, uk_bytes, compact_str = resolved
        uk: universal_key = bytes(uk_bytes)
        log.debug("resolved syntax token %r -> %s via pattern %r", name, const_name, pattern)
        prefix = (
            f'"{name}" is a notation (syntax: {display}).\n'
            f'It desugars to: {compact_str}\n'
            f'Underlying constant: {const_name}')
        if uk in hidden_keys:
            return prefix + '\n(It belongs to the theory being interpreted; read its definition from the source.)'
        sem = Semantic_DB.query(uk, with_pretty=with_pretty)
        if sem is not None:
            result = prefix + f'\n\n{sem}'
        else:
            # Constant found but not yet interpreted — still report the resolution
            result = prefix + (
                f'\n(Not yet interpreted. Use `query` with name="{const_name}" '
                f'or `desugar_and_explain` for more details.)')
        if show_defs:
            result = await _append_definition(
                result, connection, EntityKind.CONSTANT, const_name, log,
                ctxt=ctxt)
        return result
    return None


def mk_query_by_name_tool(
    connection: Connection, *, hidden_keys: 'Collection[bytes]' = frozenset(),
    with_pretty: bool = True, file_path: str | None = None,
) -> SdkMcpTool[Any]:
    """`hidden_keys`: the entities whose stored interpretation is never
    disclosed -- inside an interpretation session, every entity of the theory
    being interpreted (SEMANTIC_CHANGE_GATE_PLAN.md D18); checked on the
    RESOLVED key at every point a text would be returned."""
    log = connection.server.logger.getChild("semantics")
    description = "Look up the English translation of a dependency from parent theories."
    if hidden_keys:
        description += (
            " Entities of the theory you are interpreting cannot be queried"
            " — read their definitions from the source file yourself.")

    def refused(typed: str) -> ToolCall_ret:
        return _mk_ret(
            f"Cannot query \"{typed}\" — it belongs to the theory being interpreted;"
            " read its definition from the source.",
            is_error=True)

    @tool(
        "query",
        description,
        input_schema=_mk_query_by_name_schema(bool(hidden_keys)),
    )
    async def query_by_name_tool(args: dict[str, Any]) -> ToolCall_ret:
        t = args.get("type", "")
        name = args.get("name", "")
        log.debug("query_by_name: type=%r name=%r", t, name)
        if not isinstance(t, str) or not isinstance(name, str):
            return _mk_ret("Invalid arguments: 'type' and 'name' must be strings.", is_error=True)
        try:
            tag = EntityKind.from_label(t)
        except KeyError:
            return _mk_ret(f"Invalid type: {t!r}. Must be one of {[k.label for k in EntityKind if k != EntityKind.THEORY]}.", is_error=True)
        if not name:
            return _mk_ret("Invalid name: must be a non-empty string.", is_error=True)
        # Normalize Unicode glyphs the agent may type (e.g. ≤, ∀, subscripts)
        # into Isabelle's ASCII-escape form (\<le>, \<forall>, ...). Syntax.read_term
        # and the name-space only recognize the escape form; raw UTF-8 fails.
        typed = name
        name = ascii_of_unicode(name)

        # Resolve optional context_at position to (file, symbol_offset)
        ctxt, ctxt_note = resolve_context_at(args.get("context_at"), file_path, log)

        def _noted(s: str) -> str:
            return f"{ctxt_note}\n\n{s}" if ctxt_note else s

        try:
            sem, uk = await query_by_name_raw(connection, tag, name, with_pretty=with_pretty, ctxt=ctxt)
            if uk in hidden_keys:
                return refused(typed)
            if args.get("show_defs", False):
                sem = await _append_definition(sem, connection, tag, name, log,
                                               ctxt=ctxt)
            return _mk_ret(_noted(sem))
        except LookupError as e:
            return _mk_ret(_noted(str(e)))
        except UndefinedEntity as e:
            if "." in name:
                short = name.rsplit(".", 1)[1]
                try:
                    sem, uk = await query_by_name_raw(
                        connection, tag, short, with_pretty=with_pretty, ctxt=ctxt)
                    if uk in hidden_keys:
                        return refused(typed)
                    if args.get("show_defs", False):
                        sem = await _append_definition(
                            sem, connection, tag, short, log, ctxt=ctxt)
                    return _mk_ret(_noted(f"The {name} is undefined, but we find:\n{sem}"))
                except IsabelleInterrupt:
                    raise
                except (IsabelleError, UndefinedEntity, LookupError):
                    pass
            # Try resolving as a syntax/notation token via resolve_notation
            if tag == EntityKind.CONSTANT:
                resolved = await _try_resolve_syntax_token(
                    connection, name, ctxt, with_pretty,
                    args.get("show_defs", False), log, hidden_keys)
                if resolved is not None:
                    return _mk_ret(_noted(resolved))
            log.warning("%s: %s", type(e).__name__, e)
            return _mk_ret(
                _noted(str(e) + " Try using `mcp__proof__semantic_search` to find what you need."),
                is_error=True,
            )
        except IsabelleInterrupt:
            raise
        except IsabelleError as e:
            log.warning("%s: %s", type(e).__name__, e)
            return _mk_ret(_noted(str(e)), is_error=True)
        except Exception:
            log.exception("query_by_name: error")
            raise
    return query_by_name_tool


# --- Other utilities ---

# Per-RPC-host suppression of the update-interpretations question (the third
# dialog option, _DONT_ASK_OPTION).  The RPC host is one process per Isabelle
# instance, so the flag's scope is naturally "this Isabelle session": it
# survives across aoa connections and resets with the host.  Once set, an
# asking caller (the aoa startup check) returns right after the gate read --
# no dry run, so no silent small update either; that scan is part of what the
# user declined.  The point fix (ask_user=False) is unaffected.  2026-09-15
# decision: the scan costs seconds per `by aoa`, and a user who declined for
# the session should not keep paying it.
_dont_ask_this_session: bool = False
_DONT_ASK_OPTION: str = "No, don't ask again in this session"

# The asking threshold, in entities (the dry run's n -- the system's one
# workload number).  Locked at 400 (2026-07-29 user directive;
# CHECK_OUTDATE_PLAN.md §8).
_UPDATE_ASK_THRESHOLD: int = 400


async def update_interpretations(connection: Connection,
                                 ask_user: bool = False,
                                 theory_names: 'list[str] | None' = None,
                                 include_context: bool = True,
                                 ctxt: Any = None) -> None:
    """The interpretation policy shell (CHECK_OUTDATE_PLAN.md §8): gate, dry
    run, threshold, question -- wrapped around the Semantic_Store cone callback.
    The two callers are aoa startup (`ask_user=True`, the context's background
    theory included as a root) and `_auto_embed`'s point fix (`ask_user=False`, an explicit
    theory-name list, no context root); the `run_semantic_interpretation`
    command deliberately does NOT go through here (explicit intent gets no
    threshold, it has its own dialog).

    Steps: 1. the `auto_interpret_for_embedding` gate is read fresh (a live
    per-context option) -- off means silent return; so does, for an asking
    caller, the host-wide "don't ask again" flag (the whole check is skipped,
    dry run included).  2/3. one dry run over theory_names ∪ (the connection's
    current context when include_context) yields the workload count n, and the
    number of entities whose text another theory declares and a live run would
    write (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7).  4. both 0:
    nothing to do; n alone 0: the live run, without a line of its own, since it
    asks no LLM.  5. n below the threshold: interpret silently.  6.
    otherwise ask (three options; "don't ask again" sets the flag above) when
    ask_user, else warn with n and the explicit command -- and do nothing.
    Every answered button press is acknowledged with a writeln."""
    global _dont_ask_this_session
    gate = await connection.config_lookup("auto_interpret_for_embedding", ctxt)
    if not gate:
        return
    if ask_user and _dont_ask_this_session:
        return          # the user declined for the session: no question, no scan
    names = theory_names or []
    thy_names, n, n_others = await connection.callback(
        "Semantic_Store.interpret_theories",
        (ctxt, names, False, True, include_context))
    if n == 0 and n_others == 0:
        return
    if n < _UPDATE_ASK_THRESHOLD:
        if n:
            await connection.tracing(
                f"[Semantic_Embedding] interpreting about {n} new or outdated "
                f"{'entity' if n == 1 else 'entities'} in {len(thy_names)} "
                f"{'theory' if len(thy_names) == 1 else 'theories'}, and "
                f"{'its' if n == 1 else 'their'} dependents where a meaning changed")
        await connection.callback("Semantic_Store.interpret_theories",
                                  (ctxt, names, False, False, include_context))
        return
    if ask_user:
        shown = ", ".join(thy_names[:10]) + (", ..." if len(thy_names) > 10 else "")
        answer = await connection.dialogue(
            f"[Semantic_Embedding] About {n} entities in the following theories "
            f"are new or outdated: {shown}\n"
            f"\n"
            f"NOTE: Semantic_Embedding can only reuse prebuilt semantic "
            f"interpretations for theories that are loaded from a built heap. "
            f"If the list above looks too long — in particular if it contains "
            f"many system-library theories — consider building them into a heap "
            f"with `isabelle build <YOUR_SESSION>` and then working on top of "
            f"that heap (e.g. `isabelle jedit -l <YOUR_SESSION>`), so that these "
            f"theories' prebuilt interpretations are reused instead of being "
            f"re-generated here.\n"
            f"\n"
            f"The run interprets these and, where a meaning changed, their dependents.\n"
            f"This may call the LLM, which can take a long time and cost money. Proceed?",
            ["Yes", "No", _DONT_ASK_OPTION])
        if answer is not None:
            if answer == _DONT_ASK_OPTION:
                _dont_ask_this_session = True
                await connection.writeln(
                    "[Semantic_Embedding] Choice received; will not ask again "
                    "in this session.")
                return
            if answer != "Yes":
                await connection.writeln(
                    "[Semantic_Embedding] Choice received; skipping this update.")
                return
            await connection.writeln("[Semantic_Embedding] Choice received.")
            await connection.callback("Semantic_Store.interpret_theories",
                                      (ctxt, names, False, False, include_context))
            return
        # answer is None: no attached frontend can answer dialogs (the
        # no-responder sentinel; distinct from the user declining!).  Nobody
        # was asked, so fall through to the warning below -- checked BEFORE
        # the string comparisons, which would otherwise swallow None into a
        # silent return.
    # Nobody was asked (ask_user=False, or the dialogue had no responder): the
    # one warning point of §8's warning discipline -- report the workload
    # count and the explicit remedy, do nothing.
    await connection.warning(
        f"[Semantic_Embedding] About {n} entities in {len(thy_names)} "
        f"{'theory' if len(thy_names) == 1 else 'theories'} "
        f"are new or outdated and were not interpreted automatically. This can "
        f"degrade AoA's retrieval quality. Run run_semantic_interpretation to "
        f"update them.")


# Held while a search embeds the vectors it misses (Semantic_Vector_Store._auto_embed).
# One for the host process, whose event loop serves every connection.
_auto_embed_lock = asyncio.Lock()


class Semantic_Vector_Store(Vector_Store):

    class ExtraKey(NamedTuple):
        """A caller-supplied extra search key for ContextExtended: its universal
        key, display name, and whether it is local (proof-context-local) to the
        query. `is_local` drives the no-embedding default score in lookup."""
        key: universal_key
        name: str
        is_local: bool = False

    class Domain:
        """Domain of entities to search over in lookup."""
        pass

    class Restricted(Domain):
        """Search only within the given keys."""
        def __init__(self, keys: list[universal_key]):
            self.keys = keys

    class _ContextAll(Domain):
        """All available entities at the connection's context. Singleton."""
        pass
    ContextAll = _ContextAll()  # singleton instance

    class ContextExtended(Domain):
        """All available entities at the connection's context, plus additional keys.
        Each extra is an ExtraKey carrying its name and locality."""
        def __init__(self, extra: 'list[Semantic_Vector_Store.ExtraKey]'):
            self.extra = extra
    @staticmethod
    def clean_all_wip_in_created_dbs() -> None:
        """Remove all WIP (non-persistent) entries from every vector store on disk."""
        from Isabelle_RPC_Host.theory_hash import is_persistent
        for env in _iter_vector_store_envs():
            to_delete: list[bytes] = []
            with env.begin(write=True) as txn:
                for key, _ in txn.cursor():
                    if not is_persistent(key):
                        to_delete.append(bytes(key))
                for key in to_delete:
                    txn.delete(key)

    @staticmethod
    def created_embedding_models() -> list[str]:
        """Names of every embedding model the layered world has a store for.

        Re-expressed on THE enumerator (plan §3.2), so it now includes a model
        the system DB ships a store for but this machine has never embedded
        with."""
        return [unsanitize_model(name[len("vector_"):-len(".lmdb")])
                for name in vector_store_names()]

    def __init__(
        self,
        emb_provider: Embedding_Provider | None = None,
        connection: Connection | None = None,
    ):
        # When no provider is supplied, build one from the env-resolved
        # (driver, base_url, model) triple (no connection config available here).
        if emb_provider is None:
            driver, base_url, model = _resolve_embedding_config_env()
            emb_provider = make_embedding_provider(driver, base_url, model)
        # Identity = the canonical (HuggingFace) model name; the LMDB store
        # directory uses a filesystem-safe form of it.
        model_name = emb_provider.canonical_model
        cache_dir = semantic_DB_dir()
        os.makedirs(cache_dir, exist_ok=True)
        path = os.path.join(cache_dir, f"vector_{sanitize_model(model_name)}.lmdb")
        super().__init__(path, emb_provider, connection)
        self.model_name = model_name
        # First of the DOUBLE gate on _auto_embed's point-fix interpretation
        # (CHECK_OUTDATE_PLAN §8, 段(1)): a plain member, not a config option
        # and not on the wire.  This is the STORE-LEVEL DEFAULT only -- a
        # caller wanting a different policy for its own queries passes the
        # interpret_in_auto_embed kwarg down the lookup chain (AoA passes
        # False: its by-aoa startup sweep already covers the check, so its
        # query time short-circuits before even the config read).  Consumers
        # must NEVER write this field: the store is connection-cached and the
        # ML connection pool shares it across callers, so a field write leaks
        # one caller's policy to everyone (review R7).  Governs 段(1) only;
        # embedding in 段(2) is unaffected.
        self.enable_interpret_in_auto_embed: bool = True

    async def _get_reranker(self, ctxt: Any = None) -> 'Reranker | None':
        """The reranker configured at ``ctxt``, or None, also while Codex pauses.
        Without a key of its own a rerank endpoint uses the embedding key, but only at
        the service that key is for."""
        config = await _resolve_reranker_config(self.connection, ctxt)
        if config is None:
            return None
        base_url, model = config
        driver, _, codex_model = model.partition(".")
        if driver == "Codex":
            return None if Codex_Reranker.paused() else Codex_Reranker(codex_model)
        api_key = os.getenv("RERANKER_API_KEY", "").strip() or None
        if not api_key and same_service(base_url, self.emb_provider.base_url):
            api_key = self.emb_provider.api_key
        return Reranker_Provider(base_url, model, api_key)

    def _thy_embed_status_raw(self, theory_key: universal_key) -> 'bytes | None':
        """The embed-status record for a theory, from this model's user store:
        no system store ships one (`snapshot_sync.export`).  Embed-status keys
        are 16-byte theory hashes inside the VECTOR stores; they carry no
        tombstones (vector-store deletions are real, see Vector_Store.delete)."""
        with self._env.begin() as txn:
            return txn.get(theory_key)

    def is_thy_embedded(self, theory_key: universal_key,
                        stamp: 'tuple[str, int] | None' = None) -> bool:
        """Check whether a theory's entities are all embedded in this vector
        store.

        Mirrors Semantic_DB.is_thy_interpreted (CHECK_OUTDATE_PLAN.md §3.4):
        a persistent key answers via `finished`; a WIP key answers via the
        stored (process id, theory serial) pair against `stamp` -- the current
        loaded theory's values, fetched with `_thy_stamp`.  No stamp in hand
        reads False (a re-embed sweep, never a false skip)."""
        raw = self._thy_embed_status_raw(theory_key)
        if not raw:
            return False
        st = unpack_thy_status(raw)
        if is_WIP(theory_key):
            if stamp is None:
                return False
            return (st.get(b"process_id") == stamp[0]
                    and st.get(b"serial") == stamp[1])
        return st.get(b"finished", False)

    async def _thy_stamp(self, theory_key: universal_key) -> 'tuple[str, int] | None':
        """(process id, theory serial) of the loaded theory behind a WIP
        theory key, via the Theory_Hash.process_serial_of callback; None when
        there is no connection or the hash resolves to no loaded theory."""
        if self.connection is None:
            return None
        r = await self.connection.callback("Theory_Hash.process_serial_of",
                                           theory_key)
        return (r[0], r[1]) if r is not None else None

    def thy_embed_tokens(self, theory_key: universal_key) -> int | None:
        """Look up the total tokens used to embed a theory. Returns None if not
        found."""
        raw = self._thy_embed_status_raw(theory_key)
        if not raw:
            return None
        return unpack_thy_status(raw).get(b"total_tokens", 0)

    def mark_thy_embedded(self, theory_key: universal_key, total_tokens: int = 0,
                          stamp: 'tuple[str, int] | None' = None) -> None:
        """Mark a theory as fully embedded in this vector store, recording token usage.

        Mirrors Semantic_DB.mark_interpreted (CHECK_OUTDATE_PLAN.md §3.4):
        persistent key -> `finished`; WIP key -> the (process id, theory
        serial) pair and NO `finished` field (a legacy one is dropped).  A WIP
        mark without a stamp is ignored -- the stamp may only describe the
        loaded theory value whose entities were just embedded."""
        wip = is_WIP(theory_key)
        if wip and stamp is None:
            return
        with self._env.begin(write=True) as txn:
            raw = txn.get(theory_key)
            if raw:
                data = unpack_thy_status(raw)
            else:
                data = {}
            if wip:
                assert stamp is not None
                data.pop(b"finished", None)
                data[b"process_id"] = stamp[0]
                data[b"serial"] = stamp[1]
            else:
                data[b"finished"] = True
            if total_tokens > 0:
                data[b"total_tokens"] = data.get(b"total_tokens", 0) + total_tokens
            txn.put(theory_key, msgpack.packb(data))  # type: ignore

    async def _auto_embed(self, missing: list[key], ctxt: Any = None,
                          interpret_in_auto_embed: 'bool | None' = None
                          ) -> list[key]:
        if self.connection is None:
            return []
        from Isabelle_RPC_Host.universal_key import is_xor_prefixed_key
        # (1) Point-fix interpretation of the missing entities' theories,
        # delegated to the policy shell (update_interpretations, CHECK_OUTDATE_
        # PLAN §8) -- which never asks at query time: small jobs run silently,
        # big ones warn with the dry run's count.  DOUBLE gate:
        # first the per-call `interpret_in_auto_embed` override, falling back
        # to this store's field of the same name (AoA passes False on its
        # lookups -- its by-aoa startup sweep is where the check runs, unless
        # the user declined it for the session, so its query path pays nothing
        # here, not even a config read; a PARAMETER,
        # not a field write, so AoA's policy cannot stick to the
        # connection-cached store other consumers share, review R7); second,
        # `auto_interpret_for_embedding` is read fresh INSIDE the shell (a
        # live per-context option -- never cached).
        # XOR-prefixed keys are skipped: their prefix is an XOR pseudo-theory,
        # not a locatable theory; EXPERIENCE keys also carry their own
        # interpretation and never need this step.  The name list makes this a
        # POINT FIX (the startup sweep passes none and roots on its context);
        # the current theory is NOT excluded -- the old exclusion starved the
        # very entities the running proof needs most (§8 context-root ruling).
        interpret = (self.enable_interpret_in_auto_embed
                     if interpret_in_auto_embed is None
                     else interpret_in_auto_embed)
        if interpret:
            excluded = set(await excluded_theory_names(self.connection))
            names: set[str] = set()
            seen_th: set[bytes] = set()
            for k in missing:
                if is_xor_prefixed_key(k):
                    continue
                th = destruct_key(k).theory
                if th in seen_th:
                    continue
                seen_th.add(th)
                name = await self.connection.callback("Theory_Hash.theory_name_of", th)
                if name is not None and name not in excluded:
                    names.add(name)
            if names:
                await update_interpretations(
                    self.connection, ask_user=False,
                    theory_names=sorted(names), include_context=False, ctxt=ctxt)
        # (2) Keys embeddable NOW: record present AND document_text_of != None -- every
        # EXPERIENCE, plus entities whose theory is interpreted (including any just
        # interpreted in (1)).  This set embeds regardless of the gates (S1-a): they
        # are about spending LLM tokens to interpret, and these need no interpretation.
        # ONE read txn for the whole batch (get_many), not one per key: `missing` can be
        # 10^5 long on a library not yet embedded for this model, and we are on the
        # event loop.
        ready: 'list[key]' = [
            k for k, rec in zip(missing, Semantic_DB.get_many(missing))
            if rec is not None and document_text_of(rec) is not None]
        if not ready:                                    # C1: nothing embeddable
            if interpret:
                await self.connection.tracing(
                    f"[Semantic_Embedding] no semantic interpretations found for the missing entities, skipping")
            return []
        # Embed unconditionally.  This used to ask "N entities to embed, proceed?"
        # whenever N > 42, which made every ordinary lookup a prompt: answering No
        # returns [] without embedding, so the very next query finds the same missing
        # vectors and asks again -- permanently.  And the question was about the wrong
        # thing: this step spends EMBEDDING tokens on interpretations that already
        # exist, not LLM tokens (that is step (1), and it has its own confirmation
        # above).  The tracing line below reports the count.
        await self.connection.tracing(
            f"[Semantic_Embedding] embedding {len(ready)} of {len(missing)} missing entities into vectors")
        # No theory marking here (review R6): "fully embedded" may only be
        # asserted by a path that actually covered a WHOLE theory
        # (embed_all_entities_in_theories).  `missing` is just the keys this
        # query touched, so any mark from here was a false ledger -- worst on
        # the no-op policy-shell paths, which used to mark theories whose
        # entities were never interpreted nor embedded at all.
        # One at a time: searches that run together (AoA sends the queries of one call at
        # once) mostly miss the same entities.  The one that waited skips what the other
        # has stored, and reports every key, so that its search scans again.
        async with _auto_embed_lock:
            await self.embed_keys(ready)
        return ready

    async def _experience_hits(self, term_patterns: 'list[str]', ctxt: Any,
                               category: ExperienceCategory,
                               ) -> 'dict[universal_key, float]':
        """Available experience memories of ``category`` → hit_rate.

        A formalization experience an agent wrote is global (no constituents): the
        candidates are the ``_GLOBAL`` bucket's experiences of that category, each
        with hit_rate 1.0, and nothing is asked of Isabelle for them
        (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.3).

        A proof experience an agent wrote (Python-driven availability, §3):
        available iff every theory in its constituent list is loaded.  We get the
        loaded theory hashes from ML (Context.loaded_theory_hashes), take the
        inverted-index candidates that mention any loaded theory, then keep those
        whose FULL constituent set is loaded.  hit_rate is the fraction of query
        ``term_patterns`` matched (ML Context.experiences, relaxed bidirectional
        subterm; only >0 returned).  With no term_patterns every available
        experience gets 1.0 (pure semantic ranking; the boost is disabled
        downstream).

        Either category adds the experiences declared in ``ctxt``
        (``declared_experiences``; ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §6.1):
        a formalization one with hit_rate 1.0, a proof one through the same
        Context.experiences call."""
        from .experience_index import Experience_Index
        from .experience_store import declared_experiences
        conn = self.connection
        if category == "formalization":
            keys = sorted(Experience_Index.candidates(set()))
            hits = {uk: 1.0 for uk, rec in zip(keys, Semantic_DB.get_many(keys))
                    if rec is not None and experience_category_of(rec) == category}
            if conn is not None:
                hits |= dict.fromkeys(await declared_experiences(conn, ctxt, category), 1.0)
            return hits
        if conn is None:
            return {}
        raw = await conn.callback("Context.loaded_theory_hashes", ctxt)
        loaded = {bytes(h) for h in raw}
        available: list[tuple[universal_key, list[str]]] = []
        for uk in Experience_Index.candidates(loaded):
            rec = Semantic_DB[uk]
            if (rec is None or rec.theory_constituents is None
                    or experience_category_of(rec) != category):
                continue
            if all(h in loaded for _, h in rec.theory_constituents):
                available.append((uk, rec.goal_patterns or []))
        available += [(uk, rec.goal_patterns or [])
                      for uk, rec in (await declared_experiences(conn, ctxt, category)).items()]
        if not available:
            return {}
        if not term_patterns:
            return {uk: 1.0 for uk, _ in available}
        hit_raw = await conn.callback(
            "Context.experiences", (ctxt, (term_patterns, available)))
        return {bytes(uk): float(hr) for uk, hr in hit_raw}

    async def lookup(
        self,
        query: np.ndarray | str,
        k: int,
        kinds: list[EntityKind],
        domain: 'Semantic_Vector_Store.Domain' = ContextAll,
        term_patterns: list[str] = [],
        type_patterns: list[str] = [],
        theories_include: list[str] = [],
        name_contains: list[str] = [],
        target_type: str = "",
        ctxt: Any = None,
        interpret_in_auto_embed: 'bool | None' = None,
        experience_category: 'ExperienceCategory | None' = None,
    ) -> tuple[list[tuple[float, 'SemanticRecord']], list[str], int]:
        """Search the k closest entities to query, filtered by kinds and domain.
        Returns (results, warnings, total) where results are (score, record)
        pairs, best first: the score is the similarity, the order is the
        reranker's when there is one. Warnings include notices about undeclared
        free variables in term patterns, and total is the number of entities
        matching the filters (the full candidate pool before the top-k cut).
        Domain controls the search scope:
          ContextAll (default): all context entities of the given kinds
          ContextExtended(extra): context entities + additional keys
          Restricted(keys): only the given keys, filtered by kinds
        Pattern/theory filters (empty = no restriction):
          term_patterns: Isabelle term pattern strings (structural subterm matching)
          type_patterns: Isabelle type pattern strings (type matching)
          target_type: induction/case-split rule target type (silently ignored
            for other kinds; bidirectional Sign.typ_instance, wildcards allowed)
          theories_include: case-insensitive substrings matched against each
            entity's fully-qualified theory name (any match keeps it)
        The kind EXPERIENCE returns the experiences of ``experience_category``,
        the host's; with None it returns none.
        """
        warnings: list[str] = []
        if not kinds:
            return [], warnings, 0
        # candidate_names: uk → full name (for synthesizing placeholder records)
        candidate_names: dict[universal_key, str] = {}
        # is_local_map: uk → proof-context-local? Drives the no-embedding default
        # score below. Theorems get it from the ML callback (via entities_of);
        # ContextExtended.extra records carry their own; everything else non-local.
        is_local_map: dict[universal_key, bool] = {}
        if domain is Semantic_Vector_Store.ContextAll:
            if self.connection is None:
                return [], warnings, 0
            from Isabelle_RPC_Host.context import entities_of
            entries, warnings = await entities_of(self.connection, kinds,
                                     theories_not_include=await excluded_theory_names(self.connection),
                                     term_patterns=term_patterns,
                                     type_patterns=type_patterns,
                                     theories_include=theories_include,
                                     name_contains=name_contains,
                                     target_type=target_type,
                                     ctxt=ctxt)
            candidates = [uk for uk, _, _ in entries]
            for uk, name, is_local in entries:
                candidate_names[uk] = name
                is_local_map[uk] = is_local
        elif isinstance(domain, Semantic_Vector_Store.ContextExtended):
            if self.connection is None:
                return [], warnings, 0
            from Isabelle_RPC_Host.context import entities_of
            entries, warnings = await entities_of(self.connection, kinds,
                                     theories_not_include=await excluded_theory_names(self.connection),
                                     term_patterns=term_patterns,
                                     type_patterns=type_patterns,
                                     theories_include=theories_include,
                                     name_contains=name_contains,
                                     target_type=target_type,
                                     ctxt=ctxt)
            candidates = [uk for uk, _, _ in entries]
            for uk, name, is_local in entries:
                candidate_names[uk] = name
                is_local_map[uk] = is_local
            seen = set(candidates)
            kind_set = set(kinds)
            for rec in domain.extra:
                ek = rec.key
                if ek in seen or destruct_key(ek).kind not in kind_set:
                    continue
                # Honor the query-aware cross-kind dedup (decision 8): entities_of has
                # already suppressed the Theorem(0x02) sibling of every rule member it
                # surfaced as a rule.  If this extra is that suppressed Theorem face
                # (its rule sibling is already present), do NOT re-add it as a theorem —
                # otherwise the member would surface twice (rule face + theorem face).
                if (len(ek) == 32 and ek[16] == int(EntityKind.THEOREM)
                        and any(ek[:16] + bytes([t]) + ek[17:] in seen
                                for t in RULE_ONLY_TAG_BYTES)):
                    continue
                candidates.append(ek)
                seen.add(ek)
                candidate_names[ek] = rec.name
                is_local_map[ek] = rec.is_local
        elif isinstance(domain, Semantic_Vector_Store.Restricted):
            # NB: this branch does NOT populate `candidate_names`, so results
            # here display the DB-stored name (no live `coll(i)` override, and no
            # drop of a stale dynamic-collection member). That is safe only
            # because the Restricted domain is never constructed on the AoA query
            # path (model.py builds only ContextAll / ContextExtended), so
            # dynamic-collection-member uks cannot reach here. If a caller ever
            # routes member uks through Restricted, populate `candidate_names`
            # from a live ML enumeration here, mirroring the Context* branches.
            kind_set = set(kinds)
            candidates = [dk for dk in domain.keys if destruct_key(dk).kind in kind_set]
        else:
            raise TypeError(f"Unknown domain type: {type(domain)}")
        # The link layer (LINK_LAYER_PLAN.md §4.2), over the domains that enumerate
        # the retrieval closure: the listing hides every template any link of a
        # candidate key names (B6); a candidate with a link and no record of its
        # own is shown by its display record and ranked by its derived vector.
        from .links import NO_LINKS, retrieval_closure
        closure = (retrieval_closure(self.connection)
                   if not isinstance(domain, Semantic_Vector_Store.Restricted) else NO_LINKS)
        listing = await closure.listing(candidates)
        candidates = listing.candidates
        linked: dict[universal_key, SemanticRecord] = {}
        with_link = [uk for uk in candidates if listing.link_of(uk) is not None]
        if with_link:
            for uk, own in zip(with_link, Semantic_DB.contains(with_link)):
                if not own:
                    linked[uk] = listing.record(uk, candidate_names[uk])  # type: ignore[assignment]
        # Experience-memory track: availability + hit_rate (Python-driven, §3/§5).
        # Only when EXPERIENCE is among the requested kinds and the query is a
        # string (experiences are ranked by their own embedded query).
        exp_hit: dict[universal_key, float] = {}
        if (EntityKind.EXPERIENCE in kinds and experience_category is not None
                and self.connection is not None and isinstance(query, str)):
            exp_hit = await self._experience_hits(term_patterns, ctxt, experience_category)
        if not candidates and not exp_hit:
            return [], warnings, 0
        total = len(candidates) + len(exp_hit)

        def _resolve(uk: universal_key) -> SemanticRecord | None:
            """Look up SemanticRecord, falling back to a placeholder if name is
            known.  apply_live_name (module level) is UNCONDITIONAL here: every
            record was surfaced by this query's own live enumeration, whose
            name is the handle the agent will cite back (§2.1's table)."""
            name = candidate_names.get(uk)
            rec = listing.record(uk, name)
            if rec is not None:
                return apply_live_name(rec, name)
            if name is not None:
                return SemanticRecord(EntityKind(uk[16]), name, None, None)
            return None

        def _default_score(uk: universal_key) -> float:
            """Fallback score for an entity with no embedding vector (no
            interpretation): provider-supplied, higher for proof-context-local
            entities. Replaces the old hardcoded 0.0; values are model-dependent."""
            prov = self.emb_provider
            return (prov.default_local_score if is_local_map.get(uk, False)
                    else prov.default_score)

        # Save original query string for potential reranking (topk embeds it)
        query_str = query if isinstance(query, str) else None
        reranker = (await self._get_reranker(ctxt)) if query_str else None
        fetch_k = reranker.candidates(k) if reranker else k
        # Stage-1: entity track (embedded with the {kinds} task) merged with the
        # experience track (embedded with the experience task). EXPERIENCE never
        # reaches entities_of (no per-kind callback), so `candidates` is entity-only.
        entity_kinds = [kk for kk in kinds if kk != EntityKind.EXPERIENCE]
        top: list[tuple[universal_key, float]] = []
        stored = [uk for uk in candidates if uk not in linked]
        derived = {uk: t for uk, rec in linked.items()
                   if (t := document_text_of(rec)) is not None}
        entity_query = query
        if derived:
            # one query vector for the store's scan and the derived vectors
            entity_query = await self.query_vector(query, kinds_phrase=render_kinds(entity_kinds))
            top = await self._derived_topk(closure, entity_query, derived, fetch_k)
        if stored:
            top = top + await self.topk(entity_query, stored, fetch_k,
                                        kinds_phrase=render_kinds(entity_kinds),
                                        ctxt=ctxt,
                                        interpret_in_auto_embed=interpret_in_auto_embed)
        if exp_hit and query_str is not None and experience_category is not None:
            from . import embedding_config as _ecfg
            exp_qvec = (await self.emb_provider.embed(
                [query_str], role="query",
                task_override=_ecfg.experience_task_description(experience_category))).vectors[0]
            top = top + await self.topk(exp_qvec, list(exp_hit.keys()), fetch_k,
                                        ctxt=ctxt,
                                        interpret_in_auto_embed=interpret_in_auto_embed)
        # Stage-1 relevance boost (§6): a convex pull of the cosine toward 1 by
        # hit_rate, applied uniformly (entities default hit_rate 1). Disabled when
        # the query has <= 1 term pattern (every survivor then has hit_rate 1, so
        # the boost is a uniform monotone shift that cannot reorder). ONLY Stage 1:
        # the reranker's order is never touched. Merge-sort the two tracks by
        # (boosted) score and keep fetch_k.
        if len(term_patterns) > 1:
            _BETA = 0.25
            top = [(uk, s + (1.0 - s) * _BETA * exp_hit.get(uk, 1.0)) for uk, s in top]
        top.sort(key=lambda x: x[1], reverse=True)
        top = top[:fetch_k]
        # No-embedding entities, at the provider's default score by locality. Bounded
        # resolve: each tier is tied at one default value, so the first k of each in
        # candidate order suffice for top-k.
        top_scores = dict(top)
        unembedded: list[tuple[float, SemanticRecord]] = []
        local_quota = nonlocal_quota = k
        for uk in candidates:
            if local_quota <= 0 and nonlocal_quota <= 0:
                break
            if uk in top_scores:
                continue
            is_loc = is_local_map.get(uk, False)
            if is_loc and local_quota <= 0:
                continue
            if not is_loc and nonlocal_quota <= 0:
                continue
            rec = _resolve(uk)
            if rec is None:
                continue
            unembedded.append((_default_score(uk), rec))
            if is_loc:
                local_quota -= 1
            else:
                nonlocal_quota -= 1
        unembedded.sort(key=lambda x: x[0], reverse=True)
        # Rerank if configured and query was a string
        if reranker is not None and query_str is not None and len(top) > 1:
            doc_entries: list[tuple[universal_key, SemanticRecord, str]] = []
            for uk, _score in top:
                rec = listing.record(uk, candidate_names.get(uk))
                if rec is not None:
                    # The reranker reads the SAME canonical document that was embedded
                    # (document_text_of), per kind -- not a third, divergent text (D1).
                    doc_text = document_text_of(rec)
                    if doc_text:
                        doc_entries.append(
                            (uk, apply_live_name(rec, candidate_names.get(uk)),
                             doc_text))
            if doc_entries:
                try:
                    # One request ranks both tracks, so the phrase names the
                    # experiences beside the kinds when there are any.
                    order = await reranker.rerank(
                        query_str, [e[2] for e in doc_entries], min(k, len(doc_entries)),
                        render_kinds(kinds if exp_hit else entity_kinds))
                    # The reranker decides the order only; the score stays the similarity.
                    reranked: list[tuple[float, SemanticRecord]] = [
                        (top_scores[doc_entries[i][0]], doc_entries[i][1]) for i in order]
                    # Fill the free places with candidates that had no reranking text
                    reranked_keys = {doc_entries[i][0] for i in order}
                    for uk, score in top:
                        if len(reranked) >= k:
                            break
                        if uk not in reranked_keys and (rec := _resolve(uk)) is not None:
                            reranked.append((score, rec))
                    return (reranked + unembedded)[:k], warnings, total
                except Exception as e:
                    # Report to Isabelle, not just to the host log file. The fallback
                    # is silent by design -- results still come back, ranked by the
                    # embedding scores alone -- so without this the user sees only
                    # quietly worse retrieval and no reason for it.
                    told = reranker.failure_message(e)
                    if told is not None:
                        msg = ("[Semantic_Embedding] Reranker failed, falling back to "
                               "embedding scores: " + told)
                        _logger_of(self.connection, "semantics").warning("%s", msg)
                        if self.connection is not None:
                            await self.connection.warning(msg)
        # Non-reranker path: merge embedded entities (real KNN score) with
        # no-embedding entities (provider default score by locality), then sort by
        # final score and take top-k ("全量按最终分重排"). Embedded entities keep their
        # real score — the default only replaces the old 0.0 fallback, never floors a
        # real score.
        scored: list[tuple[float, SemanticRecord]] = []
        for uk, score in top:                       # embedded: real KNN scores (≤ k)
            rec = _resolve(uk)
            if rec is not None:
                scored.append((score, rec))
        scored += unembedded
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:k], warnings, total

    async def _derived_topk(self, closure: Any, query: np.ndarray,
                            texts: dict[universal_key, str],
                            k: int) -> list[tuple[universal_key, float]]:
        """The k best linked candidates by their derived vectors (``texts``: each
        one's composed document text), scored by the kernel ``topk`` uses."""
        keys = list(texts)
        rows = await closure.derived_vectors(self.emb_provider, [texts[uk] for uk in keys])
        idx, cos = top_k_q15_rows(rows, encode_q15(query), self.dimension, k)
        return [(keys[int(i)], float(c)) for i, c in zip(idx, cos)]

    async def embed_records(self, items: 'list[tuple[universal_key, SemanticRecord]]',
                            *, force: bool = False) -> int:
        """THE single choke point that turns records into stored vectors, using this
        store's bound (model, provider).  Text comes only from ``document_text_of`` --
        the one authority, dispatched on kind -- so every write path shares one
        convention.  Records with no embeddable text (interpretation missing, or a
        proof experience with no goal_patterns) are skipped.  With ``force=False`` skips keys
        already present in this store.  Returns tokens consumed.

        Works on in-memory records (no DB round-trip needed), which is what lets
        write_memory embed with the very text a later re-embed reconstructs -- byte
        identical by construction.  connection is optional (offline embed passes None);
        only the tracing line uses it, guarded."""
        if not force:
            keys = [k for k, _ in items]
            exist = self.contains(keys)
            items = [it for it, ex in zip(items, exist) if not ex]
        kv = [(k, t) for k, rec in items if (t := document_text_of(rec)) is not None]
        if not kv:
            return 0
        if self.connection is not None and not _embed_tracing_gated.get():
            await self.connection.tracing(
                f"[Semantic_Embedding] embedding {len(kv)} records ({sum(len(t) for _, t in kv)} chars)")
        return await self.embed(kv)

    async def embed_keys(self, keys: list[universal_key], *, force: bool = False) -> int:
        """Convenience over :meth:`embed_records`: fetch each key's record from
        Semantic_DB, then delegate.  Callers that already hold the records should call
        embed_records directly (this re-reads them).  Returns tokens consumed.

        The vector-store ``contains`` filter runs FIRST (one read txn on this store), so
        only the not-yet-embedded keys cost a Semantic_DB read (one read txn + msgpack
        decode each).  On a mostly-embedded theory that is the difference between one
        txn and N."""
        if not force:
            exist = self.contains(keys)
            keys = [k for k, ex in zip(keys, exist) if not ex]
        items = [(k, rec) for k, rec in zip(keys, Semantic_DB.get_many(keys))
                 if rec is not None]
        # force=True: `keys` is already exactly the set to write, so don't re-check.
        return await self.embed_records(items, force=True)

    async def embed_entities(self, keys: list[universal_key]) -> None:
        """Embed the given entity keys, skipping those already embedded."""
        await self.embed_keys(keys, force=False)

    async def put_experience(self, key: universal_key, rec: 'SemanticRecord') -> None:
        """Create/overwrite an experience across all three of its stores (record +
        this model's vector + availability index), embed-first.  Ergonomic entry to
        ``experience_store.put_experience``; the tri-store transaction lives there."""
        from .experience_store import put_experience
        await put_experience(self, key, rec)

    def delete_experience(self, key: universal_key) -> None:
        """Remove an experience from every store (record + vectors in ALL models +
        index).  Ergonomic entry to ``experience_store.delete_experience``; ``self`` is
        just the handle -- deletion is model-global (see Del1)."""
        from .experience_store import delete_experience
        delete_experience(key)

    async def embed_all_entities_in_theories(self, theories: list[str | universal_key],
                                              *, force: bool = False) -> None:
        """Embed semantic interpretations into vectors for the given theories.

        For each theory, collects all entity keys, embeds missing ones,
        and marks the theory as fully embedded.

        Args:
            theories: Long theory names (str) or universal keys to embed.
            force: If True, re-visit theories already marked as fully embedded.

        Raises:
            RuntimeError: If no active connection is available.
            ValueError: If a universal key is not found in the active Isabelle runtime.
        """
        if self.connection is None:
            raise RuntimeError("embed_all_entities_in_theories requires an active connection")
        from Isabelle_RPC_Host.context import entities_of

        for thy in theories:
            if isinstance(thy, str):
                thy_name = thy
                try:
                    thy_key = await universal_key_of(self.connection, EntityKind.THEORY, thy)
                except UndefinedEntity:
                    await self.connection.warning(
                        f"[Semantic_Embedding] skipping unknown theory {thy!r}")
                    continue
            else:
                thy_key = bytes(thy)
                thy_name = await self.connection.callback("Theory_Hash.theory_name_of", thy_key)
                if thy_name is None:
                    raise ValueError(
                        f"Theory key {thy_key.hex()} not found in the active Isabelle runtime; "
                        f"the theory may not be loaded")
            stamp = await self._thy_stamp(thy_key) if is_WIP(thy_key) else None
            if not force and self.is_thy_embedded(thy_key, stamp):
                continue
            entries, _warnings = await entities_of(self.connection, EntityKind.ALL, # type: ignore
                               theory=thy_name, the_theory_only=True)
            keys = [k for k, _, _ in entries]
            await self.embed_keys(keys, force=force)
            # A WIP theory whose stamp could not be resolved stays unmarked
            # (mark_thy_embedded ignores it): re-swept next time, never
            # falsely skipped.
            self.mark_thy_embedded(thy_key, stamp=stamp)


def _collect_embed_candidates(kinds: 'set | None' = None, *,
                              include_system: bool = True) -> 'list[bytes]':
    """The key of every interpreted record.  Keys only: ``complete_vector_store``
    fetches the records of the keys it will embed.

    WIP records are INCLUDED, exactly like persistent ones. Every other path in the
    pipeline already treats them alike -- Semantic_DB[k] = rec and put_experience write
    them with no WIP guard, _auto_embed embeds them with no WIP guard, and the migration
    purge deletes their vectors with no WIP guard -- so this function skipping them made
    it the one outlier, and an actively harmful one: the purge would delete a WIP
    experience's vector that the re-embed then refused to rewrite (93 of 181 experiences
    on the cluster). Symmetry here is what makes purge-then-re-embed correct BY
    CONSTRUCTION.
    Dropping WIP vectors is still available, but only as an EXPLICIT act
    (clean_wip / clean_all_wip_in_created_dbs), never as an implicit side effect of
    embedding. (mark_interpreted / mark_thy_embedded no longer skip WIP theories:
    since CHECK_OUTDATE_PLAN §3.4 they record the (process id, theory serial)
    pair for them -- an honest "this very loaded value was processed" -- instead
    of the `finished` promise only a content-addressed key can make.)

    The fetched records go to ``Semantic_Vector_Store.embed_records``, which derives the
    document text via ``document_text_of`` (the single authority, dispatched on kind).
    EXPERIENCE records are now INCLUDED: their framing document text is produced by the
    same lower-layer authority, so this offline tool re-embeds them under the identical
    convention as the AoA write path (the f63b0bb experience-exclusion stopgap is gone).
    Keys are yielded from the singleton env -- never a second lmdb.open of
    semantics.lmdb (see Semantic_DB.iter_interpreted_keys).

    ``kinds``: if given, restrict to these EntityKinds (e.g. {EXPERIENCE} for the §5
    experience-vector migration); default None = all kinds.
    ``include_system=False``: the records of the user layer alone."""
    return list(Semantic_DB.iter_interpreted_keys(kinds, include_system=include_system))


async def complete_vector_store(
        store: 'Semantic_Vector_Store',
        candidates: 'list[bytes]',
        *,
        force: bool,
        label: str,
        report,
        warn,
        confirm=None,
        verbose: bool = False,
) -> 'tuple[int, int, int]':
    """Make ``store`` complete w.r.t. ``candidates`` (keys of interpreted records):
    embed every candidate missing a vector (or all of them under ``force``), in
    batches of 256.  Only the records to embed are fetched from Semantic_DB, and
    only after the presence check -- so their text is no older than that check.

    THE shared completion routine behind both frontends: the CLI
    (`isabelle-semantics embed` / `collect --embed-models`, where report/warn print
    to stdout/stderr and ``confirm`` prompts) and the
    `Semantic_Embedding.embed_all_missing` RPC (run_semantic_interpretation's embed
    phase, where report/warn go to Isabelle via writeln/warning and there is no
    confirm).  The progress strings are the CLI's historical output, verbatim, so
    both frontends show identical lines.

    ``report``/``warn`` are async callables taking one string.  ``confirm``, when
    given, is an async ``(n, total, chars) -> bool``; a False return aborts (reported
    as "Aborted.").  Unless ``verbose``, the embed machinery's own tracing is
    suppressed for this call's dynamic extent (_embed_tracing_gated) -- at whole-DB
    scale those per-batch tracing lines would overflow editor_tracing_messages, and
    this routine's report lines carry the progress instead.

    Returns (n_embedded, n_unrenderable, total_tokens)."""
    token = _embed_tracing_gated.set(not verbose)
    try:
        if force:
            todo_keys = candidates
        else:
            present = store.contains(candidates)
            todo_keys = [k for k, p in zip(candidates, present) if not p]

        if len(todo_keys) == 0:
            await report(f"{label}: already complete ({len(candidates)} entities).")
            return (0, 0, 0)
        # embed_records SKIPS any record document_text_of cannot render (no
        # interpretation, or an unparseable experience expr). Say so out loud: a silent
        # skip after a purge would leave the record with no vector in any store and no
        # hint that it happened.  A record that does not decode is the same case.
        undecodable = object()
        chars, unrenderable, renderable = 0, [], []
        for k, rec in zip(todo_keys,
                          Semantic_DB.get_many(todo_keys, undecodable=undecodable)):
            if rec is None:      # deleted since the scan (as embed_keys, _auto_embed)
                continue
            t = None if rec is undecodable else document_text_of(rec)
            if t is None:
                unrenderable.append(k)
            else:
                chars += len(t)
                renderable.append((k, rec))
        todo, n = renderable, len(renderable)   # keep todo and n in step for the batching
        if unrenderable:
            await warn(f"{label}: WARNING -- {len(unrenderable)} record(s) have no embeddable "
                       f"document text and will be SKIPPED (they will have no vector): "
                       + ", ".join(k.hex()[:16] for k in unrenderable[:5])
                       + (" ..." if len(unrenderable) > 5 else ""))
        if n == 0:
            await report(f"{label}: nothing embeddable.")
            return (0, len(unrenderable), 0)
        await report(f"{label}: {n} of {len(candidates)} entities need vectors ({chars} chars).")

        if confirm is not None and not await confirm(n, len(candidates), chars):
            await report("Aborted.")
            return (0, len(unrenderable), 0)

        BATCH = 256
        total_tokens = 0
        for i in range(0, n, BATCH):
            # force=True: `todo` is already the exact set to (re)write, so let
            # embed_records skip its redundant contains() check. It derives each
            # record's text via document_text_of and skips any with no embeddable text.
            total_tokens += await store.embed_records(todo[i:i + BATCH], force=True)
            await report(f"  {label}: embedded {min(i + BATCH, n)}/{n}")
        await report(f"{label}: done ({n} embedded, {total_tokens} tokens).")
        return (n, len(unrenderable), total_tokens)
    finally:
        _embed_tracing_gated.reset(token)


_DEFAULT_EMBEDDING_DRIVER = "OpenAI_Embedding_Provider"
_DEFAULT_EMBEDDING_BASE_URL = "https://api.fireworks.ai/inference/v1"
_DEFAULT_EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-8B"


def _resolve_embedding_config_env() -> tuple[str, str, str]:
    """Resolve (driver, base_url, model) from env vars, falling back to defaults."""
    return (os.getenv("EMBEDDING_DRIVER", _DEFAULT_EMBEDDING_DRIVER),
            os.getenv("EMBEDDING_BASE_URL", _DEFAULT_EMBEDDING_BASE_URL),
            os.getenv("EMBEDDING_MODEL", _DEFAULT_EMBEDDING_MODEL))


def _settings_file_hint() -> str:
    """Step 3 of the setup message."""
    path = settings_file_path()
    if not path:
        # Neither the environment nor `isabelle getenv` could answer: no Isabelle on
        # PATH at all. Nothing true can be printed for the path, so tell the user how
        # to obtain it rather than inventing one.
        return ("  3. Add the line below to  etc/settings  inside the directory that\n"
                "     `isabelle getenv ISABELLE_HOME_USER` prints:\n\n"
                "         EMBEDDING_API_KEY=<your_key_here>\n\n"
                "     Then restart Isabelle.")
    return ("  3. Open your Isabelle settings file\n\n"
            f"         {path}\n\n"
            "     and add the following line\n\n"
            "         EMBEDDING_API_KEY=<your_key_here>\n\n"
            "     Then restart Isabelle.")


def _missing_api_key_message() -> str:
    return (
        "Semantic retrieval needs an embedding model to work, but no embedding\n"
        "service is configured. The system cannot continue.\n"
        "\n"
        "The author strongly recommends the hosted Qwen3-Embedding-8B service from\n"
        "Fireworks AI: it performs well in general, and it is very cheap. To set it up:\n"
        "\n"
        "  1. Open https://fireworks.ai, create an account, and top up some funds.\n"
        "     $5 is generally enough for half a year of use.\n"
        "\n"
        "  2. Go to https://app.fireworks.ai/settings/users/api-keys and create an API key.\n"
        "\n"
        + _settings_file_hint() + "\n"
        "\n"
        "To configure a different embedding provider, see\n"
        "https://github.com/xqyww123/Isabelle_Semantic_Embedding/blob/master/doc/"
        "embedding_provider.md")


class EmbeddingNotConfigured(RuntimeError):
    """No embedding service is configured: driver, base URL and model at their
    defaults and no API key (``_resolve_embedding_config``).  A RuntimeError, so a
    caller that does not tell it apart is unchanged; a write of an experience is
    stored without its embedding then (FORMALIZATION_EXPERIENCE_PLAN.md §4.4)."""


async def _resolve_embedding_config(
        connection: Connection | None, *, ctxt: Any = None,
        warn: bool = True) -> tuple[str, str, str, str | None]:
    """Resolve (driver, base_url, model, api_key), each by: ML config -> env -> default.

    Also the one place that can tell a user who has configured NOTHING from one who
    chose their endpoint deliberately, so it is where the missing-key check lives.
    `warn=False` leaves that case to the caller's own message (the interpretation
    run's startup check prints the hint once per run and never again; plan
    SEMANTIC_CHANGE_GATE_PLAN.md §5.6, D16) -- the exception is raised either way.

    The api_key has no ML config option on purpose -- config options are set from
    theory text, and secrets do not belong in .thy files -- so it comes from the
    environment only. The variables consulted, in order, are the resolved
    driver's API_KEY_ENV_VARS (var-major: the alternate variable only matters
    while the primary is unset, matching the hint copy).
    """
    driver, base_url, model = _resolve_embedding_config_env()
    if connection is not None:
        driver = (await connection.config_lookup("Semantic_Embedding.embedding_driver", ctxt)) or driver
        base_url = (await connection.config_lookup("Semantic_Embedding.embedding_base_url", ctxt)) or base_url
        model = (await connection.config_lookup("Semantic_Embedding.embedding_model", ctxt)) or model
    cls = resolve_embedding_driver_class(driver)
    key_vars = cls.API_KEY_ENV_VARS if cls is not None else ("EMBEDDING_API_KEY",)
    api_key: str | None = None
    for var in key_vars:
        # stripped: a stray blank or \r makes httpx refuse the header, printing the key
        api_key = os.getenv(var, "").strip() or None
        if api_key:
            break
    # Default configuration means the Fireworks endpoint, which cannot work without
    # a key -- so failing here is certain, not a guess, and failing NOW beats
    # failing after ~17 minutes of 401 retries with nothing to show for it.
    # Deliberately gated on the WHOLE triple being untouched: anyone pointing at a
    # local, unauthenticated embedding server (vLLM, Ollama, TEI) necessarily set
    # EMBEDDING_BASE_URL, so this check can never lock them out.
    if ((driver, base_url, model) == (_DEFAULT_EMBEDDING_DRIVER,
                                      _DEFAULT_EMBEDDING_BASE_URL,
                                      _DEFAULT_EMBEDDING_MODEL)
            and not api_key):
        msg = _missing_api_key_message()
        # Warn BEFORE raising, with the same text: the exception's own rendering
        # depends on who catches it (an ML Remote_Calling_Failure escapes it as a
        # single-line string literal with \n printed literally), whereas the
        # warning arrives readable. One of the two always gets through.
        if warn and connection is not None:
            await connection.warning(msg)
        raise EmbeddingNotConfigured(msg)
    return driver, base_url, model, api_key


_DEFAULT_RERANKER_BASE_URL = "https://api.fireworks.ai/inference/v1"


async def _resolve_reranker_config(connection: Connection | None,
                                   ctxt: Any = None) -> tuple[str, str] | None:
    """Resolve the reranker's (base_url, model), each by: ML config -> env -> default.
    None when no model is named: searches are then not reranked."""
    async def setting(name: str) -> str | None:
        value = (await connection.config_lookup(f"Semantic_Embedding.{name}", ctxt)
                 if connection is not None else None)
        return value or os.getenv(name.upper())

    model = await setting("reranker_model")
    if not model:
        return None
    return await setting("reranker_base_url") or _DEFAULT_RERANKER_BASE_URL, model


async def _conn_semantic_vector_store(self: Connection, embedding_model: str | None = None,
                                      *, ctxt: Any = None, warn: bool = True) -> Semantic_Vector_Store:
    """Get or create a store using the embedding configuration at ``ctxt``.

    With no ``embedding_model``, uses the fully resolved (driver, base_url, model)
    triple. When ``embedding_model`` is given, it overrides only the model while
    reusing the active driver + base_url.  ``warn`` is _resolve_embedding_config's.

    Different locations on one connection may select different providers for
    the same model. A model override alone never changes the endpoint.
    """
    driver, base_url, model, api_key = await _resolve_embedding_config(self, ctxt=ctxt, warn=warn)
    if embedding_model is not None:
        model = embedding_model
    # The disk store is per model. Cache clients by the configuration before
    # a driver normalizes its endpoint or translates the model to a wire id.
    key = (driver, base_url, model)
    stores = getattr(self, '_semantic_vector_stores', None)
    if stores is None:
        stores = {}
        self._semantic_vector_stores = stores  # type: ignore[attr-defined]
    if key not in stores:
        stores[key] = Semantic_Vector_Store(
            emb_provider=make_embedding_provider(driver, base_url, model, api_key),
            connection=self)
    return stores[key]

Connection.semantic_vector_store = _conn_semantic_vector_store  # type: ignore


# --- RPC wrappers ---

@isabelle_remote_procedure("Semantic_Store.query")
async def _query(arg: Any, connection: Connection) -> str | None:
    key, with_pretty = arg
    return Semantic_DB.query(bytes(key), bool(with_pretty))


@isabelle_remote_procedure("Semantic_Store.is_interpreted")
async def _is_interpreted(arg: Any, connection: Connection) -> bool:
    key, process_id, serial = bytes(arg[0]), arg[1], arg[2]
    return Semantic_DB.is_thy_interpreted(key, process_id, serial)


@isabelle_remote_procedure("Semantic_Store.mark_interpreted")
async def _mark_interpreted(arg: Any, connection: Connection) -> None:
    key, process_id, serial = bytes(arg[0]), arg[1], arg[2]
    Semantic_DB.mark_interpreted(key, process_id, serial)


@isabelle_remote_procedure("Semantic_Store.backfill_positions")
async def _backfill_positions(arg: Any, connection: Connection) -> tuple[int, int]:
    """archive/plans/ENTITY_POSITION_PLAN.md §8.3.  The theory name rides along only so a failure
    here can say which theory it was working on; ML owns the per-theory report."""
    theory_longname, entries = arg
    try:
        return Semantic_DB.backfill_positions(
            [(bytes(uk), tuple(pos) if pos is not None else None)
             for uk, pos in entries])
    except Exception as e:
        raise RuntimeError(f"backfill_positions failed for {theory_longname}: {e}") from e


@isabelle_remote_procedure("Semantic_Store.clean_wip")
async def _clean_wip(arg: Any, connection: Connection) -> int:
    return clean_wip()


@isabelle_remote_procedure("Semantic_Store.contains")
async def _contains(arg: Any, connection: Connection) -> list[bool]:
    keys = [bytes(k) for k in arg]
    return Semantic_DB.contains(keys)


@isabelle_remote_procedure("Semantic_Embedding.embed_all_missing")
async def _embed_all_missing(arg: Any, connection: Connection) -> None:
    """Embed the records of the USER layer that have no vector, for the connection's
    configured embedding model: the embed phase of run_semantic_interpretation
    (Tools/interpret_command.ML).  Not the system DB's records: it ships the AFP's
    without vectors, over a million, which a query computes when it needs them, and the
    purge of a data update deletes exactly those
    (ai-artifacts/AFP_VECTORS_PACKAGE_PLAN.md §3.5).
    Reporting goes through writeln, not tracing -- the same editor_tracing_messages
    rationale as interpretation progress (Tools/semantic_store.ML)."""
    # Function-local on purpose: semantic_interpretation imports from this module at
    # module level, so a top-level import here would be a hard import cycle.
    from .semantic_interpretation import USER_ERROR_MARKER
    try:
        store = await connection.semantic_vector_store()
    except (RuntimeError, ValueError, ImportError) as e:
        # All three are curated user-config messages (unconfigured provider,
        # version-less base_url, unknown driver): mark them so ML renders the one
        # actionable line without the traceback (Semantic_Store.extract_user_error).
        raise RuntimeError(USER_ERROR_MARKER + str(e)) from e
    candidates = _collect_embed_candidates(include_system=False)
    verbose = bool(await connection.config_lookup("Semantic_Store_verbose"))

    async def report(msg: str) -> None:
        await connection.writeln("[Semantic_Embedding] " + msg)

    async def warn(msg: str) -> None:
        await connection.warning("[Semantic_Embedding] " + msg)

    # label = the canonical model name (store.model_name), NOT emb_provider.model:
    # the OpenAI driver overwrites .model with the per-domain API wire id, which
    # would break line-for-line parity with the CLI's output.
    await complete_vector_store(
        store, candidates, force=False, label=store.model_name,
        report=report, warn=warn, verbose=verbose)
    return None


@isabelle_remote_procedure("Semantic_Embedding.query_knn")
async def _query_knn(arg: Any, connection: Connection) -> tuple[
        list[tuple[float, tuple[int, str]]], list[str]]:
    (query_str, k, kind_ints, domain_raw,
     term_patterns, type_patterns, theories_include, name_contains,
     target_type) = arg
    kinds = [EntityKind(ki) for ki in kind_ints]
    # Decode domain tagged union: (tag, payload)
    domain_tag, domain_payload = domain_raw
    if domain_tag == 0:
        domain: Semantic_Vector_Store.Domain = Semantic_Vector_Store.ContextAll
    elif domain_tag == 1:
        # Wire-supplied extras carry (key, name); they are not known to be local.
        domain = Semantic_Vector_Store.ContextExtended(
            [Semantic_Vector_Store.ExtraKey(key=bytes(k_), name=name, is_local=False)
             for k_, name in domain_payload])
    elif domain_tag == 2:
        domain = Semantic_Vector_Store.Restricted([bytes(uk) for uk in domain_payload])
    else:
        raise ValueError(f"Unknown domain tag: {domain_tag}")
    store = await connection.semantic_vector_store()  # type: ignore
    results, warnings, _total = await store.lookup(query_str, k, kinds, domain,
        term_patterns=list(term_patterns),
        type_patterns=list(type_patterns),
        theories_include=list(theories_include),
        name_contains=list(name_contains),
        target_type=str(target_type))
    return ([(score, (int(rec.kind), rec.name)) for score, rec in results],
            list(warnings))


@isabelle_remote_procedure("Semantic_Embedding.embed_all_entities_in_theories")
async def _embed_all_entities_in_theories(arg: Any, connection: Connection) -> None:
    theory_names, model_name, force = arg
    store = await connection.semantic_vector_store(model_name or None)  # type: ignore
    await store.embed_all_entities_in_theories(theory_names, force=force)


@isabelle_remote_procedure("Semantic_Embedding.embed_entities")
async def _embed_entities(arg: Any, connection: Connection) -> None:
    keys = [bytes(k) for k in arg]
    store = await connection.semantic_vector_store()  # type: ignore
    await store.embed_entities(keys)


@isabelle_remote_procedure("Semantic_Embedding.contains")
async def _embedding_contains(arg: Any, connection: Connection) -> list[bool]:
    keys = [bytes(k) for k in arg]
    store = await connection.semantic_vector_store()  # type: ignore
    return store.contains(keys)


@isabelle_remote_procedure("Semantic_Embedding.is_thy_embedded")
async def _is_thy_embedded_rpc(arg: Any, connection: Connection) -> bool:
    theory_name, model_name = arg
    store = await connection.semantic_vector_store(model_name)  # type: ignore
    try:
        thy_key = await universal_key_of(connection, EntityKind.THEORY, theory_name)
    except UndefinedEntity:
        return False
    stamp = await store._thy_stamp(thy_key) if is_WIP(thy_key) else None
    return store.is_thy_embedded(thy_key, stamp)


@isabelle_remote_procedure("Vector_Arith.library_path")
async def _vector_library_path_rpc(arg: Any, connection: Connection) -> str:
    """Tell Isabelle/ML where libisabelle_vector.so is.

    Tools/simd_vector.ML dlopens the same object, and a wheel install puts it under
    site-packages, which no path hard-coded in a theory can find. Answering here
    also guarantees ML and Python load the same file: library_path() reports the
    library only after loading it and checking it exports the kernel.

    It lives in this module rather than in _vecarith so that the numeric core stays
    importable without Isabelle_RPC_Host -- the migration script depends on that.
    """
    return _vector_library_path()
