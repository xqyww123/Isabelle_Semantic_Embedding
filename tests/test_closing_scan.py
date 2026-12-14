"""End-of-theory freshness (ai-artifacts/CLOSING_SCAN_PLAN.md §5.2), with deterministic
drivers and an isolated DB."""
import asyncio
from argparse import Namespace

import pytest

from Isabelle_Semantic_Embedding import isabelle_semantics as cli
from Isabelle_Semantic_Embedding import semantic_interpretation as si
from Isabelle_Semantic_Embedding.semantics import Semantic_DB, SemanticRecord
from layered_db import cache, thm, write_user  # noqa: F401
from live_run import dry_scan, interpret_live, until_written
from test_cross_version_migration import (
    CONST, D0, D1, DG2, FINISHED, T1, W, H, _ctx, _events, _world, ent, ns, trec)
from Isabelle_RPC_Host.universal_key import EntityKind

pytestmark = pytest.mark.usefixtures("cache")


def _cycle(*, cached, extra=()):
    """SCC {a, b, c}; only a depends on x, whose digest changed; `extra`: more
    (entry, record) pairs."""
    a, b, c, x = (ns(T1, CONST, f"Tst.{n}") for n in "abcx")
    entries = [ent(CONST, "Tst.a", a, deps=[a, b, x]),
               ent(CONST, "Tst.b", b, deps=[b, c]),
               ent(CONST, "Tst.c", c, deps=[c, a]),
               ent(CONST, "Tst.x", x, digest=DG2, deps=[x])]
    records: dict[bytes, SemanticRecord | bytes] = {
        e.universal_key: trec(CONST, e.name, deps=e.deps, version=1, ia=1, baseline="old")
        for e in entries if cached or e.universal_key == x}
    for e, r in extra:
        entries.append(e)
        records[e.universal_key] = r
    _world(records)
    return entries, a, b, c, x


def _asked(events, role="interpretation"):
    return sorted(k for e in events if e["ev"] == "turn" and e["role"] == role for k in e["keys"])


def _run(monkeypatch, tmp_path, entries, **kw):
    interpret_live(monkeypatch, tmp_path, T1, _ctx([("Tst.T", T1)]), entries, **kw)


def test_a_mint_in_an_scc_enrols_the_members_that_are_not_its_direct_dependents(
        cache, monkeypatch, tmp_path):  # noqa: F811
    entries, a, b, c, x = _cycle(cached=True)
    _run(monkeypatch, tmp_path, entries, changed={"Tst.x"})
    events = _events(cache)
    first, second = [e for e in events if e["ev"] == "close"]
    assert first["enrolled"] == [b.hex(), c.hex()] and second["enrolled"] == []
    assert _asked(events) == sorted(k.hex() for k in (a, b, c, x))
    assert dry_scan(T1, entries) == 0


def test_a_mint_in_an_scc_raises_the_members_written_before_it(cache, monkeypatch, tmp_path):  # noqa: F811
    entries, a, b, c, x = _cycle(cached=False)

    async def after(task, i):
        if task.entries[i].universal_key != x:
            await until_written(task, i)

    _run(monkeypatch, tmp_path, entries, changed={"Tst.x"}, batch_size=1, after=after)
    events = _events(cache)
    [mint] = [e for e in events if e["ev"] == "propagate"]
    assert mint["key"] == x.hex() and [r[0] for r in mint["raised"]] == [a.hex()]
    [close] = [e for e in events if e["ev"] == "close"]
    assert [r[0] for r in close["raised"]] == [b.hex(), c.hex()]
    assert close["enrolled"] == []
    assert _asked(events) == sorted(k.hex() for k in (a, b, c, x))
    assert dry_scan(T1, entries) == 0


def _first_write_after_a_mint(cache, monkeypatch, tmp_path, *, same_theory):  # noqa: F811
    """e is written, then the counter moves (a concurrent theory's mint, or a
    seed u of this theory judged different), then e's dependency d is
    first-written at the new counter value."""
    e, d, u = (ns(T1, CONST, f"Tst.{n}") for n in "edu")
    entries = [ent(CONST, "Tst.e", e, deps=[e, d])]
    if same_theory:
        entries.append(ent(CONST, "Tst.u", u, digest=DG2, deps=[u]))
    entries.append(ent(CONST, "Tst.d", d, deps=[d]))
    _world({u: trec(CONST, "Tst.u", deps=[u], version=1, ia=1, baseline="old")}
           if same_theory else {})

    async def after(task, i):
        if task.entries[i].universal_key != d:
            await until_written(task, i)
        if i == 0 and not same_theory:
            with Semantic_DB.gate_write() as w:
                w.mint()

    _run(monkeypatch, tmp_path, entries, changed={"Tst.u"}, batch_size=1, after=after)
    [event] = [x for x in _events(cache) if x["ev"] == "close"]
    assert event["raised"] == [[e.hex(), 1, 2]] and event["enrolled"] == []
    record = Semantic_DB[e]
    assert record is not None and record.version == 1
    assert _asked(_events(cache)) == sorted(x.universal_key.hex() for x in entries)
    assert dry_scan(T1, entries) == 0


