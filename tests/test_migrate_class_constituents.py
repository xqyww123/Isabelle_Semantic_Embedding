"""The one-off move of theorem/rule records to the keys that count sort classes as
constituents (migrate_class_constituents.py), and repair_xor_prefixes: its plan, its
pointer rewrites, its vectors, its batches.  A temporary DB without a system layer;
no Isabelle, no API.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_migrate_class_constituents.py
"""
import json
import pathlib
import sys
from argparse import Namespace

import lmdb
import pytest

import Isabelle_Semantic_Embedding.semantic_embedding as SE
import Isabelle_Semantic_Embedding.semantics as S
import layered_db
from Isabelle_RPC_Host.universal_key import EntityKind, xor_theory_prefix
from Isabelle_Semantic_Embedding import isabelle_semantics as cli
from Isabelle_Semantic_Embedding.experience_index import Experience_Index
from layered_db import (STORE, StopAtPut, Stopped, backup_records, cache,  # noqa: F401
                        mk_system, reg, state, thm, write_user, write_user_registry,
                        write_vectors)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import migrate_class_constituents as M  # noqa: E402

# Pure; theory A, whose constant every statement uses; C, declaring a class, named so
# that it sorts first (the script must sort as ML does); X, declaring a class the
# registry cannot name; W, a theory some lists also name.
P0, A, C, X, W = (bytes.fromhex(b * 16) for b in ("10", "22", "44", "46", "48"))
pure, a, c, w = ("Pure", P0), ("Tst.A", A), ("HOL.C", C), ("Tst.W", W)
CONST = A + bytes([int(EntityKind.CONSTANT)]) + b"A.f"
CLS_C = C + bytes([int(EntityKind.CLASS)]) + b"C.cl"
CLS_X = X + bytes([int(EntityKind.CLASS)]) + b"X.cl"

T, T_NEW = thm([A, P0], b"t"), thm([A, C, P0], b"t")      # moves: C is a class theory only
T2, T2_NEW = thm([A, P0], b"t2"), thm([A, C, P0], b"t2")
K = thm([A, C, P0], b"k")                                  # C already a constituent
N = thm([A, P0], b"n")                                     # no deps
U = thm([A, P0], b"u")                                     # X cannot be named
H = thm([A, P0], b"h")                                     # names T as its template
VEC, VEC2 = b"\x01\x02" * 64, b"\x03\x04" * 64


def record(name: str, consts: list, deps: 'list | None', template: 'bytes | None' = None) -> bytes:
    return layered_db.record(name, consts, template, qualifier="q", deps=deps)


def build(cache) -> None:
    write_user_registry({P0: reg("Pure", 1), A: reg("Tst.A", 1), C: reg("HOL.C", 1)})
    write_user({
        T: record("Tst.t", [pure, a], [CONST, CLS_C]),
        K: record("Tst.k", [c, pure, a], [CONST, CLS_C]),
        N: record("Tst.n", [pure, a], None),
        U: record("Tst.u", [pure, a], [CONST, CLS_X]),
        H: record("Tst.h", [pure, a], [CONST], template=T),
    })
    write_vectors(cache, {T: VEC})


def run(tmp_path, *args: str) -> dict:
    return layered_db.run_script(M.main, tmp_path, *args)


def test_record_moves_with_its_vector_and_the_pointer_to_it(cache, tmp_path):
    build(cache)
    before = state(cache)["records"]
    report = run(tmp_path)
    after = state(cache)
    moved = S.Semantic_DB[T_NEW]
    assert moved is not None and moved.theory_constituents == [c, pure, a]
    assert after["records"][T] == S.TOMBSTONE
    assert after["vectors"][T_NEW] == VEC and after["vectors"][T] == S.TOMBSTONE
    assert S.Semantic_DB[H].locale_provenance == S.Provenance(T_NEW, None, "q")
    for key in (K, N, U):
        assert after["records"][key] == before[key]
    assert backup_records(cache, report) == before
    assert report["write"] == {
        "constituent lists extended": 1, "missing": 0, "moved": 1,
        "template_uk rewritten": 1, "conflicts": [], "prefix disagreements left": 0,
        "taken by a second plan": 0}


