"""Experience-memory write/delete as one transaction across the three stores an
experience lives in: its record (``Semantic_DB``), its per-model vectors
(``Semantic_Vector_Store``), and the availability inverted index
(``Experience_Index``).

An experience is ONE logical entity spread over these three.  Keeping the ordering
(embed-first) and the multi-store fan-out here -- not inlined in AoA's write_memory
handler -- is what the layering refactor buys.  ``put_experience`` and
``delete_experience`` need no connection: embedding uses the store's bound (model,
provider); the two indexes are process-wide singletons.  Text is produced only by
``document_text_of`` (via ``embed_records``), so write and any later re-embed are
byte-identical by construction.

``write_experience`` is the one entry point by which a host's tool writes an
experience of either category (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §4).

See ``Isa-Mini/AoA/docs/EXPERIENCE_MEMORY.md``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from Isabelle_RPC_Host.universal_key import EntityKind

from .semantics import (Semantic_DB, SemanticRecord, ExperienceCategory, experience_category_of,
                        EmbeddingNotConfigured)
from .semantic_embedding import EmbeddingServiceFailed, invalidate_vectors
from .experience_index import Experience_Index
from .document_text import document_text_of

if TYPE_CHECKING:
    from collections.abc import Callable
    from Isabelle_RPC_Host import Connection
    from Isabelle_RPC_Host.universal_key import universal_key
    from .semantics import Semantic_Vector_Store


async def put_experience(store: 'Semantic_Vector_Store | None', key: 'universal_key',
                         rec: 'SemanticRecord') -> None:
    """Create or overwrite the experience ``rec`` under ``key``.

    RECORD, then INDEX, then EMBED (ordering rule 2).  The fallible/remote step
    goes LAST, so that when it fails everything durable is already in place.

    Embed-first, which this used to do, is now self-defeating: ``Semantic_DB``'s
    setter tombstones the key's vectors, so a vector written first would be
    tombstoned by the record write one line later.  And record-first is not
    merely forced, it is better:

    - a record+index entry with no vector is NOT the "silent, unretrievable
      orphan" this docstring used to claim.  The experience retrieval domain is
      Experience_Index-driven -- ``lookup`` runs ``topk`` over the keys the index
      returned, not over the keys the vector store holds -- so a vector-less key
      still enters the domain, is reported missing, and ``_auto_embed`` rebuilds
      it from the record (its EXPERIENCE pass ignores the interpretation gates).
    - ``delete_experience`` below already states the priority: the record holds
      the whole experience and nothing can rebuild it; the index and the vectors
      are derived.  Under a provider outage, embed-first DISCARDS agent-authored
      content that cannot be regenerated; record-first keeps it and fills the
      vector in later.
    - the index must precede the embed for the same reason it follows the
      record: ``_experience_hits`` is index-driven, so a failure before the index
      write would make the experience permanently invisible.

    Embeds into the ACTIVE model's store only; other models backfill lazily.
    Text comes from ``document_text_of`` inside ``embed_records``, i.e.
    reconstructed from ``rec`` itself.

    The embedding service failing after its retries (``EmbeddingServiceFailed``)
    is absorbed: the record and the index are written, and the next search embeds
    the experience (``_auto_embed``).  Every other exception of the embed escapes.
    With no ``store`` (no embedding service is configured) the embed is skipped
    the same way.

    Overwriting a record under ``key`` keeps its ``migrated_from``: the key is
    computed from the content, so it is the same experience, and cutting the
    chain would let its older records be listed again (``delete_experience``).

    Raises ValueError when ``rec`` has no embeddable document text (no
    interpretation, or a proof experience with no ``goal_patterns``).  Kept from
    the embed-first design, and still right under the new order: a record that
    can NEVER be embedded is a different case from one whose embedding is merely
    pending, and should still be refused.  (Do NOT test embed_records' return
    value instead: that is a token count, and a provider may legitimately report
    0.)"""
    if document_text_of(rec) is None:
        raise ValueError(
            f"refusing to store experience {rec.name!r}: it has no embeddable document "
            f"text (no interpretation, or a proof experience with no goal_patterns)")
    old = Semantic_DB[key]
    if old is not None and rec.migrated_from is None:
        rec = rec._replace(migrated_from=old.migrated_from)
    Semantic_DB[key] = rec
    Experience_Index.add(key, [h for _, h in (rec.theory_constituents or [])])
    if store is None:
        return
    try:
        await store.embed_records([(key, rec)], force=True)
    except EmbeddingServiceFailed:
        pass


def delete_experience(key: 'universal_key') -> None:
    """Remove the experience ``key`` and every older record of it -- the records its
    ``migrated_from`` chain names -- from every store (the owner, 2026-12-15).  A
    cross-version move keeps the old record and lists only its later copy; removing
    the copy alone would let the old record be listed again and copied anew by the
    next migrating collect, undoing the removal.

    The oldest record goes first and ``key`` last, so a removal stopped halfway is
    finished by calling this again on ``key``."""
    for uk in reversed(migrated_from_chain(key, Semantic_DB.__getitem__)):
        _delete_one(uk)


def migrated_from_chain(key: 'universal_key',
                        get: 'Callable[[universal_key], SemanticRecord | None]',
                        ) -> 'list[universal_key]':
    """``key`` and the older records its ``migrated_from`` chain names, newest
    first, as far as ``get`` (a record or None) finds them."""
    chain = [key]
    rec = get(key)
    while rec is not None and rec.migrated_from is not None and rec.migrated_from not in chain:
        older = rec.migrated_from
        rec = get(older)
        if rec is not None:
            chain.append(older)
    return chain


def _delete_one(key: 'universal_key') -> None:
    """Remove the one record ``key`` from EVERY store: its record, its vector in each
    model's ``vector_*.lmdb``, and its availability-index entry.

    Vectors are purged from all models (not just the active one): experience keys are
    content-addressed, so an overwrite with changed content mints a NEW key and the
    old key's vectors would otherwise linger as orphans in inactive models.  Deletion
    is cheap and dimension-agnostic, so purging everywhere is both easy and correct --
    the deliberate counterpart to ``put_experience`` embedding into one model only.

    ORDER MATTERS, and it is the exact dual of put_experience's embed-first: the
    authoritative record dies LAST.  The record holds the whole experience (patterns,
    description, the how-to-prove payload) and nothing can rebuild it; the index and the
    vectors are derived (Experience_Index.rebuild / a re-embed restore them).  So we
    stop advertising it, then drop the derived caches, and only then delete the content.
    Any failure partway -- an unopenable vector store, a killed process -- then leaves at
    worst an un-indexed, un-embedded record: recoverable, and the delete is idempotently
    retryable.  Deleting the record first (as the old inline _delete_uk did) would
    destroy agent-authored content forever if the vector loop raised."""
    old = Semantic_DB[key]
    consts = old.theory_constituents if old is not None else None
    # 1. stop advertising it (derived: rebuildable from the records)
    if consts:
        Experience_Index.remove(key, [h for _, h in consts])
    else:
        Experience_Index.remove_scanning(key)
    # 2. drop the derived vectors, in every model's store.  Through the one
    #    invalidation helper (this loop is where its single-key form came from),
    #    so this key gets a vector TOMBSTONE rather than a real deletion: a
    #    deleted user vector would let the system layer's copy show through for a
    #    record that no longer exists.
    invalidate_vectors([key])
    # 3. the authoritative content dies last
    Semantic_DB.delete(key)


# --- declared experiences (ai-artifacts/DECLARED_EXPERIENCE_PLAN.md §5.2) ---

# For the host process: the digest of a context's declared experiences of a
# category -> their keys.  Never invalidated: the digest is over the very keys it
# names.  Bounded; a dropped entry costs one more Experience.declared_keys.
_declared_keys: 'dict[bytes, list[universal_key]]' = {}
_DECLARED_KEYS_MAX = 1024


async def declared_experiences(connection: 'Connection', ctxt: Any,
                               category: ExperienceCategory,
                               ) -> 'dict[universal_key, SemanticRecord]':
    """The experiences of ``category`` declared in ``ctxt``, their records stored
    (create-only) first where the DB lacks them.  Isabelle sends the digest of
    their keys at every call, the keys the first time this process meets the
    digest, the texts the first time the DB meets a declaration
    (``Experience.declared_records``, which first stores the theory hashes of the
    recorded theories)."""
    digest = bytes(await connection.callback("Experience.declared_digest", (ctxt, category)))
    if not digest:
        return {}
    keys = _declared_keys.get(digest)
    if keys is None:
        digest, raw_keys = await connection.callback("Experience.declared_keys", (ctxt, category))
        keys = [bytes(uk) for uk in raw_keys]
        if len(_declared_keys) >= _DECLARED_KEYS_MAX:
            del _declared_keys[next(iter(_declared_keys))]
        _declared_keys[bytes(digest)] = keys
    records = dict(zip(keys, Semantic_DB.get_many(keys)))
    missing = [uk for uk, rec in records.items() if rec is None]
    if missing:
        made = {
            bytes(uk): experience_record(category, [(thy_name, bytes(thy_hash))], name,
                                         _prose(when_to_use), _prose(experience), patterns,
                                         declared=True)
            for uk, name, when_to_use, experience, patterns, (thy_name, thy_hash)
            in await connection.callback("Experience.declared_records", (ctxt, missing))}
        records |= {uk: rec for uk, (rec, _) in Semantic_DB.create_records(made).items()}
    return {uk: rec for uk, rec in records.items() if rec is not None}


def _prose(text: str) -> str:
    """A declared text as agents read it: in unicode, without the indentation of a
    multi-line cartouche's continuation lines (§4.1)."""
    from inspect import cleandoc
    from Isabelle_RPC_Host.unicode import pretty_unicode
    return cleandoc(pretty_unicode(text))