def test_a_first_write_after_another_theory_s_mint_leaves_no_earlier_dependent_stale(
        cache, monkeypatch, tmp_path):  # noqa: F811
    _first_write_after_a_mint(cache, monkeypatch, tmp_path, same_theory=False)


def test_a_first_write_after_a_mint_of_the_same_theory_leaves_no_earlier_dependent_stale(
        cache, monkeypatch, tmp_path):  # noqa: F811
    _first_write_after_a_mint(cache, monkeypatch, tmp_path, same_theory=True)


def test_a_closing_scan_enrolment_that_mints_starts_another_round(cache, monkeypatch, tmp_path):  # noqa: F811
    entries, a, b, c, x = _cycle(cached=True)
    c_written = asyncio.Event()

    async def hold(name):
        if name == "Tst.b":
            await c_written.wait()

    async def after(task, i):
        if task.entries[i].universal_key == c:
            await until_written(task, i)
            c_written.set()

    _run(monkeypatch, tmp_path, entries, changed={"Tst.x", "Tst.b"}, batch_size=1,
         hold=hold, after=after)
    events = _events(cache)
    first, second = [e for e in events if e["ev"] == "close"]
    assert first["round"] == 1 and first["enrolled"] == [b.hex(), c.hex()]
    assert second["round"] == 2 and second["enrolled"] == []
    assert [r[0] for r in second["raised"]] == [c.hex()]
    [mint] = [e for e in events if e["ev"] == "propagate" and e["key"] == b.hex()]
    assert [r[0] for r in mint["raised"]] == [a.hex()]
    assert _asked(events) == sorted(k.hex() for k in (a, b, c, x))
    assert dry_scan(T1, entries) == 0


def test_the_raise_pass_precedes_the_enrolment_pass(cache, monkeypatch, tmp_path):  # noqa: F811
    # z, outside the SCC, depends on c: stale through c until c's raise walls it off.
    c, z = ns(T1, CONST, "Tst.c"), ns(T1, CONST, "Tst.z")
    entries, a, b, c, x = _cycle(cached=False, extra=[(
        ent(CONST, "Tst.z", z, deps=[c]), trec(CONST, "Tst.z", deps=[c], version=1, ia=1))])

    async def after(task, i):
        if task.entries[i].universal_key != x:
            await until_written(task, i)

    _run(monkeypatch, tmp_path, entries, changed={"Tst.x"}, batch_size=1, after=after)
    events = _events(cache)
    [close] = [e for e in events if e["ev"] == "close"]
    assert [r[0] for r in close["raised"]] == [b.hex(), c.hex()]
    assert close["enrolled"] == []
    assert z.hex() not in _asked(events)
    assert dry_scan(T1, entries) == 0


def test_the_judge_task_has_no_closing_scan(cache, monkeypatch, tmp_path):  # noqa: F811
    assert si.JudgeTask.close is si.AgentTask.close
    x = ns(T1, CONST, "Tst.x")
    _world({x: trec(CONST, "Tst.x", deps=[x], version=1, ia=1, baseline="old")})
    _run(monkeypatch, tmp_path, [ent(CONST, "Tst.x", x, digest=DG2, deps=[x])], changed={"Tst.x"})
    judge_turns = [e["keys"] for e in _events(cache) if e["ev"] == "turn" and e["role"] == "judge"]
    assert judge_turns == [[x.hex()]]


def test_a_theory_left_stale_by_the_closing_scan_fails_instead_of_returning(monkeypatch, tmp_path):
    entries, _, b, c, _ = _cycle(cached=True)
    monkeypatch.setattr(si.InterpretationTask, "close", lambda self: False)
    with pytest.raises(RuntimeError, match=r"Tst\.b is still stale at completion \(scan criterion 'eff'\)"):
        interpret_live(monkeypatch, tmp_path, T1, None, entries, changed={"Tst.x"})
    for k in (b, c):
        record = Semantic_DB[k]
        assert record is not None and record.interpretation == "meaning"
    assert dry_scan(T1, entries) == 2


