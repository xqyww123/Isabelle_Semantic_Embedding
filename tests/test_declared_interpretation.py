"""Declared interpretations (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md), the Python side:
the wire, the scan, the run's own answers, the gate, the write, and the texts a theory
declares for entities of other theories.  Isolated store, deterministic drivers.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_declared_interpretation.py
"""
from __future__ import annotations

import asyncio

import msgpack
import pytest

import Isabelle_Semantic_Embedding.semantic_embedding as SE
import Isabelle_Semantic_Embedding.semantic_interpretation as SI
import Isabelle_Semantic_Embedding.semantics as S
from Isabelle_RPC_Host.universal_key import EntityKind
from Isabelle_Semantic_Embedding.semantics import Semantic_DB
from Isabelle_Semantic_Embedding.migration import MigrationContext
from layered_db import (STORE, cache, mk_system, reg, reset_singletons, thm,  # noqa: F401
                        write_user, write_user_registry, write_vectors)
from live_run import Calls, dry_counts, interpret_live, until_written
from test_cross_version_migration import (
    COLL, CONST, D0, D1, DG, DG2, FINISHED, H, P1, T0, T1, _ctx, _world, ent, ns, trec)

pytestmark = pytest.mark.usefixtures("cache")

T, D, X, Y = "Tst.T", "Tst.D", "Tst.X", "Tst.Y"
WT, WD, WX, WY = H(0x81), H(0x83), H(0x85), H(0x87)     # their hashes under edit
THM = EntityKind.THEOREM
C = ns(WT, CONST, "Tst.c")
SHARED = thm([P1], b"t")               # a statement over Pure only: a persistent key


def put(records: 'dict[bytes, S.SemanticRecord]') -> None:
    write_user({k: Semantic_DB._encode(r) for k, r in records.items()})


def texts(key: bytes) -> tuple:
    """The shown pair and the replaced one."""
    r = Semantic_DB[key]
    assert r is not None
    return (r.interpretation, r.declaring_theory), r.replaced_interpretation


def status(key: bytes) -> dict:
    raw = Semantic_DB._get_raw(key)
    return S.unpack_thy_status(raw) if raw else {}


def const(name="Tst.c", *, key=None, text="meaning", by=None, baseline="meaning", deps=None,
          **kw) -> 'S.SemanticRecord':
    key = key or ns(WT, CONST, name)
    return trec(CONST, name, deps=deps or [key], version=1, ia=1, interp=text,
                baseline=baseline, **kw)._replace(declaring_theory=by)


def centry(name="Tst.c", declared=None, *, digest=DG, deps=None) -> SI.Entry:
    key = ns(WT, CONST, name)
    return ent(CONST, name, key, digest=digest, deps=deps or [key])._replace(
        declared_interpretation=declared)


def lemma(declared=None, *, key=SHARED, deps=(C,)) -> SI.Entry:
    return ent(THM, "Tst.t", key, digest=None, deps=deps)._replace(
        declared_interpretation=declared)


class Run:
    """Runs `interpret_file` and keeps the lines it printed and what it asked."""

    def __init__(self, monkeypatch, tmp_path, cache):  # noqa: F811
        self.monkeypatch, self.tmp_path, self.cache = monkeypatch, tmp_path, cache
        self.lines: 'list[str]' = []

        async def report(msg, *, warn=False):
            self.lines.append(msg)
        monkeypatch.setattr(SI, "_report", report)

    def __call__(self, key, entries, theory=T, *, ctx=None, changed=(), **kw) -> Calls:
        self.lines.clear()
        calls = Calls()
        self.result = interpret_live(self.monkeypatch, self.tmp_path, key, ctx, entries,
                                     theory=theory, calls=calls, changed=changed, **kw)
        return calls


    def vector(self, key: bytes) -> 'bytes | None':
        with SE._get_lmdb_env(str(self.cache / STORE)).begin() as txn:
            return txn.get(key)


@pytest.fixture
def run(monkeypatch, tmp_path, cache):  # noqa: F811
    return Run(monkeypatch, tmp_path, cache)


def silent(calls: Calls) -> bool:
    """Neither the LLM nor the prefilter was asked anything."""
    return not (calls.sessions or calls.judged or calls.prefiltered)


