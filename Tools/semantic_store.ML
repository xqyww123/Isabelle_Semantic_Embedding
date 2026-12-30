signature SEMANTIC_STORE = sig
  type semantics = string (*in English*)
  type usage = {input: int, cache_write: int, cache_read: int, output: int, cost: real}
  val zero_usage : usage
  val add_usage : usage * usage -> usage

  (* Domain for semantic search: which entities to search over. *)
  datatype search_domain =
      ContextAll
        (* All entities of the requested kinds in the current context.
           Pattern filtering is applied by Python via ML callbacks. *)
    | ContextExtended of (Universal_Key.universal_key * string) list
        (* Like ContextAll, plus additional (key, name) pairs
           (e.g. local contextual theorems from a proof state). *)
    | Restricted of Universal_Key.universal_key list
        (* Search only within the given keys; no callback-based filtering. *)

  (* Look up the English semantic interpretation of an entity.
     If with_pretty is true, prepends the pretty-printed formal signature. *)
  val query_semantics : Context.generic -> Universal_Key.entity -> bool -> semantics option

  (* Interpret all uninterpreted ancestor theories of the current context's
     theory.  Calls Python via RPC to generate plain-English translations using a
     Claude agent. *)
  (* Concurrency width is the session's own -o threads=N (Multithreading.max_threads). *)
  val interpret : bool -> Context.generic -> unit
  (* The context is where the run reads `Semantic_Embedding.interpretation_driver`;
     it is read once, here, and carried down to every cone node as data.  Pass the
     context the USER declared it in; the roots are theories.  The two flags are
     `force` and `migrate`, the migration switch of `collect --migrate-on-hash-change`
     (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1); every other entry point
     passes false. *)
  val interpret_with_parallel : Context.generic -> bool -> bool -> theory list -> unit option
  (* The interpretation lock (SEMANTIC_CHANGE_GATE_PLAN.md §8): run `body` as the one
     live interpretation run on this database, or return NONE at once if another run
     holds the lock (D8: try once, never wait).  interpret_with_parallel is wrapped in
     it; exposed so a test can hold the lock. *)
  val with_interpretation_lock : (unit -> 'a) -> 'a option
  (* Text §12 #2, raised by run_semantic_interpretation and by `interpret` when the
     lock is busy. *)
  val lock_busy_error : string
  (* The callbacks a live interpret_file RPC carries: `interpret_file_callbacks config_cb
     context` -- the run's one Config.lookup callback (built by interpret_with_parallel
     from the context the driver was read from, so the prefilter's embedding model is the
     one the user declared, never the cone node's default), Semantic_Store.declaring_commands
     of the node being interpreted (show_defs resolves definitions through it) and
     pide_state.command_at_position with that node's context (the definition and hover
     tools cut its file with it); the list holds no entity enumeration callback.  Exposed
     so a test can assert what is on the list. *)
  val interpret_file_callbacks : Remote_Procedure_Calling.callback' -> Context.generic ->
        Remote_Procedure_Calling.callback' list

  (* The two pieces interpret_with_parallel is built from, exposed so a test can drive the
     scheduler with a cheap body -- no network, no LLM spend. `schedule_dag label body cone`
     forks one Future per cone node under Isabelle's DAG scheduler and returns the bodies'
     results in topological order. *)
  val collect_cone : theory list -> theory list
  val schedule_dag : string -> (theory -> unit -> 'a) -> theory list -> 'a list

  (* Mode 4 / dry run (CHECK_OUTDATE_PLAN.md §8): the system's ONE workload-metering
     implementation.  Level 1 filters the ancestor cone of `roots` down to the theories
     still needing interpretation (one `Semantic_Store.is_interpreted` RPC per cone
     node); level 2 enumerates each one's entities and has Python count its seed set.
     Returns (long names of the due theories, the entity count, the count of texts for
     other theories' entities).  The first count is the sum of the cone's seed sets
     (see dry_run_payload) against the store as it stands before the run; the live
     run can send more (CHANGED verdicts enrol dependents) or fewer (an ancestor
     theory's UNCHANGED verdict walls off a dependent counted here, and a seed whose
     text is declared goes to no interpretation session); exact at zero
     (SEMANTIC_CHANGE_GATE_PLAN.md §5.2).  The second is the work a live run has with
     the texts these theories declare, or no longer declare, for entities of other
     theories; it asks no LLM (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.7), so
     with the first count 0 a caller runs it without asking.  Counts only: no
     LLM call, no cost written, and no theory marked interpreted -- the same theories
     stay due until a live run completes (write-back discipline 3).  The flags are
     `force` and `migrate`, as for interpret_with_parallel. *)
  val dry_run : bool -> bool -> theory list -> string list * int * int
  (* Level 2 alone, one theory, no level-1 due-filter, the first count -- exposed for
     sizing measurements (archive/plans/INFRA_FILTER_REWORK_PLAN.md step 4). *)
  val dry_run' : Context.generic -> int

  (* How the record we are about to write names its entity, of any kind
     (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2).  Distinct from
     Context_Callbacks.entry_name, which answers a different question over a
     different population: "how is this CACHED THEOREM entry called in the
     context being queried" -- theorems only, and its member case carries no
     index because the live path recomputes it from the collection's current
     content (resolve_name).  This one carries the sweep's snapshot index.
     Neither is a duplicate of the other. *)
  datatype entity_name =
      Declared of string        (* adopted verbatim from the producer -- never invented by this
                                   enumeration; a fact name may carry a Thm_Name.print selection
                                   index, e.g. "Foo.bar(2)" *)
    | Member   of string * int  (* invented: the collection's full name, 1-based sweep index *)
  val space_name : entity_name -> string

  (* The enumerate half of the pipeline (CHECK_OUTDATE_PLAN.md §8's two-piece
     split), shared verbatim by the live path, the dry run and the backfill.
     `entries` is the wire entry: kind, name, proposition, ENTITY POSITION,
     universal key, prompt hint, locale provenance, constituents,
     from_collection (the full name of the dynamic collection the name was
     invented from, NONE for a name adopted from the producer --
     archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2), semantic digest, dependency
     edges, declared interpretation (NONE unless the theory declares one).
     `theory_finished` says that the theory value holds the whole theory, and
     `declared_for_others` the texts it declares for entities of other theories
     (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.2).
     `tie_break_degraded` says the source-order offsets behind
     the theorem dedup are not real, so the surviving occurrence -- and hence its
     position -- may be the wrong one (§8.6).  The argument is the handle of the
     run's migration context, NONE when the migration switch is off; with a handle,
     a persistent theory's entries get their digest and deps as a WIP theory's do,
     and `migration` carries the handle (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md
     §3.1-3.2).  Exposed for tests. *)
  type wire_entry =
    Universal_Key.entity * string * string * Entity_Position.entity_position option
    * Universal_Key.universal_key * string
    * (Universal_Key.universal_key option * Universal_Key.universal_key option * string) option
    * Universal_Key.constituent list * string option
    * Word8Vector.vector option * Word8Vector.vector list * string option
  type payload =
    {file_path: string, theory_longname: string, theory_key: Universal_Key.universal_key,
     migration: int option, entries: wire_entry list, theory_finished: bool,
     declared_for_others: (Universal_Key.universal_key * string) list,
     position_report: Entity_Position.report, tie_break_degraded: bool}
  val enumerate_entries : int option -> Context.generic -> payload

  (* The position backfill (archive/plans/ENTITY_POSITION_PLAN.md §8): give the records already
     collected from the AFP their entity positions, with no LLM involved.  Route A
     -- the universal keys are RECOMPUTED by re-running the enumeration above,
     which is what makes the backfill agree with collection on which occurrence of
     a duplicated proposition wins.  No bookkeeping: an interrupted sweep is
     resumed by running it again (plan L9). *)
  type backfill_report =
    {theories: int,        (* theories whose positions were written *)
     skipped: int,         (* not persistent -- a WIP theory has nothing to backfill *)
     refused: int,         (* the source-order tie-break was degraded (§8.6) *)
     hit_shortfall: int,   (* `finished` theories where NOT ONE entity had a record (§8.5) *)
     enumerated: int, hit: int, missing: int,
     no_position: int, unreadable: int, line_mismatch: int}
  (* Raises when any stop condition fires: a refused theory, a position whose derived
     line disagrees with Isabelle's, or a finished theory with no hits at all (§8.5).
     Nothing is marked anywhere (L9), so a later run simply covers everything again;
     the write is idempotent. *)
  val backfill_cone : theory list -> backfill_report
  val string_of_backfill_report : backfill_report -> string

  (* Embed every interpreted record of the user's own database (not those that only the
     prebuilt one holds) that has no vector in the store of the connection's configured
     embedding model (config option > Isabelle env > host env > default;
     _resolve_embedding_config in semantics.py).  Progress is reported Python-side via
     writeln.  The context serves the per-command Config.lookup callback. *)
  val embed_all_missing : Context.generic -> unit

  (* Remove all LMDB entries whose theory hashes are non-persistent
     (i.e., from non-loaded theories). Returns the number of entries deleted. *)
  val clean_wip : unit -> int

  (* Create a callback that Python can invoke to interpret theories by name
     (short or long).  Argument (context, names, force, dry_run, include_context);
     include_context adds the background theory of the caller's context to the
     roots;
     dry_run = true runs `dry_run` above on those roots and returns its report
     (theory long names, the two counts), dry_run = false interprets
     (via interpret_with_parallel) and returns ([], ~1, ~1) -- a live run reports
     no numbers, dry run being the one workload metering. *)
  val make_interpret_theory_callback : Context_Callbacks.context_unpacker -> Remote_Procedure_Calling.callback'

  (* Config option: when true, Semantic_Vector_Store._auto_embed will
     automatically trigger semantic interpretation for missing theories. *)
  val auto_interpret_for_embedding : bool Config.T

  (* Config option: embedding driver class name used by Semantic_Vector_Store.
     Empty string means use the environment variable EMBEDDING_DRIVER
     (default OpenAI_Embedding_Provider). *)
  val embedding_driver : string Config.T

  (* Config option: embedding endpoint base_url used by Semantic_Vector_Store.
     Empty string means use the environment variable EMBEDDING_BASE_URL
     (default the Fireworks OpenAI-compatible endpoint). *)
  val embedding_base_url : string Config.T

  (* Config option: canonical embedding model name (HuggingFace name) used by
     Semantic_Vector_Store. Empty string means use the environment variable
     EMBEDDING_MODEL (default Qwen/Qwen3-Embedding-8B). *)
  val embedding_model : string Config.T

  (* Config option: canonical name of the model that reranks search results.
     Empty string means use the environment variable RERANKER_MODEL (default none:
     no reranking). *)
  val reranker_model : string Config.T

  (* Config option: base_url of the reranker's endpoint.
     Empty string means use the environment variable RERANKER_BASE_URL
     (default the Fireworks endpoint). *)
  val reranker_base_url : string Config.T

  (* Config option: agent backend + model for semantic interpretation, as one
     "<Driver>[.<model>]" string (e.g. "Codex.gpt-5.5").  Empty string means use
     the environment variable INTERPRETATION_DRIVER (default ClaudeCode).
     Read ONCE per run by interpret_with_parallel -- see its comment. *)
  val interpretation_driver : string Config.T

  (* Config option: echo Semantic_Store's OPT-IN INTERNAL DIAGNOSTICS to the output
     panel -- the Thm_Cache delta timings, and (looked up over RPC) the Python embed
     machinery's per-batch tracing during embed_all_missing's completion run.
     Off by default; `declare [[Semantic_Store_verbose]]`.
     It does NOT gate interpretation progress or per-theory token usage: those are
     reported unconditionally via writeln, so that a run cannot fail silently. *)
  val Semantic_Store_verbose : bool Config.T

  (* Search k nearest entities by semantic similarity to a query string.
     Returns ((score, entity) list, warnings). Warnings include notices about
     undeclared free variables in term patterns. *)
  val query_knn : Context.generic ->
    {query_text: semantics, k: int, kinds: Universal_Key.entity_kind list,
     domain: search_domain,
     term_patterns: string list, type_patterns: string list,
     theories_include: string list, name_contains: string list,
     target_type: string} ->
    (real * Universal_Key.entity) list * string list


  (* Build interpretation entries from (entity, name, pos, uk) tuples:
     (entity, name, expr, line, uk, prompt_hint, provenance, constituents,
     from_collection).
     prompt_hint carries agent-only context (named_theorems members, or the
     provenance of facts generated by locale interpretations); the trailing
     provenance field (template_uk, locale_uk, qualifier) is carried into the
     stored record.  constituents is the sorted (theory long name, theory
     hash) list of the constituent theories of theorem/rule entities (whose
     theory-key component is the XOR of those hashes), [] for all other
     kinds; it is stored in the record for deletion/migration by theory.
     Exposed for tests. *)
  (* Pull the human-readable part out of a Python failure message, when Python
     marked it as already actionable (USER_ERROR_MARKER).  NONE means "unclassified,
     keep the traceback".  Exposed for tests. *)
  val extract_user_error : string -> string option

  (* NOTE for external callers: a Theorem_Collection entity is bypassed by
     locale-instance detection BY CONSTRUCTOR (the entity), and a member by its
     entity_name constructor -- not by any fact-space query on the name. *)
  val build_entries : Context.generic ->
    (Universal_Key.entity * entity_name * Position.T * Universal_Key.universal_key) list ->
    (Universal_Key.entity * string * string * Entity_Position.entity_position option
     * Universal_Key.universal_key * string
     * (Universal_Key.universal_key option * Universal_Key.universal_key option * string) option
     * Universal_Key.constituent list * string option) list * Entity_Position.report

  (* The declaring command (PIDE_State.declaring_command_at_position) of each (kind, name),
     resolved and cut in the one context given: SOME (source without a trailing `begin`,
     file as a Python receiver opens it, start symbol offset), NONE when the name does not
     resolve or no command is found.  Each item on its own: one that raises gives NONE and
     does not end the others.  A name resolves only through an entry of the context's
     theory or an ancestor, so its file is one the context's tiers hold, and an entity of a
     PIDE node (a command-id position) is found too. *)
  val declaring_commands : Context.generic -> (Universal_Key.entity_kind * string) list ->
    (string * string * int) option list
  (* declaring_commands as the callback "Semantic_Store.declaring_commands", wire
     (ctxt, [(kind, name)]), each reply item an optional (source, file, start) *)
  val make_declaring_commands_callback :
    Context_Callbacks.context_unpacker -> Remote_Procedure_Calling.callback'

  (* LINK_LAYER_PLAN.md §8 step 5 (A1): the finder's links of the context; when the finder
     fails, no links and a warning naming the failure, and an event-log record when it is
     a resource exhaustion (D69).  A proper interrupt (a cancellation, a timeout)
     propagates. *)
  val degrade_links : (Proof.context -> 'a list) -> Proof.context -> 'a list
  (* LINK_LAYER_PLAN.md §4.2: the callback "Semantic_Store.links" (argument unit)
     returning the context's (local key, link) list, computed on its first call through
     degrade_links and kept for the lifetime of the retrieval closure that holds it *)
  val make_links_callback : Proof.context -> Remote_Procedure_Calling.callback'

  (* The retrieval closure: the eleven entity enumeration callbacks, with infra
     filters and theorem cache baked in, plus "Semantic_Store.links" and
     "Semantic_Store.declaring_commands" (the definitions of what was retrieved).  The
     predicate keeps proof methods by name, on top of the infra filter.  Build
     them once per call_command: each callback owns the catalog of that request.
     In a query context other than the build-time one, the theorem-like callbacks'
     LIVE pass (the facts the build-time snapshot lacks and, in a rule callback, the
     whole classical / Induct net) and every name of the name-space callbacks are
     judged by that context's own infra filter, built on its first query and kept
     until a query on another such context; the CACHED pass keeps the build-time
     verdicts (INFRA_FILTER_CLASS_VARIANT_PLAN.md §4.9). *)
  val make_entity_callbacks : Context.generic -> (string -> bool) ->
    Context_Callbacks.context_unpacker -> Remote_Procedure_Calling.callback' list
  (* how many infra filters the retrieval closures have built for a query context,
     process-wide (the tests' counter) *)
  val query_filter_builds : unit -> int

  val strip_trailing_begin : string -> string
end

structure Semantic_Store : SEMANTIC_STORE = struct

type semantics = string (*in English*)

datatype search_domain =
    ContextAll
  | ContextExtended of (Universal_Key.universal_key * string) list
  | Restricted of Universal_Key.universal_key list

type usage = {input: int, cache_write: int, cache_read: int, output: int, cost: real}
val zero_usage : usage = {input=0, cache_write=0, cache_read=0, output=0, cost=0.0}
fun add_usage (a : usage, b : usage) : usage =
  {input = #input a + #input b, cache_write = #cache_write a + #cache_write b,
   cache_read = #cache_read a + #cache_read b, output = #output a + #output b,
   cost = #cost a + #cost b}
fun fmt_usage ({input, cache_write, cache_read, output, cost} : usage) =
  String.concat [
    "input=", Int.toString input,
    " cache_write=", Int.toString cache_write,
    " cache_read=", Int.toString cache_read,
    " output=", Int.toString output,
    " cost=$", Real.fmt (StringCvt.FIX (SOME 4)) cost]

(* Default FALSE: interpreting a theory cone is a long, paid LLM run, so it must be an
   explicit act, not something a query silently triggers.  When it is off and entities
   are missing, _auto_embed says which theories are unusable and points at
   `run_semantic_interpretation`. *)
(* Default TRUE since CHECK_OUTDATE_PLAN §8/§12 landed: the two preconditions
   for the flip -- the flat-path removal (cone-only interpretation) and the
   policy shell with its confirmation (update_interpretations,
   quoting the dry run's entity count before any large LLM spend) -- are both
   in place, so an enabled gate can no longer silently ignite an unbounded
   sweep from a query. *)
val auto_interpret_for_embedding = Attrib.setup_config_bool
  \<^binding>\<open>auto_interpret_for_embedding\<close> (K true)
val _ = Config.register_rpc_option "auto_interpret_for_embedding"
          (Config.bool_value auto_interpret_for_embedding)

val embedding_driver = Attrib.setup_config_string
  \<^binding>\<open>embedding_driver\<close> (K "")
val _ = Config.register_rpc_option
          \<^unchecked_name>\<open>Semantic_Embedding.embedding_driver\<close>
          (Config.string_value embedding_driver)

val embedding_base_url = Attrib.setup_config_string
  \<^binding>\<open>embedding_base_url\<close> (K "")
val _ = Config.register_rpc_option
          \<^unchecked_name>\<open>Semantic_Embedding.embedding_base_url\<close>
          (Config.string_value embedding_base_url)

val embedding_model = Attrib.setup_config_string
  \<^binding>\<open>embedding_model\<close> (K "")
val _ = Config.register_rpc_option
          \<^unchecked_name>\<open>Semantic_Embedding.embedding_model\<close>
          (Config.string_value embedding_model)

val reranker_model = Attrib.setup_config_string
  \<^binding>\<open>reranker_model\<close> (K "")
val _ = Config.register_rpc_option
          \<^unchecked_name>\<open>Semantic_Embedding.reranker_model\<close>
          (Config.string_value reranker_model)

val reranker_base_url = Attrib.setup_config_string
  \<^binding>\<open>reranker_base_url\<close> (K "")
val _ = Config.register_rpc_option
          \<^unchecked_name>\<open>Semantic_Embedding.reranker_base_url\<close>
          (Config.string_value reranker_base_url)

(* Agent backend + model for semantic interpretation, as one "<Driver>[.<model>]"
   string (e.g. "Codex.gpt-5.5"); the model part is optional and defaults to that
   driver's own.  Empty means "not set here": Python then falls through to
   INTERPRETATION_DRIVER and finally to ClaudeCode.

   Deliberately NOT registered as an RPC option, unlike every other option above.
   Python must never look this up per cone node: `declare [[...]]` flows only
   parent->child through the theory graph, and interpret_cone rebuilds a context
   from EACH node's own theory, so a lookup would land on ancestors like HOL.List,
   read the "" default, and silently run the whole cone on the default driver --
   with the theory record faithfully recording that default.  It is read ONCE, at
   the interpret_with_parallel entry, where the caller's context is still in hand. *)
val interpretation_driver = Attrib.setup_config_string
  \<^binding>\<open>interpretation_driver\<close> (K "")

(* Whether Semantic_Store echoes its opt-in internal diagnostics to the output panel.
   false (default) — quiet, which is what callers embedding this in a larger run
   (notably the `aoa` method) want; enable with `declare [[Semantic_Store_verbose]]`
   when diagnosing the store itself.
   SCOPE: two consumers sit behind this flag — the Thm_Cache delta timing `vtracing`
   below, and (looked up over RPC, hence the registration) the Python embed
   machinery's per-batch tracing during embed_all_missing's completion run
   (complete_vector_store in semantics.py; off = those lines are suppressed so a
   whole-DB run cannot overflow editor_tracing_messages).  Run-level
   interpretation progress, the per-theory token/cost line and the closing summary
   are unconditional `writeln` — a run that spends money must say so whether or not
   anyone opted into diagnostics. *)
val Semantic_Store_verbose = Attrib.setup_config_bool
  \<^binding>\<open>Semantic_Store_verbose\<close> (K false)
val _ = Config.register_rpc_option "Semantic_Store_verbose"
          (Config.bool_value Semantic_Store_verbose)

fun vtracing_global thy msg =
  if Config.get_global thy Semantic_Store_verbose then tracing msg else ()

structure Thm_Dedup = Hash_Table(struct
  type key = Universal_Key.universal_key
  val hash = Universal_Key.hasher
  val eq = op = : Universal_Key.universal_key * Universal_Key.universal_key -> bool
end)

(* --- Python RPC wrappers --- *)

local open MessagePackBinIO.Pack MessagePackBinIO.Unpack in

fun query_semantics_by_key (key : Universal_Key.universal_key)
    (with_pretty : bool) : string option =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Store.query\<close>,
     arg_schema = packPair (packBytes, packBool),
     ret_schema = unpackOption unpackString,
     callback = [], timeout = NONE}
    (key, with_pretty)

fun query_semantics (context : Context.generic) (entity : Universal_Key.entity)
    (with_pretty : bool) : string option =
  query_semantics_by_key (Universal_Key.key_of NONE context entity) with_pretty

(* The (process id, theory serial) pair rides both calls (CHECK_OUTDATE_PLAN.md
   §3.4): for a WIP theory it IS the skip criterion Python stores and compares
   -- `finished` does not exist on WIP status records -- while for a persistent
   theory Python ignores it and keeps the `finished` flag.  Value-passing
   discipline: the serial is read off the very theory value the caller holds
   (the one the pipeline scanned), never re-resolved by name or context. *)
fun is_interpreted' (key : Universal_Key.universal_key, pid : string, serial : int) : bool =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Store.is_interpreted\<close>,
     arg_schema = packTuple3 (packBytes, packString, packInt), ret_schema = unpackBool,
     callback = [], timeout = NONE}
    (key, pid, serial)

fun mark_interpreted' (key : Universal_Key.universal_key, pid : string, serial : int) : unit =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Store.mark_interpreted\<close>,
     arg_schema = packTuple3 (packBytes, packString, packInt), ret_schema = unpackUnit,
     callback = [], timeout = NONE}
    (key, pid, serial)

fun is_interpreted (thy : theory) : bool =
  is_interpreted' (Universal_Key.key_of_theory' thy,
                   Theory_Hash.process_id (), Context.theory_identifier thy)

fun mark_interpreted (thy : theory) : unit =
  mark_interpreted' (Universal_Key.key_of_theory' thy,
                     Theory_Hash.process_id (), Context.theory_identifier thy)

fun clean_wip () : int =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Store.clean_wip\<close>,
     arg_schema = packUnit, ret_schema = unpackInt,
     callback = [], timeout = NONE}
    ()

end (*local RPC wrappers*)

(* The theories that are never interpreted and never enter the retrieval candidate
   pool: Isabelle's meta-logic kernel plus the code generator's own machinery.
   The callback below makes this list the single authority -- Python used to hold
   a base-name-compared copy of it (D3's mistake in the other language); ids and
   names are both derived from `base_theories`, so they cannot drift
   (archive/plans/INFRA_FILTER_REWORK_PLAN.md D11, D19). *)
val base_theories =
      [@{theory Code_Generator}, @{theory Pure}, @{theory Code_Evaluation},
       @{theory Typerep}]
val base_theory_ids = map Context.theory_identifier base_theories
val base_theory_names = map Context.theory_long_name base_theories

val _ = Theory.setup (Context.theory_map (
  Remote_Procedure_Calling.register_global_callback {
    name = \<^unchecked_name>\<open>Semantic_Store.excluded_theory_names\<close>,
    on_interrupt = Remote_Procedure_Calling.Reraise,
    arg_schema = MessagePackBinIO.Unpack.unpackUnit,
    ret_schema = MessagePackBinIO.Pack.packList MessagePackBinIO.Pack.packString,
    function = fn () => base_theory_names,
    timeout = NONE
  }))

(* --- RPC protocol --- *)

type wire_entry =
  Universal_Key.entity * string * string * Entity_Position.entity_position option
  * Universal_Key.universal_key * string
  * (Universal_Key.universal_key option * Universal_Key.universal_key option * string) option
  * Universal_Key.constituent list * string option
  * Word8Vector.vector option * Word8Vector.vector list * string option

(* The argument of interpret_file and interpret_file_dry_run. *)
type interpret_file_arg =
  {file_path: string, theory_longname: string, theory_key: Universal_Key.universal_key,
   driver: string, migration: int option, entries: wire_entry list, theory_finished: bool,
   declared_for_others: (Universal_Key.universal_key * string) list}

local
  open MessagePackBinIO.Pack MessagePackBinIO.Unpack

  val pack_entry_kind = Universal_Key.pack_entity_kind

  val pack_arg =
    fn {file_path, theory_longname, theory_key, driver, migration, entries, theory_finished,
        declared_for_others} : interpret_file_arg =>
    packTuple8
      (packString, packString, packBytes, packString,
       (* The handle of the run's migration context
          (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1): NONE unless the switch
          is on and the theory is persistent. *)
       packOption packInt,
       (* Fields 10 and 11 are the incremental-invalidation payload
          (CHECK_OUTDATE_PLAN.md §3.2, step 9): the entity's semantic digest
          (NONE for theorem-alike entities and wherever the digest step did not run:
          a persistent theory with the migration switch off) and its dependency
          edges as the targets' CURRENT universal keys ([] likewise). *)
       (* Field 4 is the entity position (portable symbolic file path, line, byte
          column), NONE when there is none -- archive/plans/ENTITY_POSITION_PLAN.md §6.  It used
          to be the bare line, and the wire is not backward compatible: an ML build
          and a Python package on opposite sides of this change cannot talk. *)
       (* Field 9 (after the constituents, BEFORE the incremental pair) is
          from_collection: the full name of the dynamic collection the entry's
          name was invented from, nil for a name adopted from the producer
          (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2). *)
       (* Field 12, the last, is the interpretation the theory declares for the entity;
          after the entries come whether the theory is finished and the texts it declares
          for other theories' entities, by their universal keys
          (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §5.2). *)
       packList (packTuple12 (pack_entry_kind, packString, packString,
                              packOption (packTuple3 (packString, packInt, packInt)),
                              packBytes, packString,
                              packOption (packTuple3 (packOption packBytes, packOption packBytes, packString)),
                              packList (packPair (packString, packBytes)),
                              packOption packString,
                              packOption packBytes, packList packBytes,
                              packOption packString)),
       packBool, packList (packPair (packBytes, packString)))
      (file_path, theory_longname, theory_key, driver, migration, entries, theory_finished,
       declared_for_others)

  fun unpackUsage src =
    let val ((i, cw, cr, o_, c), src') = unpackTuple5 (unpackInt, unpackInt, unpackInt, unpackInt, unpackReal) src
    in ({input = i, cache_write = cw, cache_read = cr, output = o_, cost = c} : usage, src') end
in

val check_theorem_name_in_file_cmd :
    (string * string list, (int * int) list) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.check_theorem_name_in_file\<close>,
  arg_schema = packPair (packString, packList packString),
  ret_schema = unpackList (unpackPair (unpackInt, unpackInt)),
  callback = [],
  timeout = NONE
}

fun make_interpret_file_cmd callbacks :
    (interpret_file_arg, semantics option list * string list * usage * usage)
    Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.interpret_file\<close>,
  arg_schema = pack_arg,
  ret_schema = unpackTuple4 (unpackList (unpackOption unpackString),
                             unpackList unpackString,
                             unpackUsage, unpackUsage),
  callback = callbacks,
  timeout = NONE
}

(* Mode 4 / dry run: same payload as interpret_file (one wire format, one Python-side
   parser -- the dry scan sees exactly the entities a live run's scan sees), but
   Python stops after the scan and returns the size of its seed set and the number of
   texts for other theories' entities a live run would write or take away (see the
   signature comment of `dry_run`).  The driver field is unread on this path (no LLM
   runs) and is sent as "".  No callbacks: the dry path never invokes the
   interpretation agent's tools. *)
val interpret_file_dry_run_cmd :
    (interpret_file_arg, int * int) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.interpret_file_dry_run\<close>,
  arg_schema = pack_arg,
  ret_schema = unpackPair (unpackInt, unpackInt),
  callback = [],
  timeout = NONE
}

(* The position backfill (archive/plans/ENTITY_POSITION_PLAN.md §8.3).  Python writes each uk's
   position onto the record it already has, in ONE write transaction per theory, and
   touches no theory-status record at all (L9).  Returns (hit, missing): records
   updated, and enumerated keys with no record (legitimate -- never interpreted).

   The theory long name rides along purely so a Python-side failure can say which
   theory it was working on; the ML-side counters stay here, where the per-theory
   report is assembled.  The theory KEY is deliberately not sent: with L9 nothing
   Python-side selects a theory any more, and a parameter no code consults invites
   the next reader to build on it. *)
val backfill_positions_cmd :
    ({theory_longname: string,
      entries: (Universal_Key.universal_key * Entity_Position.entity_position option) list},
     int * int) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.backfill_positions\<close>,
  arg_schema =
    (fn {theory_longname, entries} =>
      packPair (packString,
                packList (packPair (packBytes,
                  packOption (packTuple3 (packString, packInt, packInt)))))
        (theory_longname, entries)),
  ret_schema = unpackPair (unpackInt, unpackInt),
  callback = [],
  timeout = NONE
}

end (*local MessagePack*)

(* --- Utilities --- *)

fun strip_trailing_begin src =
  let
    val len = size src
    fun rskip i = if i < 0 then i
      else if Char.isSpace (String.sub (src, i)) then rskip (i - 1) else i
    val last = rskip (len - 1)
  in
    if last >= 4 andalso String.substring (src, last - 4, 5) = "begin"
       andalso (last < 5 orelse String.sub (src, last - 5) = #"\n")
    then String.substring (src, 0, if last >= 5 then last - 5 else 0)
    else src
  end

(* The declaring commands at the entity `positions` in `context`
   (PIDE_State.declaring_commands_at_positions), parallel to the list: SOME (source without
   a trailing `begin`, the file in RPC form, start).  ONE absolutize round trip; an id it
   could not resolve still has no file and is masked as Position.none, which
   declaring_commands_at_positions answers NONE -- otherwise its own absolutize would send
   the id again. *)
fun declaring_commands_of_positions context positions =
  let
    val abs = PIDE_State.absolutize_id_based_pos {write_to_temp_file = false} positions
    val masked =
      map (fn pos => if is_some (Position.file_of pos) then pos else Position.none) abs
    fun file_of pos =
      the_default "" (try PIDE_State.rpc_path (the_default "" (Position.file_of pos)))
  in
    map2 (fn pos =>
        Option.map (fn (src, start, _) => (strip_trailing_begin src, file_of pos, start)))
      abs (PIDE_State.declaring_commands_at_positions context masked)
  end

fun declaring_commands context items =
  items
  |> map (fn item =>
       (case Option.join (try (Context_Callbacks.entry_of_name context) item) of
         SOME {pos, ...} => pos
       | NONE => Position.none))
  |> declaring_commands_of_positions context

(* --- Main orchestration --- *)

local
  open Universal_Key
  fun entity_kind_rank (Class _) = 0
    | entity_kind_rank (Locale _) = 1
    | entity_kind_rank (Type _) = 2
    | entity_kind_rank (Constant _) = 3
    | entity_kind_rank (Theorem_Collection _) = 4
    | entity_kind_rank (Method _) = 4
    | entity_kind_rank (Introduction_Rule _) = 5
    | entity_kind_rank (Named_Introduction_Rule _) = 5
    | entity_kind_rank (Elimination_Rule _) = 6
    | entity_kind_rank (Named_Elimination_Rule _) = 6
    | entity_kind_rank (Induction_Rule _) = 7
    | entity_kind_rank (Named_Induction_Rule _) = 7
    | entity_kind_rank (Case_Split_Rule _) = 8
    | entity_kind_rank (Named_Case_Split_Rule _) = 8
    | entity_kind_rank _ = 10
in
fun key_kind_ord (k1, k2) = int_ord (entity_kind_rank k1, entity_kind_rank k2)
end
(* §2.2 of archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md: one value answering "what is this
   entity called" -- not a name plus a separate index plus a separate flag kept
   in step by hand.  See the signature for its relationship to
   Context_Callbacks.entry_name. *)
datatype entity_name =
    Declared of string        (* adopted verbatim from the producer -- never invented by this
                                 enumeration; a fact name may carry a Thm_Name.print selection
                                 index, e.g. "Foo.bar(2)" *)
  | Member   of string * int  (* invented: the collection's full name, 1-based sweep index *)

fun space_name (Declared n)    = n
  | space_name (Member (c, _)) = c
  (* the carried name with no invented member index appended.  NOT always a
     name-space key as-is: a Declared fact name may carry a Thm_Name.print
     selection index, which fact-space consumers strip (Thm_Name.parse) before
     the lookup -- see serial_of. *)

(* Send order (CHECK_OUTDATE_PLAN.md §5): the primary key is the Name_Space
   entry SERIAL, not the source line.  Line order was falsified: a generated
   binding falls back to its command's first line (three HOL core
   counter-examples measured), and a dynamically loaded theory has no lines at
   all.  Serials are registration timestamps -- measured over 9 theories /
   10,758 in-theory dependency edges: zero genuine violations, no entity
   without a serial, no duplicate serials, monotone across load layers.
   The role is quality, not correctness: a dependency's fresh interpretation
   lands before its dependants' prompts reference it, and the recursive eff
   evaluation mostly follows back edges; eff does not depend on this order.

   The ordering runs decorated: the sort site pairs each entry with its serial
   (serial_of, defined where the spaces are in scope), sorts, and strips.  An
   entry whose serial cannot be resolved sorts LAST (they are theorem-alike
   fall-through names -- theory_structure's rule getters -- which nothing
   depends on). *)
fun entry_ord ((s1 : int option, e1), (s2, e2)) =
  (case (case (s1, s2) of
           (SOME a, SOME b) => int_ord (a, b)
         | (SOME _, NONE) => LESS
         | (NONE, SOME _) => GREATER
         | (NONE, NONE) => EQUAL) of
    EQUAL => (case key_kind_ord (#1 e1, #1 e2) of
      EQUAL => string_ord (space_name (#2 e1), space_name (#2 e2))
    | ord => ord)
  | ord => ord)

val contains_cmd
    : (Universal_Key.universal_key list, bool list) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.contains\<close>,
  arg_schema = MessagePackBinIO.Pack.packList Universal_Key.pack_universal_key,
  ret_schema = MessagePackBinIO.Unpack.unpackList MessagePackBinIO.Unpack.unpackBool,
  callback = [],
  timeout = NONE
}

(* Build (entity, name, prop_str, line, uk, prompt_hint, provenance,
   constituents, from_collection) entries
   from (entity, entity_name, pos, uk) tuples.  prompt_hint is extra context
   shown to the interpretation agent only (NOT stored as expr): the first
   members of a named_theorems collection, or the provenance of a fact
   generated by a locale interpretation.  The trailing provenance field
   (template_uk, locale_uk, qualifier; NONE for ordinary entries) is carried
   into the stored record.
   ONLY this function (build_entries) is shared by interpret' and
   interpret'.  build_entries itself renders a Member's coll(i) -- and sets
   from_collection in the same match, so the two can never disagree
   (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2); the Part C (entity_kind_int, name)
   uniqueness assert below runs on the live interpret' path. *)
fun build_entries (context : Context.generic)
    (raw : (Universal_Key.entity * entity_name * Position.T * Universal_Key.universal_key) list)
    : (Universal_Key.entity * string * string * Entity_Position.entity_position option
       * Universal_Key.universal_key * string
       * (Universal_Key.universal_key option * Universal_Key.universal_key option * string) option
       * Universal_Key.constituent list * string option) list * Entity_Position.report =
  let
    val thy = Context.theory_of context
    val ctxt = Context.cases Proof_Context.init_global I context
    val pp = Explain_Term.string_of_term ctxt
    val pp_typ = Explain_Term.string_of_typ ctxt
    (* An entry's expr when it is computed here -- a theorem-alike's statement, a
       constant's type, "" for the kinds that store none -- and NONE for the kinds
       whose expr is the source of the command that declared them: types, classes,
       locales, collections, methods.  Those sources come from ONE
       declaring_commands_of_positions call for the whole batch below (shared with
       declaring_commands); the same NONE both requests an entry's position there and
       consumes the answer. *)
    fun statement kind thm =
      SOME (pp (Thm.prop_of thm)
        handle ERROR msg =>
          (warning ("build_entries: " ^ kind ^ " pp failed: " ^ msg); raise ERROR msg))
    fun computed_expr entity =
      case entity of
        Universal_Key.Theorem thm => statement "Theorem" thm
      | Universal_Key.Introduction_Rule thm => statement "Introduction_Rule" thm
      | Universal_Key.Elimination_Rule thm => statement "Elimination_Rule" thm
      | Universal_Key.Induction_Rule thm => statement "Induction_Rule" thm
      | Universal_Key.Case_Split_Rule thm => statement "Case_Split_Rule" thm
      | Universal_Key.Constant cname =>
          SOME (pp_typ (Consts.the_constraint (Sign.consts_of thy) cname)
            handle TYPE _ => "" | ERROR _ => "")
      | Universal_Key.Type _ => NONE
      | Universal_Key.Class _ => NONE
      | Universal_Key.Locale _ => NONE
      | Universal_Key.Theorem_Collection _ => NONE
      | Universal_Key.Method _ => NONE
      | _ => SOME ""
    val computed = map (computed_expr o #1) raw
    val exprs =
      map2 (fn NONE => (fn (_, _, pos, _) => pos) | SOME _ => K Position.none) computed raw
      |> declaring_commands_of_positions context
      |> map2 (fn SOME e => K e | NONE => (fn SOME (src, _, _) => src | NONE => "")) computed
    (* Extra prompt-only context (never stored as expr).  For a theorem
       collection, show up to 10 current member propositions so the agent can
       describe the collection's purpose; members are deliberately kept out of
       expr/key. *)
    fun mk_prompt_hint (Universal_Key.Theorem_Collection nt_name, _) =
          (case \<^try>\<open>Context_Callbacks.dynamic_fact_members (Context.Proof ctxt)
                          (Proof_Context.facts_of ctxt) nt_name
                  catch exn =>
                    (warning ("build_entries: theorem-collection member fetch failed for "
                      ^ quote nt_name ^ ", member preview omitted: " ^ Runtime.exn_message exn);
                     NONE)\<close> of
             NONE => ""
           | SOME [] => ""
           | SOME thms =>
               let
                 val shown = Library.take 10 thms
                 fun line thm = "  - " ^ (pp (Thm.prop_of thm) handle ERROR _ => "?")
                 val more = if length thms > 10
                            then ["  \226\128\166 (" ^ string_of_int (length thms - 10) ^ " more)"]
                            else []
               in
                 "Current members (context only \226\128\148 do NOT list them in your answer):\n"
                 ^ cat_lines (map line shown @ more)
               end)
      | mk_prompt_hint _ = ""

    (* --- locale-interpretation provenance (theory contexts only).
       Detection and key computation are pure and expected to succeed;
       genuine errors propagate (the pipeline is crash-and-resume). --- *)
    val provss =
      (case context of
         Context.Theory thy' =>
           let
             (* members carry space_name = the bare coll name (coll(i) is rendered
                only at the record-write below), so detect's name tokens stay clean. *)
             val detected =
               Locale_Instance.detect thy' (map (fn (_, nm, _, uk) => (space_name nm, uk)) raw)
           in
             (* A dynamic collection itself and its members are not locale
                instances: bypass detection so they never carry provenance.  The
                constructors ARE the answer (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.2):
                a member is Member by construction, the collection entity is
                Theorem_Collection by construction.  No fact-space query -- a
                name-space lookup answered this structural question only until
                names collide across spaces (a locale carrying a constant x and a
                named_theorems x yields, under interpretation q, a constant q.x
                whose provenance a Facts.is_dynamic test silently dropped).  A
                §2.4-renamed member is Declared + non-collection and is detected,
                as intended.  The per-entry name is read post-dedup, so a
                surviving static entry keeps its own name and provenance. *)
             map2 (fn (entity, nm, _, _) => fn d =>
                     case nm of
                       Member _ => []
                     | Declared _ =>
                         (case entity of
                            Universal_Key.Theorem_Collection _ => []
                          | _ => d))
                  raw detected
           end
       | Context.Proof _ => map (K []) raw)

    fun template_uk_of (p : Locale_Instance.provenance) =
      Option.map (Universal_Key.key_of_theorem' NONE context) (#template_thm p)
    val prim_provenance = provss |> map (fn [] => NONE
      | p :: _ => SOME (template_uk_of p,
                        SOME (#1 (Universal_Key.key_of_locale context (#locale_name p))),
                        #qualifier p))

    (* Batch-check which template/locale interpretations exist in the store.
       The RPC host is an environmental dependency (absent in standalone /
       test invocations of build_entries), so RPC failures only degrade the
       hint to name + proposition — but never silently. *)
    (* This run's own entries: their stored interpretations are never fetched (D18,
       sem_of below); dropping them here spares the contains round trip as well. *)
    val own_uks = Bytehashtab.make_set (map #4 raw)
    val wanted_uks =
      prim_provenance |> maps (fn NONE => [] | SOME (t, l, _) => map_filter I [t, l])
      |> distinct (op =)
      |> filter_out (Bytehashtab.defined own_uks)
    val available : unit Bytehashtab.table = Bytehashtab.empty 64
    val _ =
      if null wanted_uks then ()
      else \<^try>\<open>
        let
          val flags = Remote_Procedure_Calling.call_command contains_cmd wanted_uks
          val _ =
            length flags = length wanted_uks orelse
              error (String.concat ["Semantic_Store.contains protocol error: sent ",
                string_of_int (length wanted_uks), " keys, got ",
                string_of_int (length flags), " flags"])
        in
          ListPair.appEq
            (fn (uk, true) => Bytehashtab.update available (uk, ()) | _ => ())
            (wanted_uks, flags)
        end
      catch exn =>
        warning ("build_entries: provenance availability check failed, " ^
          "hints degrade to name + proposition: " ^ Runtime.exn_message exn)\<close>
    (* Stored interpretations are free-form agent prose and may carry embedded
       newlines.  Such a newline would split a single provenance segment (head /
       Locale "..." line) across several physical lines, breaking the per-line
       collapse on the Python side (semantic_interpretation.format_entries).
       Scan first (cheap, early-exit, no allocation) and only rebuild when a
       newline is actually present — the common case is newline-free. *)
    fun single_line s =
      let
        val n = size s
        val i = Unsynchronized.ref 0
        val has_nl = Unsynchronized.ref false
      in
        while !i < n andalso not (!has_nl) do
          (if String.sub (s, !i) = #"\n" then has_nl := true else ();
           i := !i + 1);
        if !has_nl
        then String.map (fn c => if c = #"\n" then #" " else c) s
        else s
      end
    val sem_cache : string option Bytehashtab.table = Bytehashtab.empty 64
    (* D18: no stored interpretation of this run's own entries reaches the agent --
       the hint drops its Template-meaning / Locale lines for them. *)
    fun sem_of NONE = NONE
      | sem_of (SOME uk) =
          if Bytehashtab.defined own_uks uk orelse not (Bytehashtab.defined available uk)
          then NONE
          else (case Bytehashtab.lookup sem_cache uk of
                  SOME r => r
                | NONE =>
                    let
                      val r =
                        \<^try>\<open>query_semantics_by_key uk false
                          catch exn =>
                            (warning ("build_entries: stored interpretation lookup failed: " ^
                               Runtime.exn_message exn); NONE)\<close>
                        |> Option.map single_line
                      val _ = Bytehashtab.update sem_cache (uk, r)
                    in r end)

    fun mk_instance_hint [] _ = ""
      | mk_instance_hint ((p : Locale_Instance.provenance) :: others) (tuk, luk) =
          let
            val params_str = #inst_params p
              |> map (fn (n, t) =>
                   n ^ " := " ^ pp t ^ " :: " ^ pp_typ (Term.fastype_of t))
              |> commas
            val head = String.concat
              ["Generated by a locale interpretation (the command at this entry's line): ",
               "instance of locale ", quote (#locale_name p),
               if #qualifier p = "" then "" else ", qualifier " ^ quote (#qualifier p),
               if null (#inst_params p) then "" else ", instantiating " ^ params_str,
               "."]
            val tmpl_id = #template_name p ^
              (if #template_index p = 0 then ""
               else "(" ^ string_of_int (#template_index p) ^ ")")
            val tmpl_line =
              (case #template_thm p of
                 SOME th =>
                   "Template " ^ tmpl_id ^ ": " ^
                   (pp (Thm.prop_of th) handle ERROR _ => "?")
               | NONE => "Template " ^ tmpl_id)
            val tmpl_sem = sem_of tuk |> Option.map (fn s => "Template meaning: " ^ s)
            val loc_sem = sem_of luk
              |> Option.map (fn s => "Locale " ^ quote (#locale_name p) ^ ": " ^ s)
            val collapsed =
              (case others of
                 [] => NONE
               | _ => SOME ("Under this instantiation the same proposition also arises from: "
                   ^ commas (distinct (op =) (map #template_name others))))
          in
            cat_lines (map_filter I
              [SOME head, SOME tmpl_line, tmpl_sem, loc_sem, collapsed,
               SOME "(Provenance shown as context only \226\128\148 translate the fact itself.)"])
          end

    fun is_thm_entity (Universal_Key.Theorem _) = true
      | is_thm_entity (Universal_Key.Named_Theorem _) = true
      | is_thm_entity _ = false

    (* Constituent theories of theorem/rule entities (stored in the record for
       deletion/migration by theory).  Both branches read the registry populated
       when the key was built, eight lines above.  thm-carrying entities keep a
       recompute fallback because retag_thm_key deliberately does not write the
       registry (Universal_Key.ML's retag_thm_key comment); name-carrying ones
       cannot be reached that way, so for them a miss is an error. *)
    fun registry_constituents uk name =
      (case Universal_Key.constituents_of uk of
         SOME cs => cs
       | NONE => error ("build_entries: no constituents registered for " ^ name))
    fun thm_constituents uk thm =
      (case Universal_Key.constituents_of uk of
         SOME cs => cs
       | NONE => #2 (Universal_Key.thm_constituents context thm))
    fun mk_constituents (entity, uk, name) =
      case entity of
        Universal_Key.Theorem thm => thm_constituents uk thm
      | Universal_Key.Introduction_Rule thm => thm_constituents uk thm
      | Universal_Key.Elimination_Rule thm => thm_constituents uk thm
      | Universal_Key.Induction_Rule thm => thm_constituents uk thm
      | Universal_Key.Case_Split_Rule thm => thm_constituents uk thm
      | Universal_Key.Named_Theorem _ => registry_constituents uk name
      | Universal_Key.Named_Introduction_Rule _ => registry_constituents uk name
      | Universal_Key.Named_Elimination_Rule _ => registry_constituents uk name
      | Universal_Key.Named_Induction_Rule _ => registry_constituents uk name
      | Universal_Key.Named_Case_Split_Rule _ => registry_constituents uk name
      | _ => []
    (* The entity positions of the whole batch in one go: one absolutize round
       trip, one walk per source file (archive/plans/ENTITY_POSITION_PLAN.md §5.1). *)
    val (entity_positions, position_report) = Entity_Position.of_positions (map #3 raw)
  in
    (@{map 5} (fn (entity, nm, pos, uk) => fn provs => fn prov => fn entity_pos => fn expr =>
        let
          val hint =
            if is_thm_entity entity andalso not (null provs)
            then mk_instance_hint provs
                   (case prov of SOME (t, l, _) => (t, l) | NONE => (NONE, NONE))
            else mk_prompt_hint (entity, pos)
          (* The record's name and its from_collection field provably come from
             ONE match, so they can never disagree (archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md
             §2.2).  Hand-concatenation, NOT Thm_Name.print: the printer would
             produce the identical string, but routing the invented pair through
             the theorem-name printer would re-dress it as the very thing it is
             not, at the one site whose purpose is to keep the distinction.  A
             future consumer with a genuinely new need writes its own case. *)
          val (disp_name, from_coll) =
            case nm of
              Declared n    => (n, NONE)
            | Member (c, i) => (c ^ "(" ^ string_of_int i ^ ")", SOME c)
        in
          (entity, disp_name, expr,
           (* NONE = no entity position (archive/plans/ENTITY_POSITION_PLAN.md §10).  Python's
              Entry derives its line_number from this, and still speaks -1 for
              "no source line" -- its prompt guard (line_number > 0) and the old
              999999999 that slipped past it are CHECK_OUTDATE_PLAN §5's
              ride-along display fix. *)
           entity_pos, uk, hint, prov,
           mk_constituents (entity, uk, space_name nm),
           from_coll)
        end) raw provss prim_provenance entity_positions exprs,
     position_report)
  end

(* kind_is_elim also covers dest kinds, matching the old claset nets which
   contained make_elim'd dest rules; the extra (?) kinds were not in the nets. *)
fun extract_intro_rules ctx =
  let val ctxt = Context.cases Proof_Context.init_global I ctx
  in map #1 (Classical.dest_decls ctxt (fn (_, {kind, ...}) =>
       not (Bires.kind_is_elim kind) andalso not (Bires.kind_extra kind))) end

fun extract_elim_rules ctx =
  let val ctxt = Context.cases Proof_Context.init_global I ctx
  in map #1 (Classical.dest_decls ctxt (fn (_, {kind, ...}) =>
       Bires.kind_is_elim kind andalso not (Bires.kind_extra kind))) end

(* Source-1 (Induct.dest_rules net) providers for the induction / case-split rule
   callbacks.  The former Source-2 fact-suffix scan now lives in the persistent
   per-kind rule buckets (Thm_Cache, built incrementally via classify_rule_entries)
   plus the callback's live delta, so this returns ONLY the net as a flat thm list
   — the shared engine name-hints and dedups it. *)
fun extract_induct_or_cases_net selector ctx =
  let val ctxt = Context.cases Proof_Context.init_global I ctx
  in map #2 (selector (Induct.dest_rules ctxt)) end

val extract_induct_net = extract_induct_or_cases_net (fn r => #type_induct r @ #pred_induct r)
val extract_case_split_net = extract_induct_or_cases_net (fn r => #type_cases r @ #pred_cases r)

(* --- Theorem cache: pre-computed non-infra theorems with universal keys --- *)

structure Thm_Cache = Theory_Data(struct
  (* `entries` = non-infra theorems (tag 0x02).  intro/elim/induct/case_ = the four
     per-kind rule buckets, each a SUBSET of `entries` re-tagged via
     Universal_Key.retag_thm_key (so a static rule fact is stored once as a theorem
     and once per kind it matches; uks differ only in byte 16).  All five share the
     `facts` snapshot whose complement is each callback's live delta. *)
  type T = {
    entries: Context_Callbacks.cached_thm_entry list,
    intro:  Context_Callbacks.cached_thm_entry list,
    elim:   Context_Callbacks.cached_thm_entry list,
    induct: Context_Callbacks.cached_thm_entry list,
    case_:  Context_Callbacks.cached_thm_entry list,
    facts: Facts.T
  }
  val empty = {entries = [], intro = [], elim = [], induct = [], case_ = [], facts = Facts.empty}
  fun merge ({entries = e1, intro = i1, elim = l1, induct = n1, case_ = c1, facts = f1},
             {entries = e2, intro = i2, elim = l2, induct = n2, case_ = c2, facts = f2}) =
    let
      (* dedup each bucket independently by #uk (a fresh table per bucket: the same
         thm's 0x02/0x12/... uks differ, so cross-bucket collision is impossible). *)
      fun dedup_pair (a, b) =
        let val seen = Bytehashtab.empty (length a + length b)
            fun add entry acc =
              if Bytehashtab.defined seen (#uk entry) then acc
              else (Bytehashtab.update seen (#uk entry, ()); entry :: acc)
        in fold add a (fold add b []) end
    in {entries = dedup_pair (e1, e2), intro = dedup_pair (i1, i2),
        elim = dedup_pair (l1, l2), induct = dedup_pair (n1, n2),
        case_ = dedup_pair (c1, c2), facts = Facts.merge (f1, f2)} end
end)

(* Process a list of (name, thm list) facts into cached_thm_entry list.
   Filters out concealed, hidden, and infra theorems; computes universal keys. *)
fun process_facts_into_cache (context : Context.generic)
    (is_infra_thm : string * thm -> bool)
    (facts_to_process : (string * thm list) list)
    : Context_Callbacks.cached_thm_entry list =
  let
    val thy = Context.theory_of context
    val all_facts = Context.cases Global_Theory.facts_of Proof_Context.facts_of context
  in
    maps (fn (name, thms) =>
      let val entry_opt = Context_Callbacks.accessible_entry_of_fact all_facts name
      in case entry_opt of
           NONE => []
         | SOME _ =>
             let
               val n = length thms
             in map_index (fn (i, thm) =>
               let val thm' = Thm.transfer thy thm
               in if is_infra_thm (name, thm') then NONE
                  else let
                    val uk = Universal_Key.key_of_theorem' NONE context thm'
                    (* the constituent list built with that key, not a recompute *)
                    val theories =
                      (case Universal_Key.constituents_of uk of
                         SOME cs => map #1 cs
                       | NONE => map #1 (#2 (Universal_Key.thm_constituents context thm')))
                  in SOME {
                    uk = uk,
                    (* fact-position name: bare for a singleton fact, name(i) for
                       a multi-thm fact member.  Same n=1->0 convention as the
                       collect path (get_theorems_with_positions), so the cached
                       QUERY name matches the collect name for multi-thm facts. *)
                    name = Context_Callbacks.Fixed (name, if n = 1 then 0 else i + 1),
                    thm = thm',
                    theories = theories
                  } : Context_Callbacks.cached_thm_entry option
                  end
               end) thms |> map_filter I
             end
      end) facts_to_process
  end

(* Classify already-built theorem cached_thm_entry list into the four rule buckets
   by O(1) retag of each entry's (tag-0x02) uk — no key recompute, no Facts rescan.
   This is the persistent counterpart of the old process_static_rule_facts scan.
   Sourcing from the is_infra_thm-pre-pruned theorem cache is SET-EQUIVALENT to the
   old direct scan ONLY because is_infra_induct_thm is a strict superset of
   is_infra_thm (infra_filter.ML): any fact infra-qua-theorem is also infra-qua-rule,
   so none is lost.  intro/elim inherit the is_infra_thm verdict already applied to
   the theorem cache; induct/case re-apply the stricter is_infra_induct_thm +
   has_rule_shape gate.  Name predicates are mutually exclusive (at most one fires),
   keyed on the BASE fact name (the Fixed constructor's name, NOT bare_name's
   rendered "name(i)") to match process_static_rule_facts, which keyed on the raw
   fact name.  WARNING: a future induct-specific whitelist exception to is_infra_thm
   would break the superset invariant and silently diverge here. *)
fun classify_rule_entries (is_infra_induct_thm : string * thm -> bool)
    (thm_entries : Context_Callbacks.cached_thm_entry list)
    : Context_Callbacks.cached_thm_entry list * Context_Callbacks.cached_thm_entry list
    * Context_Callbacks.cached_thm_entry list * Context_Callbacks.cached_thm_entry list =
  let
    fun retag (e : Context_Callbacks.cached_thm_entry) tag : Context_Callbacks.cached_thm_entry =
      {uk = Universal_Key.retag_thm_key (#uk e) tag,
       name = #name e, thm = #thm e, theories = #theories e}
    fun classify (e : Context_Callbacks.cached_thm_entry) =
      case #name e of
        Context_Callbacks.Fixed (base, _) =>
          if Theory_Structure.is_introduction_rule_name base then SOME (1, retag e 0wx12)
          else if Theory_Structure.is_elimination_rule_name base then SOME (2, retag e 0wx22)
          else if Theory_Structure.is_induction_rule_name base then
            (if is_infra_induct_thm (base, #thm e) orelse not (Theory_Structure.has_rule_shape (#thm e))
             then NONE else SOME (3, retag e 0wx32))
          else if Theory_Structure.is_case_split_rule_name base then
            (if is_infra_induct_thm (base, #thm e) orelse not (Theory_Structure.has_rule_shape (#thm e))
             then NONE else SOME (4, retag e 0wx42))
          else NONE
        (* Member_of_Dynamic entries never reach here (dynamic members get their own
           rule-kind entries via process_dynamic_facts_into_cache). *)
      | _ => NONE
    val rows = map_filter classify thm_entries
    fun pick t = map_filter (fn (tag, e) => if tag = t then SOME e else NONE) rows
  in (pick 1, pick 2, pick 3, pick 4) end

(* Enumerate the members of all visible non-infra dynamic collections
   (named_theorems + raw add_thms_dynamic collections such as
   derivative_eq_intros) as cached_thm_entry.  A member whose name hint
   resolves in the GLOBAL fact space carries that name (Fixed,
   archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md §2.4); otherwise it carries
   name = Member_of_Dynamic (collection full name).  The
   Position.T component of the result is the adopted name's declaration
   position (Position.none where nothing was adopted).  Identity is the
   content-addressed uk.  A plain single pass (runs once per AoA prep,
   inside make_entity_callbacks) — no internal cache. *)
fun process_dynamic_facts_into_cache (context : Context.generic)
    (is_infra_dynamic_fact : string -> bool)
    (is_infra_thm : string * thm -> bool)
    (is_infra_induct_thm : string * thm -> bool)
    (only_new : bool)
    : (Context_Callbacks.cached_thm_entry * int * Position.T * Universal_Key.entity) list =
  let
    val thy = Context.theory_of context
    val facts = Context.cases Global_Theory.facts_of Proof_Context.facts_of context
    (* §2.4's lookup space.  The difference from `facts` is the whole
       proof-local guard: local.h1 is simply not in the global space, so the
       lookup returns NONE with no test written anywhere (measured: every
       other guard PASSES on proof-local labels -- §6's proof-context hazard). *)
    val gfacts = Global_Theory.facts_of thy
    val space = Facts.space_of facts
    val coll_names =
      Name_Space.get_names space
      |> filter (Facts.is_dynamic facts)
      |> filter (not o is_infra_dynamic_fact)
    (* A2.0 only_new (collect): a member is "new in this theory" iff its content-
       addressed 0x02 uk is NOT among the SAME bin's members as seen from any
       parent theory's own context (Proof_Context.init_global p).  Because the uk
       is content-addressed (collector-independent), the parent re-eval yields the
       same uk for an inherited member, so current \ parent leaves exactly this
       theory's additions.  Done per bin (`parent_uks coll`), never as a global
       set.  query passes only_new = false, making parents = [] and parent_uks
       empty, so nothing is dropped (all reachable members surface). *)
    val parents = if only_new then Theory.parents_of thy else []
    fun parent_uks coll =
      let val tab = Bytehashtab.empty 256
      in List.app (fn p =>
           let val pctxt = Context.Proof (Proof_Context.init_global p)
               val pfacts = Global_Theory.facts_of p
           in case Context_Callbacks.dynamic_fact_members pctxt pfacts coll of
                NONE => ()
              | SOME pthms =>
                  List.app (fn pthm =>
                    Bytehashtab.update tab
                      (Universal_Key.key_of_theorem' NONE pctxt (Thm.transfer p pthm), ()))
                    pthms
           end) parents;
         tab
      end
    (* A2.1: a rule-suffixed bin yields, per member, the Theorem (0x02) entry AND
       a rule-kind entry.  The kind is fixed by the bin NAME (at most one fires).
       intro/elim use is_infra_thm; induct/case additionally require has_rule_shape
       on the member and use is_infra_induct_thm — mirroring the static path. *)
    fun rule_kind_of coll =
      if Theory_Structure.is_introduction_rule_name coll
        then SOME (Universal_Key.Introduction_Rule, Universal_Key.key_of_introduction_rule',
                   is_infra_thm, false)
      else if Theory_Structure.is_elimination_rule_name coll
        then SOME (Universal_Key.Elimination_Rule, Universal_Key.key_of_elimination_rule',
                   is_infra_thm, false)
      else if Theory_Structure.is_induction_rule_name coll
        then SOME (Universal_Key.Induction_Rule, Universal_Key.key_of_induction_rule',
                   is_infra_induct_thm, true)
      else if Theory_Structure.is_case_split_rule_name coll
        then SOME (Universal_Key.Case_Split_Rule, Universal_Key.key_of_case_split_rule',
                   is_infra_induct_thm, true)
      else NONE
  in
    (* Dedup members by uk, keeping the first occurrence (and its position):
       identical theorems within a collection, or a theorem shared by several
       collections, share a uk; keeping one avoids duplicate same-name entries
       reaching the interpretation answer endpoint (which matches by name). *)
    let val seen = Bytehashtab.empty 256 in
    maps (fn coll =>
      let val pset = parent_uks coll
          val rk = rule_kind_of coll in
      case Context_Callbacks.dynamic_fact_members context facts coll of
        NONE => []
      | SOME thms =>
          (* index j+1 = the member's 1-based position in Facts.lookup's list
             (numbered BEFORE infra filtering and BEFORE the only_new drop, so j
             stays the FULL-bin position — collect and query agree on coll(i)).
             It is NOT authoritative for citation: the query path recomputes the
             index live via `resolve_name`, and if the collection holds aconv-
             duplicate props the live `coll(i)` may point at the first such member
             rather than this exact one. That is recall-only, not a correctness
             hazard: a whole-collection / coll(i) reference is always re-resolved
             by Isabelle against the live collection content at use time. *)
          map_index (fn (j, thm) =>
            let val thm' = Thm.transfer thy thm
                val uk0 = Universal_Key.key_of_theorem' NONE context thm'
                (* the constituent list built with that key, not a recompute *)
                val theories =
                  (case Universal_Key.constituents_of uk0 of
                     SOME cs => map #1 cs
                   | NONE => map #1 (#2 (Universal_Key.thm_constituents context thm')))
                (* §2.4: adopt the name the theorem already carries, where it
                   resolves.  One lookup, one selection, two rejections --
                   computed ONCE per member, then re-checked per face under the
                   face's own infra filter (not in scope here; `entry` takes it
                   as a parameter).  Thm.has_name_hint, not a string compare
                   against the "??.unknown" sentinel get_name_hint substitutes:
                   the absent hint is 97 % of all rejections (§6) and should not
                   be spelled as a magic string.  Facts.lookup, never
                   Facts.retrieve (retrieve errors on an unknown fact, and a
                   raise out of a per-theory future is fatal); every miss keeps
                   the invented name, never an error or a drop. *)
                val adopted =
                  if not (Thm.has_name_hint thm') then NONE
                  else
                    let val nm = Thm.the_name_hint thm'
                    in
                      case Facts.lookup context gfacts (#1 nm) of
                        NONE => NONE
                      | SOME {dynamic = true, ...} => NONE
                      | SOME {dynamic = false, thms} =>
                          (case AList.lookup (op =) (Thm_Name.make_list (#1 nm, thms)) nm of
                             NONE => NONE
                           | SOME sel =>
                               (* structural =, not aconv: the universal key
                                  folds the Abs binder name into its digest, so
                                  = is the equality the key respects (never seen
                                  to disagree with aconv over 2,190 pairs, §6). *)
                               if Thm.prop_of sel = Thm.prop_of thm' then
                                 Option.map (pair nm)
                                   (Context_Callbacks.entry_of_fact gfacts (#1 nm))
                               else NONE)
                    end
                fun invented (entity, uk) =
                  ({uk = uk, name = Context_Callbacks.Member_of_Dynamic coll,
                    thm = thm', theories = theories}
                   : Context_Callbacks.cached_thm_entry, j + 1, Position.none, entity)
                (* The re-check under the ADOPTED name takes the BASE fact name,
                   #1 nm, never the Thm_Name.print rendering: "F(2)" is not a
                   name-space key and would trip the is_hidden / "??."-extern
                   clauses for every member adopted from a multi-theorem fact.
                   A hit falls back to the invented name (on the static path a
                   hit discards the entry; here the member is a record the store
                   already has).  The induct/case faces re-check under the
                   stricter is_infra_induct_thm, so THE TWO FACES OF ONE MEMBER
                   CAN LEGITIMATELY DIFFER -- one adopting the real name, the
                   other keeping coll(i); that asymmetry is intended.  Adopted
                   members join the population whose stored names serial_of
                   re-parses with Thm_Name.parse -- a new PRODUCER of
                   parse-needing strings (the round trip is exact,
                   Pure/thm_name.ML). *)
                fun entry infra (entity, uk) =
                  (case adopted of
                     SOME (nm, e) =>
                       if infra (#1 nm, thm') then invented (entity, uk)
                       else
                         ({uk = uk, name = Context_Callbacks.Fixed nm,
                           thm = thm', theories = theories},
                          j + 1, Name_Space.entry_pos e, entity)
                   | NONE => invented (entity, uk))
            in
              if Bytehashtab.defined pset uk0 then []  (* only_new: inherited -> drop all kinds *)
              else
                (if is_infra_thm (coll, thm') then []
                 else [entry is_infra_thm (Universal_Key.Theorem thm', uk0)])
                @ (case rk of
                     NONE => []
                   | SOME (con, key_of, infra, needs_shape) =>
                       if infra (coll, thm')
                          orelse (needs_shape andalso not (Theory_Structure.has_rule_shape thm'))
                       then []
                       else [entry infra (con thm', key_of NONE context thm')])
            end) thms
          |> flat
      end) coll_names
    |> filter (fn (e, _, _, _) =>
         if Bytehashtab.defined seen (#uk e) then false
         else (Bytehashtab.update seen (#uk e, ()); true))
    end
  end

(* Dedup new_entries against existing entries by universal key. *)
fun dedup_against existing new_entries =
  let
    val seen = Bytehashtab.empty (length existing)
    val _ = List.app (fn e => Bytehashtab.update seen (#uk e, ())) existing
  in filter (fn e => not (Bytehashtab.defined seen (#uk e))) new_entries end


(* The wire form of a link (§2): (template key, statement, source locale, (note,
   index), params, rewrites, entities); the level stays in ML. *)
local open MessagePackBinIO.Pack in
(*D41: (verdict code, parameter name, instance text); code 2, rev 4's
  Type_Fixed, is never sent*)
fun pack_verdict Link_Finder.Unchanged = 0
  | pack_verdict Link_Finder.Renamed = 1
  | pack_verdict Link_Finder.Instantiated = 3

fun pack_link_param ({verdict, name, text}: Link_Finder.param) = (pack_verdict verdict, name, text)

fun pack_link ({template, statement, source, note, params, rewrites, entities, level = _}
      : Link_Finder.link) =
  packTuple7 (Universal_Key.pack_universal_key, packString, packString,
      packPair (packString, packInt),
      packList (packTuple3 (packInt, packString, packString) o pack_link_param),
      packList (packPair (packString, packString)),
      packList (packPair (packString, Universal_Key.pack_universal_key)))
    (template, statement, source, note, params, rewrites, entities)

(*Isabelle_Thread's capture turns a raw Interrupt into Interrupt_Breakdown when the
  thread's break flag is unset (resource exhaustion), which degrades and is recorded in
  the event log (D69); caught here because mk_callback would answer a breakdown as an
  interrupt and re-raise it*)
fun degrade_links finder ctxt =
  (case Exn.capture_body (fn () => finder ctxt) of
    Exn.Res links => links
  | Exn.Exn exn =>
      if Exn.is_interrupt_proper exn then Exn.reraise exn
      else
        (Exception_Log.record_breakdown \<^unchecked_name>\<open>Semantic_Store.links\<close> exn;
         warning ("No links in this context: the link finder failed: " ^
           (if Exn.is_interrupt_breakdown exn then "resource exhaustion (Interrupt_Breakdown)"
            else Runtime.exn_message exn));
         []))

fun make_links_callback ctxt =
  let val links = Lazy.lazy (fn () => degrade_links Link_Finder.links ctxt) in
    Remote_Procedure_Calling.mk_callback {
      name = \<^unchecked_name>\<open>Semantic_Store.links\<close>,
      on_interrupt = Remote_Procedure_Calling.Reraise,
      arg_schema = MessagePackBinIO.Unpack.unpackUnit,
      ret_schema = packList (packPair (Universal_Key.pack_universal_key, pack_link)),
      function = fn () => Lazy.force links,
      timeout = NONE}
  end

fun make_declaring_commands_callback (ctxt_unpack : Context_Callbacks.context_unpacker) =
  Remote_Procedure_Calling.mk_callback {
    name = \<^unchecked_name>\<open>Semantic_Store.declaring_commands\<close>,
    on_interrupt = Remote_Procedure_Calling.Reraise,
    arg_schema = MessagePackBinIO.Unpack.unpackPair (ctxt_unpack,
      MessagePackBinIO.Unpack.unpackList (MessagePackBinIO.Unpack.unpackPair
        (Universal_Key.unpack_entity_kind, MessagePackBinIO.Unpack.unpackString))),
    ret_schema = packList (packOption (packTuple3 (packString, packString, packInt))),
    function = fn (context, items) => declaring_commands context items,
    timeout = NONE}
end

val query_filter_builds_var =
  Synchronized.var \<^unchecked_name>\<open>Semantic_Store.query_filter_builds\<close> 0
fun query_filter_builds () = Synchronized.value query_filter_builds_var

fun same_context (Context.Theory a, Context.Theory b) = Context.eq_thy (a, b)
  | same_context (Context.Proof a, Context.Proof b) = pointer_eq (a, b)
  | same_context _ = false

(* Convenience callbacks with infra filters and theorem cache baked in.
   Processes any uncached facts at creation time so callbacks see 0 uncached. *)
fun make_entity_callbacks (init_context: Context.generic) (keep_method: string -> bool)
    (ctxt_unpack: Context_Callbacks.context_unpacker) =
  let val build_filters = Infra_Filter.gen_infra_filters init_context
      val {is_infra_thm, is_infra_induct_thm, is_infra_dynamic_fact,
           is_declared_infra_thm, ...} = build_filters
      (* The filter of a query context: the build-time one for the build-time context
         itself, else the one memo entry, reused only for the same context object and
         replaced on any other (one entry keeps no old proof context alive).  Not
         Proof_Data: a derived context would inherit a filter built before its facts. *)
      val memo = Synchronized.var \<^unchecked_name>\<open>Semantic_Store.query_filters\<close> NONE
      fun fresh ctx =
        let val filters = Lazy.lazy (fn () =>
              (Synchronized.change query_filter_builds_var (fn n => n + 1);
               Infra_Filter.gen_infra_filters ctx))
        in (filters, SOME (ctx, filters)) end
      fun filters_of ctx =
        if same_context (ctx, init_context) then build_filters
        else
          Synchronized.change_result memo (fn entry =>
            (case entry of
              SOME (ctx', filters) =>
                if same_context (ctx, ctx') then (filters, entry) else fresh ctx
            | NONE => fresh ctx))
          |> Lazy.force
      fun judged_by f = SOME (fn ctx => f (filters_of ctx))
      val {entries = cached_entries0, intro = cached_intro0, elim = cached_elim0,
           induct = cached_induct0, case_ = cached_case0, facts = cached_facts} =
        Thm_Cache.get (Context.theory_of init_context)
      (* Drop user-declared infra entries, and entries search_visibility made
         invisible, from the persistent caches.  The live KNN CACHED pass (context.ML
         make_thm_like_callback) does NOT re-apply the infra filter — it trusts entries
         were filtered at build time — so a declaration, or an invisible name, made
         after a fact was cached would otherwise still surface.  is_declared_infra_thm
         adds exactly those drops (proposition match + cascade of declared infra
         constants; invisible fact name + cascade of invisible constants) and is NONE
         when none can fire, so without any `declare` and with nothing invisible
         this is a no-op and runs are byte-identical.  The delta/dynamic-member lists
         below are recomputed live this run through is_infra_thm/is_infra_induct_thm,
         which already see both. *)
      fun fact_base_name (Context_Callbacks.Fixed (nm, _)) = nm
        | fact_base_name (Context_Callbacks.Member_of_Dynamic coll) = coll
      fun drop_declared es =
        (case is_declared_infra_thm of
           SOME declared =>
             filter (fn (e : Context_Callbacks.cached_thm_entry) =>
               not (declared (fact_base_name (#name e), #thm e))) es
         | NONE => es)
      val cached_entries = drop_declared cached_entries0
      val cached_intro = drop_declared cached_intro0
      val cached_elim = drop_declared cached_elim0
      val cached_induct = drop_declared cached_induct0
      val cached_case = drop_declared cached_case0
      (* Process uncached facts now, so callbacks see 0 uncached.  Option A: the
         proof-local theorem delta is folded into BOTH the theorem cache and the
         four rule buckets (via classify_rule_entries), with snapshot = current_facts,
         so each callback's live delta is empty and proof-local rules surface via the
         CACHED pass with is_local = false — exactly as the old full-rescan path did. *)
      val current_facts = Context.cases Global_Theory.facts_of Proof_Context.facts_of init_context
      val uncached_facts = Facts.dest_static false [cached_facts] current_facts
      val delta_entries =
        if null uncached_facts then []
        else dedup_against cached_entries
               (process_facts_into_cache init_context is_infra_thm uncached_facts)
      val static_combined = cached_entries @ delta_entries
      val (delta_intro, delta_elim, delta_induct, delta_case) =
        classify_rule_entries is_infra_induct_thm delta_entries
      (* Dynamic-collection members: snapshot once here (never enter the persistent
         Thm_Cache).  process_dynamic emits, per member, a Theorem (0x02) entry AND a
         rule-kind entry; partition by the entity constructor so each goes to its own
         cache.  Q1 fix: ONLY Theorem-kind members enter the theorems cache (the rule
         entries used to pollute it via the old `map #1`). *)
      val dyn = process_dynamic_facts_into_cache init_context is_infra_dynamic_fact
                  is_infra_thm is_infra_induct_thm false
      fun members pred = map_filter (fn (cte, _, _, entity) =>
            if pred entity then SOME cte else NONE) dyn
      val theorem_members = members (fn Universal_Key.Theorem _ => true | _ => false)
      (* Bundle long-name -> its non-infra member thms, for the theorem-collection
         pattern-match gate (context.ML make_theorem_collection_callback).  Built
         per-collection via dynamic_fact_members, NOT from the globally-uk-deduped `dyn`:
         `dyn`'s single seen-table drops a member shared by two bundles from whichever
         enumerates second, which would skew that bundle's match-count and make the
         keep/drop decision order-dependent.  Wrapped in Lazy: the build (one
         dynamic_fact_members sweep) is deferred and memoized, so it runs at most once
         per `by aoa` and ONLY if a patterned bundle query forces it — an unpatterned
         proof pays nothing.  Keys are the same long-names Name_Space.get_names yields
         for the dynamic-fact space, matching what ns_filter passes to the callback's
         extra_filter.  A bundle with no non-infra members is omitted (lookup miss =>
         not shown under patterns, per the zero-members rule). *)
      val collection_member_thms : thm list Strhashtab.table Lazy.lazy =
        Lazy.lazy (fn () =>
          let val thy = Context.theory_of init_context
              val space = Facts.space_of current_facts
              val tab = Strhashtab.empty 64
              val _ = List.app (fn coll =>
                        if not (Facts.is_dynamic current_facts coll)
                           orelse is_infra_dynamic_fact coll then ()
                        else case Context_Callbacks.dynamic_fact_members
                                    init_context current_facts coll of
                               NONE => ()
                             | SOME thms =>
                                 let val members = thms
                                       |> map (Thm.transfer thy)
                                       |> filter (fn thm => not (is_infra_thm (coll, thm)))
                                 in if null members then ()
                                    else Strhashtab.update tab (coll, members) end)
                      (Name_Space.get_names space)
          in tab end)
      val intro_members  = members (fn Universal_Key.Introduction_Rule _ => true | _ => false)
      val elim_members   = members (fn Universal_Key.Elimination_Rule _ => true | _ => false)
      val induct_members = members (fn Universal_Key.Induction_Rule _ => true | _ => false)
      val case_members   = members (fn Universal_Key.Case_Split_Rule _ => true | _ => false)
      (* Theorem members deduped against the static set so a member that is also a
         static fact keeps the static (Fixed) name. *)
      val combined_entries = static_combined @ dedup_against static_combined theorem_members
      val thm_cache = SOME (combined_entries, current_facts)
      (* Per-kind rule caches: persistent buckets (Thm_Cache, built incrementally by
         classify_rule_entries in update_thm_cache) + this call's proof-local delta +
         dynamic members.  Persistent/delta first so a member that is also a static
         rule fact keeps the static (Fixed) name.  current_facts is the snapshot
         pinning each rule callback's live Source-2 delta (empty under Option A). *)
      val intro_static  = cached_intro  @ delta_intro
      val elim_static   = cached_elim   @ delta_elim
      val induct_static = cached_induct @ delta_induct
      val case_static   = cached_case   @ delta_case
      fun rule_cache static mems = SOME (static @ dedup_against static mems, current_facts)
  in [
    Context_Callbacks.make_constants_callback
      (judged_by (fn fs => not o #is_uninterpreted_const fs)) ctxt_unpack,
    Context_Callbacks.make_theorems_callback
      (judged_by (fn fs => not o #is_infra_thm fs)) thm_cache ctxt_unpack,
    Context_Callbacks.make_types_callback (judged_by (fn fs => not o #is_infra_type fs)) ctxt_unpack,
    Context_Callbacks.make_classes_callback (judged_by (fn fs => not o #is_infra_class fs)) ctxt_unpack,
    Context_Callbacks.make_locales_callback (judged_by (fn fs => not o #is_infra_locale fs)) ctxt_unpack,
    Context_Callbacks.make_theorem_collection_callback
      collection_member_thms (judged_by (fn fs => not o #is_infra_dynamic_fact fs)) ctxt_unpack,
    Context_Callbacks.make_methods_callback
      (judged_by (fn fs => fn name => keep_method name andalso not (#is_infra_method fs name)))
      ctxt_unpack,
    Context_Callbacks.make_introduction_rules_callback
      extract_intro_rules Theory_Structure.is_introduction_rule_name (K true)
      (judged_by (fn fs => not o #is_infra_thm fs)) (rule_cache intro_static intro_members) ctxt_unpack,
    Context_Callbacks.make_elimination_rules_callback
      extract_elim_rules Theory_Structure.is_elimination_rule_name (K true)
      (judged_by (fn fs => not o #is_infra_thm fs)) (rule_cache elim_static elim_members) ctxt_unpack,
    Context_Callbacks.make_induction_rules_callback
      extract_induct_net Theory_Structure.is_induction_rule_name Theory_Structure.has_rule_shape
      (judged_by (fn fs => not o #is_infra_induct_thm fs)) (rule_cache induct_static induct_members)
      ctxt_unpack,
    Context_Callbacks.make_case_split_rules_callback
      extract_case_split_net Theory_Structure.is_case_split_rule_name Theory_Structure.has_rule_shape
      (judged_by (fn fs => not o #is_infra_thm fs)) (rule_cache case_static case_members) ctxt_unpack,
    make_links_callback (Context.proof_of init_context),
    (* for AoA's and PlainAgent's retrieval to render definitions (Isa-Mini retrieval.py) *)
    make_declaring_commands_callback ctxt_unpack
  ] end

(* Python marks an exception message as ALREADY human-readable by prefixing it with
   this string (semantic_interpretation.py: USER_ERROR_MARKER).  For such a failure --
   "not logged in", a billing problem, entities left unanswered -- the Python traceback
   carries nothing the reader can act on, so we report the marked text alone.  A message
   WITHOUT the marker is one we could not classify: there is no honest one-liner to give,
   and the traceback is the only lead, so it is passed through whole. *)
val user_error_marker = "[SEMANTIC_INTERPRETATION_USER_ERROR] "

fun extract_user_error msg =
  let val (_, rest) = Substring.position user_error_marker (Substring.full msg)
  in
    if Substring.isEmpty rest then NONE
    else SOME (Substring.string (Substring.triml (size user_error_marker) rest))
  end

fun interpretation_rpc_error message =
  (case extract_user_error message of
    SOME human => error human
  | NONE => error (String.concat ["Semantic interpretation RPC failed: ", message]))

(* --- The interpreter payload: one interpret_file call --- *)

type payload =
  {file_path: string, theory_longname: string, theory_key: Universal_Key.universal_key,
   migration: int option, entries: wire_entry list, theory_finished: bool,
   declared_for_others: (Universal_Key.universal_key * string) list,
   position_report: Entity_Position.report, tie_break_degraded: bool}

(* The enumerate half of interpret' (CHECK_OUTDATE_PLAN.md §8's two-piece split):
   steps 1-6 -- enumerate the context's entities, build the wire entries, run the
   label-uniqueness assert -- with no LLM-side effect.  Shared verbatim by the live
   path (interpret') and the dry run (dry_run_payload), so both see the same
   entities.  `migration` is the handle of the run's migration context, NONE when
   the switch is off (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1); the
   payload carries it only for a persistent theory. *)
fun enumerate_entries (migration : int option) (context : Context.generic) : payload =
  let
    (* 1. Get theory information *)
    val thy = Context.theory_of context
    val thy_name = Context.theory_long_name thy
    val thy_file_path = Theory_Structure.get_theory_file_path thy
    (* 2. Extract constants and theorems, filtering infrastructure *)
    val {is_uninterpreted_const, is_infra_thm, is_infra_induct_thm, is_infra_type, is_infra_class,
         is_infra_locale, is_infra_dynamic_fact, is_infra_method, ...} =
      Infra_Filter.gen_infra_filters context

    val const_entries = Theory_Structure.get_constants_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_uninterpreted_const name then NONE
          else let val entity = Universal_Key.Constant name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val raw_thm_entries = Theory_Structure.get_theorems_with_positions context
      |> filter (fn (name, _, _, thm, _) => not (is_infra_thm (name, thm)))

    (* 2c. Build named entries and check which appear in the source file. *)
    val raw_thm_entries_named = raw_thm_entries
      |> map (fn (name, idx, pos, thm, _) =>
        (Thm_Name.print (name, idx), pos, thm))
    val thy_prefix = thy_name ^ "."
    fun strip_thy_prefix name =
      if String.isPrefix thy_prefix name
      then String.extract (name, size thy_prefix, NONE)
      else name
    val file_match_names = map (strip_thy_prefix o #1) raw_thm_entries_named
    (* The flag says "these offsets are not the real ones", and the dedup below
       therefore picks the occurrence in Facts.dest_static order rather than in
       source order.  On the live path that only perturbs a tie-break, which is
       why it degrades rather than fails; the position backfill refuses such a
       theory outright, because its universal keys -- being content-addressed --
       still match perfectly while its positions are systematically the wrong
       occurrence (archive/plans/ENTITY_POSITION_PLAN.md §8.6).  It is a flag on the result and
       not a ref because these bodies run as parallel Futures under schedule_dag.
       A theory with no theorem names has no tie-break to get wrong. *)
    val degraded_results = (map (K (0, ~1)) file_match_names, not (null file_match_names))
    val (name_check_results, tie_break_degraded) = Context.cases
      (fn _ => (Remote_Procedure_Calling.call_command
          check_theorem_name_in_file_cmd (thy_file_path, file_match_names), false)
        handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
          (warning ("check_theorem_name_in_file RPC failed: " ^ message);
           degraded_results))
      (fn _ => degraded_results)
      context
    val raw_thm_entries_with_offsets =
          (raw_thm_entries_named ~~ name_check_results)

    (* 3. Compute universal keys for theorems *)
    val thm_entries_with_uks = raw_thm_entries_with_offsets
      |> map (fn ((name, pos, thm), (word_off, goal_off)) =>
        let val uk = Universal_Key.key_of NONE context (Universal_Key.Theorem thm)
        in (uk, name, pos, thm, word_off, goal_off) end)

    (* 4. Deduplicate theorems by universal key *)
    val best_thms : (string * Position.T * thm * int * int) Thm_Dedup.table =
      Thm_Dedup.empty 1024
    val _ = thm_entries_with_uks
      |> List.app (fn (uk, name, pos, thm, word_off, goal_off) =>
        case Thm_Dedup.lookup best_thms uk of
          NONE => Thm_Dedup.update best_thms
            (uk, (name, pos, thm, word_off, goal_off))
        | SOME (_, _, _, prev_word_off, prev_goal_off) =>
            let val dominated =
              if goal_off >= 0 andalso prev_goal_off < 0 then true
              else if prev_goal_off >= 0 andalso goal_off < 0 then false
              else if goal_off >= 0 then goal_off < prev_goal_off
              else word_off < prev_word_off
            in if dominated
               then Thm_Dedup.update best_thms
                 (uk, (name, pos, thm, word_off, goal_off))
               else ()
            end)
    val deduped_thm_entries = Thm_Dedup.fold
      (fn (uk, (name, pos, thm, _, _)) => fn acc =>
        (Universal_Key.Theorem thm, name, pos, uk) :: acc)
      best_thms []

    (* 5. Extract types, classes, and locales *)
    val type_entries = Theory_Structure.get_types_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_infra_type name then NONE
          else let val entity = Universal_Key.Type name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val class_entries = Theory_Structure.get_classes_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_infra_class name then NONE
          else let val entity = Universal_Key.Class name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val locale_entries = Theory_Structure.get_locales_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_infra_locale name then NONE
          else let val entity = Universal_Key.Locale name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    (* 5a'. Extract named_theorems collections and proof methods *)
    val named_theorems_entries = Theory_Structure.get_theorem_collections_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_infra_dynamic_fact name then NONE
          else let val entity = Universal_Key.Theorem_Collection name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val method_entries = Theory_Structure.get_methods_with_positions context
      |> map_filter (fn (name, pos) =>
          if is_infra_method name then NONE
          else let val entity = Universal_Key.Method name
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    (* 5b. Extract introduction and elimination rules *)
    val intro_entries = Theory_Structure.get_introduction_rules_with_positions context
      |> map_filter (fn (name, pos, thm) =>
          if is_infra_thm (#1 (Thm_Name.parse name), thm) then NONE  (* bare name: name(i) would trip is_hidden *)
          else let val entity = Universal_Key.Introduction_Rule thm
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val elim_entries = Theory_Structure.get_elimination_rules_with_positions context
      |> map_filter (fn (name, pos, thm) =>
          if is_infra_thm (#1 (Thm_Name.parse name), thm) then NONE
          else let val entity = Universal_Key.Elimination_Rule thm
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    (* 5c. Extract induction and case-split rules *)
    val induct_entries = Theory_Structure.get_induction_rules_with_positions context
      |> map_filter (fn (name, pos, thm) =>
          if is_infra_thm (#1 (Thm_Name.parse name), thm) then NONE
          else let val entity = Universal_Key.Induction_Rule thm
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    val case_split_entries = Theory_Structure.get_case_split_rules_with_positions context
      |> map_filter (fn (name, pos, thm) =>
          if is_infra_thm (#1 (Thm_Name.parse name), thm) then NONE
          else let val entity = Universal_Key.Case_Split_Rule thm
               in SOME (entity, name, pos,
                    Universal_Key.key_of NONE context entity) end)

    (* 5a''. Dynamic-collection members, deduped against ALL FIVE static lists
       by uk -- disjointness by construction, not by list order: once §2.4 lets
       a member carry a static fact's name, serial_of gives it that fact's
       serial and entry_ord's three keys (serial, kind rank, name) all tie with
       the static rule entry's, so relying on concatenation order would leave a
       positional dependency the next edit of that list could silently break.
       (Defined HERE, after the rule lists, because `val` bindings in a `let`
       are sequential; its position in the concatenation below is unchanged --
       and no longer matters, which is the point.)  The position passed on is
       derived BY CONSTRUCTOR, never by trusting the stamp site: Fixed -> the
       carried Position.T, Member_of_Dynamic -> Position.none (§1 of
       archive/plans/DYNAMIC_MEMBER_NAMING_PLAN.md declares the absence correct), so a future
       edit of the stamp site cannot silently attach a declaration site to an
       invented name. *)
    val member_entries =
      let
        val seen = Bytehashtab.empty 256
        val _ = List.app (fn (_, _, _, uk) => Bytehashtab.update seen (uk, ()))
                  (deduped_thm_entries @ intro_entries @ elim_entries
                   @ induct_entries @ case_split_entries)
      in
        process_dynamic_facts_into_cache context is_infra_dynamic_fact is_infra_thm
          is_infra_induct_thm true
        |> map_filter (fn (e, i, pos, entity) =>
             if Bytehashtab.defined seen (#uk e) then NONE
             else
               case #name e of
                 Context_Callbacks.Fixed nm =>
                   SOME (entity, Declared (Thm_Name.print nm), pos, #uk e)
               | Context_Callbacks.Member_of_Dynamic coll =>
                   (* A member index is 1-based (the j + 1 in process_dynamic
                      _facts_into_cache); Member (c, 0) would render as "c(0)",
                      a fact selection that can never resolve (Isabelle's
                      selection is 1-based) -- false in the datatype's own
                      terms.  Guard the meaning here, where the value is built;
                      do NOT "fix" the rendering to drop a 0 index instead
                      (that is Thm_Name.print's convention, and it would
                      produce the bare collection name §2.3 rules out showing). *)
                   ((i > 0 orelse
                       raise Fail ("member_entries: non-positive member index "
                                   ^ string_of_int i ^ " for " ^ coll));
                    SOME (entity, Member (coll, i), Position.none, #uk e)))
      end

    (* 6. Build entries list, sorted by source position, then a single global
       uk-dedup (reusing the uk-keyed Bytehashtab) so EVERY entry that reaches
       build_entries / the agent has a unique universal_key.

       The theorem list (deduped_thm_entries, step 4 via Thm_Dedup with
       source-position dominance) and the dynamic members (member_entries, step
       5a'', deduped against all five static lists + internally) are already
       uk-unique.  The
       ONLY remaining hole is the four rule lists (intro/elim/induct/case-split),
       which were previously concatenated with NO uk dedup: two differently
       named but content-equal rules in one list (same kind-tag, same thm128 =>
       same uk) would both reach the agent — wasted interpretation + last-write-
       wins LMDB overwrite.  Rules never collide with theorem/member by uk
       (distinct kind-tag byte in the key), so this keep-first pass removes only
       intra-rule-list duplicates (keeping the serial-dominant one, since the
       list is already sorted by entry_ord) and leaves every other kind
       untouched.  Done on the flat (entity, entity_name, pos, uk) tuples BEFORE
       build_entries so the positional raw ~~ provss zip there stays aligned.
       Non-member producers are wrapped Declared by `tag` below; a member equal
       to a static entry by uk was already dropped inside member_entries (its
       seen table is seeded from all five static lists -- disjointness by
       construction, no reliance on this sort's order), so no surviving entry
       is ever mis-rendered as coll(i). *)
    (* serial_of (§5): the entry serial from the entity's own name space.  A
       dynamic-collection member (space_name = the collection's name) borrows
       its collection's serial -- stated by the Member constructor now, not
       falling out of string shape; theorem names carry Thm_Name.print's "(i)"
       suffix, which Thm_Name.parse strips for the fact-space lookup. *)
    val serial_of =
      let
        val fact_space = Facts.space_of (Global_Theory.facts_of thy)
        val const_space = Consts.space_of (Sign.consts_of thy)
        val type_space = Type.type_space (Sign.tsig_of thy)
        val class_space = Sign.class_space thy
        val locale_space = Locale.locale_space thy
        val method_space = Method.method_space context
        fun space_serial space n =
          try (fn () => #serial (Name_Space.the_entry space n)) ()
        fun fact_serial n = space_serial fact_space (#1 (Thm_Name.parse n))
      in
        fn (entity, name) =>
          case entity of
            Universal_Key.Constant n => space_serial const_space n
          | Universal_Key.Type n => space_serial type_space n
          | Universal_Key.Class n => space_serial class_space n
          | Universal_Key.Locale n => space_serial locale_space n
          | Universal_Key.Theorem_Collection n => space_serial fact_space n
          | Universal_Key.Method n => space_serial method_space n
          (* every theorem-alike constructor, thm-valued or named: resolve the
             carried NAME (space_name of a member = its collection's name) *)
          | _ => fact_serial (space_name name)
      end
    val all_entries_with_pos =
      (* tag: every non-member producer's name was adopted verbatim from that
         producer -- true of every one of them, whatever their kind (§2.2). *)
      let val tag = map (fn (e, n, p, u) => (e, Declared n, p, u)) in
        (tag (const_entries @ deduped_thm_entries)
         @ member_entries
         @ tag (type_entries @ class_entries @ locale_entries
                @ named_theorems_entries @ method_entries
                @ intro_entries @ elim_entries
                @ induct_entries @ case_split_entries))
        |> map (fn e => (serial_of (#1 e, #2 e), e))
        |> sort entry_ord
        |> map #2
        |> (fn es =>
              let val seen = Bytehashtab.empty (Int.max (16, length es))
              in filter (fn (_, _, _, uk) =>
                   if Bytehashtab.defined seen uk then false
                   else (Bytehashtab.update seen (uk, ()); true)) es
              end)
      end
    (* coll(i) is rendered inside build_entries (from the Member constructor,
       which sets from_collection in the same match); no post-pass. *)
    val (entries, position_report) = build_entries context all_entries_with_pos
    (* The line assertion (archive/plans/ENTITY_POSITION_PLAN.md §5.2) is a self-check on the
       byte-column walk, not a drift detector: it must be zero.  Say so here too,
       not only on the backfill path, so a bug shows up on the collection path. *)
    val _ =
      if #line_mismatch position_report = 0 then ()
      else warning ("Entity_Position: " ^ string_of_int (#line_mismatch position_report) ^
                    " of " ^ string_of_int (length all_entries_with_pos) ^
                    " positions in " ^ thy_name ^ " disagree with Isabelle's own line")
    (* Enforce (entity-kind, name) uniqueness over the FINAL entries (with each
       member's coll(i) already rendered by build_entries), before they reach the
       agent.  The Python interpreter
       keys its results dict / answer routing on f"{KIND_TITLE} {name}", and
       KIND_TITLE is a function of Universal_Key.entity_kind_int (several
       constructors collapse to one title); two entries sharing
       (entity_kind_int, name) would silently collapse there and mis-route
       translations onto the wrong universal_key.  This converts the chain of
       implicit label-uniqueness arguments — Name_Space uniqueness per kind;
       theorem (name,idx) dedup; member coll(i); and the Static/Dynamic fact
       partition (facts.ML) keeping a member's coll(i) name disjoint from a
       static name(idx) of the same kind — into ONE checked invariant.  It
       should never fire unless a future change reintroduces a duplicate label.
       Scope: this check deliberately ranges over the FULL final entries (before
       the cached/uncached split), so it is STRICTER than the Python-side
       label-uniqueness guard (semantic_interpretation.py), which sees only the
       uncached subset actually sent to the agent.  The asymmetry is intentional
       fail-closed defence-in-depth: ML aborts the whole run on any duplicate,
       even one confined to already-cached entries, rather than letting it reach
       the interpreter. *)
    val _ =
      let
        fun uk_hex uk =
          Word8Vector.foldr
            (fn (b, acc) => (if b < 0w16 then "0" else "") ^ Word8.toString b ^ acc) "" uk
        val seen : Universal_Key.universal_key Strhashtab.table =
          Strhashtab.empty (Int.max (16, length entries))
      in
        List.app (fn (ent, nm, _, _, uk, _, _, _, _) =>
          let val label = Int.toString (Universal_Key.entity_kind_int ent) ^ " " ^ nm
          in case Strhashtab.lookup seen label of
               SOME uk0 =>
                 error (String.concat
                   ["Semantic_Store.interpret': duplicate interpretation label ",
                    quote label, " — two distinct entities map to one agent-facing ",
                    "(kind,name) label and would collapse silently in the interpreter ",
                    "(entity-kind int ", Int.toString (Universal_Key.entity_kind_int ent),
                    ", name ", quote nm, "; uks ", uk_hex uk0, " vs ", uk_hex uk, ")"])
             | NONE => Strhashtab.update seen (label, uk)
          end) entries
      end
    (* --- semantic digest / deps (CHECK_OUTDATE_PLAN.md §3.2, step 9) ---
       Computed for WIP theories, and for persistent ones when the migration switch
       is on (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.2); otherwise a
       persistent theory's keys are content-addressed (Merkle prefix), so the key
       itself is the change signal and the incremental fields stay absent (§2).
       Every such entry gets
       its dependency edges (as the targets' CURRENT universal keys -- the uk
       doubles as the edge's moment-in-time imprint, §4.3), and the four
       name-addressed kinds additionally get their semantic digest.  The entity
       is read off the entry itself, so no positional alignment with any other
       list is assumed. *)
    val wip = not (Theory_Hash.is_persistent (Theory_Hash.hash_of thy))
    val declared = Declared_Interpretation.declared thy
    val entries' =
      if not (wip orelse is_some migration) then
        map (fn (ent, nm, prop, epos, uk, hint, prov, consts, fc) =>
               (ent, nm, prop, epos, uk, hint, prov, consts, fc, NONE, [], declared ent)) entries
      else
        let
          val env = Semantic_Digest.make_env thy
          fun dep_target (Universal_Key.ConstantK, n) = SOME (Universal_Key.Constant n)
            | dep_target (Universal_Key.TypeK, n) = SOME (Universal_Key.Type n)
            | dep_target (Universal_Key.ClassK, n) = SOME (Universal_Key.Class n)
            | dep_target (Universal_Key.LocaleK, n) = SOME (Universal_Key.Locale n)
            | dep_target _ = NONE
          (* A dep whose current uk cannot be computed (name no longer resolves)
             is dropped: there is no target to compare against, and Python reads
             a missing record as effective version 0 anyway (§4.4). *)
          fun dep_uk d =
            case dep_target d of
              NONE => NONE
            | SOME e => try (Universal_Key.key_of NONE context) e
          fun attach (ent, nm, prop, epos, uk, hint, prov, consts, fc) =
            case Semantic_Digest.semantics_of env ent of
              NONE => (ent, nm, prop, epos, uk, hint, prov, consts, fc, NONE, [], declared ent)
            | SOME (dopt, deps) =>
                (ent, nm, prop, epos, uk, hint, prov, consts, fc,
                 Option.map (Word8Array.vector o Term_Digest.digest128_to_array) dopt,
                 map_filter dep_uk deps, declared ent)
        in map attach entries end
  in
    {file_path = thy_file_path, theory_longname = thy_name,
     theory_key = Universal_Key.key_of_theory' thy,
     migration = if wip then NONE else migration, entries = entries',
     (*get_theory refuses an unfinished theory*)
     theory_finished = can (Context.get_theory {long = true} thy) thy_name,
     declared_for_others =
       map (apfst (Universal_Key.key_of NONE context))
         (Declared_Interpretation.declared_for_others thy),
     position_report = position_report, tie_break_degraded = tie_break_degraded}
  end

(* Step 7 of interpret': the callbacks capturing context.  `config_cb` is the run's
   Config.lookup callback, made once by interpret_with_parallel from the user's context;
   it is threaded down as a value so that no cone node's context -- rebuilt from the
   node's own theory, reading the default -- can ever serve it. *)
fun interpret_file_callbacks (config_cb : Remote_Procedure_Calling.callback')
    (context : Context.generic) : Remote_Procedure_Calling.callback' list =
  let
    val su = Context_Callbacks.static_context_unpacker context
    val pu = PIDE_State.position_context_unpacker context
    val uk_cb = Universal_Key.make_universal_key_callback pu
    val theory_info_cb = Context_Callbacks.make_theory_long_name_and_path_callback su
    val desugar_cb = Explain_Term.make_desugar_callback context
    val resolve_notation_cb = Explain_Term.make_resolve_notation_callback context
    (* pu, not su: the query tool's show_defs threads a (file, offset)
       context through Semantic_Store.declaring_commands; the static unpacker
       accepts only nil and would fail to decode it. *)
    val declaring_commands_cb = make_declaring_commands_callback pu
  in
    [uk_cb, theory_info_cb, desugar_cb, resolve_notation_cb, config_cb,
     declaring_commands_cb, PIDE_State.make_command_at_position_callback context,
     make_links_callback (Context.proof_of context)]
  end

fun interpret_file_arg (driver : string)
      ({file_path, theory_longname, theory_key, migration, entries, theory_finished,
        declared_for_others, ...} : payload) : interpret_file_arg =
  {file_path = file_path, theory_longname = theory_longname, theory_key = theory_key,
   driver = driver, migration = migration, entries = entries,
   theory_finished = theory_finished, declared_for_others = declared_for_others}

(* The send half of interpret': build the tool callbacks and hand the enumerated
   entries to Python for the live interpretation (cache filter, then LLM for the
   rest).  `driver` is the "<Driver>[.<model>]" string resolved ONCE at the entry
   point (see interpretation_driver above); it is carried down as data, never re-read
   here -- this context is rebuilt from the cone node's own theory and would read the
   default.  `config_cb` is the Config.lookup callback made from that same resolution
   context, carried down for the same reason (interpret_file_callbacks). *)
fun send_for_interpretation (driver : string) (config_cb : Remote_Procedure_Calling.callback')
      (context : Context.generic) (payload : payload) : usage * usage =
  let
    val cmd = make_interpret_file_cmd (interpret_file_callbacks config_cb context)

    (* 8. Call RPC command *)
    val (_, _, current, cumulative) =
      Remote_Procedure_Calling.call_command cmd (interpret_file_arg driver payload)
        handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
          interpretation_rpc_error message
    val _ =
      if null (#entries payload) then ()
      else writeln (String.concat [
        "[Semantic_Embedding] ", #theory_longname payload, ": ", fmt_usage current,
        " (historical: ", fmt_usage cumulative, ")"])
  in
    (current, cumulative)
  end

(* A theory without entries is sent too: it may declare texts for other theories'
   entities, or have deleted the last of them, which only its status shows. *)
fun interpret' (driver : string) (config_cb : Remote_Procedure_Calling.callback')
    (migration : int option) (thy : theory) : usage * usage =
  let val context = Context.Theory thy
  in send_for_interpretation driver config_cb context (enumerate_entries migration context) end

(* Per-theory dry run (level 2 of Semantic_Store.dry_run): same enumeration as a live
   run, then the interpret_file_dry_run RPC -- Python returns two counts and does
   nothing else.  The first is the size of its seed set, a LOWER BOUND on the live
   run's work: this theory's changed / uncached entities.  Their dependents are not
   counted -- whether a change propagates is decided by the semantic change gate after
   re-interpretation, which a dry run never runs.  Exact at zero.  The second counts the
   texts for other theories' entities (the signature comment of `dry_run`).  No driver
   is involved: nothing runs. *)
fun dry_run_payload (payload : payload) : int * int =
  Remote_Procedure_Calling.call_command interpret_file_dry_run_cmd (interpret_file_arg "" payload)
  handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
    interpretation_rpc_error message

fun dry_run' (context : Context.generic) : int =
  #1 (dry_run_payload (enumerate_entries NONE context))

(* Theories that are never interpreted: `base_theories`, the kernel and code-generator
   base every HOL theory sits on. They are still TRAVERSED THROUGH -- see collect_cone.

   Infrastructure MARKING never excludes (archive/plans/INFRA_FILTER_REWORK_PLAN.md step 5, D7):
   excluding a marked theory hid its proof METHODS -- `cooper`, `mir`, `dlo` -- and
   marking gates the ENTITY judgement instead (D17).  Three of these four ARE marked;
   excluding them loses no method (not even `code_simp`) because all four are Main
   ancestors and is_infra_method (infra_filter.ML) drops every method declared in
   Main or an ancestor of it.  `base_theory_names` above exports the same list to
   Python. *)
fun is_excluded_theory thy =
  member (op =) base_theory_ids (Context.theory_identifier thy)

(* Whole ancestor cone of `roots`, in topological order (parents first), with a shared
   `seen` across roots so a common ancestor appears exactly once. Already-interpreted
   theories are included: interpret_cone turns them into relay tasks, so a work node still
   waits for its uninterpreted *transitive* ancestors.

   `seen` means "visited", nothing more. An excluded theory is walked through and merely not
   collected. Stopping at one -- as this used to -- left its non-excluded ancestors out of the
   cone entirely: a single-root collect of Elliptic_Axclass, whose sole import is the infra
   theory HOL-Decision_Procs.Reflective_Field, yielded a cone of one and interpreted it against
   an empty store; and HOL.Predicate / HOL.Lazy_Sequence / HOL.Limited_Sequence, which
   sit behind HOL.Code_Evaluation, were missed even by a full-AFP run. *)
fun collect_cone (roots : theory list) : theory list =
  let
    val seen = Inthashtab.empty 64
    fun collect thy acc =
      let val id = Context.theory_identifier thy
      in
        if Inthashtab.defined seen id then acc
        else
          let val _ = Inthashtab.update seen (id, ())
              val acc' = fold collect (Theory.parents_of thy) acc
          in if is_excluded_theory thy then acc' else thy :: acc' end
      end
  in rev (fold collect roots []) end

fun skip_interpreted (force : bool) thy = not force andalso is_interpreted thy

(* Fork one Future per cone node under Isabelle's own DAG scheduler, and join.
   This is Build.schedule_theories (Pure/Build/build.ML:168-176 in schedule_theories) --
   the code Isabelle uses to load theories in parallel -- specialised to per-node deps:
   Graph.schedule folds the cone in topological order and hands each node its immediate
   predecessors' futures, Task_Queue (a Task_Graph underneath) enforces transitivity, and
   the worker pool bounds concurrency at Multithreading.max_threads () = the REPL's
   -o threads=N.

   Failure policy is HARD CRASH, and Future supplies it: a job that raises cancels the
   shared `grp`, so every later task runs with ok = false and its body never executes
   (future.ML:230-245 in worker_exec, 448-458 in future_job); Par_Exn.release_first then
   reraises the first genuine (non-interrupt) exception (par_exn.ML:50-56).

   `body` is a parameter so the scheduler can be exercised by a test with a cheap body,
   with no network and no LLM spend. *)
fun schedule_dag (label : string) (body : theory -> unit -> 'a) (cone : theory list) : 'a list =
  if null cone then []
  else
    Thread_Attributes.uninterruptible_body (fn run =>
      let
        val id = Context.theory_identifier
        (* Keyed by the canonical theory identifier, not the long name: Graph.new_node raises
           DUP on a repeated key, and long-name uniqueness is an assumption we need not make.
           collect_cone already dedups on this same id. *)
        val nodes = fold (fn thy => Int_Graph.new_node (id thy, thy)) cone Int_Graph.empty

        (* Contract -- do not drop -- a parent that collect_cone excluded from the cone: walk
           through it to its nearest in-cone ancestors. Reachability in the resulting graph is
           then exactly `Theory.ancestors_of C ∩ cone`, i.e. what the deps used to be. Dropping
           the edge instead made Elliptic_Locale, whose sole import is the infra theory
           HOL-Decision_Procs.Reflective_Field, a zero-in-degree source that would be
           interpreted against an empty store; 182 cone theories lost at least one ancestor.
           The test is `not (Int_Graph.defined nodes ...)`, so whatever collect_cone excludes,
           for whatever reason, is contracted -- including any future exclusion.

           The memo MUST stay local to this call: in_cone_preds is a function of (thy, cone),
           not of thy alone. A structure-level memo would hand back a stale [] for
           Reflective_Field computed under a one-theory cone and silently reinstate the very
           bug this fixes -- besides racing, as Inthashtab is unsynchronised. *)
        val memo = Inthashtab.empty 64
        fun in_cone_preds thy =
          (case Inthashtab.lookup memo (id thy) of
            SOME ps => ps
          | NONE =>
              let
                val ps =
                  maps (fn p =>
                         if Int_Graph.defined nodes (id p) then [p] else in_cone_preds p)
                       (Theory.parents_of thy)
                val _ = Inthashtab.update memo (id thy, ps)
              in ps end)

        val graph = nodes |> fold (fn thy =>
              fold (fn q => Int_Graph.add_edge (id q, id thy)) (in_cone_preds thy)) cone

        val grp = Future.worker_subgroup ()   (* = Future.new_group (Future.worker_group ()) *)

        (* No sequential arm keyed on `max_threads () > 1`: upstream thy_info keeps one only
           for Thread_Data.is_virtual (ML embedded in the JVM, where there are no real
           threads), and our REPL is a standalone Poly/ML process -- thread_data.ML:43
           hard-codes is_virtual = false. Going through Future unconditionally is what gives
           us group cancellation on failure and an interrupt that lands on the join; a
           sequential arm would silently lose both. *)
        val futures = graph |> Int_Graph.schedule (fn deps => fn (_, thy) =>
          (singleton o Future.forks)
            {name = label ^ ":" ^ Context.theory_long_name thy,
             group = SOME grp,
             deps = map (Future.task_of o #2) deps,
             pri = 0, interrupts = true}
            (body thy))

        val results =
          (case Exn.capture_body (fn () => run Future.join_results futures) of
            Exn.Res res => res
          | Exn.Exn exn =>
             (if Exn.is_interrupt_proper exn then Future.cancel_group grp else ();
              Exn.reraise exn))
      in
        Par_Exn.release_first results
      end)

fun interpret_cone (driver : string) (config_cb : Remote_Procedure_Calling.callback')
      (force : bool) (migration : int option) (cone : theory list) : usage * usage =
  let
    (* An already-interpreted theory still gets a task: it relays the dependency edge on to
       its descendants without doing any work. *)
    fun body thy () =
      if skip_interpreted force thy then (zero_usage, zero_usage)
      else
        let val r = interpret' driver config_cb migration thy
            val _ = mark_interpreted thy
        in r end
    fun add2 ((c1, h1), (c2, h2)) = (add_usage (c1, c2), add_usage (h1, h2))
  in
    fold (fn r => fn acc => add2 (acc, r))
      (schedule_dag \<^unchecked_name>\<open>Semantic_Store.interpret\<close> body cone)
      (zero_usage, zero_usage)
  end

(* --- the position backfill (archive/plans/ENTITY_POSITION_PLAN.md §8) --- *)

type backfill_report =
  {theories: int, skipped: int, refused: int, hit_shortfall: int,
   enumerated: int, hit: int, missing: int,
   no_position: int, unreadable: int, line_mismatch: int}

val no_backfill : backfill_report =
  {theories = 0, skipped = 0, refused = 0, hit_shortfall = 0,
   enumerated = 0, hit = 0, missing = 0,
   no_position = 0, unreadable = 0, line_mismatch = 0}

fun add_backfill (a : backfill_report, b : backfill_report) : backfill_report =
  {theories = #theories a + #theories b, skipped = #skipped a + #skipped b,
   refused = #refused a + #refused b,
   hit_shortfall = #hit_shortfall a + #hit_shortfall b,
   enumerated = #enumerated a + #enumerated b,
   hit = #hit a + #hit b, missing = #missing a + #missing b,
   no_position = #no_position a + #no_position b,
   unreadable = #unreadable a + #unreadable b,
   line_mismatch = #line_mismatch a + #line_mismatch b}

fun string_of_backfill_report (r : backfill_report) =
  String.concatWith ", "
    [string_of_int (#theories r) ^ " theories written",
     string_of_int (#skipped r) ^ " skipped",
     string_of_int (#refused r) ^ " refused",
     string_of_int (#hit_shortfall r) ^ " hit-shortfall",
     "enumerated " ^ string_of_int (#enumerated r),
     "hit " ^ string_of_int (#hit r),
     "missing " ^ string_of_int (#missing r),
     "no-position " ^ string_of_int (#no_position r),
     "unreadable " ^ string_of_int (#unreadable r),
     "line-mismatch " ^ string_of_int (#line_mismatch r)]

(* What every per-theory sweep does before the passes diverge: skip a theory that is
   not persistent, then enumerate.  Shared by the position backfill and the entity
   dump (BUG_UNIVERSAL_KEY_SHORT_NAME_FIX_PLAN.md §B.3) so the two cannot drift on
   which theories they cover.  A WIP theory's records are a disposable cache
   (clean_wip deletes them), so neither pass has anything to do with one; the
   decision is made from the theory value in hand, with no store access.

   What a position-quality refusal MEANS is deliberately NOT shared -- see the two
   bodies below. *)
fun sweep_theory (pass : string) skip body thy =
  if not (Theory_Hash.is_persistent (Theory_Hash.hash_of thy)) then
    (warning (pass ^ ": skipping the non-persistent theory " ^
              Context.theory_long_name thy);
     skip ())
  else body (enumerate_entries NONE (Context.Theory thy))

(* One theory.  There is no skip and no mark (L9): a repeat pass rewrites the same
   bytes, so "resume" is "rerun".  A refusal (§8.6) and a line mismatch (§5.2) both
   mean "write nothing and count it"; backfill_cone raises at the end rather than on
   the first one, so the operator sees the full extent. *)
fun backfill_theory (thy : theory) : backfill_report =
  sweep_theory "backfill_positions"
    (fn () =>
      {theories = 0, skipped = 1, refused = 0, hit_shortfall = 0, enumerated = 0,
       hit = 0, missing = 0, no_position = 0, unreadable = 0, line_mismatch = 0})
    (fn {theory_longname, entries, position_report, tie_break_degraded, ...} : payload =>
    let
      val {no_file, unreadable, line_mismatch} = position_report
      fun report (theories, refused, hit_shortfall, hit, missing) : backfill_report =
        {theories = theories, skipped = 0, refused = refused,
         hit_shortfall = hit_shortfall,
         enumerated = length entries, hit = hit, missing = missing,
         no_position = no_file, unreadable = unreadable, line_mismatch = line_mismatch}
    in
      if tie_break_degraded then
        (warning ("backfill_positions: refusing " ^ theory_longname ^
                  " -- check_theorem_name_in_file degraded, so the source-order " ^
                  "tie-break picked the wrong occurrence (archive/plans/ENTITY_POSITION_PLAN.md §8.6)");
         report (0, 1, 0, 0, 0))
      else if line_mismatch > 0 then
        (warning ("backfill_positions: refusing " ^ theory_longname ^ " -- " ^
                  string_of_int line_mismatch ^ " positions disagree with Isabelle's " ^
                  "own line, which is a bug in Entity_Position, not in the sources");
         report (0, 0, 0, 0, 0))
      else
        let
          val (hit, missing) =
            Remote_Procedure_Calling.call_command backfill_positions_cmd
              {theory_longname = theory_longname,
               entries = map (fn entry => (#5 entry, #4 entry)) entries}
          (* §8.5's sharp form: a theory the store calls `finished` should have a
             record for essentially every entity it enumerates.  Zero hits means the
             recomputed keys are not the collected keys -- a different Isabelle, or a
             bug here -- and continuing would waste the rest of the sweep.  The
             threshold stays at exactly zero until the canary (§8.7) produces the
             hit-rate histogram; do not invent a percentage before then.  Under L9
             this need not run inside the write transaction: with no flag, a wasted
             pass costs only time. *)
          val shortfall =
            if hit = 0 andalso not (null entries) andalso is_interpreted thy then
              (warning ("backfill_positions: " ^ theory_longname ^ " is finished but " ^
                        "NONE of its " ^ string_of_int (length entries) ^ " enumerated " ^
                        "entities has a record -- the recomputed keys do not match the " ^
                        "collected ones (archive/plans/ENTITY_POSITION_PLAN.md §8.5)");
               1)
            else 0
          val _ = writeln (String.concat
            ["[Semantic_Embedding] ", theory_longname,
             ": enumerated ", string_of_int (length entries),
             ", hit ", string_of_int hit, ", missing ", string_of_int missing,
             ", no-position ", string_of_int no_file,
             ", unreadable ", string_of_int unreadable,
             ", line-mismatch ", string_of_int line_mismatch])
        in report (1, 0, shortfall, hit, missing) end
    end)
    thy

(* Process totals, not one run's: schedule_dag is parallel, so a per-theory delta
   would not be attributable.  A non-zero skip count means some internal name had no
   name-space entry and was left out of a key's XOR entirely
   (BUG_UNIVERSAL_KEY_SHORT_NAME_FIX_PLAN.md §A.4) -- the keys are then not comparable
   with keys computed where the name did resolve, so a non-zero count is a defect to
   chase, not a statistic. *)
fun report_constituents_totals () =
  let val {skipped, empty_name_fallback} = Universal_Key.constituents_totals () in
    writeln (String.concat
      ["[Semantic_Embedding] constituent-name totals for this process: ",
       string_of_int skipped, " names with no name-space entry, ",
       string_of_int empty_name_fallback, " propositions using the context's own theory"])
  end

fun backfill_cone (roots : theory list) : backfill_report =
  let
    val total =
      fold (fn r => fn acc => add_backfill (acc, r))
        (schedule_dag \<^unchecked_name>\<open>Semantic_Store.backfill_positions\<close>
           (fn thy => fn () => backfill_theory thy) (collect_cone roots))
        no_backfill
    val _ =
      if #refused total = 0 andalso #line_mismatch total = 0
         andalso #hit_shortfall total = 0 then ()
      else error ("backfill_positions stopped: " ^ string_of_int (#refused total) ^
                  " theories refused, " ^ string_of_int (#line_mismatch total) ^
                  " line mismatches, " ^ string_of_int (#hit_shortfall total) ^
                  " with no hits at all (archive/plans/ENTITY_POSITION_PLAN.md §8.5) -- " ^
                  string_of_backfill_report total)
    val _ = report_constituents_totals ()
  in total end


(* --- a connection held for a whole run --- *)

(* A connection of its own, held open for the whole of `body` and CLOSED afterwards,
   never released to the pool: what the host ties to it (the interpretation lock, a
   migration context) goes when the socket goes, so an interrupt anywhere in `body`
   releases it too.  The finaliser is armed before the connection exists, and the
   connect-and-record step is one uninterruptible bubble in which `get_connection` (it
   may launch a host) stays interruptible through `run`: no interrupt can leave a
   connection unguarded. *)
fun with_held_connection (body : Remote_Procedure_Calling.connection -> 'a) : 'a =
  let val conn : Remote_Procedure_Calling.connection option Unsynchronized.ref =
        Unsynchronized.ref NONE
  in
    \<^try>\<open>
      body (Thread_Attributes.uninterruptible_body (fn run =>
              let val c = run Remote_Procedure_Calling.get_connection ()
              in conn := SOME c; c end))
    finally
      (case ! conn of
        SOME c => (try Remote_Procedure_Calling.close_connection c; ())
      | NONE => ())\<close>
  end

(* --- the migration context (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1) --- *)

val begin_migration_cmd :
    (bool * (string * Theory_Hash.hash) list, int) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.begin_migration\<close>,
  arg_schema = MessagePackBinIO.Pack.packPair (MessagePackBinIO.Pack.packBool,
    MessagePackBinIO.Pack.packList (MessagePackBinIO.Pack.packPair
      (MessagePackBinIO.Pack.packString, MessagePackBinIO.Pack.packBytes))),
  ret_schema = MessagePackBinIO.Unpack.unpackInt,
  callback = [], timeout = NONE}

val end_migration_cmd : (int, string list) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.end_migration\<close>,
  arg_schema = MessagePackBinIO.Pack.packInt,
  ret_schema = MessagePackBinIO.Unpack.unpackList MessagePackBinIO.Unpack.unpackString,
  callback = [], timeout = NONE}

(* Open a run's migration context on `conn`, the connection the run holds for its whole
   length; Python drops the context when `conn` closes.  It is built from the (long
   name, current hash) pairs of the cone and the base theories.  Returns its handle,
   which the payload of each persistent theory carries. *)
fun begin_migration (conn : Remote_Procedure_Calling.connection) (dry : bool)
      (cone : theory list) : int =
  Remote_Procedure_Calling.call_command' begin_migration_cmd conn
    (dry, map (fn thy => (Context.theory_long_name thy, Theory_Hash.hash_of thy))
              (base_theories @ cone))
  handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
    interpretation_rpc_error message

(* Close the run's side of it and print the per-kind summary Python returns. *)
fun end_migration (conn : Remote_Procedure_Calling.connection) (migration : int) : unit =
  List.app writeln (Remote_Procedure_Calling.call_command' end_migration_cmd conn migration
    handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
      interpretation_rpc_error message)

(* Level 1 of the dry run, and the very filter interpret_with_parallel applies: the
   theories in the ancestor cone of `roots` that still need interpretation.  Private
   since the dry run became the system's one workload metering (CHECK_OUTDATE_PLAN.md
   §8); the name survives because interpret_with_parallel's "same set ... by
   construction" comment leans on it. *)
fun plan_interpretation (force : bool) (cone : theory list) : theory list =
  let
    val n = length cone
    (* One is_interpreted RPC per cone theory, sequentially: worth announcing. *)
    val _ = writeln (String.concat [
      "[Semantic_Embedding] Checking which of the ", string_of_int n,
      (if n = 1 then " theory" else " theories"),
      " in the cone are already interpreted..."])
  in filter_out (skip_interpreted force) cone end

(* Mode 4 / dry run -- see the signature comment.  Level 2 reuses schedule_dag: dry
   bodies neither mark nor skip (level 1 already picked the work set).  Without `migrate`
   enumeration does not depend on ancestors' state, so the edges merely bound
   concurrency.  With it they also ORDER the dry steps: a descendant's step reads the
   pass-1 outcomes its ancestors recorded in the migration context
   (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.6), and the dry-run RPC is
   synchronous -- so this must stay an ancestors-first schedule. *)
fun dry_run (force : bool) (migrate : bool) (roots : theory list) : string list * int * int =
  let
    val cone = collect_cone roots
    val work = plan_interpretation force cone
    val m = length work
    val _ =
      if m = 0 then ()
      else writeln (String.concat [
        "[Semantic_Embedding] Enumerating and cache-filtering entities of ",
        string_of_int m, (if m = 1 then " theory..." else " theories...")])
    (* Theory channel: enumerate once per theory and count via the RPC. *)
    fun count migration =
      schedule_dag \<^unchecked_name>\<open>Semantic_Store.dry_run\<close>
        (fn thy => fn () =>
          dry_run_payload (enumerate_entries migration (Context.Theory thy)))
        work
    (* A dry run takes no lock (D8), so its migration context lives on a connection of
       its own (§3.1). *)
    val counts =
      if migrate then
        with_held_connection (fn conn =>
          let
            val migration = begin_migration conn true cone
            val counts = count (SOME migration)
            val _ = end_migration conn migration
          in counts end)
      else count NONE
  in
    (map Context.theory_long_name work, fold (curry op + o #1) counts 0,
     fold (curry op + o #2) counts 0)
  end

(* --- the interpretation lock (SEMANTIC_CHANGE_GATE_PLAN.md §8) --- *)

val try_acquire_cmd : (unit, bool) Remote_Procedure_Calling.command = {
  name = \<^unchecked_name>\<open>Semantic_Store.try_acquire_interpretation_lock\<close>,
  arg_schema = MessagePackBinIO.Pack.packUnit,
  ret_schema = MessagePackBinIO.Unpack.unpackBool,
  callback = [], timeout = NONE}

(* The lock is owned by a connection held for the whole run (with_held_connection): the
   host releases the lock when the socket goes.  `body` gets that connection, on which a
   run with the migration switch on opens its migration context. *)
fun with_interpretation_lock' (body : Remote_Procedure_Calling.connection -> 'a)
    : 'a option =
  with_held_connection (fn c =>
    if (Remote_Procedure_Calling.call_command' try_acquire_cmd c ()
          handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
            interpretation_rpc_error message)
    then SOME (body c) else NONE)

fun with_interpretation_lock (body : unit -> 'a) : 'a option =
  with_interpretation_lock' (fn _ => body ())

(* The startup check of a cone run (SEMANTIC_CHANGE_GATE_PLAN.md §5.6): Python resolves
   the embedding configuration through `config_cb` -- the very Config.lookup callback
   interpret_file carries, so the check judges the configuration the prefilter will use
   -- and, when it is unconfigured, tells the user once and switches the run's prefilter
   off (the flag reaches the run's theories once the lock creates the run's state, §13
   step 7).  A configuration problem never fails the run; only an RPC-level failure
   surfaces, as interpret_file's would. *)
fun check_embedding_service (config_cb : Remote_Procedure_Calling.callback') : unit =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Store.check_embedding_service\<close>,
     arg_schema = MessagePackBinIO.Pack.packUnit,
     ret_schema = MessagePackBinIO.Unpack.unpackUnit,
     callback = [config_cb],
     timeout = NONE} ()
  handle Remote_Procedure_Calling.Remote_Calling_Failure {message, ...} =>
    interpretation_rpc_error message

(* Interpret the merged ancestor cone of `roots` under one DAG, at the width the REPL was
   started with (-o threads=N). *)
(* `cfg_context` is the context whose `declare [[Semantic_Embedding.interpretation_driver]]`
   governs this run.  It is a SEPARATE parameter because the roots are theories, which do
   not carry a declaration made in a proof or a local theory (and
   make_interpret_theory_callback resolves its roots from theory NAMES).  Resolving here,
   once, is also what keeps the whole cone on one driver (see interpretation_driver's
   comment). *)
local

fun interpret_with_parallel' (cfg_context : Context.generic) (force : bool)
      (migrate : bool) (conn : Remote_Procedure_Calling.connection)
      (roots : theory list) : unit =
  let
    val driver = Config.get_generic cfg_context interpretation_driver
    (* The run's one Config.lookup callback, built here from the same context as the
       driver (D5) and threaded down as a value: a cone node's context cannot stand in
       for it. *)
    val config_cb = Config.make_config_lookup_callback
                      (Context_Callbacks.static_context_unpacker cfg_context)
    val cone = collect_cone roots
    (* On the lock's connection, before the nothing-to-do branch: a resume reaches
       end_migration below too (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md §3.1). *)
    val migration = if migrate then SOME (begin_migration conn false cone) else NONE
    (* Same set plan_interpretation reports, by construction: the command shows the user
       a count, then this runs the work.  `cone` itself is still needed below -- interpret_cone
       turns its already-interpreted nodes into relay tasks so a work node waits for its
       uninterpreted transitive ancestors. *)
    val work = filter_out (skip_interpreted force) cone
    val n_units = length work
    (* Progress the user asked for, not opt-in diagnostics -- so NOT the
       Semantic_Store_verbose-gated `vtracing` (with the gate off this run reported nothing
       at all in Isabelle, which is how a silent failure stayed silent), and NOT `tracing`
       either: tracing is capped by `editor_tracing_messages` (default 1000) and exceeding
       it pops Isabelle's own blocking "Tracing paused" dialog (isabelle_process.ML:29-54 in
       update_tracing), which a large cone would hit.  writeln has no such cap. *)
    fun vtr msg = writeln msg
    val theories = Int.toString n_units ^ (if n_units = 1 then " theory" else " theories")
    (* Opening block: says what the run is FOR, in words.  Emitted once, before any
       parallel work, so it is the one multi-line message that cannot be interleaved. *)
    val _ = if n_units = 0 then () else
      vtr (String.concat [
        "[Semantic_Embedding] Interpreting ", theories, ": each constant, theorem, type and ",
        "locale that has no up-to-date English interpretation gets one, which is stored in the ",
        "semantic database.\n",
        "Interrupting is safe -- interpretations are saved as they arrive, and re-running resumes."])
    (* Once per run, before any theory starts, and only when something will run: a run
       that has nothing to interpret has no prefilter to configure. *)
    val _ = if n_units = 0 then () else check_embedding_service config_cb

    (* Nothing to do (the common resume case): do not build a graph or fork relay tasks. *)
    val (total, hist) =
      if null work then (zero_usage, zero_usage)
      else interpret_cone driver config_cb force migration cone
    val _ = Option.app (end_migration conn) migration

    val _ = vtr (String.concat [
        "[Semantic_Embedding] Done: ", theories, ". This run cost ",
        fmt_usage total, "; everything spent on these theories so far: ",
        fmt_usage hist, "."])
  in
    ()
  end

in

(* Every live run goes through the lock -- the unlocked body above is reachable from
   nowhere else; a dry run never does (D8). *)
fun interpret_with_parallel cfg_context force migrate roots =
  with_interpretation_lock' (fn conn =>
    interpret_with_parallel' cfg_context force migrate conn roots)

end

val lock_busy_error =
  "run_semantic_interpretation: another semantic interpretation run is in progress on \
  \this database. Wait for it to finish, then run the command again."

(* Called by Interpretation_Lock_Test only; run_semantic_interpretation is the one user
   command on this path, so its text is reused deliberately (D17). *)
fun interpret force context =
  (case interpret_with_parallel context force false [Context.theory_of context] of
    SOME () => ()
  | NONE => error lock_busy_error)

fun make_interpret_theory_callback (ctxt_unpack : Context_Callbacks.context_unpacker)
    : Remote_Procedure_Calling.callback' =
  Remote_Procedure_Calling.mk_callback {
    name = \<^unchecked_name>\<open>Semantic_Store.interpret_theories\<close>,
    on_interrupt = Remote_Procedure_Calling.Reraise,
    arg_schema = MessagePackBinIO.Unpack.unpackTuple5
      (ctxt_unpack,
       MessagePackBinIO.Unpack.unpackList MessagePackBinIO.Unpack.unpackString,
       MessagePackBinIO.Unpack.unpackBool, MessagePackBinIO.Unpack.unpackBool,
       MessagePackBinIO.Unpack.unpackBool),
    ret_schema = MessagePackBinIO.Pack.packTuple3
      (MessagePackBinIO.Pack.packList MessagePackBinIO.Pack.packString,
       MessagePackBinIO.Pack.packInt, MessagePackBinIO.Pack.packInt),
    function = fn (context, names, force, dry, include_context) =>
      let
        val ctxt = Context.proof_of context
        val named = map (fn name => Theory.resolve_theory ctxt (name, Position.none)) names
        (* include_context adds the background theory of the caller's context
           (CHECK_OUTDATE_PLAN.md §8 "aoa 启动的 context 根", its "包含当前 theory 自身"
           half): no fact of a proof context is interpreted, they are linked at query
           time (LINK_LAYER_PLAN.md D9, D39, D58, §4.2). *)
        val roots = named @ (if include_context then [Context.theory_of context] else [])
        (* As in interpret_command.ML and semantic_interpretation_app.ML: push the
           hash->name map to Python before interpreting, or Python cannot resolve the
           ancestor theories the cone sweeps in.  store_theory_hash walks
           Theory.nodes_of, so the roots cover the whole cone. *)
        val _ = List.app Theory_Hash_Store.store_theory_hash roots
      in
        if dry then dry_run force false roots
        else
          (* `context` for the config read whatever the roots are: only the
             caller's context carries its interpretation_driver declaration. *)
          (* A live run reports no numbers -- the dry run is the one workload
             metering.  ~1 says "not counted", distinct from a genuine ([], 0, 0)
             nothing-to-do dry-run report.  Lock busy: the caller (aoa's startup
             check, _auto_embed) goes on with what is stored (D8). *)
          ((case interpret_with_parallel context force false roots of
              SOME () => ()
            | NONE => writeln
                "[Semantic_Embedding] Another semantic interpretation run is in progress \
                \on this database; skipping the automatic update. The proof continues \
                \with the interpretations already stored.");
           ([], ~1, ~1))
      end,
    timeout = NONE
  }

(* --- Theorem cache update hook --- *)

fun update_thm_cache thy =
  let
    val {entries = cached, intro = cached_intro, elim = cached_elim,
         induct = cached_induct, case_ = cached_case, facts = cached_facts} = Thm_Cache.get thy
    val current_facts = Global_Theory.facts_of thy
    val new_facts = Facts.dest_static false [cached_facts] current_facts
  in
    if null new_facts then NONE
    else let
      val t0 = Time.now ()
      val context = Context.Theory thy
      val {is_infra_thm, is_infra_induct_thm, ...} = Infra_Filter.gen_infra_filters context
      val new_entries = process_facts_into_cache context is_infra_thm new_facts
      val unique_new = dedup_against cached new_entries
      (* Single delta scan: classify the new theorem entries into the four rule
         buckets by O(1) retag (no Facts rescan, no key recompute).  retag is
         injective and unique_new is uk-unique, so the per-kind appends stay uk-unique
         without a further dedup_against — matching the `entries` append above.  Post-
         caching #concealed/is_hidden re-validation is intentionally NOT performed,
         matching the monotonic Thm_Cache theorem semantics (see plan risk 6). *)
      val (ni, nl, nn, nc) = classify_rule_entries is_infra_induct_thm unique_new
      val _ = vtracing_global thy (String.concat [
        "[Semantic_Embedding] Thm_Cache updated: ", Int.toString (length unique_new), " new entries (",
        Int.toString (length cached + length unique_new), " total) in ",
        Int.toString (Time.toMilliseconds (Time.- (Time.now (), t0))), "ms"])
    in
      SOME (Thm_Cache.put {
        entries = cached @ unique_new,
        intro = cached_intro @ ni,
        elim = cached_elim @ nl,
        induct = cached_induct @ nn,
        case_ = cached_case @ nc,
        facts = current_facts
      } thy)
    end
  end

val _ = Theory.setup (Theory.at_begin update_thm_cache #> Theory.at_end update_thm_cache)

local open MessagePackBinIO.Pack MessagePackBinIO.Unpack in

fun pack_search_domain ContextAll =
      packPair (packInt, packUnit) (0, ())
  | pack_search_domain (ContextExtended extras) =
      packPair (packInt, packList (packPair (packBytes, packString))) (1, extras)
  | pack_search_domain (Restricted keys) =
      packPair (packInt, packList packBytes) (2, keys)

fun embed_all_missing (context : Context.generic) : unit =
  Remote_Procedure_Calling.call_command
    {name = \<^unchecked_name>\<open>Semantic_Embedding.embed_all_missing\<close>,
     arg_schema = packUnit,
     ret_schema = unpackUnit,
     (* Config.lookup is a per-command callback, NOT global: without it the Python
        handler's Semantic_Store_verbose lookup fails. *)
     callback = [Config.make_config_lookup_callback
                   (Context_Callbacks.static_context_unpacker context)],
     timeout = NONE} ()

fun query_knn (context : Context.generic) =
  let
    val su = Context_Callbacks.static_context_unpacker context
    val other_callbacks = [
      make_interpret_theory_callback su,
      Context_Callbacks.make_theory_long_name_callback su,
      Config.make_config_lookup_callback su
    ]
    (* the entity callbacks are built per call: each call is its own call_command *)
    fun cmd callbacks : (string * int * Universal_Key.entity_kind list *
               search_domain * string list * string list * string list * string list * string,
               (real * Universal_Key.entity) list * string list)
              Remote_Procedure_Calling.command = {
      name = \<^unchecked_name>\<open>Semantic_Embedding.query_knn\<close>,
      arg_schema = packTuple9 (packString, packInt,
                     packList Universal_Key.pack_entity_kind',
                     pack_search_domain,
                     packList packString, packList packString,
                     packList packString, packList packString,
                     packString (* target_type, "" = no filter; only honoured by
                                   induction/case-split rule kinds *)),
      ret_schema = unpackPair (
                     unpackList (unpackPair (unpackReal, Universal_Key.unpack_entity)),
                     unpackList unpackString),
      callback = callbacks,
      timeout = NONE
    }
  in
    fn {query_text, k, kinds, domain, term_patterns, type_patterns,
        theories_include, name_contains, target_type} =>
      Remote_Procedure_Calling.call_command
        (cmd (make_entity_callbacks context (K true) su @ other_callbacks))
        (query_text, k, kinds, domain, term_patterns, type_patterns,
         theories_include, name_contains, target_type)
  end

end (*local MessagePack*)

end