# --- writing (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §4) ---

# Cosine above which a stored experience is a possible duplicate of a new one, and
# how many nearest neighbours the check fetches.
DUPLICATE_THRESHOLD = 0.7
_DUPLICATE_K = 5


@dataclass(frozen=True)
class Pending_Refusal:
    """A write refused as a possible duplicate, until the next store: the name
    refused, and the experiences shown, name -> keys (§4.3)."""
    name: str
    shown: 'dict[str, set[universal_key]]'


@dataclass(frozen=True)
class Saved:
    key: 'universal_key'


@dataclass(frozen=True)
class Updated:
    """Saved, replacing the experiences stored before under its name."""
    key: 'universal_key'


@dataclass(frozen=True)
class Possible_Duplicate:
    """Refused: these stored experiences of its category overlap with it."""
    overlap: 'list[tuple[universal_key, SemanticRecord]]'


@dataclass(frozen=True)
class Empty_Field:
    """Refused: the field "name", "when_to_use", "experience" or (proof)
    "patterns" is empty."""
    field: str


@dataclass(frozen=True)
class Unreadable_Patterns:
    """Refused: Isabelle's message for each pattern it cannot read."""
    messages: 'list[str]'


@dataclass(frozen=True)
class Embedding_Failed:
    """Refused: the embedding service failed in the duplicate check; nothing
    was written."""