# --- §5.2, §6: the wire and the codec -------------------------------------------------

def wire_entry(*declared) -> tuple:
    return (int(CONST), "Tst.c", "P", None, C, "", None, [], None, DG, [], *declared)


def test_the_declared_text_of_an_entry_is_normalized():
    given, none = SI._entries_of_wire([wire_entry("for all\n  \\<forall>x"), wire_entry(None)])
    assert given.declared_interpretation == "for all ∀x"
    assert none.declared_interpretation is None
    with pytest.raises(RuntimeError, match="11 components, expected 12"):
        SI._entries_of_wire([wire_entry()])


def test_the_payload_says_whether_the_theory_is_finished_and_what_it_declares_for_others():
    payload = SI._payload_of_wire(["/T.thy", T, WT, "", None, [], False, [(C, "a \\<and>\n b")]])
    assert payload["theory_finished"] is False
    assert payload["declared_for_others"] == {C: "a ∧ b"}


def test_the_two_fields_of_the_record():
    rec = const(by=D)._replace(replaced_interpretation=("own", None))
    raw = Semantic_DB._encode(rec)
    assert Semantic_DB._decode(raw) == rec
    older = S.pack_fields(msgpack.unpackb(raw)[:18])
    assert Semantic_DB._decode(older) == rec._replace(declaring_theory=None,
                                                      replaced_interpretation=None)
    assert rec.own == const(text="own")
    assert const(by=D).own == const(by=D)


# --- §5.3: the scan -------------------------------------------------------------------

GATED = (centry(), const())
COLLECTION = (ent(COLL, "Tst.s", ns(WT, COLL, "Tst.s"), digest=None), trec(COLL, "Tst.s", digest=None))
LIBRARY = (ent(THM, "Tst.t", SHARED, digest=None), trec(THM, "Tst.t", digest=None))


@pytest.mark.parametrize("entry, record", [GATED, COLLECTION, LIBRARY])
@pytest.mark.parametrize("declared, stored, by, finished, criterion", [
    ("t", "meaning", None, True, "declared"),      # new
    ("t", "u", T, True, "declared"),               # changed
    ("t", "t", X, True, "declared"),               # moved here from X
    ("t", "t", None, True, "declared"),            # the LLM's text by chance: say whose it is
    ("t", "t", T, True, None),
    (None, "t", T, True, "undeclared"),            # removed
    (None, "t", T, False, None),                   # perhaps further down
    (None, "t", X, True, None),                    # this theory only restates it
    (None, "meaning", None, True, None),
])
def test_the_criteria(entry, record, declared, stored, by, finished, criterion):
    e = entry._replace(declared_interpretation=declared)
    r = record._replace(interpretation=stored, declaring_theory=by)
    assert SI._scan_criterion(e, r, SI._EffStar({e.universal_key: r}), 1, T, finished)[0] == criterion


def test_a_run_inside_a_theory_keeps_the_text_of_a_declaration_it_does_not_see(run):
    put({C: const(text="t", by=T, baseline="t")})
    assert silent(run(WT, [centry(digest=DG2)], theory_finished=False))
    r = Semantic_DB[C]
    assert texts(C) == (("t", T), None) and (r.semantic_digest, r.version) == (DG2, 1)
    assert dry_counts(WT, [centry(digest=DG2)], theory_finished=False) == (0, 0)
    # the whole theory, without the declaration
    assert dry_counts(WT, [centry(digest=DG2)]) == (1, 0)
    assert run(WT, [centry(digest=DG2)]).turns == [["Tst.c"]]
    assert texts(C) == (("new Tst.c", None), None)


# --- §5.4: the answer -----------------------------------------------------------------

def test_a_declared_text_is_written_without_a_session(run):
    before = {b"model": "m", b"driver": "d", b"cost_usd": 1.0, b"input_tokens": 7}
    write_user({WT: msgpack.packb(before)})
    assert silent(run(WT, [centry(declared="t"), lemma("s")]))
    assert texts(C) == (("t", T), None) and texts(SHARED) == (("s", T), None)
    assert Semantic_DB[C].baseline_interpretation == "t"
    assert status(WT) == before
    assert run.result.interpretations == ["t", "s"]
    assert run.result.cumulative_cost.cost_usd == 1.0
    assert run.lines[0] == "Interpreting Tst.T: 2 entities; 2 take a declared interpretation."