def test_dry_run_reports_the_repairs_plan_and_writes_nothing(cache, tmp_path):
    build(cache)
    before = state(cache)
    report = run(tmp_path, "--dry-run")
    assert state(cache) == before
    assert report["backup"] is None and not list(cache.glob("semantics.lmdb.bak-*"))
    assert report["with deps"] == 4 and report["without deps"] == 1
    assert report["lists to extend"] == 1
    assert report["prefix disagreements already present"] == 0
    assert report["a class theory the registry cannot name"] == 1
    assert report["unnamed class theory hashes"] == [X.hex()]
    assert report["repair"] == {"to move": 1, "conflicts": [], "template_uk to rewrite": 1}
    assert report["class theories added, most often"] == [["HOL.C", 1]]
    assert report["examples"] == [["Tst.t", ["HOL.C"]]]


def test_a_second_run_finds_nothing(cache, tmp_path):
    build(cache)
    run(tmp_path)
    report = run(tmp_path, "--dry-run")
    assert report["lists to extend"] == 0 and report["repair"]["to move"] == 0


def test_an_interrupted_run_is_finished_by_the_next(cache, tmp_path):
    """Lists extended, records not yet moved: the dry run shows the pending move, and
    the prefix repair alone makes it."""
    build(cache)
    S.Semantic_DB.backfill_field("theory_constituents", [(T, [c, pure, a])])
    dry = run(tmp_path, "--dry-run")
    assert dry["lists to extend"] == 0 and dry["prefix disagreements already present"] == 1
    assert dry["repair"] == {"to move": 1, "conflicts": [], "template_uk to rewrite": 1}
    report = run(tmp_path)
    assert report["write"]["moved"] == 1 and report["write"]["template_uk rewritten"] == 1
    assert S.Semantic_DB[T_NEW] is not None


@pytest.mark.parametrize("occupant", ["record", "tombstone"])
def test_an_occupied_new_key_is_a_conflict(cache, tmp_path, occupant):
    build(cache)
    held = (record("Other.t", [c, pure, a], [CONST, CLS_C]) if occupant == "record"
            else S.TOMBSTONE)
    write_user({T_NEW: held})
    assert run(tmp_path, "--dry-run")["repair"] == {
        "to move": 0, "conflicts": [T.hex()], "template_uk to rewrite": 0}
    with pytest.raises(SystemExit, match="verification FAILED"):
        run(tmp_path)
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["write"]["conflicts"] == [T.hex()]
    after = state(cache)
    assert after["records"][T_NEW] == held and T_NEW not in after["vectors"]
    assert after["vectors"][T] == VEC
    assert S.Semantic_DB[H].locale_provenance == S.Provenance(T, None, "q")


def test_refuses_with_a_system_layer(cache, tmp_path):
    build(cache)
    mk_system(cache)
    before = state(cache)
    with pytest.raises(SystemExit, match="refusing: a system layer is installed"):
        run(tmp_path)
    assert state(cache) == before and not list(cache.glob("semantics.lmdb.bak-*"))


def test_the_script_never_reaches_a_store_outside_the_test(cache, tmp_path, monkeypatch):
    monkeypatch.setenv("SEMANTIC_DB_DIR", str(tmp_path.parent / "elsewhere"))
    with pytest.raises(AssertionError):
        run(tmp_path, "--dry-run")


def two_moves(cache) -> 'list[tuple[bytes, bytes]]':
    """T and T2 move; T2 names T as its template and H names T2: a holder that moves
    too and one that stays."""
    write_user({
        T: record("Tst.t", [c, pure, a], [CONST, CLS_C]),
        T2: record("Tst.t2", [c, pure, a], [CONST, CLS_C], template=T),
        H: record("Tst.h", [pure, a], [CONST], template=T2),
    })
    write_vectors(cache, {T: VEC, T2: VEC2})
    mismatches = S.Semantic_DB.check_consistency().xor_mismatches
    assert mismatches == [(T, T_NEW), (T2, T2_NEW)]        # key order fixes chunk order
    return mismatches


