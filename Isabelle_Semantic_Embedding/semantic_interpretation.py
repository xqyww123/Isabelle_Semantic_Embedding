"""Semantic interpretation of Isabelle entities, driven by an LLM agent.

Driver-agnostic core: the work queue and its batches, the missing-entry retry
loop, the per-entity gate, the failure classes and the completeness invariant
live here; which agent backend actually runs a prompt is the
`interpretation_driver` subpackage's business.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import math
import os
import random
import re
import time
from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
from filelock import FileLock, Timeout as _LockTimeout
from Isabelle_RPC_Host import Connection, isabelle_remote_procedure
from Isabelle_RPC_Host.universal_key import EntityKind, is_thm_rule_key, is_WIP, universal_key
from Isabelle_RPC_Host.unicode import pretty_unicode
from claude_agent_sdk import SdkMcpTool, tool

from ._paths import semantic_DB_dir
from .base import ToolCall_ret, mk_ret as _mk_ret
from .desugar import mk_desugar_and_explain_tool
from .document_text import entity_document_text
from .interpretation_driver import (
    InterpretationDriver,
    available_interpretation_drivers,
    make_interpretation_driver,
    resolve_interpretation_driver_class,
)
from .semantic_embedding import _embed_tracing_gated, make_embedding_provider
from .semantics import (
    Provenance,
    Semantic_DB,
    SemanticRecord,
    _resolve_embedding_config,
    normalize_interpretation,
    is_tombstone,
    unpack_thy_status,
)
from .snapshot_sync import INTERPRETATION_LOCK_NAME

if TYPE_CHECKING:
    from .migration import MigrationContext
    from .semantics import Semantic_Vector_Store

# --- Module-level configuration ---

_DEFAULT_DRIVER = "ClaudeCode"

interpretation_driver_override: str = ""
"""Process-wide choice of agent backend, outranking every other source.

A ``"<Driver>[.<model>]"`` string, exactly as the Isabelle config option and the
environment variable carry it (see `_resolve_driver`).  Empty means "not set":
this is the batch CLI's channel into the pipeline (`semantics_manage collect
--driver`), and it must stay empty when the user did not ask for one."""


def _resolve_driver(from_isabelle: str) -> tuple[str, str]:
    """Which agent backend and model to run, as ``(driver_name, model)``.

    Four sources, first non-empty wins: the batch CLI, the Isabelle config option
    `Semantic_Embedding.interpretation_driver` (already resolved ML-side and
    passed down as data -- never looked up per theory, see its comment in
    semantic_store.ML), the environment, and finally ClaudeCode.  Empty string is
    "not set" at every layer, which is this package's one convention for it
    (cf. `embedding_driver`).

    The value is ONE string carrying both halves, split at the FIRST dot -- so a
    model name may contain dots (``Codex.gpt-5.5``) while a driver name may not.
    Keeping them in one value is what makes a mismatched pair (one layer naming
    the driver, another naming a model that backend has never heard of)
    structurally impossible.  An empty model half means "that driver's own
    default".  Same rule as AoA's driver spec (independent implementation)."""
    spec = (interpretation_driver_override or from_isabelle
            or os.environ.get("INTERPRETATION_DRIVER", "") or _DEFAULT_DRIVER)
    driver_name, _, model = spec.partition(".")
    return driver_name, model


def _resolve_driver_and_model(from_isabelle: str):
    """`_resolve_driver`, then the backend class and its canonical model name.

    One function because the three steps are one decision: a misspelt backend
    and a shorthand model name are both configuration errors, and both must be
    settled BEFORE the task is built -- the task's model is what the database
    records, so a name normalised any later would be recorded wrong."""
    driver_name, model = _resolve_driver(from_isabelle)
    driver_cls = resolve_interpretation_driver_class(driver_name)
    if driver_cls is None:
        raise FatalAgentError(
            f"Semantic interpretation failed: unknown interpretation driver "
            f"{driver_name!r}. Known drivers: "
            f"{', '.join(available_interpretation_drivers())}.")
    return driver_name, driver_cls, driver_cls.canonical_model(model)

# --- Entity kinds and the agent's addressing labels ---

# The kinds the interpreter never sees: theory entities are never
# interpreted, and an experience carries its own goal_description as the
# interpretation (it is written directly, never produced by this
# deformalization pipeline).
_NON_INTERPRETABLE_KINDS = (EntityKind.THEORY, EntityKind.EXPERIENCE)
# The agent echoes these labels back through the `answer` tool (its `type`
# enum is this table's values) and they are matched by `_label`.  Derived from
# EntityKind's own labels, so a kind added in Isabelle_RPC is addressable here
# without a second table to keep in step (the ML side's
# Universal_Key.entity_kind_int lists the same ints).
_KIND_PROMPT_LABELS = {
    int(k): k.label for k in EntityKind if k not in _NON_INTERPRETABLE_KINDS}

# Titles must be injective: the agent echoes the title back to address an
# entry, so two kinds sharing a title would make answers ambiguous.
assert len(set(_KIND_PROMPT_LABELS.values())) == len(_KIND_PROMPT_LABELS), (
    "_KIND_PROMPT_LABELS titles must be injective (the agent addresses entries "
    "by title + name)")

_BATCH_SIZE = 20

# Provenance-collapse markers.  Sibling facts produced by one locale
# interpretation carry, in their prompt_extra hint (built by mk_instance_hint in
# semantic_store.ML), an identical "Generated by a locale interpretation ..."
# head line and an identical — often ~1KB — 'Locale "...": ...' description
# line.  When a batch is a run of such siblings (e.g. the Tarski geometry
# interpretations), those two lines are repeated verbatim per entry and can
# dominate the batch payload, pushing the answer-tool result past the harness
# MCP token cap.  Within a batch, when an entry's two lines are byte-identical
# to the immediately preceding entry's, the head is collapsed to a back-
# reference and the locale-description line is dropped.
_HINT_HEAD_PREFIX = "Generated by a locale interpretation"
_HINT_LOCALE_PREFIX = 'Locale "'
_HINT_SAME_LOCALE = "Generated from the same locale interpretation as the fore entry"

# Upper bound on how many times _run_agent may recycle its client for the SAME
# file on hard-failure paths (poisoned session, or an unexpected transport
# exception) before giving up — these paths make no progress on their own, so
# without a cap they spin.  Usage-limit / rate-limit waits do NOT consume this
# budget (they are throttled and resume legitimately).
_MAX_AGENT_RECYCLES = 8

# Consecutive retry rounds with no newly-answered entry after which the retry
# loop gives up on the still-missing entries.  Giving up RAISES: an entry that
# never gets an interpretation is a failure, never a silently-empty result.
# See the completeness invariant on `interpret_file`.
_MAX_STALLED_RETRIES = 10

# The semantic change gate's prefilter (plan §5.4 step 2, §7): a cosine on the
# two embedding-document texts below this is CHANGED without a judge; the
# constant was measured on the document text (0 misses / 24 tracked pairs).
_GATE_SIMILARITY = 0.90
# The prefilter's one `embed` call is bounded: `embed` otherwise inherits the
# corpus embedding's retry ladder (about 17 minutes), the right policy for a
# corpus pass and the wrong one for a gate whose failure answer D2 fixes.
_PREFILTER_TIMEOUT_S = 60
# At most this many judge sessions at once, process-wide (D12).  Gates still
# start the instant an answer arrives; only the session waits for a permit.
_JUDGE_SESSIONS = asyncio.Semaphore(40)

# Standing instructions for the interpretation agent.  These are batch- and
# file-independent, so they live in the system prompt rather than the per-batch
# user messages: the system prompt is re-sent verbatim on every request and is
# never folded into a context-compaction summary, so the agent keeps the full
# translation spec even after the original batch prompts have been compacted
# away.  Only the per-batch work (which theory/file, which entries) stays in
# the user messages built by `build_prompt`.  Laid out as the task, the
# interpretation guides as reference text, then the instructions: long reference
# text goes above the instructions, XML-wrapped.
_TASK = """\
You informalize entities from Isabelle theory files: you translate each formal \
statement you are given into a thorough, self-contained plain-English description."""

_INSTRUCTIONS = """\
For each entry, aim for 2–5 sentences. \
State only what the entity defines or asserts. \
Do NOT explain how it is derived or why it is useful. \
The formal statement is already shown; describe its meaning **rather than** transcribing it. \
Prefer plain English over formulas. Wrap formulas in backticks (e.g., `x`, `x + 1`). \
When a lemma/rule/term has a well-known name (e.g., proof by contradiction), you MUST mention it explicitly in the translation. \
Every translation must be **self-contained**: assume the reader has no prior context and knows no notation. \
Do not assume they know what any symbol means — for instance, do not assume they know that `x # l` prepends `x` \
to the list `l`; spell out such notation wherever you use it. \
Make sure that every nonstandard notion has been clearly explained somewhere in each of your translations. \
Be thorough rather than terse: fully unfold what the statement means — name and explain every variable, symbol, \
and sub-expression it involves — instead of compressing it into a single line (still without explaining its \
derivation or usefulness).

- For a `named theorem bundles` entry, describe what kind of facts the collection gathers and its purpose; \
you may use the listed current members to infer this, but do NOT enumerate the members in your answer. \
The declared comment in the command (if any) is often terse, inaccurate, or incomplete, so check it \
against the members: copy it verbatim only when it is genuinely complete and accurate, otherwise \
correct and expand it into a full description using the members. \
- For a `proof method` entry, describe the proof strategy or tactic it performs, when it should be used, \
and what kinds of proof goals it is meant to solve; if its description is empty, \
draw on the surrounding context and its uses in other files to learn what it does.

Line numbers in brackets (e.g. [line 42]) indicate where each entity appears in the source file.

Examples of good translations:
- constant Nat.add: The addition operator on natural numbers, taking two natural numbers and returning their sum.
- lemma List.length_append: The length of the concatenation of two lists equals the sum of their individual lengths.
- lemma List.map_comp: Mapping `f` then `g` over a list is the same as mapping their composition `g ∘ f`.
- type Prod: The product type, consisting of a pair of two values of possibly different types.
- introduction rule notI `(P ⟹ False) ⟹ ¬P`: The rule of proof by contradiction — to prove `¬P`, assume `P` and derive `False`.
- named theorem bundles Groups.algebra_simps: A collection of rewrite rules that normalise expressions over groups, rings and related structures — multiplying products out and ordering sums and products into a canonical form — so the simplifier can decide algebraic equalities and help discharge inequalities.
- proof method Presburger.presburger: An automatic decision procedure for first-order linear arithmetic over integers and naturals (Presburger arithmetic) — it eliminates quantifiers and handles divisibility and modulo constraints via Cooper's algorithm.

Translation hints:
- Suc n → "the successor of n" or "n + 1"

When you encounter an entity whose meaning is unclear, use `mcp__isabelle_semantics__query`, \
`mcp__isabelle_semantics__hover`, or \
`mcp__isabelle_semantics__definition` to look it up before translating. \
However, you cannot query entries you have been asked to translate — do it yourself.

Submit all translations via `mcp__isabelle_semantics__answer`."""

#: The interpretation guides, `interpretation_guides/<name>.md`: how to read what
#: Isabelle generates.  Read by name, so a guide missing from an install fails the
#: import instead of leaving the agent uninformed.
_GUIDES = ("isabelle-intro-elim-rules", "isabelle-datatype", "isabelle-record")
_GUIDES_DIR = Path(__file__).resolve().parent / "interpretation_guides"


def _reference(name: str) -> str:
    text = (_GUIDES_DIR / f"{name}.md").read_text(encoding="utf-8").strip()
    return f'<reference name="{name}">\n{text}\n</reference>'


_SYSTEM_PROMPT = "\n\n".join([
    _TASK,
    "The references below explain how to read Isabelle's introduction and elimination "
    "rules, and the constants and theorems that datatype, codatatype and record "
    "definitions generate.",
    *map(_reference, _GUIDES),
    _INSTRUCTIONS])

# Standing instructions for the judge session of the semantic change gate
# (plan §5.4 step 3, §15.6): one entity, two descriptions, one verdict.
_JUDGE_SYSTEM_PROMPT = """\
You compare two English descriptions of one Isabelle entity (a constant, type, \
typeclass or locale) and report whether they describe the same mathematical meaning.

Wording, order and level of detail do not matter. A change in what is asserted or \
defined does: a different definition, a different domain, an added or dropped \
condition or argument, a different result.

