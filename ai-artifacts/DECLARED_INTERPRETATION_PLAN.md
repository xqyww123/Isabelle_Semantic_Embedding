# Declared interpretations: attributes that give an entity its interpretation

Status: implemented (2026-12-30) and its code reviewed. The owner approved its
points (§1) and its texts (§11). The test session builds on the daily tree and on stock Isabelle2026
(§9 item 5). Still to come: the Isabelle-backed run (§10 item 3), on the owner's order; with the
next release, the exporter's floor (§6).
Design answers by Fable agents, under `declared_interpretation/`: `FABLE_LOCALE_BLOCKS.md` and
`FABLE_LOCALE_BLOCKS_R2.md` (the blocks), `FABLE_OTHER_THEORIES.md` and `FABLE_WITHDRAWAL.md`
(§5.7). Where they and this plan differ, this plan counts. What the four reviews asked and where
each answer stands: `declared_interpretation/REVIEWS.md`.
Scope: six attributes that declare, in a theory, the interpretation of an entity; how the
interpretation run takes a declared text; the two record fields and the one theory-status key
this needs.
Built on `SEMANTIC_CHANGE_GATE_PLAN.md` (cited as GATE) and `archive/plans/CHECK_OUTDATE_PLAN.md`.
A sibling of `DECLARED_EXPERIENCE_PLAN.md` (cited as DE), which it does not change.
The definitions this plan names are those of Semantic_Embedding `48d542e` (version 0.9.0).

## 0. Terms

- **interpretation**: the English text of an entity's record (`Record.interpretation`). Without
  this plan the interpretation run writes it, and for a proof method `declare_interpretation`.
- **declared interpretation**: an interpretation declared in a theory with an attribute of §3.
  `normalize_interpretation` (`semantics.py`) already calls its result "the stored and shown form
  of a declared interpretation".
- **gate**, **tracked entity**, **seed**, **baseline**, **prefilter**, **judge session**: as GATE
  §0. To **mint** a version, to **enrol** an entry, the **closing scan**: GATE §3, §5.3.
- **the run**: the interpretation run on one theory. Its first step, the **scan**, lists the
  theory's entities and decides, per entity, whether the stored record serves or the entity is a
  seed, to be interpreted again.
- **theory under edit**: a WIP theory of GATE; its hash is of its name. Every other theory is
  **persistent**.
- **finished**: of a theory, that the theory value the run reads is complete (§5.2, the seventh
  component), not one seen from inside the theory. **Marked**: that its status says that it is
  completely interpreted (`mark_interpreted`).
- **migration switch**: `collect --migrate-on-hash-change` (`CROSS_VERSION_MIGRATION_PLAN.md`
  §3.1). **Installed**: from the data package, under the user's own DB.
- **named kinds**: constant, type, class, locale, named theorems. Their key is the hash of the
  theory that declares the entity, the kind and the name. "Named theorems" is the record kind
  `Theorem_Collection`: any dynamic fact, made by `named_theorems` or otherwise.
- **theorem-alike**: a theorem and its four rule kinds. Their key is the XOR of the hashes of the
  theories of the statement's constants, types and classes, and a digest of the statement: one
  statement is one record wherever it is stated, and the record belongs to no theory.
- **place**: where a declaration's text is read from the source (§3.2).
- **home**: of a theorem's declaration written in the block of a locale that is not a class,
  that locale. No other declaration has a home.

## 1. Owner's decisions (verbatim; UTC; 2026-12-24 where no date is given)

1. The request (03:25:48): 「semantic engine 有机制允许用 Isar attribute 来给一个 constant/operator 写
   semantic interpretation 吗？」; its scope (03:29:09): 「我们来看用 attribute 给常量、method、type、lemma
   等等各元素写解释」.
2. Who designs (03:33:57): 「你就是 Fable 你直接来设计吧，最后的设计要点要得到我的批准」.
3. The names (03:54:26): 「只用一个字母太吝啬了，建议用完整单次」, of the one-letter names the examples
   first showed. This session also spelled `theorem_semantics` out.
4. The design points (04:02:20), each answered 「赞同」:
   - the principle of §2, and when the texts travel (§5.6);
   - a declaration counts only in the theory that declares the entity (replaced by item 7 for
     theorems, by item 14 for the named kinds);
   - a declaration inside a locale block does not reach the locale's own entities (replaced by
     item 10);
   - one attribute per kind, a name and a text (§3);
   - a changed and a removed declaration are both found, through one record field (§5.3, §6);
   - `AoA_tactics` stays as it is (§7).
5. The order of work (04:02:20): 「没有的话请写一个方案，然后走方案评审」.
6. A named declaration for a block-local constant is refused (04:18:13): 「点头」. Item 10 replaced
   it: the name is now found (§3.3), and refused only where it names nothing.
7. A theorem's declaration. The session proposed to accept
   it only in a theory that declares an entity of the statement; the owner asked (07:31:31)
   「为什么要做这个限制？"在自己的 theory 可以改掉了 HOL 的 conjI 的解释" 会有什么问题吗？」, and the
   session withdrew the proposal. Accepted (07:40:41) 「接受」: no such restriction. One statement
   has one interpretation, a declared text replaces the LLM's, and any theory that states the
   statement may declare it, with three stated consequences:
   - the text holds on the machine in every session, and is exported, whether or not the
     declaring theory is loaded; this includes a text that a theory under edit declares for a
     statement of library entities, as the session told the owner: such a record is written and
     exported today;
   - when the declaring theory's file is deleted the text stays (a declaration deleted from a
     theory that is still scanned is found);
   - of two theories that declare different texts for one statement, the later one wins.

   The first two bullets are true only in part; item 11 has the true consequences.
8. Declarations inside locale and class blocks. The owner asked for a way to support them
   (08:19:15): 「run a Fable agent 想一下有支持 locale 块内的好办法吗？」, and to measure before
   deciding (09:04:15): 「赞同先补测、再定是否采用。派一个 Opus agent 去测」. Item 10 is the result;
   §9 lists the measurements.
9. `method_semantics` is cancelled. The owner (09:04:52): 「我想，也许我们应该取消 method_semantics，
   AoA_tactics 是否已经提供了我们所需要的功能？」; the session agreed and named what is lost (a text
   for a method that AoA is not allowed to use; a hand-written method text in the published DB,
   since `AoA_tactics` writes only when AoA starts); the owner (09:06:13): 「可以，取消」.
10. The blocks (12:24:48): 「可以，采用，按六条处理」, to the Fable agent's amended mechanism
    (`declared_interpretation/FABLE_LOCALE_BLOCKS_R2.md`; §3.2, §3.3, §5.1) with six points of
    this session:
    1. in the block of a locale that another theory declares, the attributes are refused, and
       the error tells the form that works (§3.4 item 5);
    2. in a locale's block a named declaration is for an entity of that block only, so no two
       locales' blocks can declare one entity (§3.4 item 7, §5.1; a class's block is theory
       level, where the order of writing decides, §4.4 item 1);
    3. a declaration in an heir's block for an inherited lemma has no effect; the documentation
       says so, no mechanism (§4.4 item 2);
    4. the refusal for a head also meets the `thm` command; its wording is general (§3.4 item 4);
    5. a class's entity has two records, and a text written in the class's block goes to the
       class-level one; the documentation says so (§4.3);
    6. the run reads a locale only when its block holds a declaration (§5.1).
11. The true consequences of item 7. The session put both to the owner with its proposal; the
    owner (2026-12-27, 10:08:18): 「可以，按你建议来」. So:
    - a declared text stays when its declaration leaves together with its statement (the lemma
      deleted, its statement edited). This is an accepted limit; the README gives the order of
      deletion that withdraws a text (§4.4 item 6).
    - a text declared from a theory outside the distribution and the AFP, for a statement of
      persistent constituents, is not published (§4.4 item 5). As put to the owner it stopped
      `export`; `EXPORT_OUTSIDE_THEOREMS_PLAN.md`, a plan of its own, leaves such a record out
      and names it in the log.
12. The gate's shortcut. The session proposed that a
    fresh text identical to the stored one is unchanged and the LLM is not asked, for declared
    texts and for the LLM's; the owner (2026-12-28, 11:02:46): 「可以」. §5.5 has the rule. It
    amends GATE D2, "UNCHANGED requires an explicit 'same' verdict from the judge".
13. The texts of §11 item 1 (2026-12-29): the errors (08:48:47) 「都批准」; the three forms of the
    opening line (08:49:00) 「三种进度行都批准」; the new form of GATE §12 #8 and #9 (08:49:14)
    「批准」.
14. A named entity of another theory. With the errors the owner asked (2026-12-29, 08:48:47):
    「既然 lemma 我们都放开了，对于 constants, types 是否也应该统一放开？」. A Fable agent designed it
    (`declared_interpretation/FABLE_OTHER_THEORIES.md`); the owner, to the design with the five
    consequences below (09:42:16): 「同意，写进方案并评审这一部分」. Any theory may declare the text of a
    constant, type, class, locale or collection of another theory (§4.1, §5.7):
    - a deleted declaration is found, and the entity's own theory interprets the entity again;
      until then the entity has no text and semantic search does not find it (replaced by
      item 16);
    - the entities that use the entity are not interpreted again;
    - the later writer wins, on the whole machine (for the entity's own theory replaced by
      item 16);
    - some deletions are not found, as for theorems (the declaring theory deleted or renamed);
    - the text is published with the library's record, and the export says which theories
      declared what it ships.
15. A declaration counts as deleted only when the whole theory was read (2026-12-29, 11:31:45):
    「可以，按你建议来」. A run started inside a theory (`by aoa`, `run_semantic_interpretation`) sees
    only what stands above it. There a record that names the theory is used as it stands, the
    LLM is not asked, and nothing is concluded from a declaration that is not seen. A deleted
    declaration is found when the theory is next read whole: by a run in a theory that imports
    it, or by `collect`. The rule holds for a theory's own entities and theorems (§5.3) and for
    its texts for other theories' entities (§5.7).