def test_a_repair_stopped_between_batches_is_finished_by_a_rerun(cache, monkeypatch):
    """batch=1, stopped at the second chunk's record move: the first chunk committed,
    every pointer went first, the stopped chunk's vector is still at its old key; a
    rerun moves the rest and has no pointer left to rewrite."""
    mismatches = two_moves(cache)
    env = S.Semantic_DB._ensure_env()
    with monkeypatch.context() as m:
        m.setattr(S.Semantic_DB, "_ensure_env", lambda: StopAtPut(env, T2_NEW))
        with pytest.raises(Stopped):
            S.Semantic_DB.repair_xor_prefixes(mismatches, batch=1)
    assert S.Semantic_DB.check_consistency().xor_mismatches == [(T2, T2_NEW)]
    assert S.Semantic_DB[T2].locale_provenance.template_uk == T_NEW
    assert S.Semantic_DB[H].locale_provenance.template_uk == T2_NEW
    vectors = state(cache)["vectors"]
    assert vectors[T_NEW] == VEC and vectors[T] == S.TOMBSTONE and vectors[T2] == VEC2
    assert S.Semantic_DB.repair_xor_prefixes(
        S.Semantic_DB.check_consistency().xor_mismatches) == ([(T2, T2_NEW)], [], 0)
    assert S.Semantic_DB.check_consistency().xor_mismatches == []
    assert S.Semantic_DB[T2_NEW].locale_provenance.template_uk == T_NEW
    vectors = state(cache)["vectors"]
    assert vectors[T2_NEW] == VEC2 and vectors[T2] == S.TOMBSTONE


def test_a_failed_vector_copy_leaves_its_chunk_unmoved(cache, monkeypatch):
    """The vector store refuses the copy to T2_NEW: T2 stays where it is with its
    vector, and a rerun moves it."""
    mismatches = two_moves(cache)
    get_env = SE._get_lmdb_env
    with monkeypatch.context() as m:
        m.setattr(SE, "_get_lmdb_env", lambda path: StopAtPut(
            get_env(path), T2_NEW, lmdb.MapFullError) if path.endswith(STORE) else get_env(path))
        with pytest.raises(lmdb.MapFullError):
            S.Semantic_DB.repair_xor_prefixes(mismatches, batch=1)
    assert S.Semantic_DB.check_consistency().xor_mismatches == [(T2, T2_NEW)]
    assert state(cache)["vectors"][T2] == VEC2 and S.Semantic_DB[T2_NEW] is None
    moved, _, _ = S.Semantic_DB.repair_xor_prefixes(
        S.Semantic_DB.check_consistency().xor_mismatches)
    assert moved == [(T2, T2_NEW)] and state(cache)["vectors"][T2_NEW] == VEC2


def test_a_record_deleted_after_the_scan_is_neither_moved_nor_a_conflict(cache):
    write_user({T: record("Tst.t", [c, pure, a], [CONST, CLS_C])})
    mismatches = S.Semantic_DB.check_consistency().xor_mismatches
    write_user({T: S.TOMBSTONE})
    assert S.Semantic_DB.repair_xor_prefixes(mismatches) == ([], [], 0)


def test_a_new_key_holding_the_same_bytes_takes_the_move(cache):
    same = record("Tst.t", [c, pure, a], [CONST, CLS_C])
    write_user({T: same, T_NEW: same, H: record("Tst.h", [pure, a], [CONST], template=T)})
    mismatches = S.Semantic_DB.check_consistency().xor_mismatches
    assert S.Semantic_DB.repair_xor_prefixes(mismatches) == ([(T, T_NEW)], [], 1)
    assert state(cache)["records"][T] == S.TOMBSTONE
    assert S.Semantic_DB[H].locale_provenance.template_uk == T_NEW