def test_a_session_opens_only_for_what_the_llm_is_asked(run):
    """c's new text is judged different; its dependents u and v are enrolled then, and
    only u, which declares nothing, is sent."""
    u, v = (ns(WT, CONST, f"Tst.{n}") for n in "uv")
    put({C: const(baseline="old", text="old"), u: const("Tst.u", deps=[u, C]),
         v: const("Tst.v", deps=[v, C], text="v", by=T, baseline="v")})
    open_at_the_verdict = []

    async def hold(name):
        if name == "Tst.c":
            open_at_the_verdict.append(calls.sessions)
    calls = Calls()
    interpret_live(run.monkeypatch, run.tmp_path, WT, None,
                   [centry(declared="t"), centry("Tst.u", deps=[u, C]),
                    centry("Tst.v", "v", deps=[v, C])],
                   calls=calls, changed={"Tst.c"}, hold=hold)
    assert open_at_the_verdict == [0]
    assert (calls.sessions, calls.turns, sorted(calls.judged)) == (1, [["Tst.u"]], ["Tst.c", "Tst.u"])
    assert texts(C)[0] == ("t", T) and texts(u)[0] == ("new Tst.u", None)
    assert texts(v)[0] == ("v", T) and Semantic_DB[v].interpreted_at == 2
    assert run.lines[0] == ("Interpreting Tst.T: 3 entities; 2 are already interpreted, "
                            "1 takes a declared interpretation.")


def test_a_rate_limit_in_a_turn_sends_no_declared_entry(run):
    """a's CHANGED verdict enrols c, which declares its text; then the turn dies."""
    run.monkeypatch.setattr(SI.random, "uniform", lambda lo, hi: 0.0)
    a = ns(WT, CONST, "Tst.a")
    put({a: const("Tst.a", text="old", baseline="old"),
         C: const(deps=[C, a], text="t", by=T, baseline="t")})
    queued = []

    async def after(task, i):
        if not queued:
            await until_written(task, i)
            queued.append([e.name for e, s in zip(task.entries, task.state) if s == SI._QUEUED])
            raise SI.RateLimitError()
    calls = run(WT, [centry("Tst.a", digest=DG2), centry(declared="t", deps=[C, a]),
                     centry("Tst.b")], changed={"Tst.a"}, after=after)
    assert queued == [["Tst.c"]]
    assert calls.turns == [["Tst.a", "Tst.b"], ["Tst.b"]] and calls.sessions == 2
    assert run.result.interpretations == ["new Tst.a", "t", "new Tst.b"]
    assert Semantic_DB[C].interpreted_at == 2 and calls.judged == ["Tst.a"]


def test_the_answer_tool_refuses_what_the_run_answers_itself():
    entries = [centry("Tst.a", "t"), centry("Tst.b"), centry("Tst.c")]
    records = [None, const("Tst.b", text="x", by=X), None]
    task = SI.InterpretationTask(
        None, "T.thy", T, WT, entries, epsilon=1,  # type: ignore[arg-type]
        rec_cache={e.universal_key: r for e, r in zip(entries, records)})
    for i in range(3):
        task.enqueue(i)
    accepted = []
    task.on_answer = lambda i, text: accepted.append((i, text))  # type: ignore[method-assign]
    out = asyncio.run(SI.mk_answer_tool(task).handler({"interpretations": [
        {"type": "constant", "name": e.name, "translation": "llm"} for e in entries]}))
    assert accepted == [(2, "llm")]
    said = out["content"][0]["text"]
    assert "Unknown entry: 'constant Tst.a'" in said and "Unknown entry: 'constant Tst.b'" in said


# --- §5.5: the gate and the write -----------------------------------------------------

def test_a_changed_declared_text_is_judged(run):
    put({C: const(text="t", by=T, baseline="t")})
    calls = run(WT, [centry(declared="t2")], changed={"Tst.c"})
    assert (calls.judged, calls.sessions) == (["Tst.c"], 0)
    assert texts(C)[0] == ("t2", T) and Semantic_DB[C].version == 2


