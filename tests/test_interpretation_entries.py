"""The interpreter's addressing of its entries: the agent answers an entry by
(kind title, name), the same name under two kinds is two addresses, a duplicate
address is refused, and the prompt shows the address the agent echoes back.  The
system prompt carries the interpretation guides between the task and the
instructions; no prompt mentions skills; a missing guide fails.
Run with  python -m pytest contrib/Semantic_Embedding/tests/test_interpretation_entries.py
"""
import pytest

from Isabelle_RPC_Host.universal_key import EntityKind
from Isabelle_Semantic_Embedding import semantic_interpretation as si


def _entry(kind, name, prop=""):
    return si.Entry(kind=int(kind), name=name, prop_str=prop, position=("f.thy", 57, 0),
                    universal_key=bytes([int(kind)]) * 32)


def test_answers_are_routed_by_kind_title_and_name():
    entries = [_entry(EntityKind.THEOREM, "ordering"), _entry(EntityKind.THEOREM, "ordering(2)"),
               _entry(EntityKind.LOCALE, "ordering")]
    task = si.AgentTask(None, "f.thy", "T", b"", entries)
    assert task._label_to_idx[("lemma", "ordering")] == 0
    assert task._label_to_idx[("lemma", "ordering(2)")] == 1
    assert task._label_to_idx[("locale", "ordering")] == 2


def test_a_duplicate_address_is_refused():
    entries = [_entry(EntityKind.THEOREM, "ordering"), _entry(EntityKind.THEOREM, "ordering")]
    with pytest.raises(ValueError, match="duplicate interpretation label"):
        si.AgentTask(None, "f.thy", "T", b"", entries)


def test_the_prompt_shows_the_address():
    thm = _entry(EntityKind.THEOREM, "Orderings.order.antisym", prop="x ≤ y ⟹ y ≤ x ⟹ x = y")
    assert si._label_key(thm) == ("lemma", "Orderings.order.antisym")
    assert si._entry_head(thm) == "lemma Orderings.order.antisym: x ≤ y ⟹ y ≤ x ⟹ x = y"
    assert si._entry_head(_entry(EntityKind.LOCALE, "ordering")) == "locale ordering"


def test_the_system_prompt_carries_the_guides_between_the_task_and_the_instructions():
    prompt = si._SYSTEM_PROMPT
    task_end = prompt.index(si._TASK) + len(si._TASK)
    instructions = prompt.index("For each entry, aim for 2–5 sentences")
    assert prompt.startswith(si._TASK) and prompt.endswith(si._INSTRUCTIONS)
    for name in ("isabelle-intro-elim-rules", "isabelle-datatype", "isabelle-record"):
        text = (si._GUIDES_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
        block = f'<reference name="{name}">\n{text}\n</reference>'
        assert task_end < prompt.index(block) < instructions
    assert not any(line == "---" or line.startswith(("name:", "description:"))
                   for line in prompt.splitlines())


def test_no_prompt_mentions_skills():
    task = si.InterpretationTask(None, "f.thy", "T", b"", [_entry(EntityKind.THEOREM, "a")], epsilon=1)
    prompts = [si._SYSTEM_PROMPT, si._JUDGE_SYSTEM_PROMPT, task.build_prompt([0]),
               task.build_prompt([0])]
    assert not any("skill" in p.lower() for p in prompts)


def test_a_missing_guide_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(si, "_GUIDES_DIR", tmp_path)
    with pytest.raises(FileNotFoundError):
        si._reference("isabelle-record")