16. What a deletion leaves of another theory's entity (2026-12-29), asked whether the text that
    the declaration replaced is kept and comes back: 「我觉得都可以，你怎么方便怎么来，保留原来的解释的
    意义不大」. The session takes the arrangement with the fewest rules (§8 has the other one):
    - the record keeps the replaced text; a deletion puts it back, without the LLM and without a
      time in which the entity has no text;
    - when the entity's own theory declares it too, the other theory's text is shown while it
      stands, and the two do not write over each other;
    - the entity's own theory interprets it by its usual rules meanwhile, so a changed definition
      costs an LLM answer for a text that is not shown at that time.
17. The texts of §11 item 2, the two errors of §11 item 1 that changed with them (§3.4 item 5, and
    item 8 in a locale's block), and the two names of §11 item 3 (2026-12-30, 07:48:39):
    「好，都批准」.

## 2. The principle

A declared interpretation is part of its theory's content, as the definition is, and it is one
more source of the answer the run already writes. When the run interprets a theory, an entry
whose entity has a declaration in that theory takes the declared text as its answer, and the LLM
is not asked for it. Everything after the answer is the existing path: the gate, the one write,
the vector invalidation, the re-interpretation of dependents, the export.

A declaration for a named entity of another theory is content of the declaring theory too. The
entity is no entry there, so that theory's run only puts the text in front of the one the record
holds, and takes it away again when the declaration is deleted; the entity's own theory goes on
with its own text by its own rules (§5.7).

Why not DE's way (the context is read at each search, the DB holds a copy under a content key):
an interpretation is one field of the entity's record, whose key the entity fixes, and every
reader goes through that record (search, the query tools, the run's own lookups, the links). A
text that depended on the reader's context would need every reader to ask the context, and a
second vector per text. For the named kinds the theory hash makes the record a copy of the
theory's declaration, or of the last one another theory made. A theorem-alike record belongs to
no theory; §4.2 says what follows.

What exists (read in the code):

1. No attribute gives an entity an interpretation. `AoA_tactics` (Isa-Mini) declares a text for a
   proof method, and AoA writes it at each call with `Semantic_DB.declare_interpretation`, which
   refuses every kind but METHOD.
2. `enumerate_entries` (`semantic_store.ML`) lists the entities the theory itself declares, from
   its theory-level context (`Theory_Structure.get_constants_with_positions`: "local definitions
   only"); a theorem is an entry of each theory in which it is a new fact, a restated one
   (`lemmas`) and a new member of a dynamic collection included. A persistent theory is scanned
   once per hash; a theory under edit after each edit (`is_interpreted` compares the process id
   and the theory's serial).
3. `infra_filter.ML` is the precedent for declarations read at collection.
4. `Link_Finder.replay_notes` and `template_global_fact` (`Tools/link_finder.ML`) give, for a
   locale's named note, its theorems in the locale's context and the theory-level fact made from
   it (`L.bar`).

## 3. The attributes

### 3.1 Syntax

```
declare [[constant_semantics stable_choice ‹text›]]
declare [[type_semantics quotient_ring ‹text›]]
declare [[class_semantics topological_space ‹text›]]
declare [[locale_semantics group ‹text›]]
declare [[named_theorems_semantics algebra_simps ‹text›]]
lemma representative_zero [theorem_semantics ‹text›]: …
declare representative_zero [theorem_semantics ‹text›]
```

- One attribute per kind. One attribute with a kind word is not possible: `class`, `locale` and
  `named_theorems` are command keywords, and a command keyword among the arguments ends the
  command (measured).
- The names say "semantics": `locale_interpretation` would read as Isabelle's locale
  interpretation, and `Semantic_Store.query_semantics` already calls an entity's text its
  semantics. The kinds are whole words (§1 item 3).
- No attribute for proof methods (§1 item 9).
- `text`: a cartouche.
- The five named attributes take one name and one text. `theorem_semantics` is a fact attribute
  with one text; it applies to each theorem of the fact.

### 3.2 The place

Isabelle applies an attribute many times: to scratch contexts, to the levels of a block, and
again wherever a locale is activated. What a declaration does is therefore decided where its
text is read from the source, from the context that reads it. The evaluated attribute is kept
in the token with its place (`Token.evaluate Token.Attribute`, as the simplifier's `simproc`
attribute keeps its attributes), and every later application uses the kept one. Isabelle may
read one text more than once (a lemma's at theory level three times); measured, each reading
finds the same place.

| Place, tested in this order | Test on the reading context | Applied to a proof context | Applied to a theory |
|---|---|---|---|
| in a proof | `Variable.is_body` | nothing | nothing |
| a head | a proof context with `Local_Theory.level` 0 | refused | refused |
| the block of a locale `L` that is not a class | `Named_Target.bottom_locale_of` gives `L` | recorded only under `L`'s own instance; a theorem with home `L` | nothing |
| the block of a class `C` | the same, and `Class.is_class` | recorded | recorded only by the class's own registration |
| theory level: everything else | | recorded | recorded if the theory is visible |

- In a proof (`have x [theorem_semantics ‹…›]`, `note`, `obtain`, `supply`, a method's argument)
  nothing is recorded and nothing is said: such a fact is no entity. `Variable.is_body` is
  Isabelle's own test for this (`local_defs.ML`, `syntax_phases.ML`).
- A head is the header of a locale or class (`assumes a [theorem_semantics ‹…›]`): no block is in
  sight there, so the place cannot be told. The same test meets the `thm` command and the `thm`
  antiquotation at theory level, and ML code that applies an attribute's source to a global proof
  context (`Proof_Context.init_global`). Applied to a theory it is theory level (measured).
- A declaration in a locale's block is recorded in the contexts Isabelle builds for the locale
  and never in a theory: the theorems that `interpretation`, `sublocale` and
  `global_interpretation` produce do not take the text. It was written for the statement over
  the locale's parameters; an instance is another statement, and it may be one the library
  shares (measured before this rule: `0 = 0` took the text of a locale's lemma). §5.1 says how
  the run reads it.
- `Locale.init L` applies `L`'s notes also under every other instance of `L` itself that a
  `sublocale L ⊆ dual: L "λx y. y ⊑ x"` or a cycle of sublocales gives (`locale.ML`, `roundup`).
  There a declared lemma's statement is another one, and it may be that of another lemma of `L`
  (`ex_below`, proved from `dual.ex_above`). So in a proof context the kept attribute records
  only under `L`'s own instance: `Locale.instance_of thy L phi` is `L`'s parameters, as free
  variables with their types. The kept attribute is a morphism entity, as Isabelle keeps
  attributes, so it sees the morphism `phi` it is applied under.
  - Measured (§9 item 6): without the test `ex_below` takes the text of `ex_above`; with it,
    nothing. A lemma, a constant and a nested block's lemma of such a locale keep their texts.
  - The test also ends the recording under an `interpretation` or `sublocale` of `L` inside
    another block, whose context no look-up reads. An instance that gives every parameter a
    fixed variable of its own name and type still passes (`interpret P: L f` in a proof where
    `f` is fixed); in `Locale.init L` only `L`'s own instance is such a one.
- A class always has one registration of its own, which makes its class-level theorems and
  constants (`C_class.dd`, `C_class.d`); it carries a declaration of the class's block to them.
  It is told apart by its instance in the same way: every parameter of the class goes to the
  class's constant (`Locale.instance_of`, `Class.these_params`). Any other registration of the
  class's locale records nothing.
- Theory level is the theory itself, a `context fixes … begin` block, an `instantiation`, and a
  `concept` block (the concept feature; measured, such a block is no locale).
- The visibility test (`Context_Position.is_visible_global`) is there for the concept feature:
  its import applies the declarations of a lemma marked `concept_export` again to every copy, in
  a context that is not visible. It is Pure's flag, so nothing of that feature is needed. It is
  tested only at this place and only on a theory: Isabelle applies kept attributes to the stored
  levels of a block out of sight in every case. Decided by the concept sessions' Fable agent
  (MLML `ai-artifacts/concept_E_import/e2_export_attributes_20261224/decision_fable.md`).

### 3.3 Reading the name

The place is tested first, then the name is read.

- Constant: `Proof_Context.read_const {proper = true, strict = false}`, as `infra_constant`
  reads. A name it gives as local to a block (`Long_Name.dest_local`: `local.foo`, inside a
  locale's block or a `context fixes … begin` block) stands for the theory's constant that the
  block's definition declared, `Local_Theory.full_name ctxt (Binding.qualified_name "foo")`
  (`L.foo`): `Generic_Target.background_foundation` declares it under that naming. Measured for
  `definition`, `abbreviation`, `fun`, `function`, `primrec`, `inductive`, `inductive_set`,
  `coinductive`, `qualified` and `private` definitions, and `sublocale … defines`.
- Type: `Proof_Context.read_type_name` with the same flags, as `infra_type` reads.
- Class and locale: `Proof_Context.read_class`, `Locale.check`.
- Named theorems: the name is resolved as a fact with `Proof_Context.get_fact_generic`, which
  answers a name exactly for a dynamic fact, the test by which the run lists the kind
  (`Facts.is_dynamic`, `Theory_Structure`).
- The internal name is kept in the token (`Token.evaluate Token.name_value`, as
  `Token.check_src` keeps a method's name), so Isabelle applies the declaration again without
  reading the name again (measured).

### 3.4 Refused where the text is read

The checks sit in the branch that reads text from the source. A declaration Isabelle applies
again carries its kept values and never reaches a check, so no check can fail an
`interpretation` or a re-opened block, and a declaration that fails one is never stored.
They run in this order: the place (items 4 and 5), the name (items 2, 8, 9, 7), the text
(item 1), the theorem (item 3). In a proof no check but item 2 runs.

1. The text is blank: it has no symbol that is not a blank (`Symbol.is_blank`).
2. The name does not resolve: Isabelle's own error.
3. `theorem_semantics` without a theorem: `declare [[theorem_semantics ‹…›]]` hands the attribute
   Isabelle's dummy theorem (`Thm.is_dummy`). The parser does not see the theorem, so this one
   check runs at the application that follows the reading; the attribute is kept without it.
4. A head (§3.2), for all six attributes.
5. The block of a locale that is not a class and that another theory declares (the locale's
   entry in `Locale.locale_space` names another theory), for all six. Isabelle stores such a
   declaration in the other theory's locale, and this theory's run reads only the locales it
   declares. The place is tested before the name is read, so the error cannot know what was
   named. It says what is true in every case: after the block, or after the `lemma (in L)`, the
   declaration works with the qualified name (`declare L.new [theorem_semantics ‹…›]`), for what
   this theory adds to the locale and for a named entity of the other theory (§4.1); a theorem
   that the other theory states is stated again (`lemmas my_bar = L.bar [theorem_semantics
   ‹…›]`), since `declare` alone does not make it an entry of this theory (§4.2). The refusal
   also meets `lemma (in L) foo [theorem_semantics ‹…›]` in a later theory, and an attribute on
   an `assumes` of such a lemma.
6. (No such item; the others keep their numbers, which §11 cites.)
7. In the block of a locale `L` that is not a class, a named declaration for an entity whose
   internal name is not `L` and is not qualified by `L`. Every named entity a command makes in
   the block is qualified by `L` (measured for `definition`, `abbreviation`, `fun`, `function`,
   `inductive`, `primrec`, `datatype`, `typedef`, `typedecl`, `named_theorems`); the locale and
   its predicate have the name `L`. The error says to write the declaration outside the block.
8. A constant's name that is local to a block and stands for no constant of the theory (§3.3).
   No error of this item advises a qualified name: the one an author could write is the
   interpreted locale's own constant, or a class's locale form, which is another entity.
   - In a locale's block (an inherited constant by its short name, an interpretation's
     constant): the error says that the locale declares no such constant, that the declaration
     of another locale's constant is written outside this block, and that a constant an
     `interpretation` or `sublocale` makes inside a block cannot be declared.
   - In a `context fixes … begin` block at theory level (an interpretation's constant): the
     error names the constant looked for and says that such a constant cannot be declared.
   - In a class's block, always: there a local name is either an interpretation's constant or
     the constant of a nested block, whose local name stands for the locale form and not the
     class-level one. The error says to write the declaration of a nested block's constant in
     the class's block after that block.
   - An interpretation at theory level makes its constants abbreviations of the theory, which
     take a text by their own names (measured).
9. `named_theorems_semantics` on a static fact.

Nothing is checked against the DB. A theory with declarations builds without an RPC host.

### 3.5 The data

A new `Tools/declared_interpretation.ML`, loaded after `link_finder.ML`.

- `Generic_Data`, two tables:
  - named: (kind, internal name) to its text;
  - theorems: (home, proposition) to its text, the proposition being `Thm.full_prop_of`; the
    order of the keys identifies what `Thm.eq_thm_prop` does.
- A later declaration for the same name, or the same proposition and home, replaces the earlier
  one.
- The merge of two parents keeps the first parent's item. Nothing reads a merged value: the
  theory-level data is emptied before a theory's first command (next point).
- The theory-level data is emptied at the beginning of each theory (`Theory.at_begin`, as
  `semantic_store.ML` already uses it for `update_thm_cache`; the function answers `NONE` when
  the data is empty). So a theory's data holds what was applied in that theory and nothing of
  its ancestors: a descendant that restates a declared statement inherits no declaration.
- The text is kept as declared. Python normalizes it (§5.2).
- No `del` form: a declaration is removed by deleting it from the source.

```
signature DECLARED_INTERPRETATION = sig
  (*the declared texts of a theory's entries, built once for a scan (§5.1)*)
  val declared : theory -> Universal_Key.entity -> string option
  (*the texts a theory declares for named entities of other theories (§5.7)*)
  val declared_for_others : theory -> (Universal_Key.entity * string) list
end
```

- For a named constructor of `Universal_Key.entity`, `declared` answers from the named items; for
  one that carries its theorem (`Theorem`, `Introduction_Rule`, `Elimination_Rule`,
  `Induction_Rule`, `Case_Split_Rule`) from the theorems; `NONE` for a method, for the
  constructors that carry only a name, and for a named entity that another theory declares.
- `declared_for_others` gives the theory-level named items whose entity another theory declares:
  `#theory_long_name` of the entity's name-space entry is not this theory. This is the run's own
  test of what a theory declares (measured on the 109 theories of Main: the 3889 named entities
  the run lists are exactly those with the theory's name in their entry).

## 4. Where a declaration counts

One rule: the run reads the declarations of the theory it interprets (§5.1). An entry of that
theory with a declaration there takes the text; a named entity of another theory with a
declaration there takes it too (§5.7). No other place reads the data. An entity or a theorem
that the infra filter drops has no entry and no record, so its declaration has no effect.

### 4.1 A named entity

- Of the theory itself: it is an entry of the theory, and takes the text as the answer of the
  run (§5.4).
- Of another theory, at theory level (§3.2): the entity's record takes the text when the
  declaring theory is interpreted (§5.7). This is the one way to give a text to a library's
  constant, type, class, locale or collection: the attributes live in this package, which no
  theory of the distribution or the AFP imports.
- One text is shown for an entity. Another theory's text holds on the machine in every session,
  whether or not the declaring theory is loaded; it is shown in place of the one the entity's
  own theory gives, declared there or not. Of several other theories the later writer wins (as
  §1 item 7).
- An entity without a record takes nothing, and nothing says so: one the infra filter drops, one
  of a theory that is never interpreted.

### 4.2 A theorem

- A theorem's declaration counts in every theory where the statement is an entry: stated,
  restated with `lemmas`, or a new member of a dynamic collection. It gives the statement's
  record its text (§1 item 7), and with it the rule records of the same theorem.
- The write is the run's ordinary write: the record takes that theory's name and position for
  the statement, as at every re-interpretation.
- A declaration for a theorem the theory does not state (`declare conjI [theorem_semantics ‹…›]`
  alone) has no effect and nothing says so: it is a fact attribute, and the run cannot tell why
  a declared proposition has no entry.
- A descendant theory that restates the statement without a declaration leaves the record
  alone, unless the record names it (§4.4 item 4).
- A rule attribute before the declaration changes the theorem the declaration sees
  (`[symmetric, theorem_semantics ‹…›]`); written first, the declaration sees a theorem that is
  not stored, and reaches nothing. The documentation says to write the declaration last. The
  text then goes to the fact the theory stores: at theory level and in a class's block the
  changed theorem, in a locale's block the lemma as it was stated, since Isabelle gives the
  locale's theory-level fact no attributes (measured).

### 4.3 Blocks

| Written in | A lemma's `theorem_semantics`, `declare` in the block | A named declaration |
|---|---|---|
| the block of a locale the theory declares, `lemma (in L)` | the locale's own theorem `L.bar` takes the text | `L.foo` takes it; the short name works |
| a block nested in it (`context fixes … begin`) | the same | the same |
| the block of a class, in any theory | the class-level theorem `C_class.dd` takes it | the class-level constant `C_class.d`; the short name names it |
| `context fixes … begin` at theory level, `instantiation` | the exported theorem takes it | the theory's constant takes it; the short name works |
| a `concept` block | the concept's theorem `c.foo` takes it | by the qualified name only (`c.pick`); the short name is no constant there |
| the block of a locale of another theory | refused | refused |
| a head | refused | refused |
| a proof | nothing | nothing |
| an `assumes` of a lemma's statement or of a `context` block | nothing: an assumption is no entity | |

- A named entity of another theory takes a text at every place that is theory level, a class's
  block included. In the block of a locale the theory declares it is refused (§3.4 item 7), as
  any entity not of that block is.
- A class's entity has two records, the locale form (`C.d`, `C.dd`) and the class-level form
  (`C_class.d`, `C_class.dd`); both are entries of a run (measured). A text written in the
  class's block goes to the class-level one. The locale form takes a text only when it is named:
  `declare C.dd [theorem_semantics ‹…›]`, `declare [[constant_semantics C.d ‹…›]]`.
- The theorems of an `interpretation`, `sublocale`, `global_interpretation` or a concept's
  instance take a text only when it is written for them at theory level
  (`declare I.bar [theorem_semantics ‹…›]`).
- In a concept block, a text written in the same attribute list as `concept_export` is applied
  by that feature to every copy; the visibility test of §3.2 keeps it from them.
  `[concept_export [theorem_semantics ‹…›]]` therefore does nothing anywhere.

### 4.4 Accepted limits

1. Of two declarations for one item at theory level, the later one counts. A class's block is
   theory level: an entity or a statement can be declared in two classes' blocks, or in a
   class's block and at theory level, and the later writing counts. A theory-level declaration
   counts before one in a locale's block, whatever the order of writing. A run started between
   the two sees the earlier one only and writes it; the next run below the later one writes that
   one again. So with a `by aoa` between them each check of the file writes the record twice.
   Each such write invalidates its vectors, and for a tracked entity of the theory it may cost a
   judge session and mint a version. The README says to declare an item once and to edit that
   declaration.
2. A theorem's text passes to no other locale: a lemma of `M = L + …`, or of a locale joined by
   `sublocale`, whose statement repeats a declared lemma of `L`, takes nothing (the home), and
   neither does a lemma of `L` whose statement is a declared one under another instance of `L`
   (§3.2). A declaration in an heir's block for an inherited lemma is accepted and has no effect on that
   lemma, in a locale and in a class; a lemma of the heir's own block that restates it takes the
   text. The documentation says so (§1 item 10 point 3).
3. Two locales of one theory whose blocks declare different texts for one statement (a lemma
   that uses nothing of its locale has the same theory-level statement in both): the first
   locale of the run's list counts (§5.1), the same one at every scan of the same theory text.
4. Two theories that state one statement and both declare it write the one record in turn; the
   record names the last writer (§6). A descendant scans after its ancestor, so its declaration
   counts. When the theory the record names drops its declaration, the LLM writes, even if
   another theory, an ancestor included, still declares the statement; that declaration comes
   back only when that theory is scanned again: after an edit if it is under edit, on a new
   hash or a forced run if it is persistent (for a library, its next release).
5. A statement whose constituents are all persistent has a persistent key, whatever theory
   states it. A declared text written under it is exported when the declaring theory is in the
   distribution or the AFP. When it is elsewhere, under edit or persistent, the write gives the
   record that theory's absolute position (§4.2), and the export leaves the record out and names
   it in its log, as it does for such a theory's new lemma over library constants
   (`EXPORT_OUTSIDE_THEOREMS_PLAN.md`). The library's theorem is then missing from what is
   published. Dropping the declaration does not bring it back, since the LLM's text is then
   written from the same theory; §4 item 1 of that plan says what does.
6. The scan meets a record only through its theory's entries. When the declaring theory stops
   stating the statement, the record keeps the text, the theory's name, and the lemma's name and
   position: its file is deleted; the lemma is deleted, or moved without its declaration; its
   statement is edited; the theorem is no longer a new member of a collection, or no longer a
   rule. No LLM text replaces it (§5.5), and the migration carries it on (§6). Another
   declaration for the statement replaces it, and so does the same theory stating the statement
   again without one. Under a key with a constituent under edit no other theory reads the
   record, and `clean_wip` removes it; under a persistent key item 5 applies. To withdraw a
   text, the author deletes the declaration, lets the theory be interpreted, and only then
   deletes or edits the lemma. Accepted as a limit (§1 item 11).
7. A text given through a bundle is applied by Isabelle's bundle mechanism, with the place
   where the bundle was written; the plan promises nothing for it. Measured: `unbundle` at
   theory level records it, `open_bundle … begin … end` does not (Isabelle applies it out of
   sight), a bundle opened in a locale's block reaches that block's contexts.
8. A declared text stands when the definition under it changes: no comparison of texts sees
   that the author left a text that is no longer true, and the dependents are interpreted again
   only when the gate finds the entity's text changed (§5.5).
9. A text for a named entity of another theory (§1 item 14, §5.7):
   - It gets no verdict from the gate, so the entities that use the entity are not interpreted
     again. A verdict would mint a version after the entity's own theory, and every theory
     between it and the declaring one, had been marked as interpreted. The declaring theory's
     own entities are interpreted with the new text in view. An author who wants the dependents
     to follow declares in the entity's own theory.
   - Of two theories that declare different texts, the one written last is shown: each scan of
     either writes when the record names the other. Where one imports the other, the importer
     scans last, and each run after an edit of the imported one writes the record twice; of two
     siblings, the one scanned last is shown. Each such write invalidates the entity's vectors;
     no LLM is asked. When the one shown deletes its declaration, the entity shows the text its
     record kept (its own theory's, or the installed one) until the other's next scan: after an
     edit if that one is under edit, on a new hash or a forced run if it is persistent.
   - A deletion is not found when the list of §6 is gone or is not read:
     - the declaring theory's file is deleted, or the theory is renamed or leaves the session;
     - `remove` of the declaring theory, or `clean_wip`, before its next run;
     - the declaring theory has another hash: a persistent one was edited and built again, and a
       run without the migration switch interpreted it to the end under the new hash; or it moved
       between edit and heap;
     - a migrating collect copied the record to a new hash of the entity's theory, and a declaring
       theory under edit deletes the declaration before its next run: its list lacks the key of
       the copy.

     To take the text away then: declare it again, let the theory be interpreted, delete the
     declaration, let the whole theory be interpreted again.
   - `remove` of the entity's own theory deletes the record with both texts. The declared text
     comes back only at the declaring theory's next scan: for a persistent one on a forced run or
     a new hash (as item 4).
   - A migration carries both texts on, also when the declaring theory is not in the new release.
   - A theory under edit is known by its long name alone. Two files that load under one name (a
     `Test.thy` outside every session in each of two projects: both are `Draft.Test`) are one
     declaring theory, and each takes away what the other declared.
   - A text that the installed data already holds as a declaration of a theory stays when that
     theory, under edit on the user's machine, deletes the declaration: the record has no
     replaced text. The next data release brings the change.
   - After a deletion the user's copy of an installed record stays, and hides that record in a
     later data package of the same release.
10. A deletion is found only when the theory is read whole (§1 item 15). While an author works
    inside the theory alone, a deleted declaration's text stays. And a run between a new
    entity's definition and its declaration asks the LLM for it once, since nothing is stored
    yet; the README says to write the declaration right after the definition. Of two
    declarations for one item such a run may see the earlier one only (item 1).

## 5. The run

### 5.1 Reading the declarations

`enumerate_entries` builds `Declared_Interpretation.declared thy` once and asks it for each
entry. It holds:

1. The theory-level data of `thy`: for a named entity that `thy` declares the item of its name,
   for a theorem the item of its proposition.
2. For each locale that `thy` declares, that is not a class
   (`Theory_Structure.get_locales_with_positions`, `Class.is_class`), and whose notes name one
   of the six attributes (`Locale.locale_notes`; `Token.name_of_src` of an attribute source
   gives the internal name, which `Attrib.check_src` put in its head token), the context
   `Locale.init L thy`, which is what `context L begin` opens:
   - a named item found there counts when its name is `L` or is qualified by `L`, the test of
     §3.4 item 7. That context also holds the items of the locales `L` extends or is joined
     with (nothing of `L`'s other instances, §3.2), and of a bundle opened in the block; the
     test leaves them to their own locale, so an entity takes its text from one locale's block
     at most;
   - for each named note of `L` (`Link_Finder.replay_notes thy L Morphism.identity`), the text
     that context holds for a theorem of the note, among the items whose home is `L`, goes to
     the same-numbered theorem of the theory-level fact
     (`Link_Finder.template_global_fact thy` of the note's template name). A note whose
     theory-level fact is not accessible (`private`, an `experiment`'s) has none, and neither
     has one whose fact has another number of theorems (never seen).
   - Of two notes of `L` that lead to one statement, the later one counts; of two locales, the
     first in the list of `get_locales_with_positions` (§4.4 item 3).
3. An item of 1 counts before one of 2.

- Classes need no `Locale.init`: their declarations are in the theory-level data (§3.2).
- A text inside another attribute's argument is not found by the test of item 2, so in a
  locale's block it has no effect (measured; every other way of writing is found: `declare`, a
  lemma's attribute, `lemma (in L)`, `lemmas`, a nested block, a block opened again, a bundle
  opened in the block).

### 5.2 The wire

- The entry tuple of `interpret_file` and `interpret_file_dry_run` gains one component, the
  last: the declared text, a string option (11 to 12 components; `packTuple12` exists;
  `_entries_of_wire` checks the count; the comments of `pack_arg` are brought up to date).
- `Entry` gains `declared_interpretation: str | None`, the text after
  `normalize_interpretation` (Isabelle's symbols as Unicode, every run of whitespace one space).
  Not `declared`: that is DE's mark on the record.
- `pack_arg`'s argument gains two components (`packTuple8` exists; `_payload_of_wire` checks the
  count; `payload` gains the fields):
  - the seventh, whether the theory value is finished (§1 item 15): `can (Context.get_theory
    {long = true} thy) (Context.theory_long_name thy)`, which refuses an unfinished theory;
  - the eighth, the texts for other theories' entities: a list of (universal key, text) from
    `declared_for_others`, the key by `Universal_Key.key_of`, which takes the hash of the
    entity's own theory from its name-space entry. Python normalizes the texts.
- `interpret'` and `dry_run_payload` no longer return early for a theory without entries: it may
  declare texts for other theories' entities only, or have deleted the last of them, which only
  its status shows (§6). For a theory with no entry, no such text and no old key (§5.7 steps 2
  and 5: its predecessor's list counts), Python returns at once, with no driver and no output.
  `send_for_interpretation` prints its usage line only when the payload has entries. The live run
  marks such a theory as any other (`interpret_cone`).

### 5.3 The scan

`_scan_criterion` takes the theory's long name and whether it is finished (§5.2), and gains two
criteria, right after "uncached" and before every other test, the return included that finds an
entry without digest and deps fresh: for such an entry (a collection, an entry of a persistent
theory) these two criteria are the only way a declaration is found.

```
"declared"    the entry has a declared text, and the record's interpretation differs from it
              or the record's declaring_theory is not this theory
"undeclared"  the entry has none, the record's declaring_theory is this theory, and the theory
              is finished
```

For an entry without a declared text, the record's text **stands** when the record names a
declaring theory and "undeclared" does not hold: another theory, or this one while it is not
finished. One function tests it, and three places use it: this criterion, the answer (§5.4) and
the guard of the write (§5.5).

An entry whose record holds a replaced text (§5.7) is read with the replaced text and its
declaring theory in the place of the shown ones, here and in everything the theory's run does
with it. So another theory's text for a named entity never makes the entity a seed and never
hides that it is one.

- "declared" covers a new declaration, a changed one, and one that moved: a declaration moved
  with its lemma to another theory, or in a renamed theory, writes the record again with the
  new name, so its later removal is found.
- "undeclared" covers a declaration removed while the theory still states the statement: the
  text has lost its source, and the entry is a seed for the LLM. It names this theory because a
  theorem's record is shared: the scan of another theory that states the statement without a
  declaration leaves the text alone. A declaration that leaves together with its statement is
  not found (§4.4 item 6).
- Why the theory must be finished: a run inside a theory reads the theory as it is at that
  command, without the declarations below it. Without the condition, each check of a file with
  `by aoa` between a definition and its declaration would ask the LLM, and the next `by aoa`
  below the declaration would write the declared text back.
- The closing scan (`stale_entries`) uses the same function, so an entry written in this run is
  fresh at its end.

### 5.4 The answer

- An enrolled entry that has a declared text is answered by the run, whatever enrolled it: a scan
  criterion, a CHANGED verdict on a dependency (GATE §5.3.1), or the closing scan.
- One place does it: `InterpretationTask.next_batch`, an override of `AgentTask.next_batch`. It
  calls `on_answer(i, e.declared_interpretation)` for each queued entry that has a declared
  text, then returns the base method's batch, which already leaves out an entry that is no
  longer queued. It runs inside the task group that owns the gates, which `on_answer` needs
  (`start_gate`). `JudgeTask` keeps the base method: its one entry is the parent's, declared
  text and all, and the judge must be asked about it.
- The override also answers, with the text in `rec_cache`, an enrolled entry that has no declared
  text and whose text there stands (§5.3): the write would keep that text (§5.5), so the LLM is
  not asked for an answer that is known to be discarded. Such an entry is stale for another reason: a
  restated statement whose record a persistent theory declared (no gate fields), a dependency's
  mint, a migration's copy, a definition changed above a declaration that this run does not
  see. Its write takes the
  guard's branch directly: it keeps the interpretation and `declaring_theory` as stored in the
  write transaction, never `rec_cache`'s text, and writes the other fields.
- `_run_agent` takes its next batch before it opens a session. The wait for a batch (the queue,
  the running gates, the closing scan) becomes one function, used before a session is opened
  and inside it; when it ends with no batch, no session was opened. After a recycle the
  unanswered entries of the batch in flight lead the next batch, as today.
- So a run whose seeds are all declared, and whose gates enrol nothing for the LLM, opens no
  interpretation session. A tracked entity whose declared text is judged against a baseline
  still opens a judge session (§5.5).
- The `answer` tool refuses an entry the run answers itself, of either kind, as it refuses one
  this run did not ask for ("Unknown entry"), so no answer of the LLM replaces a declared text
  within a run.
- A run that opens no session leaves the theory status's `model` and `driver` as they are:
  `interpret_file` reads its cumulative cost with `AgentTask.historical_cost` on every path, as
  the all-cached path does, and no longer ends with `write_cost`, which stamps both. Every driver
  already flushes its cost at each turn (`accumulate_usage`).
- The LLM is shown nothing new. It reads the theory source, where the declaration stands; GATE
  D18 is unchanged.

### 5.5 The gate and the write

- The gate (GATE §3) gains one row, below; the rest is unchanged. A declared text is an answer
  like any other:
  - a tracked entity's first write is not judged;
  - a tracked entity's text is judged against the baseline, and a CHANGED verdict mints a
    version, which re-interprets the dependents;
  - a theorem-alike entry, a collection and an entry of a persistent theory are written when the
    answer arrives.
- The new row (§1 item 12), after GATE §3 row 2 (a record without a baseline) and before the
  prefilter: a fresh text byte-identical to the stored interpretation or to the baseline is
  UNCHANGED, with no prefilter and no judge.
  - A tracked entity with a declared text is enrolled whenever its definition changes, a
    dependency mints or the closing scan finds it stale, and its text is the same each time.
    Without the row each enrolment costs one judge session (GATE D3: 8 to 20 s, $0.06 to
    $0.13), and a failed session, a "different" verdict or a prefilter below 0.90 mints and
    enrols the dependents.
  - Why the stored interpretation too: it was already judged against the baseline, or is it.
    After a declaration is added over an LLM text and judged "same", the baseline stays the LLM
    text, so a test against the baseline alone would judge that entity at every enrolment.
  - The row holds for every text, the LLM's included: the judge sees only texts, so on a text it
    already judged its one right answer is the same.
  - It is logged as row 6; the numbers of the other rows stay.
  - A changed declared text is judged as before: the author may have changed only the wording.
- `Gate_Writer.put_interpretation` gains `declaring_theory`: the theory's long name when the
  text written is the entry's declared text, else `None`.
- An LLM text does not replace a declared text that stands (§5.3). In its write transaction
  `_write` reads the record as stored; when the text to write is not the entry's declared text
  and the stored text stands, the write keeps the stored interpretation and `declaring_theory`
  and writes its other fields as usual, and the entry's result is the stored text. The guard
  meets another theory's text in two ways: the scan already sees the other theory's name, and the
  run answers the entry itself (§5.4); or, for a theorem-alike record, theories that state one
  statement run at once under `schedule_dag`, and each scans before the other writes. A persistent
  theory is never scanned again, so nothing else would bring its text back.
- `put_interpretation` writes the text and `declaring_theory` into the replaced text when the
  record, as read in its transaction, holds one, and leaves the shown pair (§5.7).

### 5.6 What travels, the counts, the cost

- A search sends nothing new. The declared text travels only as the new component of an entry,
  and for other theories' entities as the list of §5.2, in the existing call. That call already
  carries every entity of the theory with its statement, and is made as today: once per hash for
  a persistent theory, after an edit for a theory under edit, and from a search only when
  `_auto_embed` meets a theory that was never interpreted.
- The dry run counts a declared seed as a seed (GATE D7): n = 0 still means that the LLM is asked
  for nothing, and the number shown as "About n" may count entities the LLM is not asked for. The
  confirmation and the dialog (GATE §12 #8, #9: "This calls the LLM: it may take a long time and cost money")
  are then shown for runs whose seeds may all be declared, which call the LLM only through the
  gate or not at all (§11 item 1). The texts for other theories' entities are not in this
  number: the dry run returns them as a second one (§5.7).
- A declaration moved to a theory that imports the old one costs one LLM answer that is
  replaced at once: the old theory scans first and asks under "undeclared", then the new
  theory writes its declared text.
- The run's opening line counts what the LLM is asked for; its wording is §11 item 1.
- The cost of §5.1 item 2. With the test for attributes a library without declarations pays almost
  nothing: `declared thy` takes 1.7 and 2.5 ms for the 23 theories of Main with such a locale
  together, 0.9 and 1.2 ms for the 8 of HOL-Algebra up to `Module`, and 12.4 and 13.1 ms for a
  theory of ten locales with 240 notes and 70 declared texts (daily tree, fastest of 3, two runs).
  Reading every locale without the test takes 123 ms and 416 ms, where the ML side of the scan
  takes at least 7175 ms and 1829 ms (§9, the reports of phases 2 and 3).

### 5.7 The texts for other theories' entities

D is the theory being interpreted, E a named entity, T the theory that declares E. While D's
declaration stands, E's record holds two texts, each with its declaring theory: the one that is
shown, D's (`interpretation`, `declaring_theory`), and the one it replaced, T's
(`replaced_interpretation`, §6). Every reader outside T's run reads the shown one and stays as
it is.

**D's run.** One function in one write transaction; neither the gate nor the LLM takes part.
`interpret_file` calls it after the scan and before any session: D's own entities are
interpreted with the new text in view. An entity of another theory is recognized by its key
without the theory hash (`key[16:]`, the kind and the name, as `migration.py` does), since T's
hash differs between a heap and source and changes with a release.

1. Write. A listed E (§5.2) whose record exists, and whose interpretation differs from the text
   or whose `declaring_theory` is not D: `interpretation` and `declaring_theory` become D's
   through `_put_fields`. The pair they held goes to `replaced_interpretation`, unless that
   already holds one (T's, under the text of another declaring theory). Nothing else of the
   record changes: its name, position, statement, gate fields and `migrated_from` are T's.
2. Withdraw, only when D is finished (§1 item 15). A key of D's status list (§6) whose entity is
   not listed, and whose record, as read in this transaction, names D and holds a replaced text:
   the replaced pair goes back into the two fields, and `replaced_interpretation` becomes None.
   For any other record nothing is done.
3. The vectors are invalidated first wherever the shown text changes.
4. The status list then holds, of its old keys and the keys of §5.2's list, those whose record
   names D and, when D is finished, whose entity is in §5.2's list. It may hold several keys of
   one entity, one per hash of T. The status is written only when the list changes; T's is never
   written.
5. Under the migration switch, while a persistent D is not marked, its old keys are
   those of its own list and of its predecessor's together (§6).

A dry run calls the same function to read only: it writes nothing of this, and returns beside
the seed count n the number w of the entities that step 1 would write, that step 2 would take
D's text from, or whose key step 4 would add to the status list, each counted once. The last kind has
its text already (the list was lost with the status, D has another hash, a migration copied the
record); without the key a later deletion would not be found.

- n alone is shown and compared with the threshold (GATE D7): it is what the LLM may be asked
  for.
- When n = 0 and w > 0 the caller goes on to the live run, without a question, a dialog, the
  line `Nothing to interpret.` or the line `interpreting about …`: that run asks no LLM. There is
  nothing to do only when both are 0. The opening and the closing message of a live run are
  printed as always (§11 item 2 words the opening so that it is true here).
- When n > 0 and the run is not started (the user declines, or nobody can be asked), the texts
  wait for the next run with the rest.
- The number travels as a second integer: from `interpret_file` with `dry_run = True` through
  `interpret_file_dry_run`, `dry_run_payload` and `Semantic_Store.dry_run` to
  `run_semantic_interpretation`, and through the callback `Semantic_Store.interpret_theories` to
  `update_interpretations`. `dry_run'` keeps the seed count, and `collect --dry-run` reads
  neither.

**T's run.** T's run does with E what it would do without D's declaration:

- it reads the replaced text in the place of the shown one (§5.3): in `rec_cache`, as filled for
  the scan (after `MigrationContext.migrate`) and as put back by `_write` and `_raise_snapshot`;
- the criteria, the answer, the gate and the closing scan are unchanged: they compare, judge and
  mint on T's own text, and the dependents follow it;
- `put_interpretation` writes the result into the replaced text (§5.5). It decides that in its
  transaction, so a D that writes between T's scan and T's write is met too.

**The lines.** A live run says in one line each how many entities it gave a text and from how
many it took its text (§11 item 2), each entity counted once whatever its number of keys. A
theory without entities of its own prints only these lines. A dry run prints none.

## 6. The record

Two new fields at the tail, after DE's `declared`:

- the 19th, `declaring_theory: str | None`: the long name of the theory whose run wrote the
  record's interpretation from a declaration; `None` when the LLM wrote it;
- the 20th, `replaced_interpretation: tuple[str, str | None] | None`: the interpretation and the
  declaring theory that the record held before another theory's declaration was put in their
  place (§5.7); `None` when none is. A theorem-alike record never has it.

What they need:

- `RECORD_FIELD_COUNT` (20), `_encode`, `_decode` and its docstring's history gain the fields;
  the pin of the count in `tests/test_formalization_experience.py` moves in the same commit.
- `declaring_theory` is written by `put_interpretation` (§5.5), by the declaring theory's run
  for another theory's entity (§5.7), and by the migration step: the copy it builds from a
  predecessor (`migration.py`, pass 1, which names the fields it carries) carries the
  predecessor's `declaring_theory`. The value is a long name, the same in both generations, so
  the scan of §5.3 judges the copy while the theory still states the statement: a kept
  declaration finds it fresh, a changed or removed one makes it a seed.
- The copy carries `replaced_interpretation` too, and where it takes the interpretation for a
  missing baseline (`p.baseline_interpretation or p.interpretation`) it takes the replaced one
  when there is one: the baseline is of T's own text.
- `replaced_interpretation` stays on the build store: it joins `_BUILD_ONLY_FIELDS`. The
  published record holds the shown text alone.
- `declaring_theory` is a field of its own, not DE's `declared` mark: a declared experience is
  withheld from the export and kept out of the index, while an entity's record with a declared
  text is an ordinary record.
- `declaring_theory` ships: it is not added to `_BUILD_ONLY_FIELDS` (`snapshot_sync.py`). A
  theorem's record is shared, and a user's scan of a theory that states the statement reads the
  field (§5.3, §5.5). The export encodes every record again with the exporting library, so the
  exporter's floor in `RELEASE.md` rises to the release that has the field, as DE §5.6 item 6
  does.
- The format version (`SCHEMA_VERSION`) stays: an older library reads the fields it knows and
  ignores the tail. The existing rule holds, that no older build runs against a user DB with
  newer fields: its next write of a record would drop the fields, and a removed declaration would
  then go unnoticed for that record.
- The theory-status record gains one key, `declared_keys`: the universal keys of the other
  theories' entities whose record shows a text this theory declared (§5.7 step 4). It is what
  finds a deleted declaration, which leaves no entry behind. A theory under edit has one status
  record through all its edits, since its hash is of its name. The writers of the status carry
  keys they do not know (`write_cost`, `mark_interpreted`). It ships with the status, as every
  key of a status does; nothing on a user's machine needs it.
- Under the migration switch, the list of the predecessor of a persistent theory D
  (`MigrationContext.inverse`) counts beside D's own until D is marked (§5.7 step 5): a
  run without the switch, or one cut off, may have begun a list for the new hash. Each key of it
  is taken with the same entity's key under the current hash of its theory's long name (the name
  the registry has for `key[:16]`, then that name's hash in `MigrationContext.theories`): the
  copies hold the declared texts too, and D may have missed a generation of T.

## 7. What does not change

- Search, the query tools, the links, the document text, the vectors (`put_interpretation`
  invalidates them where the embedded document changes, `_auto_embed` embeds again).
- The export's rules: a record with a declared text is published like any other (a theorem's from
  outside the distribution and the AFP is left out, §4.4 item 5). A library's constant whose text
  one of our own theories declared keeps the library's key and position, so it ships with that
  text (§1 item 14). After its counts the export prints which theories declared what it ships,
  all of them by name (§11 item 2).
- The marks of theories: no run changes the mark of another theory, and no record is left
  without a text.
- `prune`, `orphans`, `remove`, `clean_wip`, `fsck`: the records are ordinary records (their
  limits: §4.4 items 6 and 9).
- `AoA_tactics` and `declare_interpretation`: a proof method's record never has a
  `declaring_theory`.
- No text an agent reads changes. A search result does not say where an interpretation came from.

## 8. Rejected

- Reading the context at each search (DE's way): §2.
- Writing at each host call under the entity's key, as `AoA_tactics` does: the last writer wins,
  the vector is invalidated at each change of hands, and the gate never hears of the change.
- `method_semantics`: §1 item 9.
- A theorem's declaration only in a theory that declares an entity of the statement: §1 item 7.
- Refusing the attributes in every locale and class block: §1 items 8 and 10.
- Folding the declared text into the semantic digest: it covers only the tracked kinds.
- The declared text as a hint to the LLM: the request is to write the interpretation.
- Sending a digest of the text and fetching the text on a mismatch (§5.6): a declared text is one
  more sentence on few entries, and the digest would need a callback and a record field.
- For the blocks (the Fable agent's answers, `FABLE_LOCALE_BLOCKS.md` and `…_R2.md`):
  - the attribute writing to the background theory: an attribute is applied many times per
    written occurrence, and no stock attribute does it;
  - telling Isabelle's re-application from the author's writing by the token's state: for
    `declare` every kept application reads a closed token;
  - reading the locale's stored attribute sources by hand instead of `Locale.init`: it would
    interpret Isar sources outside Isabelle's activation;
  - tags on the theorem: `declare … [theorem_semantics]` would do nothing;
  - a block-local constant as the head of its abbreviation: an author's own `abbreviation` then
    gave its text to another constant (measured);
  - reading the blocks of locales that other theories declare. It would need three things: to
    find the imported locales this theory added notes to (Isabelle keeps no public record of
    which theory added a note; the count of notes against the parents' over-reports on a
    diamond of imports), one more `Locale.init` per such locale per scan, and, kept beside the
    home, the theory in which the declaration was read. None of it was measured, and the form
    that works is one line after the block.
- For a named entity of another theory (§5.7):
  - a verdict of the gate from the declaring theory's run: it would mint after the theories
    between the two were marked (§4.4 item 9), and `_gate` and `_write` would need a second
    branch for an entity that is no entry;
  - after a deletion, asking the LLM in the declaring theory's session: its prompt names that
    theory's file, not the one that defines the entity;
  - writing over the replaced text, and after a deletion taking the mark from the entity's own
    theory so that the LLM writes a new one. It costs an LLM answer and a scan of a whole library
    theory per hash; the entity has no text meanwhile; the entity's theory would lose its mark,
    which the migration (A3) and the export read; and on a user's machine the installed text is
    there all the time;
  - the same with the user's copy deleted where an installed record lies under it: two ways to
    withdraw and a test of the layer, and the paid way stays on every store without that layer;
  - the entity's own text in `interpretation` and the declared one in the new field: every
    reader in three repositories would change, and released readers of a newer database would
    show the text that was replaced;
  - no LLM answer for the entity's own text while another is shown: that text would grow old
    under a fresh digest and nothing would see it;
  - the dry run writing these texts itself, as it does the statement refresh: a theory in a heap
    that only declares such texts would have a status and never a mark, and `export` refuses such
    a store; and the lines would have to be printed by a dry run;
  - counting these texts in n: that number is what the LLM may be asked for, and the user is
    asked about it;
  - deciding a deletion on an unfinished theory by the source positions of the list's keys: an
    edit above a declaration moves them;
  - the status list under the declaring theory's long name: a status that belongs to no hash
    would need a rule in `remove`, `list`, the export's filter and `clean_wip`;
  - the same list for theorems, to find a declaration that left with its statement (§4.4 item
    6): a theorem-alike record belongs to no theory whose own text could be kept beside it;
  - the entity's own theory always winning: an author's text for an entity of a theory of their
    own that declares one too would have no effect.
- A line at the run for a declaration that has no effect (§4.2, §4.4 item 2): no mechanism
  (§1 item 10 point 3).
- An ML entry that declares without an attribute: no caller is known.

## 9. Measured

Reports, all under `declared_interpretation/` in this directory:

| Report | What | Tree |
|---|---|---|
| `probe/Probe.thy` | the attributes over plain data: locale block, interpretation, theory level, command keywords | stock Isabelle2026; again on the daily tree, the same |
| `FABLE_LOCALE_BLOCKS.md`, `probe_locale/` | the first answer for blocks and its model | stock |
| `probe_daily/RESULTS_PHASE1.md` | that model on the daily tree (23 of 23 rows the same), what was never run, the refusals, further cases | daily, `d1dda4b` |
| `FABLE_LOCALE_BLOCKS_R2.md`, `probe_locale2/` | the amended answer: place, home, the name rule | daily |
| `probe_phase2/RESULTS_PHASE2.md` | the amended mechanism as one model with `Theory.at_begin`, every earlier row, proof positions, the name rule, classes, concept blocks, the timings of §5.6, the engine's `replay_notes` and `template_global_fact` | daily, sessions HOL, Concept, Semantic_Embedding |
| `probe_phase3/RESULTS_PHASE3.md` | a model written from §3 to §5.1 of this plan alone, with the visibility test, the refusals of §3.4 and the test for attributes; every earlier suite and new cases for each rule; the engine's functions against the model in 16 theories (no difference); the cost of `declared` | daily, `bd3922f` (differs from `d1dda4b` in one Scala file) |
| `probe_self_instance/RESULTS_SELF_INSTANCE.md` | the test of a locale's own instance on a copy of that model: a locale joined with itself, a cycle, heirs; the HOL suites again | daily, `b131924`, session HOL |

1. Every row of those suites comes out as §3 and §4 say.
2. The visibility test changes, in session HOL, only bundle cases (§4.4 item 7); the class's
   own registration is applied in sight and is untouched. In the concept suites it takes the
   text from every copy (48 outcomes), and from nothing else.
3. The test for attributes changes no answer for a theory's own entities in 25 theories, but
   for a text inside another attribute's argument (§5.1).
4. Read in the sources, not run: `on_answer` moves an entry from queued or sent to its gate;
   `next_batch` leaves out an entry that is no longer queued; `Context_Position`'s flag does
   not depend on PIDE, so nothing suggests that a batch build differs.
   - Daily (`456c1cc`) against `Isabelle2026/pristine`: the definitions this plan names have
     the same text in both: `Token.evaluate` and `name_of_src`, `Variable.is_body`,
     `Local_Theory.level` and `full_name`, `Named_Target.bottom_locale_of`,
     `Class.these_params`, `Locale.init`, `instance_of`, `add_facts`, `activate_notes`,
     `roundup`, `locale_notes` and `add_registration`, `Attrib.global_notes` and `local_notes`,
     `Context_Position`'s visibility, `Theory.at_begin`.
   - The daily tree has moved since, to `4f13b78`. Of these definitions only the way a theory
     target stores facts changed: where a hook asks for it, `theory_target_notes` passes them
     through `Token.init_assignable` first, which leaves a kept attribute as it is (read, not run).
     `Proof_Context.is_header` exists on daily only, so the test for a head stays
     `Local_Theory.level` 0 (§3.2).
   - Daily differs where a class's locale is made (`gen_class`), in `Bundle.apply_bundle`, and
     by a hook after a theory target stores facts. So the class rows of §4.3 are what the stock
     run of §10 item 1 step 1 has to show first. The bundle cases may differ there; §4.4 item 7
     promises nothing for them.
5. The implementation in batch builds: `Semantic_Embedding_Test`, with the three theories of §10
   item 3, builds on daily (`537cbca`) and on stock Isabelle2026 (2026-12-30, on trees of their own).
   Nothing differs between the two for the attributes, the blocks, the class rows of §4.3 and the
   look-up; `declared` runs there inside the real `enumerate_entries`.
6. The test of a locale's own instance (§3.2), measured on a copy of
   the third report's model (`probe_self_instance/`, daily `b131924`, session HOL):
   - A locale joined with itself under the dual instance, the lemma declared before and after
     the `sublocale`, and a cycle of two locales whose round trip is not the identity: without
     the test an undeclared lemma takes a declared lemma's text in each case; with it, none.
   - In such a locale a lemma of the block, of a nested block, by `lemma (in L)` and by
     `lemmas`, a constant, a constant of a nested block, and the own lemmas of an heir with and
     without a renamed parameter take their texts with and without the test.
   - The 22 theories of the third report's suites that need only session HOL, run again with
     the test: every answer of the look-up is the same, and the 22 comparisons over all
     entities are the same byte for byte (139 of 152 reports; in the 13 others what differs is
     the data of contexts no look-up reads, where a locale is registered under another
     instance, an `experiment`'s generated name, and the order of log lines).
   - Not run again with the test: the engine, concept and cost suites.
7. For §5.7 (2026-12-29) the code was read, and one pass made over this machine's store: of the
   411,552 persistent records of the five named kinds, 372,594 are of the AFP and 38,687 of the
   distribution, so without §1 item 14 the named attributes reach 271 of them. A paper model of
   §5.7 (`withdrawal_model/model2.py`: records, two layers and status lists as Python values)
   gives the stated result in eleven groups of situations: added, changed, deleted; T's run
   under D's text; T declaring too; two declaring theories; T's hash moving; an installed layer;
   a moved declaration; `remove T`; no record; a run inside D; two theories of one name. Not run:
   the attributes on an entity of another theory, and every piece of §5.7 in the engine.

## 10. Order of work, tests, documents

1. Order:
   1. `declared_interpretation.ML`, the attributes, their errors (§11 item 1), and the ML theory
      tests of item 3, except the entry tuple (step 3) and what reaches Python (step 4). They are built in
      the test session on the daily tree and once on a stock Isabelle2026 tree of its own, never
      the shared one, on the owner's order, before step 3; a difference goes into §3 and §4.
   2. The two record fields and their codec; the migration's copy carries them; the replaced text
      is a build-only field (§6).
   3. The wire: the twelfth component of an entry, and the seventh and eighth of `pack_arg` (step 4
      uses the eighth); `Entry.declared_interpretation`, the two scan criteria, the answer, the
      gate's new row (§5.5), the session opened on demand, the `answer` tool's refusal, the write
      and its guard, the cost read. `Test/Migration_Switch_Test.thy` and
      `Test/Entity_Position_Test.thy` match the entry tuple and are brought to 12 components in
      the same commit; `tests/test_cross_version_migration.py` pins `pack_arg`'s count and goes
      to 8.
   4. The texts for other theories' entities (§5.7): the status key, D's run, T's run on the
      replaced text, the lines, the export's line; the end of the early return and the usage line
      (§5.2); the dry run's second number and its two callers (§5.7), with the tests that read the
      first (`Test/Test_All.thy`, `tests/live_run.py`, `tests/test_locale_digest.py`) in the same
      commit.
   5. The other texts of §11 (a theory's opening line, the run's opening and closing message, GATE
      §12 #8 and #9); the documents of item 4.
2. The ML side and the Python side of `interpret_file` change together and are released
   together, as at every change of that wire (the comment in `pack_arg`).
3. Tests.
   - `Test/Declared_Interpretation_Test.thy`, a second theory that imports it and a third that
     imports the second, registered as `Infra_Decl_Test.thy` is. Attributes whose refusal is
     tested are applied from ML with `Attrib.attribute_cmd` on a local theory, and the error
     caught, as Isa-Mini's `Tactic_Declaration_Test.thy` does.
     - Each attribute at theory level, replacement, each refusal of §3.4.
     - A locale's block: a lemma, a lemma with several statements, `lemma (in L)`, a nested
       block, a definition's equation, a constant by its short name, an abbreviation; each read
       through `declared`.
     - An heir's block: the parent's constant is refused, the parent's own declarations are not
       taken twice, a restated lemma takes nothing; two notes of one locale for one statement.
     - A locale joined with itself, `sublocale L ⊆ dual: L "λx y. y ⊑ x"`, a declared `ex_above`
       and an undeclared `ex_below` proved by `dual.ex_above`: `L.ex_above` takes its text,
       `L.ex_below` nothing.
     - An inductive's rule in the block, asked as each of the four rule kinds, takes its
       theorem's text; `[symmetric, theorem_semantics ‹…›]` against the other order, at theory
       level and in the block.
     - A text inside the argument of a one-line `attribute_setup` that takes theorems: in a
       locale's block it gives nothing (the test of §5.1 item 2).
     - Precedence: one item at theory level and in a locale's block, in both orders, takes the
       theory level's text; with a class's block, the later writing's.
     - `interpretation`, `sublocale` and `global_interpretation` of that locale, in both
       theories: no text on their theorems, and nothing fails.
     - A class's block, in both theories; another registration of the class takes nothing.
     - A `context fixes` block, an `instantiation`; a proof; a head.
     - The visibility test, from ML: a declaration applied with `Attrib.global_notes` to the
       theory made invisible records nothing; applied to the visible theory, it records.
     - A collection made with `Global_Theory.add_thms_dynamic`.
     - The entry tuple through the real `enumerate_entries`, as `Entity_Position_Test` calls
       it: the last component of a declared theorem, of one of its rule entries, of a new
       member of a dynamic collection, of the theory-level fact of a lemma declared in a
       locale's block, and of an undeclared entry.
     - The second theory: the block of the first theory's locale is refused; a restated declared
       statement takes nothing; after the block, `lemmas my_bar = L.bar [theorem_semantics ‹…›]`,
       and `lemmas my_conjI = conjI [theorem_semantics ‹…›]` for a theorem of the distribution:
       through the real `enumerate_entries` each restated entry carries the text, under the key
       that the statement has in the theory that states it first.
     - Each of the five named attributes in the second theory on an entity of the first, and on
       one of the distribution, at theory level, in a class's block and in a `context` block:
       `declared_for_others` lists it with the key the entity has among its own theory's entries,
       and `declared` answers nothing for it; in the block of the second theory's own locale it is
       refused; a third theory that imports the second lists nothing; a theory that only declares
       such texts has a payload without entries that lists them (that it reaches Python shows in
       the Isabelle-backed run below).
     - `theory_finished` in the payload: false for the theory being read, true for an imported
       one.
   - `tests/test_declared_interpretation.py`, on a throwaway DB, with the driver doubles of
     `tests/live_run.py`:
     - `_entries_of_wire`: a 12-tuple whose text has `\<forall>` and a line break gives the
       normalized text, nil gives `None`, an 11-tuple is refused;
     - the two criteria: a new, a changed, a removed and a moved declaration; a record declared
       by another theory; a restating theory; each criterion on an entry with gate fields and
       on one without (a collection of a theory under edit; a theorem of a persistent theory
       whose record another theory wrote);
     - an unfinished theory (§1 item 15): a record that names it, on an entry without a declared
       text, is no seed; with a changed digest no session opens, the text and `declaring_theory`
       are kept and the digest is written; the finished theory then makes the same entry a seed;
       a key missing from the list of §5.2 is not withdrawn before the theory is finished;
     - a declared lemma under a persistent, shared key, in one case deleted, in another its
       statement edited: the record keeps its text and `declaring_theory`, and an LLM write from
       another theory keeps it;
     - a descendant declares over an ancestor's declaration, then drops it: the LLM writes; the
       ancestor's next scan restores its text; the descendant's next scan leaves it;
     - a declared seed is written with `declaring_theory`, without an interpretation session,
       and the theory status's `model` and `driver` are left as they were;
     - a tracked entity's changed text goes through the gate, and the judge is called;
     - a definition changed under an unchanged declaration: neither the prefilter nor the judge
       is called, nothing is minted, no dependent is enrolled; the same on a record whose
       baseline is an older text judged "same", for a text that returns to the baseline, and for
       an LLM text identical to the stored one;
     - a mixed run: a tracked declared seed whose text draws CHANGED, with one undeclared and one
       declared dependent; no session opens before the verdict; then one opens and is sent only
       the undeclared dependent; the declared one is written with its text;
     - the guard: an LLM write from theory Y leaves a record declared by X its text and writes
       its gate fields; the same write from X replaces the text;
     - Y restates X's declared statement and its record is stale: no session opens, X's text
       is kept, the gate fields are written; X drops its declaration between Y's scan and Y's
       write: Y keeps what X wrote; X declares after Y's scan: Y's LLM text does not replace it;
     - a rate limit in the middle of a turn, after the archived
       `test_a_rate_limit_mid_turn_recycles_and_loses_nothing`, with declared entries in the
       queue: nothing is lost and none is sent;
     - the `answer` tool's refusal; the codec with and without the two new fields; the opening line's
       forms, and the form of GATE §12 #8 and #9;
     - a text for another theory's entity (§5.7), D the declaring theory, T the entity's own:
       - added, changed, unchanged: the text and `declaring_theory` are written, the replaced
         pair is the one held at first, every other field of the record is as before, the
         vectors are gone only when the text changed, no session opens;
       - the dry run writes nothing, prints none of the lines of §11 item 2 and returns (0, w)
         for a D whose own entries are fresh, w = 1, 1, 0 for a text added, changed and
         unchanged, and 1 for one deleted; the same under the migration switch. An unchanged text
         whose key the list lacks gives 1: the status removed, D under another hash, a copy under
         T's new hash; the live run then adds the key and invalidates no vector;
       - the way back of §4.4 item 9: a list lost, the text declared again, a run, the
         declaration deleted, a run: the replaced pair is back;
       - `update_interpretations` on (0, 1), and on (0, 400): the live run starts without a
         question and without a line of its own, writes the texts, prints the lines of §11 item
         2 once, and D is marked; on (0, 0) nothing runs and no status is written;
       - an entity of §5.2's list without a record: nothing is written, and its key does not enter
         the status list;
       - T's run under D's text: an unchanged definition is no seed; a changed one asks the LLM
         once, the answer goes to the replaced text, the shown text stays, and the gate judges
         and mints on T's texts; the same with T's own declaration, added, changed and deleted;
       - D writes between T's scan and T's write: both texts are right afterwards;
       - deleted: the replaced pair is back, T's mark is as before, no session opens; for a T
         under edit, a persistent one, and one whose status and record are in the system layer;
         for a replaced pair that names a declaring theory; for the last declaration of a D
         without entries;
       - D1 deletes after D2 declared: nothing is done. D2 deletes while D1 still declares: T's
         text is back, and D1's next scan writes D1's text again;
       - T's hash moved under a D under edit (heap, then source): nothing is taken away; a
         deletion then brings the replaced pair back under both keys, and the line counts 1;
       - a run inside D, above the declaration: nothing is taken away, the list keeps the key;
       - two siblings D1 and D2 in one run, their two transactions in both orders;
       - a D with such texts and no entry of its own prints only the lines of §11 item 2, and a
         theory without entries, texts and list prints nothing.
   - `tests/test_cross_version_migration.py`: `test_namespace_copy_fields` checks that the copy
     carries both new fields, and that a missing baseline is taken from the replaced text; one
     scan over such a copy, with a kept and with a removed declaration; a D and a T both with
     new hashes, D's declaration for T's entity kept and removed. The removed one also: for a D
     without entries whose last declaration it was; when D missed one generation of T; when a run
     cut off before the collect left D's new hash a list of its own.
   - `tests/test_data_packages.py`: a shipped record has the shown text and no replaced one; the
     export's line of the declaring theories in its three forms.
   - One Isabelle-backed run on a small theory with one declaration per kind and one in a
     locale's block: each record holds the normalized text. Its undeclared entries are answered
     by a real driver of low cost, so the run costs money; the owner orders it. With it:
     - a second theory without entities of its own that declares a text for one entity of the
       first: `run_semantic_interpretation` in it prints the line of the given text, no question
       and no usage line, and the text is shown;
     - the declaration dropped, and `run_semantic_interpretation` in a third theory that imports
       the second: the other line is printed, and the first theory's own text is shown again;
     - a `run_semantic_interpretation` above and one below a declaration of the same theory, the
       whole checked twice: the second time no LLM is asked.
   - That concept applies the declarations of copies out of sight (§4.3, last point) is held by a
     test of the concept sessions; that such an application records nothing, by the visibility
     test above.
4. Documents.
   - The README, beside its section on excluding entities: the six attributes, and the rules an
     author needs:
     - write the declaration where the lemma is stated or the constant defined, in a locale's
       or class's block too; it goes to that lemma or constant, in a class to the class-level
       one, and never to what an interpretation produces;
     - write it right after the definition: a `by aoa` between the two asks the LLM for the
       entity;
     - a deleted declaration's text goes when the whole theory is next read, by a run in a
       theory that imports it or by `collect`, not at the next `by aoa` inside it;
     - in a class the locale form (`C.d`) takes a text only when it is named;
     - in a proof and on an assumption it does nothing, in a head and in the block of another
       theory's locale it is refused;
     - in an heir's block a declaration for an inherited lemma does nothing;
     - a named declaration may be made in any theory, also for a library's entity; a theorem's in
       a theory that states it (`lemmas my_conjI = conjI [theorem_semantics ‹…›]` states it);
     - a text for another theory's entity holds on the whole machine and is shown in place of the
       one its own theory gives; of several such texts the one written last is shown, an
       importing theory's after an imported one's; the entities that use the entity are not
       interpreted again; when the declaration is deleted, the entity shows its own theory's text
       again, or the installed one, and a text that another theory still declares comes back when
       that theory is next interpreted;
     - declare an item once in a theory, and edit that declaration;
     - two theories under edit that have one long name (two `Draft.Test`) count as one theory,
       and each takes away what the other declared for other theories' entities;
     - a theorem's text belongs to the statement wherever it is stated, a library's included:
       it holds on the whole machine, and the later theory wins;
     - to withdraw a text, delete the declaration and let the theory be interpreted before
       deleting or editing the lemma;
     - removing a theorem's declaration gives the statement to the LLM, even where another
       theory, an imported one included, still declares it;
     - an entity or a theorem excluded from retrieval has no record, so a text for it does
       nothing;
     - when a theory declares a text for an entity of its own, the entities that use that entity
       are interpreted again only when the text changes;
     - write it last in an attribute list; never inside `concept_export`'s argument;
     - a proof method's text is `AoA_tactics`'.
   - `CROSS_VERSION_MIGRATION_PLAN.md` §3.7's copy table gains the rows of `declaring_theory` and
     `replaced_interpretation`, and its row of `baseline_interpretation` takes the replaced text
     where there is one (§6); §3.10's list of build-only fields gains the second.
   - `SEMANTIC_CHANGE_GATE_PLAN.md`: D2's wording and §3's new row (§5.5); §5.2's description of
     the dry run, which returns a second number (§5.7; D7 itself stands); and the texts of its
     §12 that §11 changes.
   - The comments on the dry run and its zero: `interpret_command.ML` (two), `semantic_store.ML`
     (at `interpret_file_dry_run_cmd`, `dry_run_payload`, the signature and the callback),
     `interpret_file`, and the docstring of `update_interpretations`.
   - `RELEASE.md`: the exporter's floor (§6), and the export's line among what is read there
     before a release.
   - The docstring of `declare_interpretation`: its reason ("which holds for no other kind") is
     reworded, since other kinds now have a declared source too.

## 11. The texts and the names, approved

1. The texts of §1 item 13. The errors of §3.4 items 5 and 8 (in a locale's block) are those of §1
   item 17.
   - Errors, read by the theory's author:
     - §3.4 item 1: `The interpretation is empty.`
     - item 3: `theorem_semantics needs a theorem: write "declare <fact> [theorem_semantics ‹…›]".`
     - item 4: `An interpretation cannot be declared here. For an assumption in the header of a
       locale or class, write the declaration in the block, with "declare".`
     - item 5: `The locale "L" is declared in theory "T", so no interpretation can be declared in
       its block here. Write the declaration after the block, with the qualified name. For a
       theorem that this theory does not state, state it again there: "lemmas <name> = <qualified
       name> [theorem_semantics ‹…›]".`
     - item 7: `"zed" is not declared by the locale "L" itself. Write the declaration outside the
       block of "L".`
     - item 8, in a locale's block: `"foo" is not a constant that the locale "L" itself declares.
       For a constant of another locale, write the declaration outside this block. A constant
       that the command "interpretation" or "sublocale" makes inside a block cannot be given a
       text.`
     - item 8, in a `context` block at theory level, with the full name the rule computed:
       `"I.foo" is local to this block: the theory has no constant "T.I.foo". A constant that the
       command "interpretation" makes inside a block cannot be given a text.`
     - item 8, in a class: `"inn" is local to the block of the class "C" or to a block inside
       it. For a constant defined in a block inside the class, write the declaration in the
       block of the class, after that block. A constant that the command "interpretation" makes
       inside a block cannot be given a text.`
     - item 9, by the fact's number of theorems: `"foo_def" is an ordinary fact, not a collection
       such as "named_theorems" makes. For its theorem, write "declare foo_def
       [theorem_semantics ‹…›]".` and `"my_rules" is an ordinary fact of 3 theorems, not a
       collection such as "named_theorems" makes. "declare my_rules [theorem_semantics ‹…›]"
       gives the text to each of them.`
   - The run's opening line (GATE §12 #16) when the run answers some seeds itself; T, M as
     there, D = the seeds the run answers (those with a declared text, and those whose stored
     text stands, §5.4), K = the other seeds. The three existing lines stay for
     D = 0. For D > 0, one line of up to three clauses after the count:
     `[Semantic_Embedding] Interpreting <theory>: <T> entities; <M> are already interpreted,
     <D> take a declared interpretation, asking the LLM for <K> (or more).`
     - the M clause is left out when M = 0;
     - `(or more)` only when M > 0: with M = 0 every entry is enrolled from the start;
     - when K = 0 there is no LLM clause (a judge session may still run for a changed text, so
       nothing is said of the LLM);
     - singular forms: `1 entity`, `1 is already interpreted`, `1 takes a declared
       interpretation`.
     - Examples:
       `Interpreting X: 5 entities; 2 take a declared interpretation, asking the LLM for 3.`
       `Interpreting X: 1 entity; 1 takes a declared interpretation.`
       `Interpreting X: 5 entities; 4 are already interpreted, 1 takes a declared
       interpretation.`
   - GATE §12 #8 and #9 say "This calls the LLM: it may take a long time and cost money", which is
     not true when every counted seed is declared (§5.6). Both become `This may call the LLM,
     which can take a long time and cost money.`; #9 keeps its closing `Proceed?`.
2. The texts that §1 item 14 adds or changes, beside those two errors (§1 item 17).
   - The run's lines for other theories' entities (§5.7), each only when its number is not 0:
     - `[Semantic_Embedding] X: 1 entity outside this theory takes the interpretation declared
       here.` / `X: 3 entities outside this theory take the interpretations declared here.`
     - `[Semantic_Embedding] X: no interpretation is declared here any more for the constant
       "List.map".` / `X: no interpretations are declared here any more for 3 entities outside
       this theory.` The singular names the kind, since a locale and its predicate share one
       name: `constant`, `type`, `class`, `locale`, `collection`.
   - The opening message of a live run (`interpret_with_parallel'`), which says today that the
     theories' `constants, theorems, types and locales will be translated into English`: that is
     not so for one that has its interpretation, nor for a declared text. Its first sentence
     becomes `[Semantic_Embedding] Interpreting 5 theories: each constant, theorem, type and
     locale that has no up-to-date English interpretation gets one, which is stored in the
     semantic database.` The sentence on interrupting stays. Here and in the closing `Done: 5
     theories.`, one theory reads `1 theory`.
   - The export's line (§7): `1 interpretation was declared in theory A.B` / `12 interpretations
     were declared in theory A.B` / `12 interpretations were declared in 2 theories: A.B, C.D`.
3. Two names in the data (§6): the record field `replaced_interpretation` (the text that another
   theory's declaration replaced) and the theory-status key `declared_keys` (the other theories'
   entities this theory declared a text for).