def test_an_unchanged_entry_is_raised_after_a_dependency_first_write(
        cache, monkeypatch, tmp_path):  # noqa: F811
    e, d = (ns(T1, CONST, f"Tst.{n}") for n in "ed")
    _world({e: trec(CONST, "Tst.e", deps=[e, d], version=1, ia=1, baseline="old")})
    with Semantic_DB.gate_write() as w:
        assert w.mint() == 2
    entries = [ent(CONST, "Tst.e", e, digest=DG2, deps=[e, d]), ent(CONST, "Tst.d", d, deps=[d])]

    async def after(task, i):
        if i == 0:
            await until_written(task, i)

    _run(monkeypatch, tmp_path, entries, changed=(), batch_size=1, after=after)
    events = _events(cache)
    [close] = [x for x in events if x["ev"] == "close"]
    assert close["raised"] == [[e.hex(), 1, 2]] and close["enrolled"] == []
    assert not [x for x in events if x["ev"] == "propagate"]
    assert _asked(events) == sorted((e.hex(), d.hex()))
    assert dry_scan(T1, entries) == 0


def test_fsck_reports_entities_stale_under_eff_star_in_finished_theories(
        cache, monkeypatch, capsys):  # noqa: F811
    old, new, pending, dep_open, no_version = (
        ns(T1, CONST, f"Tst.{n}") for n in ("old", "new", "pending", "dep_open", "no_version"))
    d_new, unfinished, wip = ns(D0, CONST, "Tst.d_new"), ns(D1, CONST, "Tst.u"), ns(W, CONST, "Tst.w")
    t, via_d, interrupted, own = (thm([T1], n) for n in (b"stale", b"via_d", b"interrupted", b"own"))
    X = H(0xd0)                     # finished, with no name in the registry
    x_old, x_new = ns(X, CONST, "Tst.x_old"), ns(X, CONST, "Tst.x_new")
    _world({old: trec(CONST, "Tst.old", deps=[new], version=1, ia=1),
            new: trec(CONST, "Tst.new", version=2, ia=2),
            pending: trec(CONST, "Tst.pending", version=1),
            t: trec(EntityKind.THEOREM, "Tst.t", deps=[new], version=1, ia=1,
                    consts=[("Tst.T", T1)]),
            d_new: trec(CONST, "Tst.d_new", version=2, ia=2),
            via_d: trec(EntityKind.THEOREM, "Tst.via_d", deps=[d_new], version=1, ia=1,
                        consts=[("Tst.T", T1)]),
            x_new: trec(CONST, "Tst.x_new", version=2, ia=2),
            x_old: trec(CONST, "Tst.x_old", deps=[x_new], version=1, ia=1),
            # stale through its own version: no dependency identifies a theory
            own: trec(EntityKind.THEOREM, "Tst.own", version=3, ia=2, consts=[("Tst.T", T1)]),
            # not counted: a theorem-alike with no snapshot, a theory not finished,
            # a dependency in an unfinished theory, a WIP key, no version
            interrupted: trec(EntityKind.THEOREM, "Tst.interrupted", deps=[new], version=1,
                              consts=[("Tst.T", T1)]),
            unfinished: trec(CONST, "Tst.u", deps=[new], version=2, ia=1),
            dep_open: trec(CONST, "Tst.dep_open", deps=[unfinished], version=1, ia=1),
            wip: trec(CONST, "Tst.w", deps=[new], version=1, ia=1),
            no_version: trec(CONST, "Tst.no_version", deps=[new])}, finished=[T1, D0, W])
    write_user({X: FINISHED})
    assert si.eff_residue() == {T1: (3, 1), D0: (1, 0), X: (1, 0), None: (1, 0)}
    monkeypatch.setattr(cli, "SEMANTICS_DB_PATH", str(cache / "semantics.lmdb"))
    with pytest.raises(SystemExit) as exc:
        cli.cmd_fsck(Namespace(system=False, fix=False))
    assert exc.value.code == 1
    output = capsys.readouterr().out
    assert (f"      Tst.T ({T1.hex()[:8]}): 3 entities, 1 marked for the judge\n"
            f"      Tst.D ({D0.hex()[:8]}): 1 entity\n"
            f"      theory not in the registry ({X.hex()[:8]}): 1 entity\n"
            "      theory not identified: 1 entity\n") in output
    assert "they are not a list of roots to re-run" in output
    assert output.endswith("6 problems remain.\n")