@pytest.mark.parametrize("declared, stored, baseline", [
    ("t", "t", "t"),
    ("t", "t", "old"),            # judged the same as the baseline before
    ("old", "t", "old"),          # back to the baseline
    (None, "new Tst.c", "old"),   # the LLM's text, as it was
])
def test_a_text_already_judged_is_unchanged(run, declared, stored, baseline):
    u = ns(WT, CONST, "Tst.u")
    put({C: const(text=stored, by=T if declared else None, baseline=baseline),
         u: const("Tst.u", deps=[u, C])})
    calls = run(WT, [centry(declared=declared, digest=DG2), centry("Tst.u", deps=[u, C])],
                changed={"Tst.c"})
    assert not calls.judged and not calls.prefiltered
    assert calls.turns == ([] if declared else [["Tst.c"]])
    r = Semantic_DB[C]
    assert (r.semantic_digest, r.version, r.baseline_interpretation) == (DG2, 1, baseline)
    assert r.interpretation == (declared or stored)
    assert Semantic_DB[u].interpretation == "meaning"


def test_the_vector_stays_where_the_embedded_document_does(run):
    """v is enrolled by c's CHANGED verdict and answered with the text it has; e shows D's
    text while its own changes."""
    v = ns(WT, CONST, "Tst.v")
    put({C: const(text="old", baseline="old"),
         v: const("Tst.v", deps=[v, C], text="v", by=T, baseline="v"),
         E: OWN._replace(interpretation="d", declaring_theory=D,
                         replaced_interpretation=("own", None))})
    write_vectors(run.cache, {k: b"vec" for k in (C, v, E)})
    run(WT, [centry(digest=DG2), centry("Tst.v", "v", deps=[v, C]), eentry(digest=DG2)],
        changed={"Tst.c"})
    assert Semantic_DB[v].interpreted_at == 2 and texts(E) == (("d", D), ("new Tst.e", None))
    assert (run.vector(C), run.vector(v), run.vector(E)) == (S.TOMBSTONE, b"vec", b"vec")


def test_another_theory_s_text_stays_and_the_other_fields_are_written(run):
    """Y restates X's declared statement: under edit, its record is stale (no gate
    fields), and the LLM is not asked for a text that would be discarded."""
    put({SHARED: trec(THM, "X.t", digest=None, interp="x")._replace(declaring_theory=X)})
    assert silent(run(WY, [lemma()], Y))
    r = Semantic_DB[SHARED]
    assert texts(SHARED) == (("x", X), None)
    assert (r.name, r.deps, r.version) == ("Tst.t", [C], 1) and r.interpreted_at is not None
    assert run.result.interpretations == ["x"]
    # X itself asks the LLM once its declaration is gone
    assert run(WX, [lemma()], X).turns == [["Tst.t"]]
    assert texts(SHARED) == (("new Tst.t", None), None)


def test_a_declaration_written_after_the_scan_is_kept(run):
    async def after(task, i):       # the answer is given, its gate has not run
        put({SHARED: trec(THM, "X.t", digest=None, interp="x")._replace(declaring_theory=X)})
    assert run(WY, [lemma()], Y, after=after).turns == [["Tst.t"]]
    assert texts(SHARED) == (("x", X), None) and Semantic_DB[SHARED].deps == [C]
    assert run.result.interpretations == ["x"]


def test_a_declaration_dropped_after_the_scan_does_not_come_back(run):
    put({SHARED: trec(THM, "X.t", digest=None, interp="x")._replace(declaring_theory=X)})
    write = SI._write

    def x_writes_first(*args):
        put({SHARED: trec(THM, "X.t", digest=None, interp="llm")})
        return write(*args)
    run.monkeypatch.setattr(SI, "_write", x_writes_first)
    assert silent(run(WY, [lemma()], Y))
    assert texts(SHARED) == (("llm", None), None) and run.result.interpretations == ["llm"]