def test_a_moved_experience_is_indexed_under_its_new_key(cache, tmp_path):
    """An experience already at a wrong prefix moves with the rest, and the index
    follows it."""
    build(cache)
    tag = bytes([int(EntityKind.EXPERIENCE)])
    old, new = (xor_theory_prefix(hs) + tag + b"e".ljust(15, b"\0") for hs in ([A, P0], [A, C, P0]))
    write_user({old: layered_db.record("Tst.e", [c, pure, a], kind=EntityKind.EXPERIENCE)})
    Experience_Index.add(old, [A, P0])
    assert run(tmp_path)["write"]["moved"] == 2
    assert Experience_Index.all_keys(include_system=False) == {new}


def test_the_dry_run_sends_a_record_where_the_extended_list_does(cache, tmp_path):
    """R disagrees with its prefix already and misses C too; the key its extended list
    names is taken.  The dry run must call the conflict the live run meets."""
    build(cache)
    R = thm([A, P0], b"r")
    write_user({R: record("Tst.r", [pure, a, w], [CONST, CLS_C]),
                thm([A, C, P0, W], b"r"): record("Other.r", [c, pure, a, w], [CONST, CLS_C])})
    assert run(tmp_path, "--dry-run")["repair"]["conflicts"] == [R.hex()]
    with pytest.raises(SystemExit, match="verification FAILED"):
        run(tmp_path)
    assert json.loads((tmp_path / "report.json").read_text())["write"]["conflicts"] == [R.hex()]


def two_movers_one_new_key(cache) -> 'tuple[bytes, list[tuple[bytes, bytes]]]':
    """T and DUP, different records at different wrong keys, both belong at T_NEW;
    H names DUP as its template.  DUP's key sorts after T's."""
    DUP = thm([A, P0, W], b"t")
    write_user({T: record("Tst.t", [c, pure, a], [CONST, CLS_C]),
                DUP: record("Tst.dup", [c, pure, a], [CONST, CLS_C]),
                H: record("Tst.h", [pure, a], [CONST], template=DUP)})
    write_vectors(cache, {T: VEC, DUP: VEC2})
    mismatches = S.Semantic_DB.check_consistency().xor_mismatches
    assert mismatches == [(T, T_NEW), (DUP, T_NEW)]
    return DUP, mismatches


def test_the_first_of_two_moves_to_one_new_key_wins_in_any_order(cache):
    DUP, mismatches = two_movers_one_new_key(cache)
    for order in (mismatches, mismatches[::-1]):
        plan = S.Semantic_DB.plan_xor_repair(order)
        assert plan.moves == {T: T_NEW} and plan.conflicts == [DUP] and plan.pointers == []


def test_the_second_of_two_moves_to_one_new_key_writes_nothing(cache):
    DUP, mismatches = two_movers_one_new_key(cache)
    assert S.Semantic_DB.repair_xor_prefixes(mismatches[::-1], batch=1) == (
        [(T, T_NEW)], [DUP], 0)
    vectors = state(cache)["vectors"]
    assert vectors[T_NEW] == VEC and vectors[DUP] == VEC2
    assert S.Semantic_DB[H].locale_provenance.template_uk == DUP


def test_fsck_fix_moves_a_record_and_the_pointer_to_it(cache, monkeypatch, capsys):
    write_user({T: record("Tst.t", [c, pure, a], [CONST, CLS_C]),
                H: record("Tst.h", [pure, a], [CONST], template=T)})
    monkeypatch.setattr(cli, "SEMANTICS_DB_PATH", str(cache / "semantics.lmdb"))
    cli.cmd_fsck(Namespace(system=False, fix=True))
    output = capsys.readouterr().out
    assert S.Semantic_DB[T_NEW] is not None
    assert S.Semantic_DB[H].locale_provenance.template_uk == T_NEW
    assert "  rewrote 1 template_uk pointer to a moved record\n" in output
    assert output.endswith("All checks passed.\n")
