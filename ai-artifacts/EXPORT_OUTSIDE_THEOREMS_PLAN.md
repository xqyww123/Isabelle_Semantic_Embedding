# The export leaves out theorems declared outside the distribution and the AFP

Status: implemented (2026-12-30). The two documents of the search site (§6) are left to its own
session.
Scope: one change to the test of what a published artifact holds (`snapshot_sync.py`).
It comes from `DECLARED_INTERPRETATION_PLAN.md` (cited as DI) §1 item 11, and stands without it.
Code read at Semantic_Embedding `05054a4`.

## 0. Terms

- **the library**: the theories of the Isabelle distribution and of the AFP.
- **outside**: of a record, that its position is an absolute path. `Entity_Position.portable_path`
  stores `~~/…` for a file of the distribution, `$AFP/…` for one of the AFP, and the absolute
  path for every other file.
- **a named record**: a constant, type, class, locale, collection or proof method. Its key begins
  with the hash of the theory that declares it.
- **a theorem's record**: a theorem, or one of the four kinds of rule. Its key names the theories
  of the constants, types and classes in the statement (its constituents), not the theory that
  states it; one statement has one record of each kind.

## 1. Owner's decisions (verbatim; UTC)

1. The export is repaired by a plan of its own (2026-12-27, 10:08:18): 「可以，按你建议来」.
2. What is published (2026-12-28, 08:51:36): 「的确我们只发布 AFP 系统库等数据」.
3. A record keeps the name and the position of its last writer (2026-12-28, 08:51:58):
   「谁后写就显示谁 这不是挺好的吗？」. So a theory that restates a statement of the library writes
   its own name and position.
4. The one change of §3 (2026-12-28, 08:54:19): 「可以，写小方案吧」.

## 2. The problem (before this change)

- `export` stops when a record to be shipped is outside, and says: "Remove these theories
  (`isabelle-semantics remove`), or collect them from $AFP."
- `remove T` finds a named record by its key and a theorem's record by its constituents. A
  theorem of `T` whose statement uses only entities of the library does not have `T` among its
  constituents. `remove` does not reach it, and the export stops again.
- Example: `Auto_Sledgehammer.strip_Trueprop_eq`, `P ≡ Q ⟹ P ≡ Q`, has the constituents
  `HOL.HOL` and `Pure`.
- The search site's export (`contrib/isasearch-web/src/site_export.py`) has no such stop. It takes
  the same test of what ships, so it would publish the record with its absolute path.
- A theory under edit meets this with every lemma that uses only entities of the library, and
  with a text it declares for a theorem of the library (DI §4.4 item 5).

Measured on this machine's store (2026-12-27, read-only), over the records the export would ship:
outside were 20 named records, all of `Auto_Sledgehammer`, `Minilang` and `Minilang_AoA`, and 6
theorems, one of which (the example) `remove` does not reach.

## 3. The change

1. `_withheld_reason` gets a fourth reason, `"outside"`, tested last: the key is a theorem's
   (`is_xor_prefixed_key`) and its record's position is outside.
   - It is the one test of what a published artifact holds, so the records, the vectors and the
     search site follow it with no change of their own.
   - The position is read from the stored tuple, `unpack_fields(val)[F_POSITION]`, without
     decoding the record: 0.2 s for the 59,204 theorem records of this store.
   - `_position_tree` takes the position in place of the record; its three callers pass
     `rec.position`.
   - An experience's record has no position and is not touched. Neither is a member of a
     collection without a position (956 in this store, none of an outside collection).
2. `export` reports them by name, all of them and each name once; the number counts names, not
   records:
   `left out 2 theorems declared outside the distribution and the AFP: A.foo, A.bar`
   (`left out 1 theorem declared …`). The line comes after the stop of item 3, so it lists what a
   finished export left out, and no theorem that a `remove` is about to delete.
3. An outside named record stops the export as today, with the same message. Its remedy now
   works for every record the message counts.

## 4. Accepted limits

1. When an outside theory was the last to write the record of a library's theorem, that theorem
   is missing from the package and from the search site. The library's theory still ships as
   completely interpreted, so a user's semantic search does not find the theorem until the user
   forces a run over that theory.
   - The export's log names it, under the outside theory's name.
   - Counted over all generations of this store: 13,303 statements have an outside record, and
     17 of them also have a library's record, in another generation. None of the 17 outside
     records is of the current generation.
   - To bring one back: delete that one record (`Semantic_DB.delete(key)`, which takes its
     vectors along), then `collect --reinterpret` the library's theory that states it. The forced
     run alone finds the record fresh and leaves it.
   - `remove` of a constituent is no remedy. It also deletes what other theories state about the
     constituent's entities, and a new collect of the constituent does not write that again: of
     the 2,743 theorem records that name `HOL.Int`, 2,242 are other theories'.
   - A migrating collect under a new hash brings it back by itself: its copy takes the scanning
     theory's name and position (`migration.py`, pass 1).
2. The mark that says a theory is completely interpreted has no position, so an outside theory's
   mark ships unless the theory was removed. This is so today for a theory without records. With
   this change it also holds for a theory whose only records are theorems about the library: a
   user who has that theory under the same hash gets no interpretation of these theorems. The
   remedy is `remove` before the export, which deletes the mark.
3. A nameless theorem that an outside theory adds to a library's collection
   (`foo[THEN DERIV_cong, derivative_eq_intros]`) is stored without a position, under the
   collection's name and an index, and ships. This is so today; the store does not say who
   added it.

## 5. Rejected

- **Leaving out the named records too.** `remove` works for them, and it also deletes the
  theory's mark, which must not ship without its records.
- **Making `remove` find the theorems by their position.** The store does not say which theory a
  file belongs to, and `remove` would delete a library's theorem that the outside theory wrote
  last.
- **Shipping them without the path.** They are the outside theory's content, under a name the
  user does not have.

## 6. Tests and documents

`tests/test_data_packages.py`:

- a theorem over `HOL.List` with an absolute path, its introduction rule under the same name, and
  an outside theorem that names a superseded hash: the export succeeds; none of the records and
  vectors is in a payload; the log names the first theorem once and the superseded one not at
  all;
- such a theorem beside an outside constant: the export stops, and the message counts the
  constant's file only.

That a theorem with `~~/…`, with `$AFP/…` or without a position ships is already tested
(`test_superseded_hashes_stay_behind_everywhere`). The test of the stop
(`test_a_record_from_outside_the_two_trees_stops_the_export`) uses a constant and stays.

Documents:

- `RELEASE.md` step 4: the names of the theorems left out are reported to the owner, all of them;
  the line cannot tell which of them the library also states.
- `AFP_VECTORS_PACKAGE_PLAN.md` §3.1: the export leaves such a theorem out, with a pointer to this
  plan.
- The docstrings of `_withheld_reason` and `export`.
- Of the search site, for its own session to change: the table of counts in
  `isasearch-web/docs/RELEASE.md` (a row for `outside`), and `SEMANTIC_SEARCH_SITE_PLAN.md`,
  which says that a statement written in a local file over published sessions still ships.