def test_a_text_that_leaves_with_its_statement_stays(run):
    """§4.4 item 6."""
    run(WX, [lemma("x")], X)
    other = thm([P1], b"edited")
    run(WX, [], X)                                              # the lemma deleted
    run(WX, [lemma("x2", key=other)], X)                        # or its statement edited
    assert texts(SHARED) == (("x", X), None) and texts(other) == (("x2", X), None)
    assert silent(run(WY, [lemma(deps=[C, ns(WT, CONST, "Tst.n")])], Y))
    assert texts(SHARED) == (("x", X), None)


def test_two_theories_that_declare_one_statement(run):
    """§4.4 item 4: Y imports X."""
    run(WX, [lemma("x")], X)
    assert silent(run(WY, [lemma("y")], Y)) and texts(SHARED)[0] == ("y", Y)
    assert run(WY, [lemma()], Y).turns == [["Tst.t"]]
    assert texts(SHARED)[0] == ("new Tst.t", None)
    assert silent(run(WX, [lemma("x")], X)) and texts(SHARED)[0] == ("x", X)
    assert silent(run(WY, [lemma()], Y)) and texts(SHARED)[0] == ("x", X)


# --- §11: the texts -------------------------------------------------------------------

@pytest.mark.parametrize("n, n_cached, n_own, line", [
    (5, 0, 2, "5 entities; 2 take a declared interpretation, asking the LLM for 3."),
    (1, 0, 1, "1 entity; 1 takes a declared interpretation."),
    (5, 4, 1, "5 entities; 4 are already interpreted, 1 takes a declared interpretation."),
    (9, 1, 2, "9 entities; 1 is already interpreted, 2 take a declared interpretation, "
              "asking the LLM for 6 (or more)."),
])
def test_the_opening_line(n, n_cached, n_own, line):
    assert SI._msg_opening("X", n, n_cached, n_own) == "Interpreting X: " + line


class _Shell:
    """The connection of `update_interpretations`, whose dry run counts (n, n_others)."""

    def __init__(self, n, n_others):
        self.counts = (["Tst.D"], n, n_others)
        self.live = 0
        self.said: 'list[str]' = []

    async def config_lookup(self, name, ctxt):
        return True

    async def callback(self, name, arg):
        assert name == "Semantic_Store.interpret_theories"
        if arg[3]:
            return self.counts
        self.live += 1
        return ([], -1, -1)

    async def say(self, msg):
        self.said.append(msg)
    tracing = warning = writeln = say

    async def dialogue(self, msg, options):
        self.said.append(msg)
        return "No"


@pytest.mark.parametrize("n_others, live", [(0, 0), (1, 1), (400, 1)])
def test_texts_for_others_alone_are_written_without_a_word(n_others, live):
    shell = _Shell(0, n_others)
    asyncio.run(S.update_interpretations(shell, ask_user=True))  # type: ignore[arg-type]
    assert (shell.live, shell.said) == (live, [])


def test_the_question_says_that_the_llm_may_be_called():
    shell = _Shell(S._UPDATE_ASK_THRESHOLD, 3)
    asyncio.run(S.update_interpretations(shell, ask_user=True))  # type: ignore[arg-type]
    assert shell.said[0].endswith(
        "\nThis may call the LLM, which can take a long time and cost money. Proceed?")
    assert shell.live == 0


# --- §5.7: the texts for other theories' entities ---------------------------------------

E = ns(WT, CONST, "Tst.e")
OWN = const("Tst.e", text="own", baseline="own")
GIVEN = "Tst.D: 1 entity outside this theory takes the interpretation declared here."
GONE = 'Tst.D: no interpretation is declared here any more for the constant "Tst.e".'


def eentry(declared=None, **kw) -> SI.Entry:
    return centry("Tst.e", declared, **kw)


def declare(run, texts_for_others: dict, *, key=WD, theory=D, entries=(), **kw) -> Calls:
    """The run of a theory that declares `texts_for_others` and has `entries`."""
    return run(key, list(entries), theory, declared_for_others=texts_for_others, **kw)


def counts(texts_for_others: dict, *, key=WD, theory=D, entries=(), **kw) -> 'tuple[int, int]':
    return dry_counts(key, list(entries), theory=theory, declared_for_others=texts_for_others, **kw)


def snapshot() -> dict:
    with Semantic_DB._ensure_env().begin() as txn:
        return {bytes(k): bytes(v) for k, v in txn.cursor()}


