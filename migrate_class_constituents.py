#!/usr/bin/env python3
r"""Move the theorem and rule records of one user layer to the keys that count sort
classes as constituents, once (2026-12-14).

`Universal_Key.compute_constituents` now also takes the declaring theory of every
class in a proposition's sorts, so a theorem/rule key's prefix changes wherever such
a theory is not already a constituent.  A record's `deps` hold the keys of exactly
those classes (semantic_digest.ML `deps_of_term`), and a class key's first 16 bytes
are its declaring theory's hash: the new constituent list follows from the record
alone -- the old list plus, for each class theory missing from it, its (long name
from the theory-hash registry, hash), sorted by name as ML sorts it.

Two steps, each an existing operation: `backfill_field("theory_constituents", ...)`
extends the lists; each extended record then disagrees with its prefix, which
`check_consistency` reports and `repair_xor_prefixes` repairs (the record, its
vectors, the `template_uk` pointers to it).  The repair also re-keys any
disagreement already present, as `isabelle-semantics fsck --fix` would; the report
counts those apart.  An interrupted run is finished by running it again.  The dry
run reports the repair's own plan (`plan_xor_repair`) for both kinds.  These checks
re-read the stored lists; the check against the new library is a dry collect under
it after the run.

Left alone: records without `deps` (the previous Isabelle generation, whose keys the
library no longer computes), tombstones, and records naming a class theory the
registry cannot name.  A key that two homonymous theories' statements shared keeps
its one record at the key its deps name; the other statement has no record, and its
theory stays finished, until that theory is collected again with --reinterpret.
Refuses when a system layer is installed: the backfill's copy-up would copy system
records into the user layer.  A backup (`backup_store`) comes first.  It covers
semantics.lmdb only: restoring it puts the moved records back at their old keys,
whose vectors the run tombstoned (the vectors stay at the new keys); after a restore,
either those records are re-embedded on demand, or running this again moves them to
the new keys and their vectors once more.  Nothing else may write semantics.lmdb for
the duration.

    python migrate_class_constituents.py --dry-run --report dry.json
    python migrate_class_constituents.py --report run.json
"""

import argparse
import json
import os
from collections import Counter

from Isabelle_RPC_Host.universal_key import EntityKind, is_thm_rule_key, xor_theory_prefix
from Isabelle_Semantic_Embedding import theory_hash_registry
from Isabelle_Semantic_Embedding._paths import semantic_DB_dir
from Isabelle_Semantic_Embedding.semantics import Semantic_DB, backup_store
from Isabelle_Semantic_Embedding.snapshot_sync import validated_system_db

CLASS = int(EntityKind.CLASS)
EXAMPLES = 5


def plan() -> 'tuple[list[tuple[bytes, list[tuple[str, bytes]]]], dict]':
    """The constituent lists to write and their counts, from one walk of the user
    layer (the guard leaves no system layer)."""
    names = {h: theory_hash_registry.decode_entry(v)[0]
             for h, v in theory_hash_registry.iter_items()}
    writes = []
    added: Counter = Counter()
    unnamed: Counter = Counter()
    counts = Counter()
    examples = []
    for k, v in Semantic_DB.iter_items():
        if len(k) <= 16 or not is_thm_rule_key(k):
            continue
        rec = Semantic_DB._decode(v)
        if rec.deps is None or rec.theory_constituents is None:
            counts["without deps"] += 1
            continue
        counts["with deps"] += 1
        have = {h for _, h in rec.theory_constituents}
        missing = {bytes(d[:16]) for d in rec.deps if len(d) > 16 and d[16] == CLASS} - have
        if not missing:
            continue
        if not missing <= names.keys():
            unnamed.update(h.hex() for h in missing - names.keys())
            counts["a class theory the registry cannot name"] += 1
            continue
        new = sorted([*rec.theory_constituents, *((names[h], h) for h in missing)])
        writes.append((k, new))
        added.update(names[h] for h in missing)
        if len(examples) < EXAMPLES:
            examples.append([rec.name, sorted(names[h] for h in missing)])
    report = {**counts, "lists to extend": len(writes),
              "class theories added, most often": added.most_common(15),
              "unnamed class theory hashes": sorted(unnamed),
              "examples": examples}
    return writes, report


def main(argv: 'list[str] | None' = None) -> dict:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", required=True, help="where the JSON report is written")
    ap.add_argument("--dry-run", action="store_true", help="count and report; write nothing")
    args = ap.parse_args(argv)

    if validated_system_db() is not None:
        raise SystemExit("refusing: a system layer is installed (no override)")
    backup = None
    if not args.dry_run:
        # Before this process opens the store (backup_store's precondition).
        backup = backup_store(os.path.join(semantic_DB_dir(), "semantics.lmdb"))
        print(f"backup: {backup}", flush=True)

    present = Semantic_DB.check_consistency().xor_mismatches
    writes, report = plan()
    report = {"dry_run": args.dry_run, "backup": backup,
              "prefix disagreements already present": len(present), **report}
    if args.dry_run:
        # A predicted key overrides a present one: the live run re-scans after the
        # backfill, so the extended list decides.
        repair = Semantic_DB.plan_xor_repair((dict(present) | {
            k: xor_theory_prefix([h for _, h in new]) + k[16:] for k, new in writes}).items())
        report["repair"] = {"to move": len(repair.moves),
                            "conflicts": [bad.hex() for bad in repair.conflicts],
                            "template_uk to rewrite": len(repair.pointers)}
    else:
        hit, missing = Semantic_DB.backfill_field("theory_constituents", writes)
        c = Semantic_DB.check_consistency()
        moved, conflicts, rewritten = Semantic_DB.repair_xor_prefixes(c.xor_mismatches)
        if c.experience_keys:
            Semantic_DB.rebuild_experience_index()
        again, _ = plan()
        report["write"] = {
            "constituent lists extended": hit, "missing": missing,
            "moved": len(moved), "template_uk rewritten": rewritten,
            "conflicts": [bad.hex() for bad in conflicts],
            "prefix disagreements left": len(Semantic_DB.check_consistency().xor_mismatches),
            "taken by a second plan": len(again)}
    with open(args.report, "w") as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    print(json.dumps({k: v for k, v in report.items() if k != "examples"},
                     indent=1, ensure_ascii=False))
    if not args.dry_run and any(report["write"][k] for k in (
            "missing", "conflicts", "prefix disagreements left", "taken by a second plan")):
        raise SystemExit(f"verification FAILED; report: {args.report}")
    return report


if __name__ == "__main__":
    main()
