#!/usr/bin/env python3
"""Manage the Isabelle semantic interpretation database.

The database is LAYERED (archive/plans/SEMANTIC_DB_LAYERED_PLAN.md): a read-only system DB
(the `isabelle-semantic-data` conda package, or a copy installed by `pull`)
under a writable user DB; deletions are tombstones in the user layer.

Subcommands:
  collect   Collect semantic interpretations for a theory (requires Isa-REPL)
  list      List all theories in the layered database (offline)
  experiences  List the experiences of both layers (offline)
  remove    Remove theories or experiences: tombstone their records, any residency (offline)
  prune     Remove OLD GENERATIONS of named theories; dry run by default (offline)
  orphans   Read-only report of records no known theory name can claim (offline)
  reindex   Rebuild the user experience index from semantics.lmdb (offline)
  fsck      Check semantics.lmdb invariants; --fix repairs the derived ones (offline)
  embed     Embed interpreted entities lacking a vector for MODEL, whole DB (offline)
  status    Show the system and user layers (offline)
  pull      Install/update the system DB from the conda channel (manual, explicit)
  export    Rewrite the store into a publishable payload (CI/offline)
"""
import argparse
import os
import sys
import time
from collections import defaultdict
from collections.abc import Collection
from typing import TYPE_CHECKING

import lmdb
import msgpack
from Isabelle_Semantic_Embedding._paths import semantic_DB_dir
import Isabelle_Semantic_Embedding.theory_hash_registry as theory_hash_registry

from Isabelle_RPC_Host.universal_key import is_xor_prefixed_key

if TYPE_CHECKING:
    from Isabelle_Semantic_Embedding.semantics import SemanticRecord

# NOTE: Isabelle_Semantic_Embedding is imported lazily, inside the subcommands.
# Importing it pulls in transformers, httpx and the Claude SDK — seconds of startup that
# `list` and `remove` have no use for.

CACHE_DIR = semantic_DB_dir()
SEMANTICS_DB_PATH = os.path.join(CACHE_DIR, "semantics.lmdb")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _loud(line: str) -> str:
    """Red bold on a terminal -- for the one line a skimming reader must not
    miss (user request 2026-07-28); plain when piped or redirected, so logs
    and scripts stay clean."""
    if sys.stdout.isatty():
        return f"\033[1;31m{line}\033[0m"
    return line


def _load_theory_names() -> dict[bytes, str]:
    """Load hash→name mapping from the LAYERED theory-hash registry."""
    return {key: theory_hash_registry.decode_entry(val)[0]
            for key, val in theory_hash_registry.iter_items()}


def _vector_store_paths() -> list[str]:
    """User-layer paths of every vector store the layered world knows about.

    THE enumerator (plan §3.2), so this now unions the system DB's stores in and
    may name a path that does not exist yet -- opening it creates it, which is
    how a system-shipped model gets a user store to hold its tombstones."""
    from Isabelle_Semantic_Embedding.semantic_embedding import user_vector_store_paths
    return user_vector_store_paths()


def _resolve_identifiers(identifiers: list[str],
                         thy_hashes_in_db: set[bytes],
                         hash_to_name: dict[bytes, str],
                         ) -> list[bytes]:
    """Resolve theory names or hex prefixes to theory hashes.

    Returns list of resolved hashes. Prints errors and returns empty list
    on ambiguity or missing identifiers.
    """
    name_to_hashes: dict[str, list[bytes]] = defaultdict(list)
    for h, name in hash_to_name.items():
        if h in thy_hashes_in_db:
            name_to_hashes[name].append(h)

    resolved: list[bytes] = []
    had_error = False

    for ident in identifiers:
        # Try as theory name first
        if ident in name_to_hashes:
            matches = name_to_hashes[ident]
            if len(matches) == 1:
                resolved.append(matches[0])
                continue
            else:
                print(f"Error: '{ident}' matches multiple universal keys:", file=sys.stderr)
                for h in matches:
                    print(f"  {h.hex()}", file=sys.stderr)
                print(f"Use a universal key prefix to disambiguate.", file=sys.stderr)
                had_error = True
                continue

        # Try as hex prefix
        try:
            prefix_bytes = bytes.fromhex(ident) if len(ident) % 2 == 0 else None
        except ValueError:
            prefix_bytes = None

        if prefix_bytes is not None:
            matches = [h for h in thy_hashes_in_db if h.startswith(prefix_bytes)]
        else:
            matches = [h for h in thy_hashes_in_db if h.hex().startswith(ident.lower())]

        if len(matches) == 1:
            resolved.append(matches[0])
        elif len(matches) == 0:
            print(f"Error: '{ident}' does not match any theory in the database.", file=sys.stderr)
            had_error = True
        else:
            print(f"Error: '{ident}' is ambiguous, matches {len(matches)} theories:", file=sys.stderr)
            for h in matches:
                name = hash_to_name.get(h, "?")
                print(f"  {h.hex()}  {name}", file=sys.stderr)
            had_error = True

    if had_error:
        return []
    return resolved


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------

def _parse_thy_status(val: bytes) -> dict:
    data = msgpack.unpackb(val)
    finished = data.get(b"finished", data.get("finished", False))
    cost = data.get(b"cost_usd", data.get("cost_usd", 0.0))
    model = data.get(b"model", data.get("model", b""))
    if isinstance(model, bytes):
        model = model.decode("utf-8", errors="replace")
    driver = data.get(b"driver", data.get("driver", b""))
    if isinstance(driver, bytes):
        driver = driver.decode("utf-8", errors="replace")
    # Report it back in the very syntax that would reproduce it (`--driver`,
    # `declare [[Semantic_Embedding.interpretation_driver]]`).  Records written
    # before there was a choice of backend carry no b"driver" and keep showing
    # the bare model, as they always did.
    return {"finished": finished, "cost_usd": cost,
            "model": f"{driver}.{model}" if driver else model}