def test_a_text_for_another_theory_s_entity(run):
    put({E: OWN})

    def step(declared, w, line, shown, *, invalidated):
        before = snapshot()
        write_vectors(run.cache, {E: b"v"})
        run.lines.clear()
        assert counts(declared) == (0, w) and not run.lines and snapshot() == before
        assert silent(declare(run, declared))
        assert run.lines == ([line] if line else [])
        assert texts(E) == shown
        # every other field is the entity's own theory's
        assert Semantic_DB[E].own == OWN
        assert run.vector(E) == (S.TOMBSTONE if invalidated else b"v")
        assert Semantic_DB.declared_keys(WD) == ({E} if declared else set())
        assert counts(declared) == (0, 0)
    held = ("own", None)
    step({E: "d"}, 1, GIVEN, (("d", D), held), invalidated=True)
    step({E: "d2"}, 1, GIVEN, (("d2", D), held), invalidated=True)
    step({E: "d2"}, 0, None, (("d2", D), held), invalidated=False)
    step({}, 1, GONE, (held, None), invalidated=True)


def _status_lost():
    with Semantic_DB._ensure_env().begin(write=True) as txn:
        txn.delete(WD)
    return WD, E


def _another_hash_of_d():
    return H(0x90), E


def _a_copy_under_another_hash_of_t():
    copy = ns(H(0x92), CONST, "Tst.e")
    put({copy: Semantic_DB[E]})
    return WD, copy


@pytest.mark.parametrize("move", [_status_lost, _another_hash_of_d, _a_copy_under_another_hash_of_t])
def test_an_unchanged_text_whose_key_the_list_lacks_is_listed_again(run, move):
    put({E: OWN})
    declare(run, {E: "d"})
    key, e = move()
    write_vectors(run.cache, {e: b"v"})
    assert counts({e: "d"}, key=key) == (0, 1)
    assert silent(declare(run, {e: "d"}, key=key)) and run.lines == []
    assert e in Semantic_DB.declared_keys(key) and counts({e: "d"}, key=key) == (0, 0)
    assert run.vector(e) == b"v"
    declare(run, {}, key=key)
    assert texts(e) == (("own", None), None)


def test_an_entity_without_a_record_takes_nothing(run):
    assert counts({E: "d"}) == (0, 0)
    declare(run, {E: "d"})
    assert Semantic_DB[E] is None and run.lines == [] and snapshot() == {}


def test_the_entity_s_own_theory_goes_on_with_its_own_text(run):
    put({E: OWN})
    declare(run, {E: "d"})
    assert dry_counts(WT, [eentry()]) == (0, 0)
    # a changed definition: the LLM is asked, the judge compares T's texts
    calls = run(WT, [eentry(digest=DG2)], changed={"Tst.e"})
    assert (calls.turns, calls.judged) == ([["Tst.e"]], ["Tst.e"])
    assert texts(E) == (("d", D), ("new Tst.e", None))
    r = Semantic_DB[E]
    assert (r.semantic_digest, r.version, r.baseline_interpretation) == (DG2, 2, "new Tst.e")
    assert run.result.interpretations == ["new Tst.e"]
    # T declares it too: added, changed, deleted
    run(WT, [eentry("t", digest=DG2)])
    assert texts(E) == (("d", D), ("t", T))
    run(WT, [eentry("t2", digest=DG2)])
    assert texts(E) == (("d", D), ("t2", T)) and dry_counts(WT, [eentry("t2", digest=DG2)]) == (0, 0)
    assert run(WT, [eentry(digest=DG2)]).turns == [["Tst.e"]]
    assert texts(E) == (("d", D), ("new Tst.e", None))
    declare(run, {})
    assert texts(E) == (("new Tst.e", None), None)


def test_d_writes_between_the_scan_and_the_write_of_t(run):
    put({E: OWN})

    async def after(task, i):
        Semantic_DB.declare_for_others(D, WD, {E: "d"}, set(), theory_finished=True, dry_run=False)
    run(WT, [eentry(digest=DG2)], after=after)
    assert texts(E) == (("d", D), ("new Tst.e", None))