type Write_Outcome = (Saved | Updated | Possible_Duplicate | Empty_Field
                      | Unreadable_Patterns | Embedding_Failed)


def experience_key(category: ExperienceCategory, constituents: 'list[tuple[str, bytes]]',
                   name: str, when_to_use: str, experience: str,
                   patterns: 'list[str]') -> 'universal_key':
    """The content-addressed key: the XOR of the constituent theory hashes (zero for
    none), the tag of EXPERIENCE, 15 bytes of xxh128 over the texts with their
    whitespace normalised.  A formalization experience hashes the word
    ``formalization`` first, which keeps it apart from a proof experience with
    the same texts (§3.2)."""
    import xxhash
    from Isabelle_RPC_Host.universal_key import xor_theory_prefix

    def norm(t: str) -> str:
        return " ".join(t.split())
    parts = ([category] if category == "formalization" else []) + [
        norm(name), *(norm(p) for p in patterns), norm(when_to_use), norm(experience)]
    hash15 = xxhash.xxh128("\x00".join(parts).encode("utf-8")).digest()[:15]
    return (xor_theory_prefix([h for _, h in constituents])
            + bytes([int(EntityKind.EXPERIENCE)]) + hash15)


def experience_record(category: ExperienceCategory, constituents: 'list[tuple[str, bytes]]',
                      name: str, when_to_use: str, experience: str, patterns: 'list[str]',
                      declared: 'bool | None' = None) -> SemanticRecord:
    """The record of an experience of ``category``
    (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.1)."""
    return SemanticRecord(
        EntityKind.EXPERIENCE, name, None, when_to_use, None, constituents, experience,
        list(patterns) if category == "proof" else None,
        experience_category=None if category == "proof" else category, declared=declared)