def cmd_list(args: argparse.Namespace) -> None:
    """List the theories of the LAYERED database.

    The `Layer` column reads `system` / `user` / `system+user` / `removed`
    (all records tombstoned); entities are counted at their VISIBLE layer (a
    user record shadowing a system one counts as user).  Status is
    `complete` / `partial` (the b"finished" flag; a removed theory shows —).
    """
    from Isabelle_Semantic_Embedding.snapshot_sync import validated_system_db
    from Isabelle_Semantic_Embedding.semantics import record_constituent_hashes
    sysdb = validated_system_db()
    if not os.path.exists(SEMANTICS_DB_PATH) and sysdb is None:
        print(f"No semantic database found at {SEMANTICS_DB_PATH}")
        return
    hash_to_name = _load_theory_names()

    def attr_of(key: bytes, val: bytes) -> 'set[bytes] | None':
        """The theories a record belongs to; None for a legacy XOR record."""
        if is_xor_prefixed_key(key):
            return record_constituent_hashes(val)
        if len(key) > 16:
            return {key[:16]}
        return set()

    usr_status: dict[bytes, dict] = {}
    usr_status_tomb: set[bytes] = set()
    usr_keys: set[bytes] = set()          # entity keys visible in the user layer
    user_tombs: set[bytes] = set()        # entity keys tombstoned in the user layer
    usr_count: dict[bytes, int] = defaultdict(int)
    legacy_thm_count = 0

    if os.path.exists(SEMANTICS_DB_PATH):
        env = lmdb.open(SEMANTICS_DB_PATH, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key, val = bytes(key), bytes(val)
                if len(key) == 16:
                    if val == b"":
                        usr_status_tomb.add(key)
                    else:
                        usr_status[key] = _parse_thy_status(val)
                elif val == b"":
                    user_tombs.add(key)
                else:
                    attr = attr_of(key, val)
                    if attr is None:
                        legacy_thm_count += 1
                        continue
                    usr_keys.add(key)
                    for h in attr:
                        usr_count[h] += 1
        env.close()

    sys_status: dict[bytes, dict] = {}
    sys_count: dict[bytes, int] = defaultdict(int)
    tomb_count: dict[bytes, int] = defaultdict(int)
    if sysdb is not None:
        env = lmdb.open(os.path.join(sysdb.path, "semantics.lmdb"),
                        readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key, val = bytes(key), bytes(val)
                if len(key) == 16:
                    sys_status[key] = _parse_thy_status(val)
                    continue
                attr = attr_of(key, val)
                if attr is None:
                    legacy_thm_count += 1
                    continue
                if key in user_tombs:
                    for h in attr:
                        tomb_count[h] += 1       # a masked system record
                elif key not in usr_keys:        # not shadowed by a user record
                    for h in attr:
                        sys_count[h] += 1
        env.close()
    # Inert-or-user-only tombstones: attribution is only possible for
    # prefix-addressed keys (an XOR tombstone's constituents died with its value).
    for key in user_tombs:
        if not is_xor_prefixed_key(key) and len(key) > 16:
            tomb_count[key[:16]] += 1

    all_hashes = sorted(
        set(usr_status) | set(usr_status_tomb) | set(sys_status)
        | set(usr_count) | set(sys_count) | set(tomb_count),
        key=lambda h: hash_to_name.get(h, h.hex()),
    )
    if not all_hashes:
        print("Database is empty.")
        return

    name_w = max(max((len(hash_to_name.get(h, "?")) for h in all_hashes), default=6), 6)
    name_w = min(name_w, 60)

    print(f"{'Theory':<{name_w}}  {'Entities':>8}  {'Layer':<12}  {'Status':<10}  "
          f"{'Cost':>9}  {'Driver':<32}  Universal Key")
    print("─" * (name_w + 8 + 12 + 10 + 9 + 20 + 16 + 14))

    n_complete = n_partial = n_removed = 0
    from Isabelle_RPC_Host.theory_hash import is_persistent
    for h in all_hashes:
        name = hash_to_name.get(h, "?")
        usr, syc, tmb = usr_count.get(h, 0), sys_count.get(h, 0), tomb_count.get(h, 0)
        # LIVE evidence (visible entities, then a live status record) decides
        # the layer BEFORE any tombstone evidence: a masked XOR record is
        # attributed to ALL its constituent theories, so `removed` on tombstone
        # counts alone would mislabel a live zero-direct-entity co-constituent
        # (the common "theory complete, 0 entities" case).  `removed` = no
        # visible entities AND no live status record, per §14's "all records
        # tombstoned".
        status_tombed = h in usr_status_tomb
        live_status = (usr_status.get(h) if not status_tombed else None) \
            or (sys_status.get(h) if not status_tombed else None)
        if usr and syc:
            layer = "system+user"
        elif syc:
            layer = "system"
        elif usr:
            layer = "user"
        elif live_status is not None:
            layer = "user" if h in usr_status and not status_tombed else "system"
        else:
            layer = "removed"
        if layer == "removed":
            status = "—"
            meta: dict = {}
            n_removed += 1
        else:
            # A tombstoned status key must NOT fall through to the system
            # status (the tombstone masks it, same as every other read).
            meta = live_status or {}
            status = "complete" if meta.get("finished", False) else "partial"
            if meta.get("finished", False):
                n_complete += 1
            else:
                n_partial += 1
        if not is_persistent(h):
            status += " *"
        cost = meta.get("cost_usd", 0.0)
        model = meta.get("model", "")
        print(f"{name:<{name_w}}  {usr + syc:>8}  {layer:<12}  {status:<10}  "
              f"${cost:>8.4f}  {model:<32}  {h.hex()}")

    print()
    total_entities = sum(usr_count.values()) + sum(sys_count.values())
    print(f"{len(all_hashes)} theories ({n_complete} complete, {n_partial} partial, "
          f"{n_removed} removed), {total_entities} entities total "
          f"(theorem/rule records are counted once per constituent theory)")
    if legacy_thm_count:
        print(f"WARNING: {_counted(legacy_thm_count, 'legacy theorem/rule record', 'legacy theorem/rule records')} "
              f"without a constituent list (pre-XOR keys); to purge them, take the script "
              f"migrate_xor_thm_keys.py from this repository's commit 8ab828f^.")


# ---------------------------------------------------------------------------
# experiences
# ---------------------------------------------------------------------------

def cmd_experiences(args: argparse.Namespace) -> None:
    """List every experience the index lists, of both layers, one per line: key,
    category, layer, name (ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.6).
    The key is what `remove` takes; an experience tombstoned in the user layer,
    or moved to a later generation, is not listed."""
    from Isabelle_RPC_Host.universal_key import EntityKind
    from Isabelle_Semantic_Embedding.experience_index import Experience_Index
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB, experience_category_of
    system_sem_path = _system_sem_path()
    exp_tag = int(EntityKind.EXPERIENCE)

    def experiences_in(path: str) -> 'dict[bytes, SemanticRecord | None]':
        """key -> record, or None for a tombstone."""
        found: 'dict[bytes, SemanticRecord | None]' = {}
        env = lmdb.open(path, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key, val = bytes(key), bytes(val)
                if len(key) == 32 and key[16] == exp_tag:
                    found[key] = None if val == b"" else Semantic_DB._decode(val)
        env.close()
        return found

    user = experiences_in(SEMANTICS_DB_PATH) if os.path.exists(SEMANTICS_DB_PATH) else {}
    system = experiences_in(system_sem_path) if system_sem_path is not None else {}
    rows = []
    for key in (user.keys() | system.keys()) & Experience_Index.all_keys():
        rec = user[key] if key in user else system[key]
        if rec is None:
            continue
        layer = ("system+user" if key in user and key in system
                 else "user" if key in user else "system")
        rows.append((experience_category_of(rec), rec.name, key.hex(), layer))
    if not rows:
        print("No experiences in the database.")
        return
    print(f"{'KEY':<64}  {'CATEGORY':<13}  {'LAYER':<11}  NAME")
    for category, name, key_hex, layer in sorted(rows):
        print(f"{key_hex}  {category:<13}  {layer:<11}  {name}")


# ---------------------------------------------------------------------------
# remove
# ---------------------------------------------------------------------------

def _system_sem_path() -> 'str | None':
    """Path of the system layer's semantics.lmdb, or None; exits when NEITHER
    layer exists."""
    from Isabelle_Semantic_Embedding.snapshot_sync import validated_system_db
    sysdb = validated_system_db()
    if not os.path.exists(SEMANTICS_DB_PATH) and sysdb is None:
        print(f"No semantic database found at {SEMANTICS_DB_PATH}", file=sys.stderr)
        sys.exit(1)
    return (os.path.join(sysdb.path, "semantics.lmdb")
            if sysdb is not None else None)


def _discover_theory_hashes(system_sem_path: 'str | None',
                            ) -> tuple[set[bytes], set[bytes]]:
    """(theory hashes attributable in EITHER layer, user-tombstoned keys).

    User tombstones are not records.  Theorem/rule keys carry XOR pseudo-theory
    prefixes: their theories come from the record's constituent list, never
    from the prefix."""
    from Isabelle_Semantic_Embedding.semantics import record_constituent_hashes
    thy_hashes_in_db: set[bytes] = set()
    tombstoned_keys: set[bytes] = set()
    if os.path.exists(SEMANTICS_DB_PATH):
        env = lmdb.open(SEMANTICS_DB_PATH, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key, val = bytes(key), bytes(val)
                if val == b"":
                    tombstoned_keys.add(key)
                elif is_xor_prefixed_key(key):
                    thy_hashes_in_db |= record_constituent_hashes(val) or set()
                elif len(key) >= 16:             # < 16 = the 0xF0 counter key
                    thy_hashes_in_db.add(key[:16])
        env.close()
    if system_sem_path is not None:
        env = lmdb.open(system_sem_path, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key = bytes(key)
                if key in tombstoned_keys:
                    continue                     # already masked
                if is_xor_prefixed_key(key):
                    thy_hashes_in_db |= record_constituent_hashes(bytes(val)) or set()
                elif len(key) >= 16:             # < 16 = the 0xF0 counter key
                    thy_hashes_in_db.add(key[:16])
        env.close()
    return thy_hashes_in_db, tombstoned_keys


def _collect_removal(resolved_set: set[bytes], tombstoned_keys: set[bytes],
                     system_sem_path: 'str | None',
                     include_experiences: bool = True,
                     experience_keys: 'Collection[bytes]' = (),
                     ) -> 'tuple[set[bytes], dict[bytes, int], dict[bytes, list[bytes]], bool, dict[bytes, SemanticRecord]]':
    """Every key belonging to a theory hash in `resolved_set`, over BOTH layers:
    name-addressed by prefix, thm/rule/experience by constituent list, the
    16-byte theory-status key included; and every EXPERIENCE record stored at a
    key of `experience_keys`.  Every experience removed takes along the older
    records its migrated_from chain names (the owner, 2026-12-15, for a removal
    by key; the review of 0.7.0, ruling 15, for one through a theory): left
    alone, an older record would be listed again and copied anew by the next
    migrating collect.  They count among the records, not among a theory's
    entities.  Returns (keys_to_tomb, per-hash entity counts, experience
    removals with their constituents, any_system_resident, the records found
    at `experience_keys`).

    `include_experiences=False` leaves the EXPERIENCE records an agent wrote
    untouched (prune's scope, CHECK_OUTDATE_PLAN §10: experience retrieval walks
    the bucket index, not recomputed keys, so old-generation constituents do not
    strand them).  A declared experience is a cache under its theory's hash and
    goes with that generation (DECLARED_EXPERIENCE_PLAN.md §5.4)."""
    from Isabelle_RPC_Host.universal_key import EntityKind
    from Isabelle_Semantic_Embedding.experience_store import migrated_from_chain
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB, record_constituent_hashes
    exp_tag = int(EntityKind.EXPERIENCE)
    del_counts: dict[bytes, int] = defaultdict(int)
    keys_to_tomb: set[bytes] = set()
    exp_removals: dict[bytes, list[bytes]] = {}
    named_experiences: 'dict[bytes, SemanticRecord]' = {}
    any_system_resident = False
    # every visible EXPERIENCE record (the user layer's wins), and those with a
    # system copy: what the migrated_from chains are followed through
    experiences: 'dict[bytes, SemanticRecord]' = {}
    system_experiences: set[bytes] = set()

    def visit(key: bytes, val: bytes, in_system: bool) -> None:
        nonlocal any_system_resident
        is_exp = len(key) == 32 and key[16] == exp_tag
        if is_exp:
            rec = experiences.get(key) or Semantic_DB._decode(val)
            if not (include_experiences or rec.declared):
                return
            experiences[key] = rec
            if in_system:
                system_experiences.add(key)
        if key in keys_to_tomb:
            # Already collected from the user layer — but a system-resident
            # copy at the same key IS still being masked, and the §14 Note
            # must say so (a user copy shadowing it does not change that).
            if in_system:
                any_system_resident = True
            return
        matched: set[bytes] = set()
        consts: 'set[bytes] | None' = None
        if is_xor_prefixed_key(key):
            consts = record_constituent_hashes(val)
            if consts:
                matched = consts & resolved_set
        elif key[:16] in resolved_set:
            matched = {key[:16]}                 # incl. the 16-byte status key
        named = is_exp and key in experience_keys
        if not matched and not named:
            return
        keys_to_tomb.add(key)
        if in_system:
            any_system_resident = True
        for thy in matched:
            if len(key) > 16:
                del_counts[thy] += 1
        if is_exp:
            exp_removals[key] = sorted(consts or set())
        if named:
            named_experiences[key] = experiences[key]

    if os.path.exists(SEMANTICS_DB_PATH):
        env = lmdb.open(SEMANTICS_DB_PATH, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key, val = bytes(key), bytes(val)
                if val != b"":
                    visit(key, val, in_system=False)
        env.close()
    if system_sem_path is not None:
        env = lmdb.open(system_sem_path, readonly=True, lock=False)
        with env.begin() as txn:
            for key, val in txn.cursor():
                key = bytes(key)
                if key not in tombstoned_keys:
                    visit(key, bytes(val), in_system=True)
        env.close()
    for key in list(exp_removals):
        for older in migrated_from_chain(key, experiences.get)[1:]:
            keys_to_tomb.add(older)
            exp_removals[older] = sorted(
                {h for _, h in experiences[older].theory_constituents or []})
            any_system_resident |= older in system_experiences
    return keys_to_tomb, del_counts, exp_removals, any_system_resident, named_experiences


def _execute_removal(keys_to_tomb: set[bytes],
                     exp_removals: 'dict[bytes, list[bytes]]') -> None:
    """The tombstoning engine shared by `remove` and `prune`.

    ORDER: derived data first, the record tombstones LAST -- the exact dual of
    the discipline in experience_store.delete_experience.  The record tombstone
    is what makes a key invisible to the discovery scans, so writing it first
    would leave an interruption unrecoverable: a re-run could no longer derive
    keys_to_tomb.  Interrupted THIS way, a re-run just re-derives everything and
    converges."""
    from Isabelle_Semantic_Embedding.semantics import SEMANTICS_MAP_SIZE
    from Isabelle_Semantic_Embedding.semantic_embedding import invalidate_vectors

    # TOMBSTONE the vectors -- do not really delete them.  Under the vector-layer
    # self-sufficiency invariant a deleted user vector lets the SYSTEM layer's
    # copy show through, so a removed theory's entities would keep scoring in
    # topk: the candidate lists come from live ML enumeration, which knows
    # nothing about this store.  Through the shared helper, which is also what
    # gets this off its own second opening mechanism (a bare lmdb.open/close per
    # store) and onto the process-cached opener and its failure policy.
    invalidate_vectors(sorted(keys_to_tomb))

    # Drop the user-index entries of removed experiences.
    if exp_removals:
        from Isabelle_Semantic_Embedding.experience_index import Experience_Index
        for uk, consts in exp_removals.items():
            if consts:
                Experience_Index.remove(uk, consts)
            else:
                Experience_Index.remove_scanning(uk)

    # Tombstone in the user layer (L8: uniform, no residency check).  The user
    # store may not exist yet on a system-DB-only machine: create it.
    os.makedirs(CACHE_DIR, exist_ok=True)
    env = lmdb.open(SEMANTICS_DB_PATH, map_size=SEMANTICS_MAP_SIZE)
    with env.begin(write=True) as txn:
        for key in keys_to_tomb:
            txn.put(key, b"")
    env.close()


def _is_experience_key(ident: str) -> bool:
    """A full experience key, 64 hex digits (from `experiences` output).  A theory
    hash prefix has at most 32, so the two kinds of argument cannot be confused."""
    return len(ident) == 64 and all(c in "0123456789abcdefABCDEF" for c in ident)


def _counted(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def cmd_remove(args: argparse.Namespace) -> None:
    """Remove theories or experiences from the LAYERED database (§4 of the plan,
    per L8; experiences by key, ai-artifacts/FORMALIZATION_EXPERIENCE_PLAN.md §3.6).

    Every record of each requested theory -- ANY residency -- is tombstoned in
    the user layer (`put(key, b"")`), as are its vectors; user-index entries are
    really dropped.  A system-resident record is thereby masked locally and drops
    out of the published snapshot at the next release.  An experience named by its
    full key is removed the same way."""
    from Isabelle_Semantic_Embedding.semantics import experience_category_of
    system_sem_path = _system_sem_path()
    hash_to_name = _load_theory_names()

    thy_hashes_in_db, tombstoned_keys = _discover_theory_hashes(system_sem_path)

    exp_args = list(dict.fromkeys(i.lower() for i in args.identifiers if _is_experience_key(i)))
    thy_args = [i for i in args.identifiers if not _is_experience_key(i)]
    resolved: list[bytes] = []
    if thy_args:
        resolved = _resolve_identifiers(thy_args, thy_hashes_in_db, hash_to_name)
        if not resolved:
            sys.exit(1)
    resolved_set = set(resolved)

    keys_to_tomb, del_counts, exp_removals, any_system_resident, named = \
        _collect_removal(resolved_set, tombstoned_keys, system_sem_path,
                         experience_keys={bytes.fromhex(i) for i in exp_args})
    unmatched = [i for i in exp_args if bytes.fromhex(i) not in named]
    if unmatched:
        for i in unmatched:
            print(f"Error: '{i}' does not match any experience in the database.",
                  file=sys.stderr)
        sys.exit(1)

    # Print summary
    print("Will remove:")
    for h in resolved:
        name = hash_to_name.get(h, "?")
        count = del_counts.get(h, 0)
        print(f"  {name:<50}  {count:>5} entities  [{h.hex()}]")
    for i in exp_args:
        rec = named[bytes.fromhex(i)]
        print(f"  experience {rec.name}  ({experience_category_of(rec)})  [{i}]")
    if any_system_resident:
        # A statement of fact, not an alarm -- hence no "Warning:" prefix, and
        # one line rather than a per-row tag.  It belongs BEFORE the confirmation
        # prompt: it is something to know while deciding, not afterwards.
        print("Some of these records come from the installed semantic database.")

    vec_paths = _vector_store_paths()
    if vec_paths:
        print(f"Also cleaning {_counted(len(vec_paths), 'vector store', 'vector stores')}.")

    if not args.force:
        try:
            answer = input("\nConfirm? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(1)
        if answer != "y":
            print("Aborted.")
            return

    _execute_removal(keys_to_tomb, exp_removals)

    # "tombstoned" is the name of a storage technique; the user asked to remove
    # records, and what they get told is that the records went, with the derived
    # data that hung off them.
    records = _counted(len(keys_to_tomb), "record", "records")
    if not exp_args:
        print(f"Removed {_counted(len(resolved), 'theory', 'theories')} ({records}, "
              f"with their vectors and index entries).")
    elif not resolved:
        print("Removed 1 experience (with its vector and index entry)." if len(exp_args) == 1
              else f"Removed {len(exp_args)} experiences (with their vectors and index entries).")
    else:
        print(f"Removed {_counted(len(resolved), 'theory', 'theories')} and "
              f"{_counted(len(exp_args), 'experience', 'experiences')} ({records}, "
              f"with their vectors and index entries).")


# ---------------------------------------------------------------------------
# prune / orphans (CHECK_OUTDATE_PLAN §10: batch deletion, not GC)
# ---------------------------------------------------------------------------

def _prune_backup() -> None:
    """The prune-owned rolling backup (§10, approved variant (a)): ONE copy of
    the semantics.lmdb store alone, refreshed in place -- copy to a temp
    directory, then swap it in for the previous backup, so exactly one backup
    ever exists.  Vector stores and the experience index are deliberately NOT
    backed up: vectors are a lazily refilled cache and the index can be rebuilt
    (rebuild_experience_index); the only irreplaceable data is the
    interpretation text itself.  A failed copy (ENOSPC included) aborts the
    whole prune BEFORE anything is deleted."""
    import shutil
    from Isabelle_Semantic_Embedding.semantics import SEMANTICS_MAP_SIZE
    dst = SEMANTICS_DB_PATH + ".prune-backup"
    tmp = f"{dst}.tmp-{os.getpid()}"
    env = lmdb.open(SEMANTICS_DB_PATH, map_size=SEMANTICS_MAP_SIZE)
    try:
        os.makedirs(tmp)
        env.copy(tmp, compact=True)
    except (lmdb.Error, OSError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        sys.exit(f"backup failed ({e}); nothing was deleted")
    finally:
        env.close()
    old = dst + ".old"
    if os.path.isdir(old):
        shutil.rmtree(old)
    if os.path.isdir(dst):
        os.rename(dst, old)
    os.rename(tmp, dst)
    if os.path.isdir(old):
        shutil.rmtree(old)
    print(f"backup written: {dst}")
    print("  (restore = stop the RPC host, then swap this directory back in "
          f"place of {os.path.basename(SEMANTICS_DB_PATH)})")


def cmd_prune(args: argparse.Namespace) -> None:
    """Remove OLD GENERATIONS of the named theories (§10).

    A "generation" is one persistent hash the theory-hash registry has seen for
    a theory name and that still owns records in the semantic store.  The
    newest --keep generations (by registry timestamp) survive; the rest are
    handed to the shared removal engine.  The EXPERIENCE records an agent wrote
    are out of scope; a declared one goes with its generation.
    DEFAULT IS A DRY RUN: nothing is deleted without --apply."""
    # --current-from repl: DELIBERATELY UNIMPLEMENTED (user decision,
    # 2026-07-28).  What it would be: instead of trusting the registry's
    # newest timestamp, ask a LIVE Isabelle session -- via the Isa-REPL Python
    # client, hence the --repl-addr/--session flags -- for the hash each named
    # theory is ACTUALLY loaded under right now, and treat those hashes as the
    # current generations.  Why it exists on paper (CHECK_OUTDATE_PLAN §10):
    # "most recently touched" can lie about "current" -- run anything on an
    # old checkout and the OLD content's hash gets a fresh registry timestamp,
    # so a subsequent store-mode prune would keep the old generation and offer
    # to delete the main line's.  Why it is deferred: the failure needs that
    # inverted-recency workflow AND an --apply without reading the dry-run
    # listing (which prints every generation with its timestamp and verdict),
    # AND the damage is bounded anyway (tombstones + the pre-apply backup;
    # worst case, the pruned generation re-interprets as uncached at LLM
    # cost).  If the scenario ever bites, implement it here: connect with the
    # Isa-REPL client, resolve each target name in the session, fetch its
    # current theory hash (Theory_Hash.hash_of on the loaded value), and use
    # that set -- with an explicit error for a theory the session has not
    # loaded -- in place of the newest-timestamp rule below.
    if args.current_from == "repl":
        sys.exit("--current-from repl is not implemented (see the comment "
                 "here for the design); the default store mode -- newest "
                 "registry timestamp -- covers the common case")
    system_sem_path = _system_sem_path()
    thy_hashes_in_db, tombstoned_keys = _discover_theory_hashes(system_sem_path)
    generations = theory_hash_registry.load_theory_generations()

    # Generations that actually own records, newest first, per name.
    live: 'dict[str, list[tuple[bytes, int]]]' = {
        name: sorted((g for g in gens if g[0] in thy_hashes_in_db),
                     key=lambda g: -g[1])
        for name, gens in generations.items()}

    if args.all:
        targets = sorted(n for n, gens in live.items() if len(gens) > args.keep)
        if not targets:
            print(f"No theory has more than {args.keep} generation(s) with "
                  f"records; nothing to prune.")
            return
    else:
        if not args.identifiers:
            sys.exit("name at least one theory, or pass --all")
        targets = []
        for ident in args.identifiers:
            if ident in live:
                targets.append(ident)
                continue
            matches = [n for n in live if n.endswith("." + ident) or n == ident]
            if len(matches) == 1:
                targets.append(matches[0])
            elif not matches:
                sys.exit(f"unknown theory {ident!r} (not in the theory-hash "
                         f"registry, or no records)")
            else:
                sys.exit(f"ambiguous theory {ident!r}: " + ", ".join(sorted(matches)))

    doomed: set[bytes] = set()
    print("Generations (newest first; the newest "
          f"{args.keep} per theory survive):")
    print("(A timestamp is when some machine last loaded that theory. Once the "
          "registry travels with the database, that machine may be the one "
          "that published it rather than this one.)")
    for name in targets:
        gens = live.get(name, [])
        print(f"  {name}")
        for rank, (h, ts) in enumerate(gens):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
            if rank < args.keep:
                print(f"    keep    {h.hex()}  {when}")
            else:
                doomed.add(h)
                print(f"    DELETE  {h.hex()}  {when}")
        if len(gens) <= args.keep:
            print(f"    (only {len(gens)} generation(s) with records -- nothing to delete)")

    if not doomed:
        print("Nothing to prune.")
        return

    keys_to_tomb, del_counts, exp_removals, _sys_res, _ = _collect_removal(
        doomed, tombstoned_keys, system_sem_path, include_experiences=False)
    n_vec = len(_vector_store_paths())
    records = _counted(len(keys_to_tomb), "record", "records")
    generations_text = _counted(len(doomed), "old generation", "old generations")
    print(f"\nWould tombstone {records} across {generations_text}"
          + (f"; vectors dropped from {_counted(n_vec, 'store', 'stores')}." if n_vec else "."))

    if not args.apply:
        print(_loud("This was a DRY RUN: the listing above only shows what "
                    "WOULD be deleted -- nothing has been touched.  Re-run "
                    "the same command with --apply to actually delete."))
        return

    # Confirm FIRST, backup second, delete last (review R8): the rolling
    # backup rotation is irreversible -- it replaces the previous backup, the
    # only recovery copy of whatever the LAST applied prune deleted.  A run
    # the user aborts at the prompt must consume nothing; the invariant is
    # only ever "backup before deletion".
    if not args.yes:
        try:
            answer = input("\nConfirm? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\nAborted.")
            sys.exit(1)
        if answer != "y":
            print("Aborted.")
            return
    if not args.no_backup:
        _prune_backup()
    _execute_removal(keys_to_tomb, exp_removals)
    print(f"Pruned {generations_text}: {records} "
          f"tombstoned; vectors and index entries dropped.")


def cmd_orphans(args: argparse.Namespace) -> None:
    """Read-only report of records whose prefix/constituents resolve to no
    known theory name (§10).  No automatic deletion: review, then use
    `remove <hash>` on what you judge dead."""
    from Isabelle_Semantic_Embedding.semantics import record_constituent_hashes
    hash_to_name = _load_theory_names()
    if args.system:
        path = _system_sem_path()
        if path is None:
            sys.exit("no system DB installed")
    else:
        if not os.path.exists(SEMANTICS_DB_PATH):
            sys.exit(f"No semantic database found at {SEMANTICS_DB_PATH}")
        path = SEMANTICS_DB_PATH
    from Isabelle_RPC_Host.universal_key import EntityKind
    # Orphans GROUPED by the unknown theory hash that claims them: orphans come
    # in clusters (all the records of one forgotten theory), the group's hash
    # is exactly what `remove` takes, and kind numbers mean nothing to a
    # reader -- so each group shows a count and a few sample entities by kind
    # label and name.
    groups: 'dict[bytes, list[str]]' = defaultdict(list)
    legacy = scanned = n_orphans = 0
    env = lmdb.open(path, readonly=True, lock=False)
    with env.begin() as txn:
        for key, val in txn.cursor():
            key, val = bytes(key), bytes(val)
            if len(key) <= 16 or val == b"":
                continue                         # status / counter / tombstone
            scanned += 1
            if is_xor_prefixed_key(key):
                consts = record_constituent_hashes(val)
                if consts is None:
                    legacy += 1                  # pre-constituent record: unattributable
                    continue
                if not consts:
                    continue                     # a global experience: no theory claims it
                if any(h in hash_to_name for h in consts):
                    continue
                owner = min(consts)
            else:
                if key[:16] in hash_to_name:
                    continue
                owner = key[:16]
            n_orphans += 1
            try:
                vals = msgpack.unpackb(val)
                kind = EntityKind(vals[0]).label
                name = vals[1].decode() if isinstance(vals[1], bytes) else vals[1]
                groups[owner].append(f"{kind} {name}")
            except Exception:
                groups[owner].append("<undecodable record>")
    env.close()

    where = ("the read-only system database" if args.system
             else "your local (user) database")
    print(f"Scanned {scanned} records in {where}.")
    if not n_orphans and not legacy:
        print("No orphans: every record belongs to a theory name this "
              "machine's registry knows.")
        return
    print(f"{n_orphans} of them are ORPHANED: no theory name known to this "
          f"machine claims them.  That usually means leftovers of theories "
          f"interpreted long ago, or on another machine, whose names never "
          f"reached the local registry.  Grouped by the unknown theory hash "
          f"that owns them:")
    ranked = sorted(groups.items(), key=lambda g: -len(g[1]))
    for owner, members in ranked[:args.limit]:
        samples = "; ".join(members[:3]) + (", ..." if len(members) > 3 else "")
        print(f"  {owner.hex()}  --  {_counted(len(members), 'record', 'records')}, e.g. {samples}")
    if len(ranked) > args.limit:
        rest = sum(len(m) for _, m in ranked[args.limit:])
        groups_text = _counted(len(ranked) - args.limit, "more group", "more groups")
        print(f"  ... (and {groups_text}, {_counted(rest, 'record', 'records')}; "
              f"raise --limit to see them)")
    if legacy:
        print(f"  (plus {_counted(legacy, 'very old record that carries', 'very old records that carry')} "
              f"no theory information at all and cannot be grouped)")
    print(_loud("Read-only report; nothing was deleted.")
          + "  To delete one group after reviewing it, feed its hash to the "
            "remove command:\n"
            f"  isabelle-semantics remove {ranked[0][0].hex() if ranked else '<hash>'}")


# ---------------------------------------------------------------------------
# reindex / fsck
# ---------------------------------------------------------------------------

def _require_db() -> None:
    if not os.path.exists(SEMANTICS_DB_PATH):
        print(f"No semantic database found at {SEMANTICS_DB_PATH}", file=sys.stderr)
        sys.exit(1)


def cmd_reindex(args: argparse.Namespace) -> None:
    _require_db()
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB
    n = Semantic_DB.rebuild_experience_index()
    print(f"Rebuilt the experience index from {n} EXPERIENCE record(s) in semantics.lmdb.")


def _count_user_tombstones() -> int:
    """One cursor scan of the user semantics env, counting b'' values (the
    same single-scan mechanism `status` uses)."""
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB, is_tombstone
    n = 0
    with Semantic_DB._ensure_env().begin() as txn:
        for _k, v in txn.cursor():
            if is_tombstone(v):
                n += 1
    return n


def _count_vectors_with_no_visible_record() -> int:
    """Real user-layer vectors whose key has NO record visible in either layer.

    The structural half of what the read path gave up.  Under the vector-layer
    self-sufficiency invariant nothing corrects a writer that forgets to
    invalidate, so this checks the one thing that CAN be checked without a
    digest: a real vector standing over a record that is gone -- which is exactly
    what a missed `delete`-side invalidation leaves behind.  It cannot catch
    staleness (a vector that is merely out of date sits over a perfectly present
    record), and it is not meant to.

    LAYERED-visible, not user-visible.  Reading it as "no USER record" would flag
    every legitimate L14 stand-in -- the ordinary state of a machine using the
    shipped database -- and fire on a healthy DB.  §7's purge uses precisely that
    narrower predicate, on purpose; the two are different questions."""
    import contextlib
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB, is_tombstone
    from Isabelle_Semantic_Embedding.semantic_embedding import user_vector_store_envs
    total = 0
    sys_sem = Semantic_DB._ensure_system_env()
    for venv in user_vector_store_envs():
        with contextlib.ExitStack() as stack:
            vtxn = stack.enter_context(venv.begin())
            utxn = stack.enter_context(Semantic_DB._ensure_env().begin())
            stxn = (stack.enter_context(sys_sem.begin())
                    if sys_sem is not None else None)
            for k, v in vtxn.cursor():
                k = bytes(k)
                if len(k) == 16 or is_tombstone(v):
                    continue                     # embed status; vector tombstone
                r = utxn.get(k)
                if r is not None:
                    if is_tombstone(r):
                        total += 1               # deleted record, live vector
                    continue
                if stxn is None or stxn.get(k) is None:
                    total += 1                   # no record in either layer
    return total


def cmd_fsck(args: argparse.Namespace) -> None:
    """Check the invariants of semantics.lmdb that can break silently.

    Deliberately NOT checked: whether a record has a vector.  Vectors are a
    lazily-filled derived cache — topk hands unknown keys to _auto_embed, which
    embeds anything whose interpretation is already stored.  A record with no
    vector is legitimate; reporting a cold cache as damage would be noise.

    Both repairable classes are repaired the same way, by recomputing a derived
    artefact from the primary data it is derived from:
      * the experience index is a derived view of the EXPERIENCE records -> rebuild
      * an XOR key prefix is derived from the record's constituent list -> re-key
    """
    from Isabelle_Semantic_Embedding.semantics import Semantic_DB, SEMANTICS_MAP_SIZE
    from Isabelle_Semantic_Embedding.experience_index import Experience_Index

    if args.system:
        # Read-only report on the system layer; nothing here is repairable
        # locally (the payload is immutable), so --fix is refused.
        if args.fix:
            print("Error: --fix cannot repair the read-only system DB.", file=sys.stderr)
            sys.exit(1)
        sys_env = Semantic_DB._ensure_system_env()
        if sys_env is None:
            print("No system DB is installed.", file=sys.stderr)
            sys.exit(1)
        c = Semantic_DB.check_consistency(env=sys_env)
        print(f"system semantics.lmdb : {c.n_records} records, of which "
              f"{len(c.experience_keys)} experiences")
        print(f"  legacy XOR record (no constituent list)      {c.legacy_xor:>7}")
        print(f"  XOR key prefix disagrees with constituents   {len(c.xor_mismatches):>7}")
        if c.legacy_xor or c.xor_mismatches:
            print(
                "\nThe system DB is the published read-only snapshot: nothing on this\n"
                "machine can legitimately produce the problems above, and --fix cannot\n"
                "repair a read-only layer. First rule out a corrupted install by\n"
                "reinstalling it:\n"
                "    conda install --force-reinstall isabelle-semantic-data"
                "   (conda-managed)\n"
                "    isabelle-semantics pull --force"
                "                          (pulled copy)\n"
                "If the problems persist, the published snapshot itself is defective —\n"
                "please report it at https://github.com/xqyww123/Premise_Embedding/issues\n"
                "so the next release can be fixed. Retrieval keeps working meanwhile;\n"
                "the affected records only misbehave for theory attribution\n"
                "(`list` / `remove`).")
            sys.exit(1)
        print("All checks passed.")
        return

    _require_db()
    c = Semantic_DB.check_consistency()
    # USER index only: check_consistency scanned the user layer, so both sides
    # of the two set differences below must be user-scoped -- the system index
    # is immutable and legitimately lists uks the user layer lacks (L17).
    indexed = Experience_Index.all_keys(include_system=False)
    # An experience moved to a later generation is listed by its copy alone.
    listed = {k for k, _ in Semantic_DB.experience_entries()}
    missing_from_index = listed - indexed
    stale_in_index = indexed - listed

    def row(label: str, n: int, note: str = "") -> None:
        print(f"  {label:<46}{n:>7}{'   ' + note if note else ''}")

    print(f"semantics.lmdb   : {c.n_records} records, of which {len(c.experience_keys)} experiences")
    print(f"experience_index : {len(indexed)} keys")
    print()

    print("[repairable by --fix]")
    row("experience missing from the index", len(missing_from_index))
    row("index key of no experience, or of a moved one", len(stale_in_index))
    row("XOR key prefix disagrees with constituents", len(c.xor_mismatches))
    for bad, good in c.xor_mismatches[:5]:
        rec = Semantic_DB[bad]
        print(f"      {rec.name if rec else '?'}")
        print(f"        prefix {bad[:16].hex()} -> should be {good[:16].hex()}")
        if rec is not None and rec.theory_constituents:
            print(f"        constituents: {', '.join(n for n, _ in rec.theory_constituents)}")
    if len(c.xor_mismatches) > 5:
        print(f"      ... and {len(c.xor_mismatches) - 5} more")
    if c.xor_mismatches:
        print("      !! This invariant cannot break on its own. Something wrote a key that")
        print("         disagrees with its own constituent list — check that ML's")
        print("         Universal_Key.compute_constituents still mirrors xor_theory_prefix.")

    print("\n[report only]")
    row("legacy XOR record (no constituent list)", c.legacy_xor, "(purge: migrate_xor_thm_keys.py of commit 8ab828f^)")
    n_tombstones = _count_user_tombstones()
    row("tombstones in the user DB", n_tombstones)
    # Silent below the threshold: a modest residue of orphan vectors is the
    # normal cost of the lazy vector cache and reporting it is noise.  A vector
    # store keyed differently from the record store, on the other hand, orphans
    # essentially ALL of its entries, so the threshold is what separates the two.
    # Report only -- it does not enter `problems` and must not move the exit code.
    ORPHAN_VECTOR_WARN_AT = 10_000
    n_orphan_vectors = _count_vectors_with_no_visible_record()
    if n_orphan_vectors > ORPHAN_VECTOR_WARN_AT:
        row("vectors whose record is gone", n_orphan_vectors,
            "(a missed invalidation; run remove again)")
        print(f"      !! {n_orphan_vectors} is far past the {ORPHAN_VECTOR_WARN_AT} at which this "
              "stops looking like\n"
              "         missed invalidations. Check that the vector store is keyed the same "
              "way as\n"
              "         semantics.lmdb — a whole-store key change leaves exactly this trace.")

    from Isabelle_Semantic_Embedding.semantic_interpretation import eff_residue

    residue = eff_residue()
    n_stale = sum(n for n, _ in residue.values())
    print("\n[needs re-interpretation]")
    row("entity stale under eff* in a finished theory", n_stale)
    if n_stale:
        names = _load_theory_names()
        # Most entities first; theorem-alikes whose theory is not identified last.
        for theory, (n, pending) in sorted(
                residue.items(), key=lambda pair: (pair[0] is None, -pair[1][0], pair[0] or b"")):
            label = (f"{names.get(theory, 'theory not in the registry')} ({theory.hex()[:8]})"
                     if theory is not None else "theory not identified")
            unit = "entity" if n == 1 else "entities"
            note = f", {pending} marked for the judge" if pending else ""
            print(f"      {label}: {n} {unit}{note}")
        print("Some semantic records are stale. The theories listed above identify where\n"
              "staleness was detected; they are not a list of roots to re-run. Re-run\n"
              "collection using the full set of roots used to build this database:\n\n"
              "  isabelle-semantics collect --migrate-on-hash-change --reinterpret <roots>")

    db_bytes = os.path.getsize(os.path.join(SEMANTICS_DB_PATH, "data.mdb"))
    pct = 100.0 * db_bytes / SEMANTICS_MAP_SIZE
    print(f"\n  semantics.lmdb size {db_bytes / 1024 ** 2:.1f} MiB / "
          f"{SEMANTICS_MAP_SIZE / 1024 ** 3:.0f} GiB map_size ({pct:.1f}%)"
          f"{'   ** writes fail once this reaches 100% **' if pct > 80 else ''}")

    problems = (len(missing_from_index) + len(stale_in_index)
                + len(c.xor_mismatches) + c.legacy_xor + n_stale)

    if args.fix:
        repaired = 0
        if c.xor_mismatches:
            print("\n--fix: re-keying records whose XOR prefix disagrees with their constituents...")
            moved, conflicts, rewritten = Semantic_DB.repair_xor_prefixes(c.xor_mismatches)
            for bad, good in moved:
                print(f"  moved {bad.hex()[:24]}… -> {good.hex()[:24]}…")
            if rewritten:
                print("  rewrote 1 template_uk pointer to a moved record" if rewritten == 1
                      else f"  rewrote {rewritten} template_uk pointers, each to a moved record")
            repaired += len(moved)
            for bad in conflicts:
                print(f"  CONFLICT, left alone: {bad.hex()} — the correct key already holds "
                      f"a different record", file=sys.stderr)
        if missing_from_index or stale_in_index or repaired:
            print("\n--fix: rebuilding the experience index...")
            # The index is derived, so one rebuild subsumes every index-level
            # discrepancy: the entries missing above, the stale ones, and the
            # re-keyed experiences just moved by repair_xor_prefixes.
            n = Semantic_DB.rebuild_experience_index()
            print(f"  Rebuilt from {n} EXPERIENCE record(s) in semantics.lmdb.")
            repaired += len(missing_from_index) + len(stale_in_index)
        problems -= repaired

    print()
    if problems:
        print("1 problem remains." if problems == 1 else f"{problems} problems remain.")
        sys.exit(1)
    print("All checks passed.")


# ---------------------------------------------------------------------------
# status / pull / export  (the snapshot artifact surfaces)
# ---------------------------------------------------------------------------

def _run_fail_fast(fn, *a, **kw) -> None:
    """Run a snapshot_sync entry point under this script's fail-fast contract:
    every subcommand is typed by a human at a terminal, so an incompatible
    snapshot or a busy installer must stop the run with a non-zero exit."""
    from Isabelle_Semantic_Embedding.snapshot_sync import SnapshotError
    try:
        fn(*a, **kw)
    except SnapshotError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_status(args: argparse.Namespace) -> None:
    from Isabelle_Semantic_Embedding import snapshot_sync
    _run_fail_fast(snapshot_sync.status)


def cmd_pull(args: argparse.Namespace) -> None:
    from Isabelle_Semantic_Embedding import snapshot_sync
    _run_fail_fast(snapshot_sync.install_system_db, afp_vectors=args.afp_vectors,
                   force=args.force)


def cmd_post_install_system_db(args: argparse.Namespace) -> None:
    """Run the system-upgrade purge.  THE ENTRY POINT OF THE CONDA POST-LINK HOOK.

    Called by isabelle-semantic-data's post-link script, which fires exactly when
    the payload changes.  That timing is what
    makes the whole design cheap: no remembered created_at, no comparison, no
    bootstrap case, no marker file, no per-process check, and none of the
    deadlock hazard a lazy trigger inside validated_system_db() would have
    created.

    IT MUST EXIT 0 ON EVERY PATH.  A nonzero post-link makes conda roll the whole
    install back (measured on this project's own CI, run 29637825807) -- so a
    machine whose cache directory is unreadable would lose the data package
    entirely rather than merely skip a cache cleanup.  Hence the bare except:
    this is the one entry point where the §8 "report and raise" policy is
    inverted, by entry point and not by policy.

    Output on success is not reliably displayed (conda-build swallows post-link
    stdout), so printing is best-effort; the exit status is the contract."""
    try:
        from Isabelle_Semantic_Embedding.semantics import (
            purge_vectors_without_a_user_record)
        n = purge_vectors_without_a_user_record()
        if n:
            print(f"Dropped {n} cached vector{'' if n == 1 else 's'} that the previous "
                  f"semantic database supplied the text for.")
    except Exception as e:
        print(f"[Semantic_Embedding] Could not clean the vector cache after the "
              f"semantic database was installed: {e}\n"
              f"The database itself was installed correctly.  Stale cached "
              f"vectors may be used until this is re-run:\n"
              f"    isabelle-semantics post-install-system-db",
              file=sys.stderr)
    sys.exit(0)


def cmd_export(args: argparse.Namespace) -> None:
    _require_db()
    from Isabelle_Semantic_Embedding import snapshot_sync
    _run_fail_fast(snapshot_sync.export, args.outdir)


# ---------------------------------------------------------------------------
# collect
# ---------------------------------------------------------------------------

async def stream_app_messages(c, sink=None) -> bool:
    """Print an Isa-REPL app's streamed output until its terminating unit arrives,
    and say whether anything came through as an error.

    One reader for every app registered through
    Tools/semantic_interpretation_app.ML's shared framing (`collect`,
    `backfill_positions`, ...): they all stream packString messages, mark failures
    with an "ERROR:" prefix, and finish with packUnit.

    `sink`, if given, receives every decoded message as well.  The position
    backfill keeps the stream on disk: its per-theory lines are the only way to
    attribute leftover records to theories afterwards, since a record cannot name
    the theory that produced it (archive/plans/ENTITY_POSITION_PLAN.md §8.4)."""
    def _emit(text: str, err: bool = False) -> None:
        print(text, file=sys.stderr if err else sys.stdout, flush=True)
        if sink is not None:
            sink(text)

    has_error = False
    try:
        while True:
            raw = await c._feed_and_unpack()
            if isinstance(raw, (list, tuple)) and len(raw) == 2:
                msg, err = raw
                if err is not None and err != ():
                    err_str = err.decode("utf-8") if isinstance(err, bytes) else str(err)
                    _emit(err_str, err=True)
                    has_error = True
                    continue
                if msg is None or msg == ():
                    if (msg is None or msg == ()) and (err is None or err == ()):
                        break
                    continue
                if isinstance(msg, bytes):
                    msg = msg.decode("utf-8", errors="replace")
                if isinstance(msg, str):
                    if msg.startswith("ERROR:"):
                        _emit(msg, err=True)
                        has_error = True
                    else:
                        _emit(msg)
            elif raw is None:
                break
            else:
                _emit(f"[unexpected: {raw!r}]")
    except Exception as e:
        print(f"Connection error: {e}", file=sys.stderr, flush=True)
        raise
    return has_error


def cmd_collect(args: argparse.Namespace) -> None:
    if args.re_embed and args.reinterpret:
        print("Error: --re-embed and --reinterpret are mutually exclusive.",
              file=sys.stderr)
        sys.exit(1)
    if args.re_embed and not args.embed_models:
        print("Error: --re-embed requires --embed-models.", file=sys.stderr)
        sys.exit(1)
    if args.dry_run and not args.migrate_on_hash_change:
        print("Error: --dry-run requires --migrate-on-hash-change.", file=sys.stderr)
        sys.exit(1)
    if args.dry_run and args.embed_models:
        print("Error: --dry-run and --embed-models are mutually exclusive (a dry run "
              "writes nothing).", file=sys.stderr)
        sys.exit(1)

    import asyncio

    # Interpretation phase (needs the REPL + RPC host). --re-embed skips it entirely
    # and goes straight to the offline embed below — no Isabelle required.
    if not args.re_embed:
        import threading
        import time
        import Isabelle_RPC_Host
        import Isabelle_Semantic_Embedding.semantic_interpretation as si
        # Only when the user actually asked for one: left empty, the Isabelle
        # config option / environment / default chain decides (see
        # semantic_interpretation._resolve_driver).
        si.interpretation_driver_override = args.driver
        from IsaREPL import Client

        import socket
        host, port = args.rpc_addr.split(":")
        port = int(port)
        rpc_already_running = False
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            rpc_already_running = s.connect_ex((host, port)) == 0

        if rpc_already_running:
            print(f"RPC server already running on {args.rpc_addr}, reusing.", flush=True)
        else:
            logger = Isabelle_RPC_Host.mk_logger_(args.rpc_addr, None)
            rpc_thread = threading.Thread(
                target=Isabelle_RPC_Host.launch_server_,
                args=(args.rpc_addr, logger), daemon=True)
            rpc_thread.start()
            time.sleep(1)

        async def main():
            async with Client(args.repl_addr, args.session, timeout=None) as c:
                await c.set_register_thy(False)
                print("Loading theories...", flush=True)
                fullnames = await c.load_theory(
                    list(args.theory) + ["Semantic_Embedding.Semantic_Collection_App"])
                print(f"Loaded: {fullnames}", flush=True)
                targets = fullnames[:-1]   # drop the Semantic_Collection_App entry

                print("Running app...", flush=True)
                await c.run_app("Semantic_Store.collect")
                # Interpret-only protocol: (theory_names, force, migrate, dry_run).
                # Concurrency width is the REPL's own -o threads=N; there is no
                # per-call override.
                await c._write(targets, args.reinterpret, args.migrate_on_hash_change,
                               args.dry_run)

                has_error = await stream_app_messages(c)

                if has_error:
                    print("Failed.", file=sys.stderr)
                    sys.exit(1)
                elif not args.dry_run:      # a dry run interpreted nothing
                    print("Interpretation done.")

        asyncio.run(main())

    # Embed phase (option D): Python-side whole-DB completeness, offline.
    models = [m.strip() for m in args.embed_models.split(",") if m.strip()] \
        if args.embed_models else []
    if models:
        asyncio.run(_embed_models(models, driver="", base_url="",
                                  force=args.re_embed, yes=args.yes_embed))


# ---------------------------------------------------------------------------
# embed
# ---------------------------------------------------------------------------

def _purge_experience_vectors() -> int:
    """Delete every EXPERIENCE vector from EVERY ``vector_*.lmdb`` (plan §5 migration).

    Experience keys are 32 bytes, XOR-prefixed, with the kind tag at byte 16 (the same
    judgment `_Semantic_DB._scan_experiences` uses), so they are recognized from the key
    alone -- which means this also removes ORPHANS (vectors whose record is gone). A
    force re-embed alone cannot: it only overwrites keys still present in Semantic_DB,
    and it only touches the models named on the command line, leaving old-convention
    vectors alive in every other store (where `contains()` would then keep `_auto_embed`
    from ever refreshing them). Purging everywhere and re-embedding is what makes the
    single document-text convention actually hold across models: unnamed stores simply
    backfill lazily under the new convention (Del1's asymmetry).

    Returns the number of vectors deleted."""
    from Isabelle_Semantic_Embedding.semantics import _iter_vector_store_envs
    from Isabelle_RPC_Host.universal_key import EntityKind
    tag = int(EntityKind.EXPERIENCE)
    deleted = 0
    for env in _iter_vector_store_envs():
        to_delete: list[bytes] = []
        with env.begin() as txn:
            for k, _ in txn.cursor():
                k = bytes(k)
                if len(k) == 32 and k[16] == tag:
                    to_delete.append(k)
        if to_delete:
            with env.begin(write=True) as txn:
                for k in to_delete:
                    txn.delete(k)
            deleted += len(to_delete)
    return deleted


def _parse_kinds(spec: str) -> 'set | None':
    """Parse a comma-separated EntityKind list (e.g. 'experience,theorem') to a set,
    or None for 'all'. Unknown names are a hard error listing the valid ones."""
    from Isabelle_RPC_Host.universal_key import EntityKind
    spec = (spec or "").strip()
    if not spec:
        return None
    out = set()
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.add(EntityKind[tok.upper()])
        except KeyError:
            valid = ", ".join(k.name.lower() for k in EntityKind)
            raise SystemExit(f"unknown kind {tok!r}; valid kinds: {valid}")
    return out


async def _embed_models(models: list[str], *, driver: str, base_url: str,
                        force: bool, yes: bool, kinds: 'set | None' = None) -> None:
    """Make vector_MODEL complete w.r.t. semantics.lmdb, for each model.

    Config resolution + per-model store construction + the CLI's report/warn/confirm
    hooks around the shared ``complete_vector_store`` routine (semantics.py), which
    owns the scan/partition/batch logic and the progress strings.  Drives the scan
    off the Semantic_DB singleton (never a second lmdb.open of semantics.lmdb).
    Non-interactive without ``yes`` and with real work to do is a hard error, never
    a silent skip or an input() hang. Text is derived per (key, record) by
    embed_records -> document_text_of; this tool never assembles it."""
    from Isabelle_Semantic_Embedding.semantics import (
        Semantic_Vector_Store, _resolve_embedding_config_env,
        _collect_embed_candidates, complete_vector_store)
    from Isabelle_Semantic_Embedding.semantic_embedding import make_embedding_provider
    env_driver, env_base_url, _ = _resolve_embedding_config_env()
    driver = driver or env_driver
    base_url = base_url or env_base_url

    async def report(msg: str) -> None:
        print(msg, flush=True)

    async def warn(msg: str) -> None:
        print(msg, file=sys.stderr, flush=True)

    async def confirm(n: int, total: int, chars: int) -> bool:
        if yes:
            return True
        if sys.stdin.isatty():
            return input("Proceed? [y/N] ").strip().lower() == "y"
        # sys.exit is a CLI-only concern and stays in this hook --
        # complete_vector_store itself never exits the process.
        print(f"Refusing to embed {n} entities non-interactively; pass --yes "
              f"(or --yes-embed to `collect`).", file=sys.stderr)
        sys.exit(1)

    candidates = _collect_embed_candidates(kinds)
    for model in models:
        provider = make_embedding_provider(driver, base_url, model)
        store = Semantic_Vector_Store(emb_provider=provider, connection=None)
        await complete_vector_store(
            store, candidates, force=force, label=model,
            report=report, warn=warn, confirm=confirm)


def cmd_embed(args: argparse.Namespace) -> None:
    """Make vector_MODEL complete w.r.t. semantics.lmdb, offline (no Isabelle)."""
    _require_db()
    import asyncio
    from Isabelle_RPC_Host.universal_key import EntityKind
    kinds = _parse_kinds(args.kinds)
    yes = args.yes
    # §5 migration: `--kinds experience --force` must first PURGE every experience vector
    # from EVERY vector_*.lmdb -- otherwise old-convention vectors survive in the stores
    # not named here (and orphans survive everywhere), and `contains()` would keep
    # `_auto_embed` from ever refreshing them. See _purge_experience_vectors.
    #
    # The purge is DESTRUCTIVE, so its confirmation must happen HERE, before it runs --
    # NOT in _embed_models, whose gate sits after it. Otherwise every abort path
    # ("Aborted." on a declined prompt; "Refusing ... non-interactively" + exit 1) would
    # report that nothing was done while the vectors were already gone.
    if args.force and kinds == {EntityKind.EXPERIENCE}:
        if not yes:
            if not sys.stdin.isatty():
                print("Refusing to purge and re-embed experience vectors "
                      "non-interactively; pass --yes.", file=sys.stderr)
                sys.exit(1)
            if input("This DELETES every experience vector from every vector_*.lmdb, "
                     "then re-embeds them. Proceed? [y/N] ").strip().lower() != "y":
                print("Aborted.")
                return
            yes = True           # confirmed here; don't prompt again per model below
        n = _purge_experience_vectors()
        print(f"Purged {n} experience vector(s) from all vector_*.lmdb; re-embedding "
              f"the named model(s) now (other models backfill lazily).")
    asyncio.run(_embed_models(args.models, driver=args.driver, base_url=args.base_url,
                              force=args.force, yes=yes, kinds=kinds))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    """Console entry point (``isabelle-semantics``).

    The parser and dispatch used to run at import time, which is fine for
    ``python isabelle_semantics.py`` and impossible for an entry point: importing
    the module would parse argv and exit.  Wrapped so it can be both.
    """
    parser = argparse.ArgumentParser(
        description="Manage the Isabelle semantic interpretation database.")
    sub = parser.add_subparsers(dest="command", required=True)

    # collect
    p_collect = sub.add_parser("collect", help="Collect semantic interpretations for theories")
    p_collect.add_argument("theory", nargs="+",
        help="Theory name(s) to interpret (e.g., HOL.List HOL.Map). Their ancestor cones "
             "are merged and interpreted under one DAG.")
    p_collect.add_argument("--repl-addr", default="127.0.0.1:6666", help="Isa-REPL server address")
    p_collect.add_argument("--rpc-addr", default="127.0.0.1:27182", help="RPC host address")
    p_collect.add_argument("--session", default="HOL", help="Session qualifier for theory name resolution")
    p_collect.add_argument("--driver", default="",
        help="Agent backend and model for semantic interpretation, as "
             "'<Driver>[.<model>]' (e.g. 'ClaudeCode', 'Codex.gpt-5.6-sol'); the "
             "model part is optional and defaults to that backend's own. Outranks "
             "the Isabelle config option Semantic_Embedding.interpretation_driver "
             "and the INTERPRETATION_DRIVER environment variable; unset means let "
             "those decide (default: ClaudeCode). REQUIRES the REPL server to have "
             "been started with RPC_Host set to this --rpc-addr: this setting is "
             "delivered in-process, and with RPC_Host unset Isabelle starts an RPC "
             "host of its own, which never sees it.")
    p_collect.add_argument("--embed-models", default="",
        help="Comma-separated canonical (HuggingFace) embedding model names "
             "(e.g., 'Qwen/Qwen3-Embedding-8B'). NOTE: all listed models are embedded "
             "via the one active driver+base_url, so they must be served by the same "
             "endpoint.")
    p_collect.add_argument("--reinterpret", action="store_true",
        help="Re-interpret already-finished theories to pick up new entities")
    p_collect.add_argument("--migrate-on-hash-change", action="store_true",
        help="When a theory is first seen under a new hash, copy from its previous "
             "generation every entity whose definition and dependencies kept their "
             "meaning, and re-interpret the rest (the semantic change gate decides what "
             "propagates). Persistent theories then also carry semantic digests. Release "
             "builds only; the build store always runs with it.")
    p_collect.add_argument("--dry-run", action="store_true",
        help="Scan and migrate in memory, but write nothing, ask the LLM nothing and "
             "mark nothing; print per theory what a live run would send and why.")
    p_collect.add_argument("--re-embed", action="store_true",
        help="Re-embed vectors for --embed-models (force, whole DB), not just the missing ones")
    p_collect.add_argument("--yes-embed", action="store_true",
        help="Proceed with the chained embed without confirmation (needed when stdin is not a "
             "TTY, e.g. in a fleet).")
    # Interpretation runs on Isabelle's future worker pool, so its DAG width is the REPL's own
    # `-o threads=N` (Multithreading.max_threads). Start the REPL with the width you want:
    #   isabelle REPL -l <SESSION> -o threads=32 127.0.0.1:6666 <outdir>

    # list
    p_list = sub.add_parser("list", help="List all theories in the semantic database")

    # experiences
    sub.add_parser("experiences", help="List the stored experiences of both layers")

    # remove
    p_remove = sub.add_parser("remove", help="Remove theories or experiences from the database")
    p_remove.add_argument("identifiers", nargs="+",
        help="Theory names, universal key hex prefixes (from 'list' output), or full "
             "experience keys (from 'experiences' output)")
    p_remove.add_argument("--force", action="store_true", help="Skip confirmation prompt")

    # prune (CHECK_OUTDATE_PLAN §10)
    p_prune = sub.add_parser("prune",
        help="Remove OLD GENERATIONS of the named theories (dry run by default)")
    p_prune.add_argument("identifiers", nargs="*",
        help="Theory names (long, or unambiguous base names)")
    p_prune.add_argument("--all", action="store_true",
        help="Every theory that has prunable old generations")
    p_prune.add_argument("--keep", type=int, default=1, metavar="N",
        help="How many newest generations survive per theory (default 1)")
    p_prune.add_argument("--apply", action="store_true",
        help="Actually delete (the default is a dry run)")
    p_prune.add_argument("--yes", action="store_true",
        help="With --apply: skip the confirmation prompt")
    p_prune.add_argument("--no-backup", action="store_true",
        help="With --apply: skip the rolling semantics.lmdb backup")
    p_prune.add_argument("--current-from", choices=["store", "repl"],
        default="store",
        help="What decides the current generation: the registry's newest "
             "timestamp (store, default) or a live REPL session (repl)")
    p_prune.add_argument("--repl-addr", default=None,
        help="With --current-from repl: the Isa-REPL address")
    p_prune.add_argument("--session", default=None,
        help="With --current-from repl: the session name")

    # orphans (CHECK_OUTDATE_PLAN §10)
    p_orphans = sub.add_parser("orphans",
        help="Read-only report of records attributable to no known theory name")
    p_orphans.add_argument("--limit", type=int, default=50, metavar="N",
        help="How many orphans to list (default 50)")
    p_orphans.add_argument("--system", action="store_true",
        help="Report on the read-only system layer instead of the user layer")

    # reindex
    p_reindex = sub.add_parser("reindex",
        help="Rebuild experience_index.lmdb from the EXPERIENCE records in semantics.lmdb")

    # fsck
    p_fsck = sub.add_parser("fsck", help="Check semantics.lmdb invariants")
    p_fsck.add_argument("--fix", action="store_true",
        help="Repair the derived artefacts: rebuild the experience index, and re-key "
             "records whose XOR prefix disagrees with their constituent list.")
    p_fsck.add_argument("--system", action="store_true",
        help="Report on the read-only system DB instead of the user DB (no --fix).")

    # embed
    p_embed = sub.add_parser("embed",
        help="Embed every interpreted entity that lacks a vector for MODEL, over the whole "
             "database (offline; no Isabelle). Incremental.")
    p_embed.add_argument("models", nargs="+", metavar="MODEL",
        help="Canonical (HuggingFace) names of the embedding models, e.g. 'Qwen/Qwen3-Embedding-8B'. "
             "All are served by the one active driver+base_url.")
    p_embed.add_argument("--yes", action="store_true",
        help="Proceed without the confirmation prompt (required when stdin is not a TTY).")
    p_embed.add_argument("--force", action="store_true",
        help="Re-embed even entities that already have a vector for the model.")
    p_embed.add_argument("--kinds", default="",
        help="Comma-separated EntityKinds to restrict to (e.g. 'experience'); default all. "
             "Use '--kinds experience --force' for the §5 experience-vector migration "
             "(re-embed every experience under the single document-text convention).")
    p_embed.add_argument("--driver", default="",
        help="Override the embedding driver class (else env EMBEDDING_DRIVER / default).")
    p_embed.add_argument("--base-url", dest="base_url", default="",
        help="Override the embedding endpoint base_url, version segment included, "
             "e.g. https://api.openai.com/v1 (else env EMBEDDING_BASE_URL / default).")

    # status
    p_status = sub.add_parser("status",
        help="Show the system and user layers of the semantic database (offline)")

    # pull
    p_pull = sub.add_parser("pull",
        help="Install or update the read-only system DB from the conda channel "
             "into <cache>/system (manual, explicit; atomic swap)")
    p_pull.add_argument("--afp-vectors", action="store_true",
        help="Also install the embedding vectors of the AFP, which are otherwise "
             "computed when a query first needs them. Later pulls keep them up to date; "
             "to drop them, delete <cache>/system/vec-afp.")
    p_pull.add_argument("--force", action="store_true",
        help="Install even when the installed snapshot already matches the channel.")

    # post-install-system-db  (the conda post-link hook's entry point)
    sub.add_parser("post-install-system-db",
        help="Drop cached vectors the replaced system database supplied the text "
             "for. Run automatically when the semantic database is installed; "
             "always exits 0.")

    # export
    p_export = sub.add_parser("export",
        help="Rewrite the store at SEMANTIC_DB_DIR into the payloads of the two data "
             "packages: tombstones and superseded generations dropped, experience index "
             "rebuilt, manifests stamped, gates run. Used by the release; offline.")
    p_export.add_argument("outdir", help="Output directory (must be empty or absent)")

    # The public search site's export and page pipeline live in
    # contrib/isasearch-web (site_export.py there); no subcommand here.

    args = parser.parse_args()
    {"collect": cmd_collect, "list": cmd_list, "experiences": cmd_experiences,
     "remove": cmd_remove,
     "prune": cmd_prune, "orphans": cmd_orphans,
     "reindex": cmd_reindex, "fsck": cmd_fsck, "embed": cmd_embed,
     "status": cmd_status, "pull": cmd_pull, "export": cmd_export,
     "post-install-system-db": cmd_post_install_system_db}[args.command](args)


if __name__ == "__main__":
    main()