@pytest.mark.parametrize("held", [("own", None), ("x", X)])
@pytest.mark.parametrize("where", ["under edit", "persistent", "installed"])
def test_a_deletion_puts_the_replaced_text_back(run, where, held):
    h = WT if where == "under edit" else T1
    e = ns(h, CONST, "Tst.e")
    records = {e: Semantic_DB._encode(OWN._replace(interpretation=held[0], declaring_theory=held[1])),
               h: FINISHED}
    if where == "installed":
        mk_system(run.cache, records)
        reset_singletons()
    else:
        write_user(records)
    declare(run, {e: "d"})
    assert texts(e) == (("d", D), held)
    assert silent(declare(run, {}))
    assert texts(e) == (held, None) and status(h) == {b"finished": True}
    assert Semantic_DB.declared_keys(WD) == set() and run.lines == [GONE]
    assert silent(declare(run, {})) and run.lines == []         # nothing is left to do


def test_the_later_of_two_theories_is_shown(run):
    put({E: OWN})
    held = ("own", None)
    for first, second in (((WX, X, "x"), (WD, D, "d")), ((WD, D, "d"), (WX, X, "x"))):
        for key, theory, text in (first, second):
            declare(run, {E: text}, key=key, theory=theory)
        assert texts(E) == ((second[2], second[1]), held)
    # shown is X's.  D deletes: nothing is done.
    declare(run, {})
    assert texts(E) == (("x", X), held) and run.lines == []
    assert Semantic_DB.declared_keys(WD) == set()
    # D declares again, X still does; D deletes; X's next scan writes X's text again
    declare(run, {E: "d"})
    declare(run, {})
    assert texts(E) == (held, None)
    assert counts({E: "x"}, key=WX, theory=X) == (0, 1)
    declare(run, {E: "x"}, key=WX, theory=X)
    assert texts(E) == (("x", X), held)


def test_the_entity_s_theory_under_two_hashes(run):
    """D under edit reads T from a heap, then from its source."""
    heap = ns(T1, CONST, "Tst.e")
    put({E: OWN, heap: OWN._replace(interpretation="own, in the heap")})
    declare(run, {heap: "d"})
    assert silent(declare(run, {E: "d"}))
    assert texts(heap)[0] == texts(E)[0] == ("d", D)
    assert Semantic_DB.declared_keys(WD) == {heap, E}
    assert counts({}) == (0, 1)
    declare(run, {})
    assert texts(E) == (("own", None), None) and texts(heap) == (("own, in the heap", None), None)
    assert run.lines == [GONE]


def test_a_run_inside_the_declaring_theory_takes_nothing_away(run):
    put({E: OWN})
    declare(run, {E: "d"})
    assert counts({}, theory_finished=False) == (0, 0)
    declare(run, {}, theory_finished=False)
    assert texts(E) == (("d", D), ("own", None)) and Semantic_DB.declared_keys(WD) == {E}
    declare(run, {E: "d2"}, theory_finished=False)
    assert texts(E)[0] == ("d2", D)
    declare(run, {})
    assert texts(E) == (("own", None), None)


def test_the_lines_and_the_entities_of_the_declaring_theory(run):
    f, loc = ns(WT, CONST, "Tst.f"), ns(WT, EntityKind.LOCALE, "Tst.L")
    put({E: OWN, f: const("Tst.f"), loc: trec(EntityKind.LOCALE, "Tst.L")})
    own = ent(CONST, "Tst.d", ns(WD, CONST, "Tst.d"), deps=[E])
    calls = declare(run, {E: "e", f: "f", loc: "l"}, entries=[own])
    assert calls.turns == [["Tst.d"]]
    several = "Tst.D: 3 entities outside this theory take the interpretations declared here."
    assert run.lines[1] == several and sum("outside" in line for line in run.lines) == 1
    # its entity uses e: no verdict was given on e, so nothing is stale
    assert counts({E: "e", f: "f", loc: "l"}, entries=[own]) == (0, 0)
    declare(run, {E: "e", f: "f"})
    assert run.lines == ['Tst.D: no interpretation is declared here any more for the locale "Tst.L".']
    declare(run, {})
    assert run.lines == [
        "Tst.D: no interpretations are declared here any more for 2 entities outside this theory."]