async def write_experience(connection: 'Connection', ctxt: Any,
                           category: ExperienceCategory, name: str, when_to_use: str,
                           experience: str, patterns: 'list[str] | None',
                           created: 'dict[str, universal_key]',
                           pending: 'Pending_Refusal | None',
                           ) -> 'tuple[Write_Outcome, Pending_Refusal | None]':
    """Write an experience of ``category`` for a host's agent (§4).

    ``patterns`` (proof only) are in Isabelle's ASCII notation, read in ``ctxt``.
    ``created`` (name -> key, the experiences the agent created) and ``pending``
    are the host's state of §4.3; ``created`` is updated in place, and the
    pending refusal after this write is returned with the outcome.

    The rule, for a write of name ``n``.  Its targets are the keys ``created`` has
    for ``n`` and the keys ``pending`` showed under ``n`` that are still stored.
    1. ``n`` has a target: store, delete every target but the new key: Updated.
    2. ``n`` is the name ``pending`` refused: the agent confirms it is new: Saved.
    3. Otherwise check for duplicates among the experiences of ``category``,
       those declared in ``ctxt`` included: an overlap refuses the write and
       becomes the pending refusal, whose ``shown`` holds no declared one; else
       Saved.
    Storing clears the pending refusal.  With no embedding service configured
    the write has no store: rule 3 skips the duplicate check, which needs the
    embedding, and the experience is stored unembedded (§4.4).  Every expected
    outcome is data; the only exceptions caught are the embedding service's
    failing after its retries and its not being configured."""
    fields = {"name": name, "when_to_use": when_to_use, "experience": experience}
    for field, text in fields.items():
        if not text.strip():
            return Empty_Field(field), pending
    if category == "proof" and (not patterns or not all(p.strip() for p in patterns)):
        return Empty_Field("patterns"), pending

    constituents: 'list[tuple[str, bytes]]' = []
    if category == "proof":
        consts_raw, unreadable = await connection.callback(
            "Experience.constituents", (ctxt, patterns))
        if unreadable:
            return Unreadable_Patterns(list(unreadable)), pending
        constituents = [(n if isinstance(n, str) else n.decode("utf-8"), bytes(h))
                        for n, h in consts_raw]
    key = experience_key(category, constituents, name, when_to_use, experience, patterns or [])
    # Built once: every later text is document_text_of of this record.
    rec = experience_record(category, constituents, name, when_to_use, experience,
                            patterns or [])
    try:
        store = await connection.semantic_vector_store(ctxt=ctxt, warn=False)
    except EmbeddingNotConfigured:
        store = None

    candidates = ([created[name]] if name in created else []) + sorted(
        pending.shown.get(name, ()) if pending is not None else ())
    targets = [uk for uk, stored in zip(candidates, Semantic_DB.contains(candidates))
               if stored]
    if targets:                                               # rule 1
        await put_experience(store, key, rec)
        for uk in set(targets) - {key}:
            delete_experience(uk)
        created[name] = key
        return Updated(key), None
    if pending is not None and pending.name == name:          # rule 2
        await put_experience(store, key, rec)
        created[name] = key
        return Saved(key), None
    try:                                                      # rule 3
        overlap = (await _overlap(connection, store, ctxt, category, key, rec)
                   if store is not None else [])
    except EmbeddingServiceFailed:
        return Embedding_Failed(), pending
    if overlap:
        # a declared experience is never a target (DECLARED_EXPERIENCE_PLAN.md §9.3)
        shown: 'dict[str, set[universal_key]]' = {}
        for uk, other in overlap:
            if not other.declared:
                shown.setdefault(other.name, set()).add(uk)
        return Possible_Duplicate(overlap), Pending_Refusal(name, shown)
    await put_experience(store, key, rec)
    created[name] = key
    return Saved(key), None


async def _overlap(connection: 'Connection', store: 'Semantic_Vector_Store', ctxt: Any,
                   category: ExperienceCategory, key: 'universal_key', rec: SemanticRecord,
                   ) -> 'list[tuple[universal_key, SemanticRecord]]':
    """The stored experiences of ``category`` among the five nearest to ``rec``
    above DUPLICATE_THRESHOLD, ``key`` itself excepted.  Over every experience
    key of both layers (not the availability-scoped ``_experience_hits``), so a
    duplicate made under other theories is found too, and over the experiences
    of ``category`` declared in ``ctxt`` (DECLARED_EXPERIENCE_PLAN.md §9.1); raw
    cosines from ``topk``, without the boost and the reranker of ``lookup``."""
    from . import embedding_config
    keys = sorted(Experience_Index.all_keys())
    records = {uk: r for uk, r in zip(keys, Semantic_DB.get_many(keys))
               if r is not None and experience_category_of(r) == category}
    records |= await declared_experiences(connection, ctxt, category)
    if not records:
        return []
    doc_text = document_text_of(rec)
    assert doc_text is not None
    qvec = (await store.emb_provider.embed(
        [doc_text], role="query",
        task_override=embedding_config.experience_task_description(category))).vectors[0]
    hits = await store.topk(qvec, list(records), _DUPLICATE_K, ctxt=ctxt,
                            interpret_in_auto_embed=False)
    return [(uk, records[uk]) for uk, score in hits
            if uk != key and score > DUPLICATE_THRESHOLD]