Report exactly one verdict through `mcp__isabelle_semantics__verdict` \
(same=true when the two descriptions mean the same, same=false otherwise, \
with a one-sentence reason), then stop."""


def _label_key(e: Entry) -> 'tuple[str, str]':
    """The agent-facing address of an entry: (kind title, name).

    This is the ONLY handle the agent has to address an entry (it echoes
    ``{type, name}`` back through the ``answer`` tool), so the routing map
    `_label_to_idx` is keyed by this pair and the prompt shows the same two
    strings (`_entry_head`).  Use `.get(..., "unknown")` (not `[...]`) so the
    key matches what the prompt shows."""
    return (_KIND_PROMPT_LABELS.get(e.kind, 'unknown'), e.name)


def _label(e: Entry) -> str:
    """The address as one string, for logs and messages."""
    return " ".join(_label_key(e))


def _entry_head(e: Entry) -> str:
    """The head line of an entry as the prompt and every printer show it:
    `<title> <name>: <statement>` (no statement part for an entity without
    one).  One function, so the prompt, the retry prompt and the pretty
    printer cannot drift apart."""
    pp = _label(e)
    if e.prop_str:
        pp += f": {e.prop_str}"
    return pp


class Entry(NamedTuple):
    """A single entity to interpret."""
    kind: int            # the EntityKind int (Universal_Key.entity_kind_int)
    name: str            # fully qualified name (Unicode)
    prop_str: str        # printed proposition / type signature (Unicode); stored as expr
    # where the entity is declared, as (portable symbolic file path, line, byte
    # column); None when it has none (archive/plans/ENTITY_POSITION_PLAN.md §10).  Stored in the
    # semantic DB record; `line_number` below reads its line.
    position: "tuple[str, int, int] | None"
    universal_key: universal_key
    prompt_extra: str = ""  # extra context shown to the agent only, NOT stored as expr
                            # (e.g. current members of a named_theorems collection,
                            # or locale-interpretation provenance)
    # locale-interpretation provenance (None for ordinary entries); stored
    # alongside the interpretation in the semantic DB
    locale_provenance: "Provenance | None" = None
    # constituent theories of theorem/rule entities — sorted (theory long
    # name, 16-byte theory hash) list whose XOR is the key's theory prefix;
    # None for non-theorem kinds.  Stored in the semantic DB record.
    theory_constituents: "list[tuple[str, bytes]] | None" = None
    # full name of the dynamic collection the entry's name was invented from;
    # None when the name was adopted from the producer
    # (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2).  Stored in the semantic DB record.
    from_collection: "str | None" = None
    # --- incremental invalidation (CHECK_OUTDATE_PLAN.md §3.2, step 9) ---
    # 16-byte semantic digest of the entity's own content; None for
    # theorem-alike entries (their key's thm128 is the digest) and for every
    # entry the ML digest step skipped (see SemanticRecord's incremental fields).
    semantic_digest: "bytes | None" = None
    # dependency edges as the targets' CURRENT universal keys, resolved at
    # scan time on the ML side; empty when the digest step skipped the entry.
    # An entry is increment-tracked iff it carries a digest or any edges.
    deps: "list[bytes] | None" = None
    # the interpretation the theory's text declares for the entity, normalized as it is
    # stored (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.2); None: none
    declared_interpretation: "str | None" = None

    @property
    def line_number(self) -> int:
        """Source line, -1 if unavailable -- the form the agent prompt speaks
        (format_entries guards on line_number > 0).  A property, not a field: the
        line now travels inside `position`, and a NamedTuple may carry properties
        as long as the name is not also a field."""
        return self.position[1] if self.position is not None else -1


class CostSummary(NamedTuple):
    """Token usage and dollar cost for an interpretation run."""
    input_tokens: int
    cache_creation_tokens: int
    cache_read_tokens: int
    output_tokens: int
    cost_usd: float

    def plus(self, other: 'CostSummary') -> 'CostSummary':
        return CostSummary(*(a + b for a, b in zip(self, other)))  # type: ignore[arg-type]


_NO_COST = CostSummary(0, 0, 0, 0, 0.0)


class InterpretationResult(NamedTuple):
    """Result of interpreting a theory file."""
    interpretations: list[str | None]   # per-entry semantic interpretation (None if unanswered)
    pretty_prints: list[str]            # per-entry Unicode pretty-print
    current_cost: CostSummary           # cost incurred in this call
    cumulative_cost: CostSummary        # total cost including historical


# The entity states of one interpretation run (plan §5.3.1), 1:1 with the
# task's entries.  `results[idx] is None` iff _QUEUED or _SENT.
_NOT_ENROLLED, _QUEUED, _SENT, _GATING, _DONE = range(5)


class RunState:
    """State scoped to one interpretation run (plan §15.8 "Run-scoped
    state"): the holder of the interpretation lock (§8); off the lock, one
    `interpret_file` (`current_run_state`)."""

    def __init__(self) -> None:
        # The prefilter is skipped for the rest of the run: set by the startup
        # check when the embedding service is unconfigured, and by the first
        # failed embedding call (§5.4 failures).
        self.prefilter_disabled = False

    def claim_prefilter_disable(self) -> bool:
        """Disable the prefilter for the rest of the run, and say whether THIS
        caller disabled it -- so §12 #5 is announced once even by the gates
        that were all inside the failing call when the service went down.
        One synchronous step: the read and the flip cannot be separated."""
        first, self.prefilter_disabled = not self.prefilter_disabled, True
        return first


# The RunState of the run holding the interpretation lock, or None.  One
# host serves one database directory and the lock admits one run per
# directory, so one slot is the whole registry (plan §15.8).
_locked_run: RunState | None = None


def current_run_state() -> RunState:
    """The run's `RunState`: the lock holder's while a run holds the lock;
    otherwise (unit tests, an unlocked caller) a fresh one, so the scope
    degrades to the one `interpret_file` that resolves it at its top -- never
    a module-level singleton that would outlive the run."""
    return _locked_run if _locked_run is not None else RunState()


@isabelle_remote_procedure("Semantic_Store.try_acquire_interpretation_lock")
async def _try_acquire_interpretation_lock(arg: Any, connection: Connection) -> bool:
    """The interpretation lock (plan §8.1, D8): one live run per database
    directory, tried once, never waited for.  A `filelock.FileLock` -- the
    OS drops it when the holder dies, two instances in one process exclude
    each other -- owned by THIS connection: the lock and the run's `RunState`
    go when the connection closes (`on_close`), so there is no release
    procedure to forget and an interrupted run releases through its socket."""
    global _locked_run
    cache = semantic_DB_dir()
    os.makedirs(cache, exist_ok=True)
    lock = FileLock(os.path.join(cache, INTERPRETATION_LOCK_NAME), timeout=0,
                    thread_local=False)
    try:
        lock.acquire()
    except _LockTimeout:
        return False
    run = RunState()

    def release() -> None:
        global _locked_run
        if _locked_run is run:
            _locked_run = None
        lock.release()

    connection.on_close.append(release)
    _locked_run = run
    return True


# Theory-status keys of the cost accumulators, in the order of the
# `(input, cache_creation, cache_read, output, cost)` tuples used throughout.
_COST_KEYS = (b"input_tokens", b"cache_creation_tokens", b"cache_read_tokens",
              b"output_tokens", b"cost_usd")


class AgentTask:
    """The state of one agent session: the entries it may be asked about, the
    answers, the batch in flight and the cost accumulators.  `_run_agent`, the
    drivers and the MCP server all take "the task" through this base; the
    interpretation task adds the theory's work queue and the entity states,
    the judge task (plan §15.6) holds one entity and records a verdict."""

    #: prefix of the extra theory-status keys `write_cost` folds this task's
    #: cost into beside the unprefixed totals (b"judge_" on a judge task, §15.9)
    cost_prefix: bytes = b""
    #: entries per turn; fixed when the task is built (tests set it per task)
    batch_size: int = _BATCH_SIZE
    #: stalled retry rounds `_retry_unanswered` allows before it gives up: on
    #: the interpretation task "raise after this many", on the judge "ask
    #: once more, then CHANGED" (plan §15.6)
    max_stalled_retries: int = _MAX_STALLED_RETRIES
    #: what its `turn` events call the session
    role: str = "interpretation"

    def __init__(self, connection: Connection, file_path: str,
                 theory_longname: str, theory_key: universal_key,
                 entries: list[Entry], driver: str = _DEFAULT_DRIVER,
                 model: str = ""):
        self.connection = connection
        self.file_path = file_path
        self.theory_longname = theory_longname
        self.theory_key = theory_key
        self.entries = entries
        # Which backend and model produced these interpretations.  write_cost
        # records them, so a theory's provenance stays readable after the config
        # that chose them has changed.  `model` may start empty when the backend
        # picks the model itself (ClaudeCode with an empty model half runs the
        # CLI's configured default); the driver then backfills it from the
        # response stream before the first cost flush.
        self.driver = driver
        self.model = model
        # results / state are index-aligned with `entries`; the agent addresses
        # an entry only by its label (see `_label` and `mk_answer_tool`), routed
        # through _label_to_idx.  Two entries sharing a label would be mutually
        # un-addressable, so the map RAISES on the first duplicate -- the ML
        # side (Semantic_Store, (entity-kind, name) assert) guarantees
        # uniqueness, so this only ever fires on a genuine regression.
        self.results: list[str | None] = [None] * len(entries)
        self._label_to_idx: dict[tuple[str, str], int] = {}
        for i, e in enumerate(entries):
            key = _label_key(e)
            if key in self._label_to_idx:
                j = self._label_to_idx[key]
                raise ValueError(
                    f"duplicate interpretation label {_label(e)!r} at entries {j} and {i} "
                    f"(uks {bytes(entries[j].universal_key).hex()} and "
                    f"{bytes(e.universal_key).hex()}); (kind,name) labels must be "
                    f"unique to be addressable by the agent")
            self._label_to_idx[key] = i
        self.state: list[int] = [_NOT_ENROLLED] * len(entries)
        self._queue: deque[int] = deque()
        # D18: no stored interpretation of THIS theory's entities is disclosed
        # to the agent in this session, enrolled or not -- an entity enrolled
        # by a later CHANGED verdict may already have been read otherwise, and
        # an echoed text would make the judge say "same" on a real change.
        self.theory_keys: frozenset[bytes] = frozenset(e.universal_key for e in entries)
        self.batch: list[int] = []          # indices sent in the turn in flight
        self.gates_running = 0
        self._progress = asyncio.Event()    # set when a gate finishes or enrols
        # `total_*` is the pending delta not yet flushed to LMDB; write_cost()
        # accumulates it into the theory record and resets it to 0.  Cost is
        # flushed per agent turn (see the drivers' _record_turn_cost) -- so an
        # interrupt (the parallel scheduler's by-design hard-crash) cannot drop
        # the cost of the turns already run.
        self.total_input_tokens = 0
        self.total_cache_creation_tokens = 0
        self.total_cache_read_tokens = 0
        self.total_output_tokens = 0
        self.total_cost_usd = 0.0
        # `run_*` is the cumulative cost of THIS interpret_file invocation; it is
        # never reset by write_cost(), so it survives the per-turn flushes and
        # is reported as `current_cost`.
        self.run_input_tokens = 0
        self.run_cache_creation_tokens = 0
        self.run_cache_read_tokens = 0
        self.run_output_tokens = 0
        self.run_cost_usd = 0.0
        # (error_status, error) of every `api_retry` system message seen this run.
        # The terminal ResultMessage of an expired credential is byte-identical to
        # that of a dead network; this trail is the only thing that tells them apart.
        self.api_retry_errors: list[tuple[Any, Any]] = []
        # The run's migration context, whose event log records every turn
        # (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.12); None: no log.
        self.migration: 'MigrationContext | None' = None
        # The turn in flight: the indices it sends, whether it is a retry, its start.
        self._turn: tuple[list[int], bool, float] = ([], False, time.monotonic())

    # --- the work queue (plan §5.3) ---

    def enqueue(self, idx: int) -> None:
        """Enrol an entry: it will be sent in a later batch."""
        self.results[idx] = None
        self.state[idx] = _QUEUED
        self._queue.append(idx)
        self._progress.set()

    def next_batch(self) -> list[int]:
        """The indices to send next: what the turn in flight left unanswered
        (non-empty only after a recycle), then the queue's head, up to
        `batch_size` in all -- marked sent and remembered as the batch in flight."""
        batch = self.unanswered_in_batch()
        while self._queue and len(batch) < self.batch_size:
            i = self._queue.popleft()
            if self.state[i] == _QUEUED:        # else answered ahead of its turn
                self.state[i] = _SENT
                batch.append(i)
        self.batch = batch
        return batch

    def unanswered_in_batch(self) -> list[int]:
        return [i for i in self.batch if self.state[i] == _SENT]

    def unanswered(self) -> list[int]:
        """The enrolled entries still without an answer, run-wide (m of §12)."""
        return [i for i, s in enumerate(self.state) if s in (_QUEUED, _SENT)]

    def enrolled(self) -> int:
        """N of §12: the entries enrolled so far (grows, never shrinks)."""
        return sum(1 for s in self.state if s != _NOT_ENROLLED)

    def answered(self) -> int:
        """k of §12: the entries answered so far, gate running or done."""
        return sum(1 for s in self.state if s in (_GATING, _DONE))

    def n_interpreted(self) -> int:
        """A of §12 #7: the entities this run wrote -- counted once however
        many gates each needed (a correction re-runs the gate, D11)."""
        return sum(1 for s in self.state if s == _DONE)

    async def wait_for_progress(self) -> None:
        """Sleep until a gate finishes or enrols an entry.  A set that lands
        before the wait is not lost: the event stays set until cleared here."""
        await self._progress.wait()
        self._progress.clear()

    def gate_started(self) -> None:
        self.gates_running += 1

    def gate_finished(self) -> None:
        self.gates_running -= 1
        self._progress.set()

    def session_started(self) -> None:
        """Called by `_run_agent` when a fresh driver session opens (the first
        one and every recycle)."""

    def close(self) -> bool:
        """Called by `_run_agent` with the queue empty and no gate running.
        True: it enrolled entries, and the session goes on with them."""
        return False

    # --- supplied by the subclasses ---

    def format_entries(self, indices: Iterable[int]) -> str:
        raise NotImplementedError

    def build_prompt(self, indices: list[int]) -> str:
        raise NotImplementedError

    def on_answer(self, idx: int, text: str) -> None:
        raise NotImplementedError

    def retry_report(self, n_missing: int, attempt: int) -> str:
        """The warning line shown before a retry turn; "" for none."""
        raise NotImplementedError

    def retry_prompt(self, chunk: list[int]) -> str:
        raise NotImplementedError

    def unanswered_failure(self, missing_names: list[str]) -> str:
        """The message of the FatalAgentError raised when retries give up."""
        raise NotImplementedError

    # --- cost ---

    def begin_turn(self, indices: list[int], retry: bool) -> None:
        """Called just before a turn is sent: what its `turn` event reports."""
        self._turn = (indices, retry, time.monotonic())

    def log_turn(self, **usage: Any) -> None:
        """The `turn` event of the turn whose usage was just accounted (§3.12)."""
        if self.migration is None:
            return
        indices, retry, started = self._turn
        self.migration.log.event(
            "turn", theory=self.theory_longname, role=self.role, retry=retry,
            keys=[self.entries[i].universal_key for i in indices],
            seconds=round(time.monotonic() - started, 3), driver=self.driver,
            model=self.model, **usage)

    def run_cost(self) -> CostSummary:
        """The cost of THIS invocation so far (the `run_*` accumulators)."""
        return CostSummary(self.run_input_tokens, self.run_cache_creation_tokens,
                           self.run_cache_read_tokens, self.run_output_tokens,
                           self.run_cost_usd)

    @staticmethod
    def historical_cost(theory_key: bytes) -> tuple[int, int, int, int, float]:
        """Read a theory's cumulative cost from LMDB (without modifying it).  A
        layered read: a system-resident status counts, a tombstoned one reads
        as zero."""
        raw = Semantic_DB._get_raw(theory_key)
        if not raw:
            return (0, 0, 0, 0, 0.0)
        prev = unpack_thy_status(raw)
        *tokens, cost_usd = (prev.get(k, 0) for k in _COST_KEYS)
        return (*tokens, float(cost_usd))  # type: ignore[return-value]  # ML unpacks a real

    def write_cost(self) -> None:
        """Accumulate cost into the LMDB store.

        Read-modify-write: copy-up-then-modify (plan §3.1).  The previous status
        is read through the layers (user first, tombstone = start fresh, then
        system), the updated one lands in the user env with every untouched
        field carried forward -- so system-layer cost/tokens accumulate onward
        and ``finished`` is never defaulted to False over a layered True.

        The delta goes into the unprefixed keys (the theory's totals) and, when
        `cost_prefix` is set, into the prefixed keys as well, so a judge's cost
        is a breakdown of the totals rather than a second sum (§15.9)."""
        import msgpack
        delta = (self.total_input_tokens, self.total_cache_creation_tokens,
                 self.total_cache_read_tokens, self.total_output_tokens,
                 self.total_cost_usd)
        env = Semantic_DB._ensure_env()
        with env.begin(write=True) as txn:
            raw = txn.get(self.theory_key)
            if raw is not None and len(raw) == 0:
                raw = None                                # tombstoned: start fresh
            elif raw is None:
                raw = Semantic_DB._system_get(self.theory_key)   # copy-up
            prev = unpack_thy_status(raw) if raw else {}
            data = dict(prev)      # preserve every field this write does not touch
            data.update({k: prev.get(k, 0) + d for k, d in zip(_COST_KEYS, delta)})
            if self.cost_prefix:
                data.update({self.cost_prefix + k: prev.get(self.cost_prefix + k, 0) + d
                             for k, d in zip(_COST_KEYS, delta)})
            data.update({
                b"model": self.model,
                # New field; readers use .get, so older records (no b"driver")
                # need no migration -- they all predate any driver but ClaudeCode.
                b"driver": self.driver,
            })
            if is_WIP(self.theory_key):
                # WIP status records carry no `finished` field at all
                # (CHECK_OUTDATE_PLAN.md §3.4) -- their skip criterion is the
                # (process id, theory serial) pair, written by mark_interpreted
                # only after a completed run; this cost flush must neither
                # introduce the field nor keep a legacy one alive.
                data.pop(b"finished", None)
            else:
                data[b"finished"] = prev.get(b"finished", False)
            packed: bytes = msgpack.packb(data)  # type: ignore[assignment]
            txn.put(self.theory_key, packed)
        self.total_input_tokens = 0
        self.total_cache_creation_tokens = 0
        self.total_cache_read_tokens = 0
        self.total_output_tokens = 0
        self.total_cost_usd = 0.0


class InterpretationTask(AgentTask):
    """One theory's interpretation run: the work queue over its entries, the
    entity states, and the gate started by each answer (plan §5.3-§5.5)."""

    def __init__(self, connection: Connection, file_path: str,
                 theory_longname: str, theory_key: universal_key,
                 entries: list[Entry], driver: str = _DEFAULT_DRIVER,
                 model: str = "", *, unicode_file_path: str = "",
                 rec_cache: 'dict[bytes, SemanticRecord | None] | None' = None,
                 dependents: 'list[list[int]] | None' = None,
                 emb_store: 'Semantic_Vector_Store | None' = None,
                 run_state: RunState | None = None,
                 make_judge_driver: 'Callable[[JudgeTask], InterpretationDriver] | None' = None,
                 migration: 'MigrationContext | None' = None, epsilon: int,
                 theory_finished: bool = True):
        super().__init__(connection, file_path, theory_longname, theory_key,
                         entries, driver, model)
        self.migration = migration
        self.epsilon = epsilon
        # Whether the whole theory was read (`interpret_file`).
        self.theory_finished = theory_finished
        self._close_round = 0
        self.unicode_file_path = unicode_file_path or file_path
        self._first_turn_sent = False
        # The gate's collaborators (plan §15.3): the vector store whose
        # provider embeds the prefilter's two texts (None: no prefilter for
        # this theory), the run's state, and the judge session factory.
        self.emb_store = emb_store
        self.run_state = run_state if run_state is not None else RunState()
        self.make_judge_driver = make_judge_driver
        self.judge_cost = _NO_COST          # the finished judge sessions' cost (§15.9)
        # The record per universal key AS CURRENTLY STORED: filled by the
        # scan, written back from inside every gate transaction, read by every
        # eff* (plan §15.5, §15.8).  The task carries no pre-run record, so a
        # second gate on an entity cannot roll a committed version back (§3).
        # An entry's record is its `own` one: another theory's text shown in
        # front of it is not this run's business
        # (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7).
        self.rec_cache = rec_cache if rec_cache is not None else {}
        # The theory-internal reverse graph: dependents[j] = the entries whose
        # deps name entry j (§15.8 item 5); read by the propagation (§5.3.1).
        self.dependents = dependents or [[] for _ in entries]
        # The task group owning the gate tasks; `interpret_file` sets it.
        self.task_group: asyncio.TaskGroup | None = None

    def stale_entries(self, state: int | None = None) -> Iterator[tuple[int, str, int | None]]:
        """(index, criterion, eff*) of every entry, in `state` if given, that
        `_scan_criterion` finds stale over `rec_cache` now."""
        eff = _EffStar(self.rec_cache)
        for i, entry in enumerate(self.entries):
            if state is None or self.state[i] == state:
                reason, snapshot = _scan_criterion(
                    entry, self.rec_cache[entry.universal_key], eff, self.epsilon,
                    self.theory_longname, self.theory_finished)
                if reason is not None:
                    yield i, reason, snapshot

    def close(self) -> bool:
        """The closing scan (SEMANTIC_CHANGE_GATE_PLAN.md §5.3.3): raise every
        stale written entry's snapshot, then enrol every stale entry not
        enrolled yet."""
        # Compute all raises before changing any walls in the dependency graph.
        raised = []
        for i, reason, snapshot in list(self.stale_entries(_DONE)):
            if reason != "eff" or snapshot is None:
                raise FatalAgentError(detail=f"{self.entries[i].name} was written in this run, "
                                             f"yet the scan criterion {reason!r} finds it stale")
            raised.append(_raise_snapshot(self, i, snapshot))
        enrolled = []
        for i, _, _ in self.stale_entries(_NOT_ENROLLED):
            self.enqueue(i)
            enrolled.append(self.entries[i].universal_key)
        if self.migration is not None:
            self._close_round += 1
            self.migration.log.event("close", theory=self.theory_longname,
                                     round=self._close_round, raised=raised, enrolled=enrolled)
        return bool(enrolled)

    def own_answer(self, idx: int) -> str | None:
        """The text the run itself answers entry `idx` with, or None: the LLM is
        asked (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.4).  It is the entry's
        declared text, or the stored text when that stands (`_stands`): `_write`
        would keep it, whatever the LLM said."""
        e = self.entries[idx]
        return _own_answer(e, self.rec_cache[e.universal_key],
                           self.theory_longname, self.theory_finished)

    def next_batch(self) -> list[int]:
        """The next batch for the LLM.  The queued entries the run answers itself are
        answered first: here, and not where they are enrolled, because an answer
        starts a gate in the task group, which the seeds are enrolled before."""
        for i in list(self._queue):
            if self.state[i] == _QUEUED and (text := self.own_answer(i)) is not None:
                self.on_answer(i, text)
        return super().next_batch()

    def session_started(self) -> None:
        # A fresh session has seen no batch: its first prompt takes the
        # first-turn form ("Informalize ...", not "Continue with ...").
        self._first_turn_sent = False

    def start_gate(self, idx: int) -> None:
        """Run the entry's gate as a task of the group, the `gates_running`
        count paired to the task itself: incremented before `create_task` (the
        loop must never see zero gates between an answer and its gate's first
        step), decremented by the task's done callback whatever its terminal
        state, compensated if the group refuses the task."""
        assert self.task_group is not None, "interpret_file owns the gate task group"
        coro = _gate(self, idx)
        self.gate_started()
        try:
            t = self.task_group.create_task(coro)
        except BaseException:               # an aborting group; or a cancellation delivered here
            self.gate_finished()
            coro.close()
            raise
        t.add_done_callback(lambda _t: self.gate_finished())

    def on_answer(self, idx: int, text: str) -> None:
        """Record an answer in memory and start its gate (plan §5.3, D14).  A
        re-submission of an entry (a correction, D11) is an answer like any
        other: it re-runs the gate, whose verdict depends on the text; one that
        changes nothing does nothing, and a gate already running picks the new
        text up itself (see `_gate`)."""
        old, self.results[idx] = self.results[idx], text
        if text == old:
            return
        if self.state[idx] == _GATING:
            return
        self.state[idx] = _GATING           # from _QUEUED / _SENT, or from _DONE (a correction)
        self.start_gate(idx)

    @staticmethod
    def _collapse_provenance(prompt_extra: str,
                             prev: 'tuple[str | None, str | None]',
                             ) -> 'tuple[str, tuple[str | None, str | None]]':
        """Collapse the repeated locale-interpretation provenance of a sibling
        fact against the preceding entry.

        When this entry's "Generated by ..." head line is byte-identical to
        ``prev``'s (with the same 'Locale "...": ' description line, or none
        on both -- D18 omits that line whenever the locale is an entry of this
        run), the head is replaced by a back-reference and the description
        line, if any, is dropped.  The head names the locale, the qualifier
        and the whole instantiation, so it is the identity of the
        interpretation.  Returns the (possibly rewritten)
        prompt_extra and this entry's ORIGINAL (head, locale) pair, which feeds
        the next entry's comparison — chaining always compares against the
        un-collapsed lines, so a whole run of siblings collapses correctly."""
        src = prompt_extra.split("\n")
        head = next((l for l in src if l.startswith(_HINT_HEAD_PREFIX)), None)
        locale = next((l for l in src if l.startswith(_HINT_LOCALE_PREFIX)), None)
        if head is not None and (head, locale) == prev:
            kept = [_HINT_SAME_LOCALE if l == head else l
                    for l in src if l != locale]
            return "\n".join(kept), (head, locale)
        return prompt_extra, (head, locale)

    def format_entries(self, indices: Iterable[int]) -> str:
        lines = []
        prev_prov: 'tuple[str | None, str | None]' = (None, None)
        for i in indices:
            e = self.entries[i]
            line = (f"  [line {e.line_number}] " if e.line_number > 0 else "  ") + _entry_head(e)
            if e.prompt_extra:
                extra, prev_prov = self._collapse_provenance(e.prompt_extra, prev_prov)
                # indent the extra context block under the entry line
                line += "\n    " + extra.replace("\n", "\n    ")
            else:
                prev_prov = (None, None)
            lines.append(line)
        return "\n".join(lines)

    def build_prompt(self, indices: list[int]) -> str:
        entries_text = self.format_entries(indices)
        if self._first_turn_sent:
            return (
                f'Continue with the following entities from Isabelle theory "{self.theory_longname}" (location: {self.unicode_file_path}).\n\n'
                f"Entries:\n{entries_text}\n\n"
                f"Submit translations via `mcp__isabelle_semantics__answer`."
            )
        self._first_turn_sent = True
        return (
            f'Informalize the following entities from Isabelle theory "{self.theory_longname}" (location: {self.unicode_file_path}).\n\n'
            f"Entries:\n{entries_text}\n\n"
            f"Submit translations via `mcp__isabelle_semantics__answer`."
        )

    def retry_report(self, n_missing: int, attempt: int) -> str:
        return (f"{self.theory_longname}: {n_missing} of {self.enrolled()} entities "
                f"still have no interpretation; asking the LLM again "
                f"(attempt {attempt} of {_MAX_STALLED_RETRIES}).")

    def retry_prompt(self, chunk: list[int]) -> str:
        # Re-send the full entry text (line, kind, name, proposition) via
        # format_entries, NOT bare names: after context compaction the original
        # batch prompts are gone, and for facts generated by locale
        # interpretations the proposition is unrecoverable from the source file
        # -- a names-only list forces the agent to answer from memory, inviting
        # mispaired translations.
        return (
            f"You still have {len(chunk)} unanswered entries from theory "
            f'"{self.theory_longname}" (location: {self.file_path}):\n'
            f"{self.format_entries(chunk)}\n\n"
            f"Submit their translations via the `mcp__isabelle_semantics__answer` tool. "
            f"Each translation must describe the formal statement shown above next to that exact name."
        )

    def unanswered_failure(self, missing_names: list[str]) -> str:
        return _msg_unanswered(self.theory_longname, missing_names, self.enrolled())


class JudgeTask(AgentTask):
    """One judge session of the semantic change gate (plan §15.6): the one
    entity whose baseline and fresh descriptions it compares, and the
    verdict it reports through the `verdict` tool.  No queue beyond its one
    entry, no database writer: the gate that built it writes."""

    cost_prefix = b"judge_"
    max_stalled_retries = 1             # ask once more, then CHANGED (§5.4 step 3)
    role = "judge"

    def __init__(self, parent: InterpretationTask, idx: int, baseline: str, fresh: str):
        super().__init__(parent.connection, parent.file_path, parent.theory_longname,
                         parent.theory_key, [parent.entries[idx]], parent.driver,
                         parent.model)
        self.migration = parent.migration
        self.baseline, self.fresh = baseline, fresh
        self.verdict: bool | None = None    # True: "same"; None: no verdict given
        self.enqueue(0)

    def format_entries(self, indices: Iterable[int]) -> str:
        return "\n".join(_label(self.entries[i]) for i in indices)

    def build_prompt(self, indices: list[int]) -> str:
        return (f"Entity: {_label(self.entries[0])}\n\n"
                f"Description 1:\n{self.baseline}\n\n"
                f"Description 2:\n{self.fresh}\n\n"
                f"Do they describe the same meaning? "
                f"Answer with the `mcp__isabelle_semantics__verdict` tool.")

    def on_answer(self, idx: int, text: str) -> None:
        self.results[idx] = text            # the verdict's `why`
        self.state[idx] = _DONE

    def retry_report(self, n_missing: int, attempt: int) -> str:
        return ""                           # host log only (D10)

    def retry_prompt(self, chunk: list[int]) -> str:
        return ("You have not reported a verdict. Call "
                "`mcp__isabelle_semantics__verdict` now with same=true or "
                "same=false, then stop.")

    def unanswered_failure(self, missing_names: list[str]) -> str:
        return f"judge gave no verdict for {missing_names[0]}"


_log = logging.getLogger(__name__)


# --- MCP Tool: answer ---

_answer_schema = {
    "type": "object",
    "properties": {
        "interpretations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": list(_KIND_PROMPT_LABELS.values()),
                    },
                    "name": {
                        "type": "string",
                        "description": "The name of the entity, e.g. 'Groups.abel_semigroup'.",
                    },
                    "translation": {
                        "type": "string",
                        "description": "The plain-English translation of this entity.",
                    },
                },
                "required": ["type", "name", "translation"],
            },
            "description": "List of English translations to submit.",
        },
    },
    "required": ["interpretations"],
}


def mk_answer_tool(task: InterpretationTask) -> SdkMcpTool[Any]:
    """The `answer` tool of one interpretation task.  A closure over the task
    (not an ambient variable): the interpretation session and the concurrent
    judge sessions each carry their own tools, so an answer can never be
    routed to another task."""

    @tool(
        "answer",
        "Submit English translations for one or more of the listed entries. "
        "Each translation should be a concise plain-English description of what the entity defines or asserts. "
        "You may also resubmit an entry to correct a previous answer. "
        "To see the remaining unanswered entries in the current batch, call this tool with an empty list [].",
        input_schema=_answer_schema,
    )
    async def answer(args: dict[str, Any]) -> ToolCall_ret:
        errors = []
        count = 0
        for item in args["interpretations"]:
            key = (item['type'], item['name'])
            # Address by the label->entry-index map: it indexes the FULL
            # `entries` list (a lookup through a deduplicated label list once
            # wrote translations onto neighbouring entries' universal_keys).
            # An entry this run did not ask for is refused (plan §15.8): it
            # starts no gate.  The LLM is not asked for one the run answers itself.
            idx = task._label_to_idx.get(key)
            if (idx is None or task.state[idx] == _NOT_ENROLLED
                    or task.own_answer(idx) is not None):
                errors.append(f"Unknown entry: {' '.join(key)!r}")
                continue
            # Strip lone UTF-16 surrogates the model occasionally emits mid math-
            # alphanumeric glyph (e.g. a bare U+D835 with no low half).  They
            # crash msgpack's strict-UTF-8 packb at the write -- so the answer
            # would be lost on exactly the entry that glitched -- and, left in
            # the conversation, make every subsequent API request fail with 400
            # "no low surrogate in string", wedging the whole file.
            trans = re.sub(r"[\ud800-\udfff]", "", item["translation"])
            task.on_answer(idx, trans)
            _log.info("answer: %s = %s", " ".join(key), trans)
            count += 1
        remaining = task.unanswered_in_batch()
        cs = "" if count == 1 else "s"
        _log.info("answer: submitted %d, batch_remaining %d, %d/%d done",
                  count, len(remaining), task.answered(), task.enrolled())
        # The only fine-grained sign of life during a long theory.  Always name
        # the theory: several run concurrently, so an unqualified "20 of 244"
        # would be unattributable.
        await _report(f"{task.theory_longname}: "
                      f"{task.answered()} of {task.enrolled()} done.")
        if not remaining:
            msg = ("Batch complete. If you noticed any mistakes in your translations, "
                   "correct them now using `mcp__isabelle_semantics__answer`. "
                   "Otherwise, stop immediately without any further output.")
        else:
            msg = (f"Answered {count} translation{cs}, remaining {len(remaining)} in this batch.\n\n"
                   f"Unanswered entries:\n{task.format_entries(remaining)}\n"
                   f"In file: {task.file_path}\n\n"
                   f"Submit translations via `mcp__isabelle_semantics__answer`.")
        if errors:
            msg += "\nErrors:\n" + "\n".join(errors)
        return _mk_ret(msg)

    return answer


# --- MCP Tool: verdict ---

_verdict_schema = {
    "type": "object",
    "properties": {
        "same": {
            "type": "boolean",
            "description": "true when the two descriptions describe the same meaning, false otherwise.",
        },
        "why": {
            "type": "string",
            "description": "One sentence: what is the same, or what differs.",
        },
    },
    "required": ["same", "why"],
}


def mk_verdict_tool(judge: JudgeTask) -> SdkMcpTool[Any]:
    """The `verdict` tool of one judge session (plan §15.6): records the
    verdict on its task and writes nothing.  A closure like `mk_answer_tool`,
    for the same reason: many judge sessions run at once."""

    @tool(
        "verdict",
        "Report whether Description 1 and Description 2 describe the same meaning.",
        input_schema=_verdict_schema,
    )
    async def verdict(args: dict[str, Any]) -> ToolCall_ret:
        judge.verdict = bool(args["same"])
        judge.on_answer(0, str(args["why"]))     # answered, for the retry loop
        _log.info("verdict: %s same=%s: %s", _label(judge.entries[0]),
                  judge.verdict, args["why"])
        return _mk_ret("Verdict received. Stop now.")

    return verdict


# --- Agent runner ---

async def _report(msg: str, *, warn: bool = False) -> None:
    """Put one progress line in front of the user, in Isabelle.

    Everything this pipeline knows used to go only to the host log file
    ($ISABELLE_HOME_USER/log/RPC_*), which neither frontend ever shows: the REPL app
    hijacks *ML* output channels, and the jEdit command has no hijack at all.  So a run
    could stall, retry, or fail for a reason plainly visible in the log while Isabelle
    showed nothing.  Connection.writeln/warning is the existing route back (the global
    `log` callback), so use it -- and keep logging too, so the log stays complete.

    writeln, not tracing: tracing is capped by the `editor_tracing_messages` option
    (default 1000) and exceeding it pops Isabelle's own blocking "Tracing paused" dialog
    (isabelle_process.ML:29-54 in update_tracing).  A large cone would hit that.
    """
    msg = f"[Semantic_Embedding] {msg}"
    (_log.warning if warn else _log.info)("%s", msg)
    conn = Connection.current()
    if conn is None:
        return          # no live call (unit tests, offline use) -- the log line stands
    try:
        await (conn.warning(msg) if warn else conn.writeln(msg))
    except Exception:
        # Reporting must never be able to fail the interpretation it is reporting on.
        _log.exception("could not forward this line to Isabelle")


class ReachLimitError(Exception):
    """Usage cap hit (e.g. 'You've hit your limit')."""
    pass

class RateLimitError(Exception):
    """API rate limit (429)."""
    pass

class PoisonedSessionError(Exception):
    """The conversation carries content the API rejects on every request
    (HTTP 400) — e.g. a lone UTF-16 surrogate the model emitted in an earlier
    answer is now pinned in the subprocess transcript.  Recoverable only by
    discarding the session, so `_run_agent` recycles the client (fresh, no
    resume) and continues with the still-missing entries."""
    pass

# Prefix marking an exception message as ALREADY human-readable: the Isabelle
# side reports only the marked line and suppresses the Python traceback, which
# for a recognised condition ("not logged in") carries no information a user can
# act on.  Anything WITHOUT this marker keeps its full traceback -- for the
# unrecognised bucket there is no one-liner to give, and the stack is the only
# lead.  Matched by Semantic_Store's RPC failure handler in semantic_store.ML.
USER_ERROR_MARKER = "[SEMANTIC_INTERPRETATION_USER_ERROR] "


class FatalAgentError(Exception):
    """A failure that retrying cannot fix: authentication, billing, a malformed
    request, or an unrecognised agent error.

    Raised the moment it is detected and NEVER recycled -- unlike a poisoned
    session or a transport blip, no amount of client recycling changes the
    outcome, and the 8 x 2 s recycle loop would only bury the cause.

    `human` is a one-line actionable message; when given it is emitted under
    USER_ERROR_MARKER so Isabelle can drop the traceback."""

    def __init__(self, human: str | None = None, detail: str = ""):
        self.human = human
        self.detail = detail
        msg = (USER_ERROR_MARKER + human) if human else (detail or "unexpected agent failure")
        if human and detail:
            msg = f"{msg}\n({detail})"
        super().__init__(msg)


# ---------------------------------------------------------------------------
# User-facing failure text.  Kept next to the failure classes so the wording can
# be reviewed in one place rather than hunted through the control flow.  The
# driver-specific wording (authentication, billing, invalid request) lives with
# the driver that can recognise those conditions.
# ---------------------------------------------------------------------------

def _msg_unanswered(theory: str, missing: list[str], total: int) -> str:
    shown = ", ".join(missing[:10])
    more = f" (and {len(missing) - 10} more)" if len(missing) > 10 else ""
    return (f"Semantic interpretation failed: theory {theory} left {len(missing)} of "
            f"{total} entities uninterpreted after {_MAX_STALLED_RETRIES} retry rounds: "
            f"{shown}{more}\n"
            f"The theory has NOT been marked as interpreted; re-running will retry it.")

def _msg_opening(theory: str, n: int, n_cached: int, n_own: int) -> str:
    """The opening line of a run that answers `n_own` > 0 of a theory's `n` entities
    itself (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §11); `n_cached` are not stale."""
    n_asked = n - n_cached - n_own
    clauses = []
    if n_cached:
        clauses.append(f"{n_cached} {'is' if n_cached == 1 else 'are'} already interpreted")
    clauses.append(f"{n_own} {'takes' if n_own == 1 else 'take'} a declared interpretation")
    if n_asked:
        clauses.append(f"asking the LLM for {n_asked}{' (or more)' if n_cached else ''}")
    return (f"Interpreting {theory}: {n} {'entity' if n == 1 else 'entities'}; "
            f"{', '.join(clauses)}.")


#: The kinds of `declared_for_others`, as the line on a withdrawn text names them.
_NAMED_KIND_WORDS = {
    EntityKind.CONSTANT: "constant", EntityKind.TYPE: "type", EntityKind.CLASS: "class",
    EntityKind.LOCALE: "locale", EntityKind.THEOREM_COLLECTION: "collection"}


def _msgs_for_others(theory: str, others: 'Semantic_DB.Texts_For_Others') -> list[str]:
    """The lines on the entities of other theories that take `theory`'s text and that
    lose it (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §11)."""
    lines = []
    n = len(others.given)
    if n == 1:
        lines.append(f"{theory}: 1 entity outside this theory takes the interpretation "
                     f"declared here.")
    elif n:
        lines.append(f"{theory}: {n} entities outside this theory take the interpretations "
                     f"declared here.")
    n = len(others.withdrawn)
    if n == 1:
        [rec] = others.withdrawn
        lines.append(f"{theory}: no interpretation is declared here any more for the "
                     f"{_NAMED_KIND_WORDS[rec.kind]} \"{rec.name}\".")
    elif n:
        lines.append(f"{theory}: no interpretations are declared here any more for {n} "
                     f"entities outside this theory.")
    return lines


class TransientAgentError(Exception):
    """A server-side failure worth one more attempt.  Falls into `_run_agent`'s
    recycle handler, which is bounded by _MAX_AGENT_RECYCLES."""
    pass


# --- the eff* evaluator (plan §4, §15.5) ---

class _EffStar:
    """eff*(E) = max(version(E), contrib of each direct dependency), where a
    FRESH dependency contributes only its own version and a stale one its
    whole eff* (`_contrib`; ai-artifacts/SEMANTIC_CHANGE_GATE_PLAN.md §4),
    evaluated by iterative Tarjan DFS with one numeric memo over `rec_cache`
    ∪ store (parent §4.1).  A missing record contributes 0 (§4.4:
    infrastructure targets carry no record by design).

    Folding a cycle to a max preserves the INTRA-SCC signal, but memo finalization must
    be SCC-wide: a node memoized before its SCC root pops misses contributions
    reachable only through the back edge (an SCC-mate's external dep), and the
    poisoned memo then serves every later lookup -- the order-dependent
    false-fresh of the 2026-07-28 review (R1, blocker; class parameter <->
    class edges make the shape an everyday one).  So no node writes memo until
    its SCC root pops; the root assigns the SCC-wide value (max over member
    versions and the effs of all external successors) to all members.

    The memo is per instance: the scan builds one and shares it across every
    entry (nothing changes during a scan); a gate builds a FRESH one per
    call, because a write between two calls changes a record.  `rec_cache`
    is the caller's dict and is extended in place by every store read, so
    "rec_cache == store" keeps holding for the keys it has seen."""

    def __init__(self, rec_cache: 'dict[bytes, SemanticRecord | None]'):
        self.rec_cache = rec_cache
        self.memo: dict[bytes, int] = {}

    def _rec_of(self, k: bytes) -> 'SemanticRecord | None':
        if k not in self.rec_cache:
            self.rec_cache[k] = Semantic_DB[k]
        return self.rec_cache[k]

    def _contrib(self, d: bytes, e: int) -> int:
        """What a FINALIZED dependency `d` whose eff is `e` hands upwards.

        A dependency that has absorbed everything upstream of it (eff <=
        interpreted_at) and whose meaning the semantic change gate judged
        unchanged (version not bumped) is a wall: the parent sees only
        version(d), not the upstream number d already dealt with.  A dependency
        that is itself stale passes its whole upstream signal through, as
        before.  None reads as 0 (§4.4), so a record with no version or no
        interpreted_at is never a wall."""
        r = self._rec_of(d)
        if r is None:
            return 0
        ver, ia = r.version or 0, r.interpreted_at or 0
        return ver if ver > 0 and ia > 0 and e <= ia else e

    def eff_uk(self, root: bytes) -> int:
        memo = self.memo
        if root in memo:
            return memo[root]
        r0 = self._rec_of(root)
        if r0 is None:
            memo[root] = 0
            return 0
        # index/low are per-call (finalized nodes live in memo and are never
        # re-indexed); scc is the candidate stack -- a node stays on it,
        # un-memoized, until its SCC root pops.  An SCC always forms a
        # contiguous DFS subtree under its root, so the val flow at non-root
        # frame pops accumulates every member's contribution into the root.
        index: dict[bytes, int] = {}
        low: dict[bytes, int] = {}
        val: dict[bytes, int] = {}
        scc: list[bytes] = []
        on_scc: set[bytes] = set()

        def _open(k: bytes, r: 'SemanticRecord') -> list:
            index[k] = low[k] = len(index)
            val[k] = r.version or 0
            scc.append(k)
            on_scc.add(k)
            return [k, iter(r.deps or [])]

        stack = [_open(root, r0)]
        while stack:
            frame = stack[-1]
            k = frame[0]
            pushed = False
            for d in frame[1]:
                if d in memo:              # finalized in an earlier SCC
                    c = self._contrib(d, memo[d])
                    if c > val[k]:
                        val[k] = c
                    continue
                if d in on_scc:            # edge into the candidate region:
                    if index[d] < low[k]:  # lowlink only -- d's own value
                        low[k] = index[d]  # reaches the root via tree pops
                    continue
                r = self._rec_of(d)
                if r is None:
                    memo[d] = 0
                    continue
                stack.append(_open(d, r))
                pushed = True
                break
            if not pushed:
                stack.pop()
                if low[k] == index[k]:
                    # SCC root: assign the SCC-wide value to every member,
                    # then flow it to the parent like any finalized successor
                    # (the parent pushed this child, so it never saw a memo
                    # hit for it -- without this flow the whole subtree's
                    # contribution would be lost).  A finished SCC never
                    # lowers the parent's lowlink.  The parent is necessarily
                    # OUTSIDE this SCC -- a parent inside it would have pulled
                    # low[k] below index[k] -- so this edge, and only this
                    # edge, takes the wall test; inside an SCC there is no wall.
                    v = val[k]
                    while True:
                        m = scc.pop()
                        on_scc.discard(m)
                        memo[m] = v
                        if m == k:
                            break
                    if stack:
                        c = self._contrib(k, v)
                        if c > val[stack[-1][0]]:
                            val[stack[-1][0]] = c
                else:
                    parent = stack[-1][0]
                    if low[k] < low[parent]:
                        low[parent] = low[k]
                    if val[k] > val[parent]:
                        val[parent] = val[k]
        return memo[root]

    def eff_value(self, version: int, deps: 'list[bytes] | None') -> int:
        """eff* of an entity whose own version is `version` (passed, never
        read back from a fabricated record) and whose direct deps are `deps`."""
        best = version
        for d in deps or []:
            v = self._contrib(d, self.eff_uk(d))
            if v > best:
                best = v
        return best

    def stale(self, rec: SemanticRecord, deps: list[bytes] | None,
              epsilon: int) -> tuple[bool, int]:
        """Whether `rec` with direct deps `deps` is stale under eff*, and that
        eff*; a version-less record reads ε."""
        snapshot = self.eff_value(rec.version or epsilon, deps)
        return snapshot > (rec.interpreted_at or 0), snapshot


def _stands(rec: SemanticRecord, theory: str, theory_finished: bool) -> bool:
    """Whether the text of `rec`, the own record of an entry of `theory` that has no
    declared text, is a declared one that stands
    (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.3): another theory declared it, or
    `theory` itself, which was not read whole -- the declaration may be further down."""
    return rec.declaring_theory is not None and not (
        rec.declaring_theory == theory and theory_finished)


def _own_answer(e: Entry, rec: SemanticRecord | None, theory: str,
                theory_finished: bool) -> str | None:
    """`InterpretationTask.own_answer`, on the entry's own record."""
    if e.declared_interpretation is not None:
        return e.declared_interpretation
    return (rec.interpretation if rec is not None and _stands(rec, theory, theory_finished)
            else None)


def _scan_criterion(e: Entry, rec: SemanticRecord | None, eff: _EffStar, epsilon: int,
                    theory: str, theory_finished: bool) -> tuple[str | None, int | None]:
    """The scan's staleness test for wire entry `e` of `theory` and its own record: the
    criterion that finds it stale ("uncached", "declared", "undeclared", "digest",
    "deps", "eff") or None, and eff* when computed.

    "declared": the theory declares another text than the stored one, or the record does
    not say that the text is this theory's declaration.  "undeclared": the stored text is
    this theory's declaration, which is gone.  Both come before the test on the digest:
    they are the only ones for an entry without one
    (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.3)."""
    if rec is None or rec.interpretation is None:
        return "uncached", None
    if e.declared_interpretation is not None:
        if (rec.interpretation, rec.declaring_theory) != (e.declared_interpretation, theory):
            return "declared", None
    elif rec.declaring_theory is not None and not _stands(rec, theory, theory_finished):
        return "undeclared", None
    if e.semantic_digest is None and not e.deps:
        return None, None
    if e.semantic_digest is not None and rec.semantic_digest != e.semantic_digest:
        # Changed -- or a record that never had a digest: its text was written
        # for content nobody can reconstruct, stale by §4.4.
        return "digest", None
    # Unified dep criterion (§4.3): with the digest equal the dep names are
    # unchanged (I3), so a difference means a target's key moved (a
    # WIP<->persistent flip); the eff* walk would read the old key forever.
    if rec.deps is not None and set(rec.deps) != set(e.deps or []):
        return "deps", None
    stale, snapshot = eff.stale(rec, e.deps, epsilon)
    return "eff" if stale else None, snapshot


def eff_residue() -> dict[bytes | None, tuple[int, int]]:
    """CLOSING_SCAN_PLAN.md §4.2: records stale under eff* in finished theories,
    by the theory hash fsck reports them under (None: not identified), as
    (entities, of them marked for the judge)."""
    from functools import cache

    from .migration import TRACKED_KINDS, _finished

    result: dict[bytes | None, tuple[int, int]] = {}
    with Semantic_DB._ensure_env().begin() as txn:
        epsilon = Semantic_DB._unpack_counter(txn.get(Semantic_DB.COUNTER_KEY))

        @cache
        def finished(h: bytes) -> bool:
            return _finished(txn, h)

        class ResidueEff(_EffStar):
            # Reads this transaction; caches only what eff* reads.
            def _rec_of(self, k: bytes) -> SemanticRecord | None:
                if k not in self.rec_cache:
                    raw = txn.get(k)
                    r = None if raw is None or is_tombstone(raw) else Semantic_DB._decode(raw)
                    self.rec_cache[k] = r and SemanticRecord(
                        r.kind, "", None, None, deps=r.deps, version=r.version,
                        interpreted_at=r.interpreted_at)
                return self.rec_cache[k]

        eff = ResidueEff({})
        for key, raw in txn.cursor():
            if len(key) <= 16 or is_WIP(key) or is_tombstone(raw):
                continue
            rec = Semantic_DB._decode(raw)
            if rec.version is None:
                continue
            if rec.kind in TRACKED_KINDS:
                theory = key[:16]
                if not finished(theory):
                    continue
            elif is_thm_rule_key(key) and rec.interpreted_at is not None:
                theory = None
            else:
                continue
            if any(not finished(d[:16]) for d in rec.deps or [] if eff._rec_of(d) is not None):
                continue
            if not eff.stale(rec, rec.deps, epsilon)[0]:
                continue
            if theory is None:
                theory = next((d[:16] for d in rec.deps or []
                               if eff._contrib(d, eff.eff_uk(d)) > (rec.interpreted_at or 0)), None)
            n, pending = result.get(theory, (0, 0))
            result[theory] = n + 1, pending + (rec.interpreted_at is None)
    return result


def _statement(e: Entry, rec: 'SemanticRecord | None') -> 'str | None':
    """The statement text to store for `e` (D19): the wire `prop_str`, or the
    stored one when the wire's is "" -- `mk_prop_str` yields "" when the
    statement could not be computed (an ML_file method, an unreadable theory
    file), never for an entity that has none."""
    return e.prop_str or (rec.expr if rec is not None else e.prop_str)


def _refresh_statements(entries: list[Entry],
                        rec_cache: 'dict[bytes, SemanticRecord | None]',
                        not_enrolled: Iterable[int]) -> None:
    """The statement refresh (plan §5.3.2): for every entry this run did not
    write, a stored `expr` that differs from the wire statement is rewritten
    (and its vector tombstoned).  The one write a dry run makes."""
    for i in not_enrolled:
        e = entries[i]
        rec = rec_cache[e.universal_key]
        assert rec is not None, "not enrolled means filled from the store"
        expr = _statement(e, rec)
        if rec.expr != expr:
            Semantic_DB.update_expr(e.universal_key, expr)


# --- the gate (plan §5.4) ---

@contextlib.contextmanager
def _note_on_failure(note: str) -> Generator[None, None, None]:
    """Let a store write's own exception propagate, saying which entity it was
    writing (plan §5.4 failures).  No wrapper class: nothing matches a gate
    failure by class, and the traceback is the lead.  `Exception` only, so a
    cancellation passes untouched."""
    try:
        yield
    except Exception as exc:
        exc.add_note(note)
        raise


class _Verdict(enum.Enum):
    """The gate's verdict on a judged entry whose record carries a digest
    (plan §3 rows 2-5): CHANGED mints, UNCHANGED keeps the stored version."""
    CHANGED = enum.auto()
    UNCHANGED = enum.auto()


def _cosine(u: np.ndarray, v: np.ndarray) -> float | None:
    """dot(u, v) / (‖u‖ ‖v‖) by hand: provider normalisation is a per-model
    config entry defaulting False.  None when it cannot be computed -- a zero
    norm or a non-finite value -- because a bare `sim < 0.90` would let NaN
    through in the wrong direction (§5.4 step 2)."""
    nu, nv = float(np.linalg.norm(u)), float(np.linalg.norm(v))
    if not (nu > 0.0 and nv > 0.0):
        return None
    sim = float(np.dot(u, v)) / (nu * nv)
    return sim if math.isfinite(sim) else None


async def _prefilter(task: InterpretationTask, e: Entry,
                     baseline: str, fresh: str) -> float | None:
    """The prefilter (§5.4 step 2): the cosine of the two embedding-document
    texts -- the baseline and the fresh interpretation, each under the wire
    statement, rendered by the ONE document-text authority
    -- or None when it is skipped or could not be computed.  A failed call
    disables it for the rest of the run; the caller that flips the flag is
    the one that reports it (§12 #5), so "skipped for the rest of the run"
    and "printed once" are one operation, whatever gates were already
    inside the failing call.  The embed machinery's own tracing is gated
    for the call: per judged entity it would count against Isabelle's
    editor_tracing_messages cap, whose overflow blocks the command."""
    if task.emb_store is None or task.run_state.prefilter_disabled:
        return None
    docs = [entity_document_text(SemanticRecord(EntityKind(e.kind), e.name, e.prop_str, t))
            for t in (baseline, fresh)]
    token = _embed_tracing_gated.set(True)
    try:
        async with asyncio.timeout(_PREFILTER_TIMEOUT_S):
            u, v = (await task.emb_store.emb_provider.embed(docs, role="document")).vectors
    except Exception as exc:
        _log.warning("prefilter: the embedding call failed; skipped for the rest "
                     "of the run", exc_info=True)
        if task.run_state.claim_prefilter_disable():
            # a bare TimeoutError (the timeout cuts the provider's retry
            # ladder before it can raise a message) has an empty str
            await _report(f"The embedding service did not respond: "
                          f"{str(exc) or type(exc).__name__}", warn=True)
        return None
    finally:
        _embed_tracing_gated.reset(token)
    return _cosine(u, v)


async def _judge(task: InterpretationTask, idx: int, baseline: str,
                 fresh: str) -> 'tuple[bool, str | None]':
    """The judge session (§5.4 step 3): one fresh session over the one pair,
    under a permit of `_JUDGE_SESSIONS` (D12).  True iff the judge said
    "same", with the reason it gave.  Every other outcome -- no verdict after
    the one extra ask, a `FatalAgentError`, any failure of the session --
    reads as CHANGED, logged to the host only (D10); a cancellation
    propagates."""
    assert task.make_judge_driver is not None, "interpret_file hands the task its judge driver"
    judge = JudgeTask(task, idx, baseline, fresh)
    try:
        async with _JUDGE_SESSIONS:
            await _run_agent(lambda: task.make_judge_driver(judge), judge)  # type: ignore[misc]
    except Exception:
        _stop_if_cancelled()
        _log.warning("judge: the session on %s failed; verdict CHANGED",
                     _label(judge.entries[0]), exc_info=True)
    finally:
        task.judge_cost = task.judge_cost.plus(judge.run_cost())
    return judge.verdict is True, judge.results[0]


def _write(task: InterpretationTask, idx: int, rec: 'SemanticRecord | None',
           verdict: _Verdict | None, text: str) -> bool:
    """Write one answered entry: `text`, the other wire fields and the gate
    fields in ONE transaction (plan §5.4 step 5, §3, §6.4), over `rec`, the
    record as stored when this gate read it, at the `verdict` reached on
    `text` -- so what is written and what was judged cannot drift.  Returns
    whether a version was minted.

    Two predicates, each keyed on the digest, never on the kind (a constant
    the digest step skipped, or a four-kind entry whose digest is NONE, has a
    tracked kind and no digest and must NOT be given a baseline): `judged` =
    the entry has a digest (§3 rows 1-5); `has_gate_fields` = digest or deps
    (false only for entries the digest step skipped and for collections /
    methods, which get None everywhere, D15).

    A declared text that stands is kept, and only the other fields are written
    (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.5).  It is read in the transaction:
    of two theories that state one theorem, each scans before the other writes."""
    e = task.entries[idx]
    judged = e.semantic_digest is not None
    has_gate_fields = judged or bool(e.deps)
    with _note_on_failure(f"while writing the interpretation of {e.name}"), \
         Semantic_DB.gate_write() as w:
        declaring_theory = None
        if e.declared_interpretation is not None:
            declaring_theory = task.theory_longname
        else:
            stored = w.stored(e.universal_key)
            stored = stored and stored.own
            # The first test: this run answered the entry with a stored text, which
            # another theory may have replaced since.
            if stored is not None and (
                    task.own_answer(idx) is not None
                    or _stands(stored, task.theory_longname, task.theory_finished)):
                assert stored.interpretation is not None, "a declared text"
                task.results[idx] = text = stored.interpretation
                declaring_theory = stored.declaring_theory
        if not judged:
            # theorem-alike (deps present): the stored version, else ε; never
            # a mint (I2).  Skipped by the digest step, collection, method:
            # None everywhere.
            version = ((rec.version if rec is not None and rec.version else w.counter_value())
                       if has_gate_fields else None)
            baseline, digest = None, None
        elif rec is None or rec.semantic_digest is None:
            # §3 row 1, a first write: ε, the text becomes the baseline
            version, baseline, digest = w.counter_value(), text, e.semantic_digest
        elif verdict is _Verdict.CHANGED:
            # §3 rows 2-5: a new version, the text becomes the new baseline
            version, baseline, digest = w.mint(), text, e.semantic_digest
        else:
            # UNCHANGED: the stored version and baseline stand (a version-less
            # record reads ε, the same reading as everywhere else)
            assert verdict is _Verdict.UNCHANGED, "a digest-bearing record needs a verdict"
            version = rec.version or w.counter_value()
            baseline, digest = rec.baseline_interpretation, e.semantic_digest
        deps = (e.deps or []) if has_gate_fields else None
        # The record keeps its predecessor's meaning only on an UNCHANGED verdict
        # (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.8).
        migrated_from = (rec.migrated_from
                         if verdict is _Verdict.UNCHANGED and rec is not None else None)
        # The snapshot after this entity's own version: passed to a FRESH
        # evaluator over rec_cache, not read back from a fabricated record.
        ia = (_EffStar(task.rec_cache).eff_value(version, e.deps)  # type: ignore[arg-type]
              if has_gate_fields else None)
        written = w.put_interpretation(
            e.universal_key, kind=EntityKind(e.kind), name=e.name,
            expr=_statement(e, rec), interpretation=text,
            locale_provenance=e.locale_provenance,
            theory_constituents=e.theory_constituents,
            position=e.position, from_collection=e.from_collection,
            semantic_digest=digest, deps=deps, version=version,
            interpreted_at=ia, baseline_interpretation=baseline,
            migrated_from=migrated_from, declaring_theory=declaring_theory)
    task.rec_cache[e.universal_key] = written.own    # "rec_cache == store" for every later eff*
    task.state[idx] = _DONE
    return judged and verdict is _Verdict.CHANGED


def _raise_snapshot(task: InterpretationTask, idx: int, ia: int) -> tuple[bytes, int | None, int]:
    """Set written entry `idx`'s `interpreted_at` to `ia` (§5.3.1): a gate-field
    write, no mint; returns (key, before, after) for the event log."""
    entry = task.entries[idx]
    key = entry.universal_key
    r = task.rec_cache[key]
    assert r is not None, "done means written and put back into rec_cache"
    with _note_on_failure(f"while raising the interpreted_at snapshot of {entry.name}"), \
         Semantic_DB.gate_write() as w:
        task.rec_cache[key] = w.update_gate_fields(
            key, semantic_digest=r.semantic_digest, deps=r.deps,
            version=r.version, interpreted_at=ia,
            baseline_interpretation=r.baseline_interpretation).own
    return key, r.interpreted_at, ia


def _propagate(task: InterpretationTask, idx: int) -> None:
    """Entry `idx` minted (§5.3.1): each of its theory-internal direct
    dependents is enrolled (not enrolled yet), left to its own coming write
    (queued, sent, gating -- that write recomputes eff* from `rec_cache`), or
    has its `interpreted_at` raised to the eff* that now includes the mint
    (done) -- a gate-field write, no mint, no re-interpretation, and nothing
    beyond it here. The closing scan checks any remaining stale entries."""
    enrolled: list[bytes] = []
    pending: list[bytes] = []
    raised: list[tuple[bytes, int | None, int]] = []
    for j in task.dependents[idx]:
        ej = task.entries[j]
        if task.state[j] == _NOT_ENROLLED:
            task.enqueue(j)
            enrolled.append(ej.universal_key)
        elif task.state[j] == _DONE:
            r = task.rec_cache[ej.universal_key]
            assert r is not None, "done means written and put back into rec_cache"
            ia = _EffStar(task.rec_cache).eff_value(r.version or 0, r.deps)
            raised.append(_raise_snapshot(task, j, ia))
        else:
            pending.append(ej.universal_key)
    if task.migration is not None:
        task.migration.log.event(
            "propagate", theory=task.theory_longname, key=task.entries[idx].universal_key,
            enrolled=enrolled, pending=pending, raised=raised)


async def _gate(task: InterpretationTask, idx: int) -> None:
    """The gate of one answered entry (plan §5.4), a task of `interpret_file`'s
    group: which §3 row applies, the prefilter, the judge, the one write,
    and the propagation of a mint.

    A gate writes only the text it judged, over the record it read: both are
    captured at the top of a round and, with no await between the test and
    the write, a round whose text a correction (D11) replaced meanwhile
    starts over on the newer text instead of writing.  Every extra round is
    paid for by one distinct correction, so the loop terminates.  The record
    cannot move under a round: only this entity's own gate writes it, and
    two gates of one entity never overlap (`_write` marks the entry done as
    its last statement and nothing awaits after it -- `_propagate`'s writes
    are synchronous -- so an answer that finds the entry done runs strictly
    after this gate)."""
    e = task.entries[idx]
    rounds = 0
    while True:
        rounds += 1
        rec = task.rec_cache[e.universal_key]       # the record as currently stored (§3's R)
        text = task.results[idx]
        assert text is not None
        verdict: _Verdict | None = None             # row 1, theorem-alike, no digest: no verdict needed
        # The §3 row, the prefilter's similarity, the judge's reason: for the
        # `gate` event (migration plan §3.12).  An entry with no digest has no row.
        row: int | None = 1 if e.semantic_digest is not None else None
        sim: float | None = None
        why: str | None = None
        if e.semantic_digest is not None and rec is not None and rec.semantic_digest is not None:
            if rec.baseline_interpretation is None:
                row, verdict = 2, _Verdict.CHANGED  # §3 row 2: a record from before the gate
            elif text in (rec.interpretation, rec.baseline_interpretation):
                # §3 row 6: the stored text was judged against the baseline, or is it,
                # and the judge sees nothing but the two texts.
                row, verdict = 6, _Verdict.UNCHANGED
            else:
                sim = await _prefilter(task, e, rec.baseline_interpretation, text)
                if sim is not None and sim < _GATE_SIMILARITY:
                    row, verdict = 3, _Verdict.CHANGED      # §3 row 3
                    _log.info("gate: %s CHANGED by the prefilter (similarity %.3f)",
                              _label(e), sim)
                else:
                    same, why = await _judge(task, idx, rec.baseline_interpretation, text)
                    row, verdict = ((4, _Verdict.UNCHANGED) if same     # §3 row 4
                                    else (5, _Verdict.CHANGED))         # §3 row 5
        if task.results[idx] != text:               # a correction landed mid-gate:
            continue                                # judge the new text; nothing written, nothing minted
        minted = _write(task, idx, rec, verdict, text)
        break
    if task.migration is not None:
        w = task.rec_cache[e.universal_key]
        assert w is not None, "_write puts the written record back into rec_cache"
        task.migration.log.event(
            "gate", theory=task.theory_longname, key=e.universal_key, row=row,
            similarity=sim, verdict=verdict.name if verdict else None, why=why,
            rounds=rounds, version_before=rec.version if rec else None,
            version_after=w.version, interpreted_at=w.interpreted_at,
            migrated_from=w.migrated_from, minted=minted)
    if minted:
        _propagate(task, idx)


def _first_failure(eg: BaseExceptionGroup) -> BaseException:
    """The ONE exception `interpret_file` raises for what the gate task group
    collected (plan §5.4 failures): the first leaf, with the others logged.
    A group would reach the user with its gutter, and ML's one-line
    user-error contract (`USER_ERROR_MARKER`, extract_user_error) needs the
    bare exception.  Cancellations are not failures; a group of nothing else
    is returned as it is.  Returned, not raised: raising inside the caller's
    `except` block would overwrite the leaf's own `__context__` with the
    group."""
    def leaves(exc: BaseException) -> list[BaseException]:
        if isinstance(exc, BaseExceptionGroup):
            return [leaf for sub in exc.exceptions for leaf in leaves(sub)]
        return [exc]

    failures = [x for x in leaves(eg) if not isinstance(x, asyncio.CancelledError)]
    if not failures:
        return eg
    for extra in failures[1:]:
        _log.error("interpret_file: a further failure in the same run",
                   exc_info=extra)
    return failures[0]


# --- the queue loop (plan §5.3, §15.4) ---

async def _retry_unanswered(driver: InterpretationDriver, task: AgentTask) -> None:
    """Ask again for the entries of the batch in flight the agent left
    unanswered, until none is left or the loop stalls.

    Stopping RAISES rather than leaving the entries None: an entry with no
    interpretation is a failure, and swallowing it here is what used to let a
    whole cone be marked interpreted with nothing in it.  See the completeness
    invariant on interpret_file."""
    prev_missing: int | None = None
    stall = 0
    while True:
        chunk = task.unanswered_in_batch()
        if not chunk:
            return
        # Stop if the retry loop makes no progress: a chunk the agent cannot
        # (or will not) answer — refusal, an undetected request error — must
        # not spin forever.
        if prev_missing is not None and len(chunk) >= prev_missing:
            stall += 1
            if stall >= task.max_stalled_retries:
                missing_names = [task.entries[i].name for i in task.unanswered()]
                _log.error("agent: %d entries unanswered after %d stalled "
                           "retry rounds: %s", len(missing_names), stall, missing_names)
                raise FatalAgentError(task.unanswered_failure(missing_names))
        else:
            stall = 0
        prev_missing = len(chunk)
        line = task.retry_report(len(task.unanswered()), stall + 1)
        if line:
            await _report(line, warn=True)
        task.begin_turn(chunk, retry=True)
        await driver.run_turn(task.retry_prompt(chunk))


def _stop_if_cancelled() -> None:
    """Called first in every recovering arm of `_run_agent`: a cancellation
    that a driver's teardown replaced with an ordinary exception (a cost
    flush on the broken store, the transport's __aexit__) must not be
    recycled -- the gate task group is tearing this session down, and a
    recycled session would have every gate refused and park for ever.  It
    raises a `CancelledError` (the arm's exception kept as its context), never
    that exception itself.  Also called first in `_judge`'s `except Exception`,
    which reads any session failure as CHANGED and would otherwise let the
    gate write and mint on a run being torn down -- whichever arm of the
    judge's `_run_agent` let the laundered exception out."""
    t = asyncio.current_task()
    if t is not None and t.cancelling():
        _log.info("agent: the session is being cancelled; its teardown raised "
                  "instead of the cancellation", exc_info=True)
        raise asyncio.CancelledError()


async def _next_batch(task: AgentTask) -> list[int]:
    """`task`'s next batch, waited for while a gate or the closing scan may still
    enrol entries; [] when nothing is left (plan §5.3, §5.3.3)."""
    while True:
        batch = task.next_batch()
        if batch:
            return batch
        if task.gates_running:
            await task.wait_for_progress()
            continue
        try:
            enrolled = task.close()
        except FatalAgentError:
            raise
        except Exception as exc:
            # A store failure, not the session's: recycling cannot help.
            raise FatalAgentError(detail=f"closing scan: {exc!r}") from exc
        if not enrolled:
            return []


async def _run_agent(make_driver: Callable[[], InterpretationDriver],
                     task: AgentTask) -> None:
    """Drive agent sessions over `task`'s queue until it is empty, every gate
    has finished and the closing scan enrols nothing (plan §5.3, §5.3.3): one
    turn per batch, the batch's unanswered entries retried, the session kept
    open while a gate or the closing scan may still enrol.  A session is opened
    only once there is a batch for it
    (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.4).

    `make_driver` builds a FRESH driver per attempt — every recycle path below
    re-enters through it, which is what discards a poisoned conversation; the
    task's queue and states survive, so a recycle continues where the session
    stopped (its unanswered entries lead the next batch).  The two throttle
    arms never give up and never consume the recycle budget; their sleeps are
    jittered so concurrent sessions do not retry in lockstep."""
    recycles = 0        # consumed by the two hard-failure arms only
    throttled = 0       # consecutive rate-limit hits; reset by a completed turn
    while True:
        try:
            batch = await _next_batch(task)
            if not batch:
                return
            async with make_driver() as driver:
                task.session_started()
                while batch:
                    _log.info("agent: sending %d entries (%d gates running)",
                              len(batch), task.gates_running)
                    task.begin_turn(batch, retry=False)
                    await driver.run_turn(task.build_prompt(batch))
                    throttled = 0
                    await _retry_unanswered(driver, task)
                    batch = await _next_batch(task)
            _log.info("total usage: input=%d cache_write=%d cache_read=%d output=%d tokens, cost=$%.4f",
                      task.run_input_tokens, task.run_cache_creation_tokens,
                      task.run_cache_read_tokens, task.run_output_tokens, task.run_cost_usd)
            return
        except ReachLimitError:
            _stop_if_cancelled()
            delay = 1200 + random.uniform(-60, 60)
            _log.info("agent: reached usage limit, waiting %.0fs to retry", delay)
            await asyncio.sleep(delay)
        except RateLimitError:
            _stop_if_cancelled()
            delay = min(2 * 2 ** throttled, 60) * random.uniform(0.5, 1.5)
            throttled += 1
            _log.info("agent: API rate limit, waiting %.1fs to retry", delay)
            await asyncio.sleep(delay)
        except PoisonedSessionError:
            # The conversation is irrecoverably rejected by the API (e.g. a lone
            # surrogate pinned in the transcript).  Recycle with a FRESH driver
            # (it starts a new session, so the bad history is dropped) and
            # continue with the still-unanswered entries.
            _stop_if_cancelled()
            if recycles >= _MAX_AGENT_RECYCLES:
                # Do NOT return here: returning would hand back a task with
                # unanswered entries and no error, which interpret_file would
                # report as success.
                raise FatalAgentError(None,
                    f"poisoned session (API 400) persisted after {recycles} client recycles")
            recycles += 1
            _log.warning("agent: poisoned session (API 400); recycling client "
                         "(recycle %d/%d)", recycles, _MAX_AGENT_RECYCLES)
        except FatalAgentError:
            # Authentication, billing, a malformed request, unanswered entries, or an
            # unrecognised agent error.  Recycling cannot change any of these outcomes;
            # it would only burn 8 x 2 s and bury the cause under the last failure.
            # A driver raises this itself for its own deterministic failures (e.g. a
            # missing Claude Code CLI), which is why no driver-specific exception
            # reaches this level.
            raise
        except Exception:
            # An unexpected transport/SDK failure can escape a driver's run_turn with
            # no preceding error message, bypassing the loops above and killing the
            # whole file.  Recycle a bounded number of times, then re-raise so
            # genuine bugs still surface.  TransientAgentError lands here too.
            _stop_if_cancelled()
            if recycles >= _MAX_AGENT_RECYCLES:
                _log.exception("agent: unexpected failure persisted after %d "
                               "recycles; re-raising", recycles)
                raise
            recycles += 1
            _log.exception("agent: unexpected failure; recycling client "
                           "(recycle %d/%d)", recycles, _MAX_AGENT_RECYCLES)
            await asyncio.sleep(2)


# --- Public API ---

async def interpret_file(
    connection: Connection,
    file_path: str,
    theory_longname: str,
    theory_key: universal_key,
    entries: list[Entry],
    driver: str = "",
    dry_run: bool = False,
    migration: MigrationContext | None = None,
    theory_finished: bool = True,
    declared_for_others: dict[universal_key, str] | None = None,
) -> InterpretationResult | tuple[int, int]:
    """Interpret entities from an Isabelle theory file.

    Looks up cached interpretations in LMDB. For uncached entries, launches
    an agent to generate plain-English translations.

    Args:
        connection: Active Isabelle RPC connection.
        file_path: Path to the theory source file.
        theory_longname: Fully qualified theory name (e.g. "HOL.List").
        theory_key: Universal key for the theory (used for cost tracking).
        entries: Entities to interpret, each with kind, name, prop_str,
            position, and universal_key.
        driver: The Isabelle side's `"<Driver>[.<model>]"` choice, "" if it made
            none; `_resolve_driver` decides what actually runs.
        dry_run: Mode 4 (CHECK_OUTDATE_PLAN.md §8): stop after the scan and
            return two numbers.  The first is the seed set's size against the
            store as it stands now --
            per theory, against the store state this scan read, every counted
            seed is sent but those the run answers itself (a declared text,
            another theory's that stands; the dependents the gate enrols are
            not counted), summed over a
            cone neither bound (an ancestor theory's UNCHANGED verdict can
            wall off a seed counted here; plan §5.2); exact at zero.  The
            second counts the entities of other theories a live run would write
            for `declared_for_others`, which asks no LLM
            (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7).  No LLM
            runs, no cost is written, and the theory is never marked
            interpreted.
        migration: The run's migration context
            (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1); None when the
            switch is off or the theory is WIP.
        theory_finished: Whether `entries` and `declared_for_others` come from the
            whole theory; False when the run was started inside it, where a
            declaration that is not seen may stand further down
            (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §1 item 15).
        declared_for_others: The interpretations the theory declares for named
            entities of other theories, by their keys, normalized (§5.7 there).

    Returns:
        InterpretationResult with per-entry interpretations, pretty-prints,
        and cost summaries (current run + cumulative); under ``dry_run``, the
        two counts.
    """
    n = len(entries)
    declared_for_others = declared_for_others or {}
    # What the predecessor of a theory under a new hash declared for others.
    inherited = migration.declared_keys(bytes(theory_key)) if migration is not None else set()
    if not (entries or declared_for_others or inherited
            or Semantic_DB.declared_keys(theory_key)):
        return (0, 0) if dry_run else InterpretationResult(
            [], [], _NO_COST, CostSummary(*AgentTask.historical_cost(theory_key)))

    # Inherit RPC server's logging configuration (idempotent, no race).  The
    # driver package gets it too: its loggers are NOT children of this module's,
    # so without this the driver's lines (tool allowed/denied, model output,
    # per-turn usage) would silently vanish from the host log.
    for lg in (_log, logging.getLogger(f"{__package__}.interpretation_driver")):
        if not lg.handlers and connection.server.logger.handlers:
            for h in connection.server.logger.handlers:
                lg.addHandler(h)
            lg.setLevel(connection.server.logger.level)
    _log.info("interpret_file%s: %s (%s), %d entries",
              " (dry run)" if dry_run else "", theory_longname, file_path, n)
    run_state = current_run_state()
    started = time.monotonic()
    if migration is not None:
        migration.log.event("theory_start", theory=theory_longname, hash=theory_key,
                            old_hash=migration.inverse.get(bytes(theory_key)),
                            entities=n, file=file_path)

    # --- the scan (plan §5.2, §15.8) ---
    # Nothing minted, no gate field written, no counter put.  Per entry: the
    # stored record serves (filled into `results`), or the entry is a SEED of
    # the work queue -- uncached, locally stale (digest changed, never
    # digested, dep keys moved) or stale under eff* over the store.  A
    # dependent of a seed is NOT enrolled here: it is enrolled the moment the
    # seed's verdict is CHANGED (§5.3.1); until then the seed's record, which
    # still looks fresh, is rightly a wall.
    results: list[str | None] = [None] * n
    rec_cache: 'dict[bytes, SemanticRecord | None]' = dict(zip(
        (e.universal_key for e in entries),
        Semantic_DB.get_many([e.universal_key for e in entries])))
    if migration is not None:
        # The migration step (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.5-3.7):
        # the previous generation's records copied in, before the scan reads them.
        step = await migration.migrate(theory_longname, entries, rec_cache)
    for e in entries:
        if (r := rec_cache[e.universal_key]) is not None:
            rec_cache[e.universal_key] = r.own
    recs = [rec_cache[e.universal_key] for e in entries]
    # ε for a version-less record (§9 "ε epoch"): read, never put -- the gate
    # takes its own ε from its own transaction.
    epsilon = Semantic_DB.counter_snapshot()
    eff = _EffStar(rec_cache)          # one instance: nothing changes during a scan
    seeds: list[int] = []
    scanned: list[dict[str, Any]] = []      # the `scan` events (migration plan §3.12)
    for i, (e, rec) in enumerate(zip(entries, recs)):
        stale, eff_star = _scan_criterion(e, rec, eff, epsilon, theory_longname,
                                          theory_finished)
        cached = rec is not None and rec.interpretation is not None
        if stale is None:
            assert rec is not None
            results[i] = rec.interpretation
        else:
            seeds.append(i)
        if migration is not None:
            scanned.append({"theory": theory_longname, "key": e.universal_key,
                            "cached": cached, "stale": stale, "eff": eff_star,
                            "version": rec.version if rec else None,
                            "interpreted_at": rec.interpreted_at if rec else None})
    not_enrolled = [i for i in range(n) if results[i] is not None]   # filled from the store
    if migration is not None:
        migration.log.write("scan", scanned)
        line = migration.count(entries, step, seeds)
        if dry_run and entries:
            await _report(f"{theory_longname}: {line}")

    # The theory-internal dependency graph, reversed: dependents[j] lists the
    # entries whose deps name entry j; a CHANGED verdict on j enrols them
    # (§5.3.1).  Nothing outside the theory is walked.
    uk_to_idx = {e.universal_key: i for i, e in enumerate(entries)}
    dependents: list[list[int]] = [[] for _ in entries]
    for i, e in enumerate(entries):
        for d in e.deps or []:
            j = uk_to_idx.get(d)
            # A constant's dep list names its own key (semantic_digest.ML's
            # deps_of_term (Const ...)); the self edge carries no signal --
            # the entity's own version is already eff*'s floor -- and following
            # it would make every CHANGED verdict re-write its own record.
            if j is not None and j != i:
                dependents[j].append(i)

    def declare_for_others() -> 'Semantic_DB.Texts_For_Others':
        return Semantic_DB.declare_for_others(
            theory_longname, theory_key, declared_for_others, inherited,
            theory_finished=theory_finished, dry_run=dry_run)

    if dry_run:
        # A LOWER BOUND on the live run's work: this theory's changed /
        # uncached entities.  Their dependents are not counted -- whether a
        # change propagates is decided by the semantic change gate after
        # re-interpretation, which a dry run never runs.  Exact at zero.
        #
        # Mode 4 returns here: no driver resolution (nothing will run), no
        # cost write, no report into the user's buffer (the caller aggregates
        # the per-theory counts and does the talking), and no
        # InterpretationTask is ever created -- so nothing marks the theory.
        # The statement refresh is its only write, so an `expr`-only change
        # is refreshed even when the cone quotes zero (§5.3.2).
        _refresh_statements(entries, rec_cache, not_enrolled)
        n_others = declare_for_others().count
        _log.info("interpret_file (dry run): %s -- %d of %d entries are seeds, "
                  "%d entities of other theories to write",
                  theory_longname, len(seeds), n, n_others)
        if migration is not None:
            migration.log.event("theory_end", theory=theory_longname,
                                seconds=round(time.monotonic() - started, 3),
                                seeds=len(seeds), line=line)
        return len(seeds), n_others

    # Resolve before any LLM work: a misspelt driver name is a configuration
    # error and should say so immediately rather than mid-run.  A theory without
    # entities has no such work.
    driver_name, driver_cls, model = (
        _resolve_driver_and_model(driver) if entries else ("", None, ""))

    # Build Unicode pretty-prints for all entries
    pretty_prints = [_entry_head(e) for e in entries]
    n_cached = n - len(seeds)
    n_own = sum(_own_answer(entries[i], recs[i], theory_longname, theory_finished) is not None
                for i in seeds)
    # Say what is about to happen in words, not internal vocabulary: "entries/cached/to
    # interpret" means nothing to someone watching from a theory buffer.
    if not entries:
        pass                    # only `declared_for_others` or its remains: its lines say it
    elif n_own:
        await _report(_msg_opening(theory_longname, n, n_cached, n_own))
    elif not seeds:
        await _report(f"{theory_longname}: all {n} entities are already interpreted "
                      f"in the semantic database, nothing to ask.")
    elif n_cached:
        await _report(f"Interpreting {theory_longname}: {n} entities; {n_cached} are "
                      f"already interpreted, asking the LLM for {len(seeds)} (or more).")
    else:
        await _report(f"Interpreting {theory_longname}: {n} entities, none are in the "
                      f"semantic database yet, asking the LLM for all {n}.")
    current_cost = _NO_COST
    # What the `theory_end` event reports of the agent work (migration plan §3.12).
    spent: dict[str, Any] = {"interpreted": 0, "enrolled": 0, "driver": driver_name,
                             "model": model, "interpretation": _NO_COST._asdict(),
                             "judge": _NO_COST._asdict()}

    # Before the session: this theory's entities are interpreted with these texts in view.
    others = declare_for_others()
    for line_of_others in _msgs_for_others(theory_longname, others):
        await _report(line_of_others)

    if seeds:
        from .hover import mk_definition_tool, mk_hover_tool
        from .semantics import mk_query_by_name_tool
        from .theory_structure import mk_unicode_file

        unicode_file_path = mk_unicode_file(file_path)

        # The prefilter's embedding store, resolved on THIS connection (the
        # user's context governs the model, D5) and only for this run's use.
        # None -- unconfigured (the startup check said so, or the resolution
        # raises here), or the service already failed this run -- means the
        # judge decides alone (D2); the host log keeps the reason.  The
        # startup check has printed the setup hint once for the run (§12 #4,
        # D16): the resolution must not repeat it per theory.
        emb_store: 'Semantic_Vector_Store | None' = None
        if not run_state.prefilter_disabled:
            try:
                emb_store = await connection.semantic_vector_store(warn=False)   # type: ignore[attr-defined]
            except Exception:
                _log.warning("interpret_file: no embedding store for the prefilter; "
                             "the judge decides alone", exc_info=True)

        def make_judge_driver(judge: JudgeTask) -> InterpretationDriver:
            return make_interpretation_driver(
                driver_name,
                model=model,
                system_prompt=_JUDGE_SYSTEM_PROMPT,
                tools=[mk_verdict_tool(judge)],
                task=judge,
                on_context_reset=lambda: None,
                cli_tools=False,
            )

        # The task spans ALL of the theory's entries: a dependent that is not
        # a seed must be enrollable later, so it needs an index, a state and a
        # result slot.  Non-seeds start _NOT_ENROLLED with their stored text;
        # seeds are enqueued in wire order.
        task = InterpretationTask(
            connection, file_path, theory_longname, theory_key, entries,
            driver=driver_name, model=model,
            unicode_file_path=unicode_file_path,
            rec_cache=rec_cache, dependents=dependents,
            emb_store=emb_store, run_state=run_state,
            make_judge_driver=make_judge_driver,
            migration=migration, epsilon=epsilon, theory_finished=theory_finished,
        )
        for i in not_enrolled:
            task.results[i] = results[i]
        for i in seeds:
            task.enqueue(i)

        # The desugar tool annotates each constant it shows with its English
        # description, and skips a constant it has already annotated in this
        # conversation.  Once the backend compacts the conversation those
        # annotations are gone from the agent's context while this set still
        # says "told them" — so the driver clears it just before compacting
        # (`on_context_reset`), and the agent never sees an unexplained
        # constant.  It is a bare local reachable from neither `task` nor the
        # tool objects, hence its own channel into the driver.
        seen_constants: set[str] = set()
        # Both lookup tools hide this theory's stored interpretations (D18,
        # `AgentTask.theory_keys`): the agent interprets from the source.
        query_by_name_tool = mk_query_by_name_tool(
            connection, hidden_keys=task.theory_keys, file_path=file_path)
        definition_tool = mk_definition_tool(connection, unicode=True)
        hover_tool = mk_hover_tool(connection, unicode=True)
        desugar_tool = mk_desugar_and_explain_tool(
            connection, file_path=file_path, seen_constants=seen_constants,
            dedup=driver_cls.REPORTS_CONTEXT_RESET, hidden_keys=task.theory_keys)
        tools = [query_by_name_tool, definition_tool, hover_tool,
                 desugar_tool, mk_answer_tool(task)]

        def make_driver() -> InterpretationDriver:
            return make_interpretation_driver(
                driver_name,
                model=model,
                system_prompt=_SYSTEM_PROMPT,
                tools=tools,
                task=task,
                on_context_reset=seen_constants.clear,
            )

        _log.info("interpret_file: starting %s agent on %s with %d entries",
                  driver_name, model or "the backend's default model",
                  task.enrolled())
        # The gates are tasks of this group, so interpret_file returns only
        # after every one of them has joined -- which is what makes every
        # write of this theory visible to the descendants schedule_dag
        # starts afterwards (plan §5.3 termination).  A failure is raised
        # OUTSIDE the except block, so the leaf keeps its own __context__
        # instead of the group (plan §5.4 failures).
        failure: BaseException | None = None
        try:
            async with asyncio.TaskGroup() as tg:
                task.task_group = tg
                await _run_agent(make_driver, task)
        except ExceptionGroup as eg:
            failure = _first_failure(eg)
        if failure is not None:
            raise failure
        _log.info("interpret_file: agent finished, %d/%d interpreted",
                  task.n_interpreted(), task.enrolled())
        # COMPLETENESS INVARIANT: interpret_file either gives every entry an
        # interpretation or raises; the returned `interpretations` never
        # contains None.  Isabelle relies on this -- Semantic_Store.interpret'
        # discards the list entirely, and interpret_cone marks a theory
        # interpreted as soon as interpret' RETURNS.  Were a partial result to
        # get back, the theory would be recorded as done with entities missing,
        # and only `force` could ever redo it.
        #
        # The retry loop already raises when it stalls; this is the backstop
        # that keeps the invariant true no matter how the loop is later
        # restructured.  "Answered" is not "durable" (D14): the certificate
        # that licenses mark_interpreted is that every gate joined without
        # raising (the group above) AND every entry is written or was in
        # the store to begin with -- the state clause asserted here -- AND
        # no entry is stale by the scan criterion (the closing scan's
        # outcome, §5.3.3).
        # ANYONE RELAXING THIS must also revisit semantic_store.ML's
        # `val (_, _, current, cumulative)` and interpret_cone's
        # unconditional mark_interpreted.
        missing = [i for i, sem in enumerate(task.results) if sem is None]
        if missing:
            raise FatalAgentError(task.unanswered_failure(
                [task.entries[i].name for i in missing]))
        assert all(s in (_DONE, _NOT_ENROLLED) for s in task.state), \
            "every gate joined, yet an answered entry was not written"
        stale = next(task.stale_entries(), None)
        if stale is not None:
            raise RuntimeError(f"{task.entries[stale[0]].name} is still stale at completion "
                               f"(scan criterion {stale[1]!r})")
        # current_cost = cost of THIS run: the interpretation session's
        # run-level accumulator (write_cost resets total_*, never run_*)
        # plus the judge sessions' (§15.9).  The drivers have flushed both,
        # turn by turn.
        current_cost = task.run_cost().plus(task.judge_cost)
        await _report(f"{theory_longname}: {task.n_interpreted()} entities interpreted; "
                      f"cost ${current_cost.cost_usd:.4f}.")
        spent.update(interpreted=task.n_interpreted(), enrolled=task.enrolled(),
                     model=task.model, interpretation=task.run_cost()._asdict(),
                     judge=task.judge_cost._asdict())

        results = list(task.results)     # 1:1 with `entries`; the store was written by the gates
    # Read, not written back: a run that asked no LLM leaves the status's model and
    # driver as they are.
    cumulative_cost = CostSummary(*AgentTask.historical_cost(theory_key))

    # The statement refresh (§5.3.2), on every live path -- a theory with no
    # seed included.  The scan's not-enrolled list is the right one: every
    # entry that left _NOT_ENROLLED was written by its gate with `expr =
    # _statement(e, rec)` and put back into rec_cache, and `_statement` over
    # that written record returns the same string, so the guard is a no-op.
    _refresh_statements(entries, rec_cache, not_enrolled)
    if migration is not None:
        migration.log.event("theory_end", theory=theory_longname,
                            seconds=round(time.monotonic() - started, 3),
                            seeds=len(seeds), line=line, **spent)
    return InterpretationResult(
        results,
        pretty_prints,
        current_cost,
        cumulative_cost,
    )


# --- RPC shims ---

_MISMATCHED_HALVES = (
    " the Isabelle/ML and Python halves are from different releases."
    " Install matching versions (the conda package ships both"
    " together; PyPI ships the Python half alone).")


def _payload_of_wire(arg: Any) -> dict[str, Any]:
    """The argument of Semantic_Store.interpret_file / its dry-run twin (one
    `pack_arg` on the ML side, so one decoder here), as `interpret_file`'s keyword
    arguments."""
    from .migration import migration_context
    if len(arg) != 8:
        raise RuntimeError(
            f"interpret_file payload has {len(arg)} components, expected 8:"
            + _MISMATCHED_HALVES)
    (file_path, theory_longname, theory_key, driver, handle, raw_entries,
     theory_finished, declared_for_others) = arg
    return dict(
        file_path=file_path, theory_longname=theory_longname, theory_key=bytes(theory_key),
        driver=driver, migration=migration_context(handle),
        entries=_entries_of_wire(raw_entries), theory_finished=theory_finished,
        declared_for_others={bytes(uk): normalize_interpretation(text)
                             for uk, text in declared_for_others})


@contextlib.contextmanager
def _failure_logged(migration: 'MigrationContext | None',
                    theory: str) -> Generator[None, None, None]:
    """A theory whose `interpret_file` raises -- an interrupt included -- ends
    its events with a `theory_end` that names the exception (migration plan
    §3.12)."""
    try:
        yield
    except BaseException as exc:
        if migration is not None:
            migration.log.event("theory_end", theory=theory,
                                error=f"{type(exc).__name__}: {exc}")
        raise


def _entries_of_wire(raw_entries: Any) -> list[Entry]:
    from Isabelle_RPC_Host.universal_key import THM_RULE_KINDS
    for e in raw_entries:
        if len(e) != 12:
            raise RuntimeError(
                f"interpret_file wire entry has {len(e)} components, expected 12:"
                + _MISMATCHED_HALVES)
    return [
        Entry(
            kind=kind,
            name=pretty_unicode(name),
            prop_str=pretty_unicode(prop),
            # The file is a filesystem path, NOT Isabelle source text: it does
            # not go through pretty_unicode, which would rewrite a literal
            # \<...> inside a path into a Unicode character.
            position=(tuple(position) if position is not None else None),
            universal_key=bytes(uk),
            prompt_extra=pretty_unicode(hint),
            locale_provenance=(Provenance(
                template_uk=bytes(prov[0]) if prov[0] is not None else None,
                locale_uk=bytes(prov[1]) if prov[1] is not None else None,
                qualifier=prov[2],
            ) if prov is not None else None),
            theory_constituents=(
                [(n, bytes(h)) for n, h in consts]
                if EntityKind(kind) in THM_RULE_KINDS else None),
            # like `name` where present, guarded like `position` when nil: the
            # field is nil on every non-member entry and pretty_unicode(None)
            # raises.  Where present it MUST go through, or ML-written and
            # pass-written records would hold two spellings of one collection
            # (collections with symbols in their names do occur).
            from_collection=(pretty_unicode(from_coll)
                            if from_coll is not None else None),
            semantic_digest=bytes(digest) if digest is not None else None,
            deps=[bytes(u) for u in deps],
            declared_interpretation=(normalize_interpretation(declared)
                                     if declared is not None else None),
        )
        for kind, name, prop, position, uk, hint, prov, consts, from_coll,
            digest, deps, declared
        in raw_entries
    ]


@isabelle_remote_procedure("Semantic_Store.interpret_file")
async def _interpret_file(arg: Any, connection: Connection) -> InterpretationResult:
    payload = _payload_of_wire(arg)
    with _failure_logged(payload["migration"], payload["theory_longname"]):
        result = await interpret_file(connection, **payload)
    assert isinstance(result, InterpretationResult)  # not a dry run
    return result


@isabelle_remote_procedure("Semantic_Store.check_embedding_service")
async def _check_embedding_service(arg: Any, connection: Connection) -> None:
    """The startup check of a cone run (plan §5.6), once, before any theory
    starts: resolve the embedding configuration under the caller's context
    (its `Config.lookup` callback; D5) and construct the provider, which is
    where the model's dimension is looked up -- then discard it.  A failure
    means the run's prefilter is off (D2) and the user is told once, text §12
    #4; the resolution's own warning stays silent (D16) so the setup hint
    appears exactly once per run.  Network reachability is not tested here:
    it is only known at the first embedding call (§5.4 step 2)."""
    try:
        driver, base_url, model, api_key = await _resolve_embedding_config(
            connection, warn=False)
        make_embedding_provider(driver, base_url, model, api_key)
    except Exception as exc:
        _log.warning("startup check: the embedding service is not configured; "
                     "the prefilter is off for this run", exc_info=True)
        current_run_state().prefilter_disabled = True
        await _report("The embedding service is not configured: "
                      f"{str(exc) or type(exc).__name__}", warn=True)


@isabelle_remote_procedure("Semantic_Store.interpret_file_dry_run")
async def _interpret_file_dry_run(arg: Any, connection: Connection) -> tuple[int, int]:
    """Mode 4 (CHECK_OUTDATE_PLAN.md §8): count, over the same wire payload an
    ordinary run sends, the entries that are changed or uncached (the seed
    set, plan §5.2), and the entities of other theories that this theory's
    declarations would write.  The driver field arrives as "" and is never
    read -- nothing runs on this path."""
    payload = _payload_of_wire(arg)
    with _failure_logged(payload["migration"], payload["theory_longname"]):
        counts = await interpret_file(connection, **payload, dry_run=True)
    assert not isinstance(counts, InterpretationResult)  # the dry-run branch returns them
    return counts