def test_a_theory_with_nothing_at_all_is_not_touched(run):
    assert silent(declare(run, {})) and run.lines == [] and snapshot() == {}
    assert counts({}) == (0, 0)
    assert run.result == SI.InterpretationResult([], [], SI._NO_COST, SI._NO_COST)
    # marked as interpreted and never charged: the cost is still a real, which ML unpacks
    write_user({WD: FINISHED})
    declare(run, {})
    assert run.result.cumulative_cost == SI._NO_COST
    assert isinstance(run.result.cumulative_cost.cost_usd, float)


# --- §6: the texts of a predecessor, under the migration switch ----------------------------

E0, E1 = ns(T0, CONST, "Tst.e"), ns(T1, CONST, "Tst.e")


def upgrade(listed: 'list[bytes]', records: 'dict[bytes, S.SemanticRecord]',
            new_status=None) -> 'MigrationContext':
    """T and D of the older generation, finished, D's status listing `listed`; the context
    of a run over their new hashes."""
    _world(records)
    write_user({D0: msgpack.packb({"finished": True, "declared_keys": listed})})
    if new_status is not None:
        write_user({D1: msgpack.packb(new_status)})
    return _ctx([("Pure", P1), (T, T1), (D, D1)])


def shown_by_d(name="Tst.e", h=T0) -> 'S.SemanticRecord':
    key = ns(h, CONST, name)
    return const(name, key=key, text="d", by=D, baseline="own")._replace(
        replaced_interpretation=("own", None))


def test_a_declaration_kept_across_a_migration(run):
    ctx = upgrade([E0], {E0: shown_by_d()})
    assert silent(run(T1, [ent(CONST, "Tst.e", E1, deps=[E1])], ctx=ctx))
    assert texts(E1) == (("d", D), ("own", None)) and Semantic_DB[E1].migrated_from == E0
    assert counts({E1: "d"}, key=D1, ctx=ctx) == (0, 1)       # the new list lacks the key
    assert silent(declare(run, {E1: "d"}, key=D1, ctx=ctx)) and run.lines == []
    assert Semantic_DB.declared_keys(D1) == {E0, E1}


def test_a_declaration_removed_with_the_new_release(run):
    """D has no entries, and the declaration was its last."""
    ctx = upgrade([E0], {E0: shown_by_d()})
    run(T1, [ent(CONST, "Tst.e", E1, deps=[E1])], ctx=ctx)
    assert counts({}, key=D1, ctx=ctx) == (0, 1)
    assert silent(declare(run, {}, key=D1, ctx=ctx)) and run.lines == [GONE]
    assert texts(E1) == (("own", None), None)
    # Marked, D reads its own list alone.
    write_user({D1: FINISHED})
    assert ctx.declared_keys(D1) == set()


def test_the_declaring_theory_missed_a_generation(run):
    """D0's list names T's hash before T0, whose copy in T0 D has never seen."""
    older = H(0x2E)
    ctx = upgrade([ns(older, CONST, "Tst.e")],
                  {ns(older, CONST, "Tst.e"): shown_by_d(h=older), E0: shown_by_d()})
    write_user_registry({older: reg(T, 0)})
    run(T1, [ent(CONST, "Tst.e", E1, deps=[E1])], ctx=ctx)
    declare(run, {}, key=D1, ctx=ctx)
    assert texts(E1) == (("own", None), None) and run.lines == [GONE]


def test_a_run_cut_off_before_left_a_list_under_the_new_hash(run):
    f0, f1 = ns(T0, CONST, "Tst.f"), ns(T1, CONST, "Tst.f")
    ctx = upgrade([E0, f0], {E0: shown_by_d(), f0: shown_by_d("Tst.f")},
                  {"declared_keys": [E1]})
    run(T1, [ent(CONST, "Tst.e", E1, deps=[E1]), ent(CONST, "Tst.f", f1, deps=[f1])], ctx=ctx)
    declare(run, {}, key=D1, ctx=ctx)
    assert texts(E1) == texts(f1) == (("own", None), None)
    assert run.lines == [
        "Tst.D: no interpretations are declared here any more for 2 entities outside this theory."]
