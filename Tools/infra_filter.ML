signature INFRA_FILTER = sig
  val smart_size_of_term : term -> int
  (*The judgement on a constant.  The string names the rule that decided, for
    diagnostics.  Uninterpreted and Infra both deny the constant a record and an
    interpretation; only Infra cascades, i.e. makes every theorem mentioning the
    constant infrastructure.*)
  datatype const_verdict = Kept | Uninterpreted of string | Infra of string
  val why_of_verdict : const_verdict -> string option
  (* True if the theory is marked, with either verdict: a member of the
     enumerated table of theory long names (marked_theories below).  Whole-theory
     predicate for callers that want to exclude a theory outright (e.g. the
     AoA-learning target scope), complementing the per-entity filters. *)
  val is_marked_theory : theory -> bool
  val gen_infra_filters : Context.generic ->
    {is_uninterpreted_const: string -> bool,
     is_infra_thm: string * thm -> bool,
     is_infra_induct_thm: string * thm -> bool,
     is_infra_type: string -> bool,
     is_infra_class: string -> bool,
     is_infra_locale: string -> bool,
     is_infra_dynamic_fact: string -> bool,
     is_infra_method: string -> bool,
     (* The theorem drops driven by declarations and by search_visibility only
        (see the definition); NONE when none can fire, so callers gate on its
        presence. *)
     is_declared_infra_thm: (string * thm -> bool) option,
     (* Which rule decided.  `is_uninterpreted_const` and the cascade are the two
        projections of the constant verdict; `is_infra_thm` is `is_some` of the
        theorem rule.  A cascade rejection reads "const:<name>" -- ask
        `infra_const_rule` again to learn why that constant is infrastructure. *)
     infra_const_rule: string -> const_verdict,
     infra_thm_rule: string * thm -> string option}
end

structure Infra_Filter : INFRA_FILTER = struct

val smart_size_of_term = smart_size_of_term (* from Performant_Isabelle_ML *)

datatype const_verdict = Kept | Uninterpreted of string | Infra of string

fun why_of_verdict Kept = NONE
  | why_of_verdict (Uninterpreted why) = SOME why
  | why_of_verdict (Infra why) = SOME why

fun name_of_verdict Kept = "kept"
  | name_of_verdict (Uninterpreted _) = "uninterpreted"
  | name_of_verdict (Infra _) = "infrastructure"

(* Theories whose own entities get no record and are not retrievable, whatever
   their kind -- except proof methods, which D17 keeps.  The table's value is
   the verdict on the theory's CONSTANTS:
   Infra makes them cascade (any theorem whose statement mentions one is
   dropped too, via is_infra_thm); Uninterpreted leaves downstream theorems
   untouched -- and, since the marking is consulted before the built-in rules,
   it also switches off any cascade those rules would have imposed on the
   theory's hidden or lifting-generated constants (SSymb's Abs_symbol moved from
   Infra "hidden" to Uninterpreted; nothing outside SSymb mentions it).
   The marking is an ENUMERATED table of theory LONG names:
   - long names, because a base name is not an identity — the AFP has its own
     `Cooper` and `Approximation`, both ordinary mathematics;
   - enumeration rather than "session default plus exceptions", because a
     theory added upstream then defaults to ordinary mathematics: machinery
     shows up as visible store noise, which is repairable, whereas a session
     default deletes mathematics silently (the Algebra_Aux incident).
   Composition (53 names).  Infra (52):
   - 15 marked HOL-Decision_Procs theories — reflected-syntax machinery behind
     decision procedures.  The session's ordinary-mathematics theories
     (Algebra_Aux, Polynomial_List, DP_Library, Approximation,
     Approximation_Bounds, Rat_Pair) are deliberately NOT here; per-theory
     rationale in archive/plans/DECISION_PROCS_INFRA_THEORY_LIST.md.
   - 23 tool-support theories (Quickcheck/Nitpick/SMT internals, code-generator
     bridges, HOL-Real_Asymp's expansion engine), each vetted against AFP
     statement-level citations; evidence table in archive/plans/TOOL_THEORY_MARKING_LIST.md.
     `HOL.Random`, `HOL.Predicate_Compile` and `HOL.Code_Numeral` are
     deliberately absent — AFP entries state lemmas about their constants.
   - 12 cvc5 proof-reconstruction theories new in Isabelle2026 (`HOL.SMT_CVC`, imported
     by Main; `HOL.SMT_CVC_Real`, by Complex_Main; the ten `HOL.Alethe_*` rewrite
     theories), vetted the same way (2026-11-11): their only constants, the cvc_*
     list operators of Alethe_Rare_Nary_Ops, occur in no AFP 2026-10-26 theory and
     nowhere in Isabelle outside the Alethe/SMT tooling.
   - `Minilang.Minilang`: internal proof-language plumbing (TAG/GOAL/PROTECT/
     ISO_* constants + their _def lemmas); `hide_const (open)` only hides the
     short names, the fully-qualified names still leak.
   - `HOL.Code_Evaluation`: evaluation-oracle plumbing.
   Uninterpreted (1): see uninterpreted_theories below. *)
val infra_theories = [
  (* HOL-Decision_Procs, marked (15) *)
  "HOL-Decision_Procs.Commutative_Ring",
  "HOL-Decision_Procs.Commutative_Ring_Complete",
  "HOL-Decision_Procs.Reflective_Field",
  "HOL-Decision_Procs.Conversions",
  "HOL-Decision_Procs.Cooper",
  "HOL-Decision_Procs.Ferrack",
  "HOL-Decision_Procs.MIR",
  "HOL-Decision_Procs.Reflected_Multivariate_Polynomial",
  "HOL-Decision_Procs.Dense_Linear_Order",
  "HOL-Decision_Procs.Parametric_Ferrante_Rackoff",
  "HOL-Decision_Procs.Decision_Procs",
  "HOL-Decision_Procs.Commutative_Ring_Ex",
  "HOL-Decision_Procs.Approximation_Ex",
  "HOL-Decision_Procs.Approximation_Quickcheck_Ex",
  "HOL-Decision_Procs.Dense_Linear_Order_Ex",
  (* tool support (23) *)
  \<^unchecked_name>\<open>HOL.Quickcheck_Exhaustive\<close>,
  \<^unchecked_name>\<open>HOL.Quickcheck_Narrowing\<close>,
  \<^unchecked_name>\<open>HOL.Quickcheck_Random\<close>,
  \<^unchecked_name>\<open>HOL.Random_Pred\<close>,
  \<^unchecked_name>\<open>HOL.Random_Sequence\<close>,
  \<^unchecked_name>\<open>HOL.Lazy_Sequence\<close>,
  \<^unchecked_name>\<open>HOL.Limited_Sequence\<close>,
  \<^unchecked_name>\<open>HOL.Nitpick\<close>,
  \<^unchecked_name>\<open>HOL.Nunchaku\<close>,
  \<^unchecked_name>\<open>HOL.SMT\<close>,
  \<^unchecked_name>\<open>HOL.Meson\<close>,
  \<^unchecked_name>\<open>HOL.Metis\<close>,
  \<^unchecked_name>\<open>HOL.Record\<close>,
  \<^unchecked_name>\<open>HOL.Typerep\<close>,
  \<^unchecked_name>\<open>HOL.Extraction\<close>,
  "HOL-Library.Code_Test",
  "HOL-Library.Code_Lazy",
  "HOL-Library.Code_Target_Nat",
  "HOL-Library.Code_Target_Int",
  "HOL-Library.Code_Cardinality",
  \<^unchecked_name>\<open>Tools.Code_Generator\<close>,
  "HOL-Real_Asymp.Multiseries_Expansion",
  "HOL-Real_Asymp.Lazy_Eval",
  (* Isabelle2026 cvc5 proof reconstruction (12) *)
  \<^unchecked_name>\<open>HOL.SMT_CVC\<close>,
  \<^unchecked_name>\<open>HOL.SMT_CVC_Real\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Arith_Real_Rewrites\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Arith_Rewrites_Lemmas\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Arith_Rewrites\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Boolean_Rewrites_Lemmas\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Boolean_Rewrites\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Builtin_Rewrites\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_cvc5_Rewrites\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Rare_Interface\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_Rare_Nary_Ops\<close>,
  \<^unchecked_name>\<open>HOL.Alethe_UF_Rewrites\<close>,
  (* proof-language / evaluation plumbing (2) *)
  \<^unchecked_name>\<open>Minilang.Minilang\<close>,
  \<^unchecked_name>\<open>HOL.Code_Evaluation\<close>]

(* `Performant_Isabelle_HOL.SSymb`: runtime symbols.  Its constants (the digits
   Z, A..F, mk_symbol) are process-local numerals with nothing to interpret, and
   its own lemmas are statements about those numerals; but a downstream theorem
   mentioning a symbol (phi-system's aggregate lemmas over named fields) is
   ordinary mathematics and must not be dropped. *)
val uninterpreted_theories = [\<^unchecked_name>\<open>Performant_Isabelle_HOL.SSymb\<close>]

val marked_theories =
  Symtab.make
    (map (rpair (Infra "infra_theory")) infra_theories @
     map (rpair (Uninterpreted "uninterpreted_theory")) uninterpreted_theories)

fun is_marked_theory thy =
  Symtab.defined marked_theories (Context.theory_long_name thy)

(* User-declared entities (via `declare [[infra_constant c ...]]`,
   `declare [[uninterpreted_constant c ...]]`, `declare [[infra_type T ...]]`,
   `declare some_lemma[infra_thm]`), consulted by `gen_infra_filters` below.
   Constants map to their declared verdict (never Kept: no attribute produces it);
   types are a name set.  A later declaration of the same constant replaces the
   earlier one, as `simp`/`simp del` do; on theory merge a conflict keeps the
   first parent's verdict and warns.
   Theorems are stored as the *thm itself* in an `iNet` discrimination net keyed by
   proposition (NOT by name): a fact attribute receives the morphism-transformed thm at
   each locale interpretation, so storing the thm records the per-interpretation EXPORTED
   theorem `I.foo` — which a name (the stale `local.foo` hint, never re-stamped by the
   morphism) cannot.  Matching is by proposition (`Thm.eq_thm_prop`), exactly as Isabelle's
   own `named_theorems`.  A constant declared `infra_constant` behaves identically to a
   built-in infra constant (e.g. `Minilang.*`): filtered AND cascading to every theorem
   whose statement mentions it (via `cascades_const` feeding `is_infra_thm`). *)
fun merge_verdict name (v1, v2) =
  if v1 = v2 then raise Symtab.SAME
  else (warning ("Constant " ^ quote name ^ " is declared " ^ name_of_verdict v1 ^
                 " in one parent theory and " ^ name_of_verdict v2 ^
                 " in another; keeping " ^ name_of_verdict v1 ^ ", from the first parent");
        v1)

structure Infra_Decl = Generic_Data (
  type T = const_verdict Symtab.table * thm iNet.net * Symtab.set   (* consts, thms, types *)
  val empty = (Symtab.empty, iNet.empty, Symtab.empty)
  fun merge ((c1,t1,y1),(c2,t2,y2)) =
    (Symtab.join merge_verdict (c1,c2),
     iNet.merge Thm.eq_thm_prop (t1,t2),
     Symtab.merge (K true) (y1,y2))
)

(* `infra_constant`/`uninterpreted_constant`/`infra_type` are no-fact declarations
   (`declare [[infra_constant c ...]]`): constants/types cannot carry attributes, and
   `Args.const`/`Args.type_name` resolve the GLOBAL entity at parse time, closing over
   the interned name — immune to locale morphism replay.  `infra_thm`, by contrast, is
   an ordinary fact attribute
   (`declare some_lemma[infra_thm]`): the locale morphism transforms the *thm* (not its
   name tag), so storing the thm itself records the per-interpretation exported theorem and
   is locale-safe.  The declaration is always honoured; since matching is by proposition we
   additionally WARN on a trivially-shaped proposition (reflexivity / `True`), which would
   also suppress every same-statement lemma from retrieval.  (An earlier `[[infra_thm name]]`
   arg form stored a fact-name token that locale interpretation re-resolves globally and
   aborted on locale-local facts; and a name-hint variant silently recorded the stale
   `local.foo` and did nothing on interpretation.) *)
fun infra_decl_attr add = Thm.declaration_attribute (K (Infra_Decl.map add))

(* A proposition whose retrieval value is nil and which would over-match by proposition:
   `True`, reflexive HOL equality `t = t`, reflexive Pure `t \<equiv> t` / `A \<Longrightarrow> A`. *)
fun is_trivial_prop t =
  (case t of
     Const(\<^const_name>\<open>Trueprop\<close>, _) $ Const(\<^const_name>\<open>True\<close>, _) => true
   | Const(\<^const_name>\<open>Trueprop\<close>, _) $ (Const(\<^const_name>\<open>HOL.eq\<close>, _) $ a $ b) =>
       a aconv b
   | Const(\<^const_name>\<open>Pure.eq\<close>, _) $ a $ b => a aconv b
   | Const(\<^const_name>\<open>Pure.imp\<close>, _) $ a $ b => a aconv b
   | _ => false)

(* Each attribute accepts an optional leading `del` to UNdeclare (remove from the set/net)
   rather than add — mirroring `simp`/`simp del`. *)
val del_flag = Scan.lift (Scan.optional (Args.del >> K true) false)

(* One parser for both constant attributes; `del` clears the verdict whichever
   attribute set it. *)
fun const_decl_attr verdict =
  (del_flag -- Scan.repeat1 (Args.const {proper = true, strict = false})) >>
    (fn (del, ns) => infra_decl_attr (fn (c,t,y) =>
       (fold (if del then Symtab.delete_safe else fn n => Symtab.update (n, verdict)) ns c,
        t, y)))

val _ = Theory.setup (
  Attrib.setup \<^binding>\<open>infra_constant\<close> (const_decl_attr (Infra "declared"))
    "declare (or, with `del`, undeclare) constants as semantic-retrieval infrastructure: \
    \no record, and every theorem mentioning one is infrastructure too" #>
  Attrib.setup \<^binding>\<open>uninterpreted_constant\<close> (const_decl_attr (Uninterpreted "declared"))
    "declare (or, with `del`, undeclare) constants as not worth a semantic record; \
    \theorems mentioning them are unaffected" #>
  Attrib.setup \<^binding>\<open>infra_type\<close>
    ((del_flag -- Scan.repeat1 (Args.type_name {proper = true, strict = false})) >>
      (fn (del, ns) => infra_decl_attr (fn (c,t,y) =>
         (c, t, fold (if del then Symtab.remove_set else Symtab.insert_set) ns y))))
    "declare (or, with `del`, undeclare) types as semantic-retrieval infrastructure" #>
  Attrib.setup \<^binding>\<open>infra_thm\<close>
    (del_flag >>
      (fn del => Thm.declaration_attribute (fn th => fn context =>
       let val th' = Thm.trim_context th
           (* honour the declaration either way; warn only when ADDING a trivially-shaped
              proposition, since matching is by proposition (it would also suppress every
              same-statement lemma from retrieval) *)
           val _ = if not del andalso is_trivial_prop (Thm.prop_of th')
                   then warning ("infra_thm on a trivially-shaped theorem " ^
                          quote (Syntax.string_of_term (Context.proof_of context)
                                   (Thm.prop_of th'))
                          ^ "; matching is by proposition, so this also suppresses every \
                            \same-statement lemma from retrieval")
                   else ()
       in Infra_Decl.map (fn (c,t,y) =>
            (c, (if del then iNet.delete_term_safe else iNet.insert_term_safe)
                  Thm.eq_thm_prop (Thm.full_prop_of th', th') t, y)) context
       end)))
    "declare (or, with `del`, undeclare) a theorem as semantic-retrieval infrastructure")

fun gen_infra_filters (context : Context.generic) =
  let
    (* User-declared entities (see `Infra_Decl` above). *)
    val (decl_consts, decl_thms, decl_types) = Infra_Decl.get context
    val has_thm_decls = not (iNet.is_empty decl_thms)
    fun is_declared_infra_const name =
      (case Symtab.lookup decl_consts name of SOME (Infra _) => true | _ => false)
    val has_infra_const_decls = Symtab.exists (fn (_, Infra _) => true | _ => false) decl_consts
    (* membership by proposition: structural candidates from the net, then exact aconv.
       Short-circuits to zero work (no full_prop_of / match) when nothing is declared. *)
    fun decl_infra_thm thm =
      has_thm_decls andalso
      exists (fn t => Thm.eq_thm_prop (t, thm))
        (iNet.match_term decl_thms (Thm.full_prop_of thm))
    val type_space = Context.cases Sign.type_space Proof_Context.type_space context
    val consts = Context.cases Sign.consts_of Proof_Context.consts_of context
    val const_space = Consts.space_of consts
    val facts = Context.cases Global_Theory.facts_of Proof_Context.facts_of context
    val fact_space = Facts.space_of facts
    val class_space = Context.cases Sign.class_space Proof_Context.class_space context
    val locale_space = Locale.locale_space (Context.theory_of context)
    fun is_hidden space name =
      Long_Name.is_hidden (Name_Space.intern space name)
    (* The table of the search_visibility patch, Semantic side: an entity set
       invisible there is not retrievable (rule "search_invisible"). *)
    val search_invisible = Search_Visibility_Hooks.is_invisible context
    fun is_search_invisible space name = search_invisible (Name_Space.kind_of space, name)
    val any_search_invisible = Search_Visibility_Hooks.any_invisible context
    (* Entity → declaring-theory membership in the marking, via the name-space
       entry rather than the spelling of the name: instantiation-generated
       names are qualified by type, not by declaring theory (e.g.
       Set.typerep_set_inst.typerep_set is declared in HOL.List). *)
    fun theory_marking_of space name =
      (case try (Name_Space.theory_name {long = true} space) name of
         SOME t => Symtab.lookup marked_theories t
       | NONE => NONE)
    fun is_from_marked_theory space name = is_some (theory_marking_of space name)
    val all_type_names = Name_Space.get_names type_space
    val type_names = all_type_names
      |> filter (fn name =>
          name <> "fun"
          andalso not (Name_Space.is_concealed type_space name)
          andalso not (Long_Name.is_hidden (Name_Space.intern type_space name)))
    val type_name_prefixes = map (fn T => T ^ ".") type_names

    (* --- ADT/record infrastructure constants --- *)

    (* Preserved constant names: datatype constructors/selectors/case, BNF map/pred/rel/sets,
       record selectors/updaters/make/fields/extend/truncate *)
    (* BNF map/pred/rel/set (and ctr/case/co_rec) functions are NOT always bare
       Consts: a composed or custom-registered BNF -- e.g. the BNF_Operations /
       BNF_CC meta-theories (Compose.H, GFP.JF1/JF2, LFP.IF1/IF2, Lift.F',
       Permute.F', Subtypes.S) -- has a map that is a composition term, on which
       Term.dest_Const raises TERM.  So field extraction must tolerate non-Const
       terms, exactly like the guarded twin (safe_const_name) used for
       bnf_origin_pos_set below.  There is no const name to preserve for a
       non-Const field, so map_filter simply drops it. *)
    val safe_const_name = try (fst o Term.dest_Const)
    val thy = Context.theory_of context
    val (preserved_names, adt_record_prefixes) =
      let
        fun ctr_sugar_names T =
          case Context.cases Ctr_Sugar.ctr_sugar_of_global Ctr_Sugar.ctr_sugar_of context T of
            NONE => []
          | SOME cs =>
              map_filter safe_const_name (#ctrs cs)
              @ maps (map_filter safe_const_name) (#selss cs)
              @ map_filter safe_const_name [#casex cs]
              (* discriminators (isl, lnull, ...): user-facing interface cited
                 in AFP statements — whitelisted like the selectors *)
              @ map_filter safe_const_name (#discs cs)
        fun bnf_names T =
          case Context.cases BNF_Def.bnf_of_global BNF_Def.bnf_of context T of
            NONE => []
          | SOME bnf =>
              map_filter safe_const_name
                ([BNF_Def.map_of_bnf bnf, BNF_Def.pred_of_bnf bnf, BNF_Def.rel_of_bnf bnf]
                 @ BNF_Def.sets_of_bnf bnf)
        fun record_names T =
          case Record.get_info thy T of
            NONE => []
          | SOME info =>
              let val fields = map fst (#fields info)
                  val prefix = T ^ "."
              in
                fields
                @ map (fn f => f ^ Record.updateN) fields
                @ [prefix ^ "more", prefix ^ "more" ^ Record.updateN,
                   prefix ^ "make", prefix ^ "fields", prefix ^ "extend", prefix ^ "truncate"]
              end
        fun co_rec_names T =
          case Context.cases BNF_FP_Def_Sugar.fp_sugar_of_global BNF_FP_Def_Sugar.fp_sugar_of context T of
            NONE => []
          | SOME fp =>
              (case #fp_co_induct_sugar fp of
                NONE => []
              | SOME sugar => map_filter safe_const_name [#co_rec sugar])
        (* the size-plugin family (size_list, size_option, ...): user-facing
           (List.thy proves a lemma section about size_list; 78 AFP entries cite
           it).  The whole family, via the plugin's own registry. *)
        fun size_names T =
          case BNF_LFP_Size.size_of_global thy T of
            NONE => []
          | SOME (size_name, _) => [size_name]
        val (all_names, prefixes) = fold (fn T => fn (names, pfxs) =>
          let val ns = ctr_sugar_names T @ bnf_names T @ record_names T @ co_rec_names T
                       @ size_names T
          in (ns @ names, if null ns then pfxs else (T ^ ".") :: pfxs) end)
          type_names ([], [])
      in (all_names, prefixes) end
    val preserved_set = Strhashtab.make_set preserved_names

    (* BNF origin position set: positions (file, offset) where BNF-generated constants live.
       Used to distinguish auto-generated ADT constants from lift_definition/user constants. *)
    val bnf_origin_pos_set =
      let
        fun collect_bnf_names T =
          let
            val from_ctr = case Context.cases Ctr_Sugar.ctr_sugar_of_global Ctr_Sugar.ctr_sugar_of context T of
                NONE => []
              | SOME cs =>
                  map_filter safe_const_name (#ctrs cs)
                  @ maps (map_filter safe_const_name) (#selss cs)
                  @ map_filter safe_const_name [#casex cs]
                  @ map_filter safe_const_name (#discs cs)
            val from_bnf = case Context.cases BNF_Def.bnf_of_global BNF_Def.bnf_of context T of
                NONE => []
              | SOME bnf =>
                  map_filter safe_const_name
                    ([BNF_Def.map_of_bnf bnf, BNF_Def.pred_of_bnf bnf, BNF_Def.rel_of_bnf bnf]
                     @ BNF_Def.sets_of_bnf bnf)
            val from_fp = case Context.cases BNF_FP_Def_Sugar.fp_sugar_of_global BNF_FP_Def_Sugar.fp_sugar_of context T of
                NONE => []
              | SOME fp =>
                  let val res = #fp_res fp
                      val co_rec_names = case #fp_co_induct_sugar fp of
                          NONE => []
                        | SOME sugar => map_filter safe_const_name [#co_rec sugar]
                  in
                    map_filter safe_const_name
                      (#ctors res @ #dtors res @ #xtor_un_folds res @ #xtor_co_recs res)
                    @ co_rec_names
                  end
            val from_pre_bnf = case Context.cases BNF_FP_Def_Sugar.fp_sugar_of_global BNF_FP_Def_Sugar.fp_sugar_of context T of
                NONE => []
              | SOME fp =>
                  let val pre = #pre_bnf fp
                  in map_filter safe_const_name
                      ([BNF_Def.map_of_bnf pre] @ BNF_Def.sets_of_bnf pre)
                  end
          in from_ctr @ from_bnf @ from_fp @ from_pre_bnf end
        val all_bnf_names = maps collect_bnf_names type_names
        fun pos_key_of cname =
          case try (Name_Space.the_entry_pos const_space) cname of
            NONE => NONE
          | SOME pos =>
              (case (Position.file_of pos, Position.offset_of pos) of
                (SOME file, SOME offset) => SOME (String.concat [file, "\t", Int.toString offset])
              | _ => NONE)
      in Strhashtab.make_set (map_filter pos_key_of all_bnf_names) end

    fun on_bnf_origin_pos name =
      case try (Name_Space.the_entry_pos const_space) name of
        NONE => false
      | SOME pos =>
          (case (Position.file_of pos, Position.offset_of pos) of
            (SOME file, SOME offset) =>
              Strhashtab.defined bnf_origin_pos_set (String.concat [file, "\t", Int.toString offset])
          | _ => false)

    (* Quotient type infrastructure constants:
       - Abs_T/Rep_T (typedef-level; users work with quotient-level abs_T/rep_T instead)
       - pcr_T/cr_T (Lifting package correspondence relations) *)
    val quotient_typedef_infra = Strhashtab.make_set
      (maps (fn T =>
        case Quotient_Info.lookup_quotients_global thy T of
          NONE => []
        | SOME _ =>
            let val base = Long_Name.base_name T
                val qual = Long_Name.qualifier T
                fun mk name = if qual = "" then name else qual ^ "." ^ name
            in
              maps (fn ({Rep_name, Abs_name, ...}, _) => [Rep_name, Abs_name])
                (Typedef.get_info_global thy T)
              @ [mk ("pcr_" ^ base), mk ("cr_" ^ base)]
            end)
        type_names)

    (* Pre-BNF intermediate constant prefixes *)
    val pre_prefixes = map_filter (fn T =>
      case Context.cases BNF_FP_Def_Sugar.fp_sugar_of_global BNF_FP_Def_Sugar.fp_sugar_of context T of
        NONE => NONE
      | SOME fp =>
          (case safe_const_name (BNF_Def.map_of_bnf (#pre_bnf fp)) of
             SOME map_name => SOME (Long_Name.qualifier map_name ^ ".")
           | NONE => NONE))
      type_names

    (* Class instance constant infixes.  Deliberately over the UNFILTERED
       type-name list: `instantiation` machinery is also generated for the `fun`
       type (Sup_fun_inst.Sup_fun, ...) and for concealed types (Quickcheck's),
       and those instance constants are the same plumbing.  The other consumers
       of type names keep the filtered list. *)
    val inst_infixes = map (fn T => "_" ^ Long_Name.base_name T ^ "_inst.") all_type_names

    (* Constant-NAME prefixes of lifting/transfer plumbing, plus the HOL.equal
       constant itself.  These are name tests, not theory identities: rel_fun,
       bi_unique &c. are cited by thousands of transfer_rule lemmas yet are
       plumbing — kept rejected by design (ruled 08-24).  Theory-identity
       marking lives in marked_theories instead. *)
    val internal_prefixes = ["Lifting.", "BNF_Def.", "Transfer.",
          \<^unchecked_name>\<open>HOL.equal\<close>, "ATP.", "Code_Evaluation."]

    (* Rule class_pred, authoritative form: the exact set of class-predicate
       constant names.  Logic.const_of_class appends "_class" to the class's
       full name, so this is a subset of the old string test (fail-closed), and
       it cannot produce a locale predicate (Sigma_Algebra.subset_class
       survives with no returns-prop guard). *)
    val class_pred_set =
      Strhashtab.make_set (map Logic.const_of_class (Sign.all_classes thy))

    (* Class-definition theorems (`*_dict`, e.g. Orderings.ord_class.max_dict): the
       statement of a definition of Class.these_defs with its two sides swapped,
       compared up to bound names (Termtab's order ignores them).  `Class.is_class`
       drops Axclass-only classes (e.g. HOL.type): they carry no Class data and
       would make these_defs raise. *)
    val class_def_statements =
      Class.these_defs thy (filter (Class.is_class thy) (Sign.all_classes thy))
      |> map_filter (fn th =>
           (case Thm.prop_of th of
              Const (\<^const_name>\<open>Pure.eq\<close>, T) $ lhs $ rhs =>
                SOME (Const (\<^const_name>\<open>Pure.eq\<close>, T) $ rhs $ lhs)
            | _ => NONE))
      |> Termtab.make_set
    val is_class_definition = Termtab.defined class_def_statements

    fun is_declared_const name = can (Consts.the_constraint consts) name

    (* First rule that fires, or NONE.  Thunks keep the short-circuit the plain
       `orelse` chain had: the later tests (on_bnf_origin_pos, the_constraint)
       are not cheap. *)
    fun first_rule tests =
      let fun go [] = NONE
            | go ((why, f) :: rest) = if f () then SOME why else go rest
      in go tests end

    val infra_const_cache : const_verdict Strhashtab.table = Strhashtab.empty 4096
    (* Keyed by name only: every type-dependent rule reads the declared type via
       Consts.the_constraint itself. *)
    fun infra_const_rule name =
      case Strhashtab.lookup infra_const_cache name of
        SOME result => result
      | NONE =>
          let val result =
            (* first, so that nothing below can keep the constant or stop its
               cascade: search_visibility has no undo *)
            if is_search_invisible const_space name then Infra "search_invisible" else
            (* explicit declaration takes precedence over `preserved_set` *)
            case Symtab.lookup decl_consts name of SOME verdict => verdict | NONE =>
            (* The theory marking beats the veto too (owner ruling 2026-08-25,
               superseding the 08-24 ordering ruling): in a marked theory only
               proof METHODS deserve records, so its datatype machinery dies here
               instead of surviving through preserved_set.  Safe because a theory
               whose declarations have external users belongs on the kept side
               (the floatarith precedent), and the measured cascade delta of this
               hoist is zero -- 254 constants, none mentioned by any of the
               92,217 kept theorems scanned (archive/data/INFRA_FLIP_SET.tsv). *)
            case theory_marking_of const_space name of SOME verdict => verdict | NONE =>
            if Strhashtab.defined preserved_set name then Kept
            else
            case first_rule
             [("concealed",       fn () => Name_Space.is_concealed const_space name),
              ("hidden",          fn () => is_hidden const_space name),
              ("internal_prefix", fn () => exists (fn pfx => String.isPrefix pfx name) internal_prefixes),
              ("pre_bnf_prefix",  fn () => exists (fn pfx => String.isPrefix pfx name) pre_prefixes),
              ("inst_infix",      fn () => exists (fn infix_ => String.isSubstring infix_ name) inst_infixes),
              ("quotient_typedef", fn () => Strhashtab.defined quotient_typedef_infra name),
              ("adt_record",      fn () => exists (fn pfx => String.isPrefix pfx name) adt_record_prefixes
                                           andalso on_bnf_origin_pos name),
              (* the .class. qualifier comes only from the `class` command's own
                 binding qualification; the _axioms companion is its
                 delta-introduction predicate, machinery.  The base predicate
                 class.X itself is human-cited (relativization lemmas) and KEPT. *)
              ("class_infix",     fn () => String.isSubstring ".class." name
                                           andalso String.isSuffix "_axioms" (Long_Name.base_name name)),
              ("class_pred",      fn () => Strhashtab.defined class_pred_set name),
              (* function-package pre-derivation combinator: humans cite f.simps,
                 never f_sumC.  The f_graph sibling is generated in the same
                 batch, so its existence makes a hand-written *_sumC name
                 structurally impossible to misjudge. *)
              ("sumC_graph",      fn () => String.isSuffix "_sumC" (Long_Name.base_name name)
                                           andalso is_declared_const
                                             (String.substring (name, 0, size name - 5) ^ "_graph")),
              (* Quickcheck's per-type random generators, defined via the
                 function package inside library theories — same _graph
                 existence guard as sumC_graph *)
              ("random_aux_graph", fn () => String.isPrefix "random_aux_" (Long_Name.base_name name)
                                            andalso is_declared_const (name ^ "_graph")),
              (* Quickcheck's valtermify_/valterm_ helpers: their declared type
                 mentions the reflection type Code_Evaluation.term, which a
                 mathematical constant's type never does *)
              ("valtermify_term", fn () =>
                 (String.isPrefix "valtermify_" (Long_Name.base_name name)
                  orelse String.isPrefix "valterm_" (Long_Name.base_name name))
                 andalso (case try (Consts.the_constraint consts) name of
                            SOME T => Term.exists_subtype
                                        (fn Type (\<^type_name>\<open>Code_Evaluation.term\<close>, _) => true
                                          | _ => false) T
                          | NONE => false))]
              of SOME why => Infra why | NONE => Kept
              val _ = Strhashtab.update infra_const_cache (name, result)
          in result end
    (* The two projections of the verdict: no record / no interpretation, and
       the cascade. *)
    fun is_uninterpreted_const name = (case infra_const_rule name of Kept => false | _ => true)
    fun cascades_const (name, _ : typ) = (case infra_const_rule name of Infra _ => true | _ => false)

    (* --- ADT infrastructure theorem names --- *)

    fun is_ADT_infra_thm full_name =
      String.isSuffix "_def" full_name
      andalso exists (fn pfx => String.isPrefix pfx full_name) type_name_prefixes

    (* --- Inductive infrastructure theorem names --- *)

    val ctxt = Context.proof_of context
    (* Check if name or its predicate form (name ^ "p") is inductive.
       inductive_set registers the inductive info under the predicate form
       (e.g. "listsp"), not the set form ("lists").
       the_inductive_global stores locale names (e.g. "ccpo.iteratesp") but
       fact names use class names (e.g. "ccpo_class.iteratesp").
       We strip "_class" from qualifier segments to recover the locale name. *)
    val is_inductive = can (Inductive.the_inductive_global ctxt)
    fun declass name =
      let val segs = Long_Name.explode name
      in case segs of
           [] => NONE
         | _ => let val segs' = map (fn s =>
                      if String.isSuffix "_class" s
                      then String.substring (s, 0, size s - 6)
                      else s) segs
                    val name' = Long_Name.implode segs'
                in if name' = name then NONE else SOME name' end
      end
    fun check_inductive name =
      is_inductive name orelse is_inductive (name ^ "p")
      orelse (String.isSubstring "_class." name
              andalso case declass name of
                SOME name' => is_inductive name' orelse is_inductive (name' ^ "p")
              | NONE => false)

    fun is_inductive_infra_thm full_name =
      String.isSuffix "_def" (Long_Name.base_name full_name)
      andalso check_inductive (String.substring (full_name, 0, size full_name - 4))

    (* --- Proposition content check --- *)

    fun is_internal_class (Const(name1, _) $ Const(\<^const_name>\<open>Pure.type\<close>, _)) =
          String.isSuffix "_class" name1
      | is_internal_class (Const(\<^const_name>\<open>Pure.eq\<close>, _) $ A $ B) =
          is_internal_class A orelse is_internal_class B
      | is_internal_class (Const(\<^const_name>\<open>Pure.imp\<close>, _) $ _ $ X) = is_internal_class X
      | is_internal_class (Const(\<^const_name>\<open>Pure.conjunction\<close>, _) $ A $ B) =
          is_internal_class A orelse is_internal_class B
      | is_internal_class _ = false

    (* The first cascading constant a proposition mentions.  Term.exists_Const
       answers whether, not which, and the cascade bucket needs which. *)
    fun first_cascading_const thm =
      Term.fold_aterms
        (fn Const c => (fn acc => if is_some acc then acc
                                  else if cascades_const c then SOME (fst c) else NONE)
          | _ => I)
        (Thm.prop_of thm) NONE

    fun infra_thm_rule (full_name, thm) =
      case first_rule
             [("declared",  fn () => decl_infra_thm thm),  (* matched by proposition *)
              ("concealed", fn () => Name_Space.is_concealed fact_space full_name),
              ("hidden",    fn () => is_hidden fact_space full_name),
              ("search_invisible", fn () => is_search_invisible fact_space full_name),
              (* No accessible short name in this context (e.g. shadowed, or a
                 class-localized fact outside its locale): the agent cannot cite it
                 by name, so it is useless to surface. Facts.extern marks such
                 names with a "??." prefix (the exact string the agent would see). *)
              ("shadowed",  fn () => String.isPrefix "??." (Facts.extern ctxt facts full_name)),
              (* the bucket name covers both markings; kept for the archived measurements *)
              ("infra_theory",    fn () => is_from_marked_theory fact_space full_name),
              ("adt_infra",       fn () => is_ADT_infra_thm full_name),
              ("inductive_infra", fn () => is_inductive_infra_thm full_name)] of
        SOME why => SOME why
      | NONE =>
          (case first_cascading_const thm of
             SOME c => SOME ("const:" ^ c)
           | NONE =>
               first_rule
                 [("internal_class", fn () => is_internal_class (Thm.prop_of thm)),
                  ("class_definition", fn () => is_class_definition (Thm.prop_of thm)),
                  (* the simplifier's `c.cong`, `c params \<equiv> c params`, protecting a
                     constant defined in a locale or class target (Pure/simplifier.ML,
                     add_foundation_cong); a hand-written congruence rule such as
                     sum.cong has premises *)
                  ("simplifier_cong", fn () => Long_Name.base_name full_name = "cong"
                                               andalso Thm.is_reflexive thm),
                  ("too_big", fn () => smart_size_of_term (Thm.prop_of thm) > 1000)])
    fun is_infra_thm x = is_some (infra_thm_rule x)

    (* Stricter than is_infra_thm: also rejects induction rules from theory
       prefixes that emit too-generic auto-generated rules (e.g. Basic_BNFs's
       fsts.inducts / snds.inducts). *)
    val infra_induct_thy_prefixes = ["Basic_BNFs."]
    fun is_infra_induct_thm (full_name, thm) =
        is_infra_thm (full_name, thm)
        orelse exists (fn p => String.isPrefix p full_name) infra_induct_thy_prefixes

    (* --- Methods: drop any method defined in a Main-ancestor theory --- *)
    val main_anc_set =
      let val thy = Context.theory_of context
          val ancs = Theory.ancestors_of thy
      in case find_first (fn t => Context.theory_base_name t = "Main") ancs of
           SOME m => Symtab.make_set (map Context.theory_long_name (m :: Theory.ancestors_of m))
         (* current theory is Main or below it: filter everything inherited *)
         | NONE => Symtab.make_set (map Context.theory_long_name (thy :: ancs))
      end
    val method_space = Method.method_space context
    (* Same concealed/hidden/shadowed guards as is_infra_dynamic_fact:
       a method the agent cannot cite by name is useless to surface, and an
       inaccessible name crashes Universal_Key.key_of_method (intern yields the
       "??."-hidden form, the_entry then fails with "Inaccessible method"). *)
    fun is_infra_method name =
      (case try (Name_Space.the_entry method_space) name of
         SOME e => Symtab.defined main_anc_set (#theory_long_name e)
       | NONE => true)
      orelse Name_Space.is_concealed method_space name
      orelse is_hidden method_space name
      orelse String.isPrefix "??." (Name_Space.extern ctxt method_space name)
      orelse is_search_invisible method_space name

    (* --- Theorem collections (dynamic facts): tool-internal blacklist --- *)
    (* A theorem collection is any dynamic fact (named_theorems or raw
       add_thms_dynamic).  The blacklist keys by fact name; it covers known
       tool-internal collections regardless of which kind they are, so it can be
       extended with non-named_theorems names as needed. *)
    val dynamic_fact_blacklist = Symtab.make_set [
        \<^unchecked_name>\<open>HOL.no_atp\<close>, \<^unchecked_name>\<open>HOL.atomize_elim\<close>,
        \<^unchecked_name>\<open>HOL.nitpick_simp\<close>, \<^unchecked_name>\<open>HOL.nitpick_psimp\<close>,
        \<^unchecked_name>\<open>HOL.nitpick_unfold\<close>, \<^unchecked_name>\<open>HOL.nitpick_choice_spec\<close>,
        \<^unchecked_name>\<open>HOL.code_pred_def\<close>, \<^unchecked_name>\<open>HOL.code_pred_inline\<close>,
        \<^unchecked_name>\<open>HOL.code_pred_simp\<close>, \<^unchecked_name>\<open>SMT.smt_arith_combine\<close>,
        \<^unchecked_name>\<open>SMT.smt_arith_multiplication\<close>, \<^unchecked_name>\<open>SMT.smt_arith_simplify\<close>,
        \<^unchecked_name>\<open>Quotient.quot_equiv\<close>, \<^unchecked_name>\<open>Quotient.quot_preserve\<close>,
        \<^unchecked_name>\<open>Quotient.quot_respect\<close>, \<^unchecked_name>\<open>Quotient.quot_thm\<close>,
        \<^unchecked_name>\<open>Quotient.id_simps\<close>, \<^unchecked_name>\<open>Lifting.relator_eq_onp\<close>,
        \<^unchecked_name>\<open>Fun_Def.measure_function\<close>, \<^unchecked_name>\<open>Fun_Def_Base.termination_simp\<close>,
        \<^unchecked_name>\<open>Partial_Function.partial_function_mono\<close>]
    (* Theory prefixes whose dynamic facts are all tool-internal (Transfer/Lifting
       relators, SMT proof rules, Pure method_facts).  None of these four packages
       emits a dynamic collection worth retrieving, so filter the whole prefix
       rather than maintaining a per-name list.  NB: this is local to the
       dynamic-fact filter, NOT the shared is_from_infra_theory (which also gates
       constants/types/classes/locales). *)
    val infra_dynamic_thy_prefixes = ["Transfer.", "Lifting.", "SMT.", "Pure."]
    (* Codatatype packages auto-generate, per codatatype, coinduction-upto
       congruence collections (<codatatype>.cong_* and <codatatype>.coinduct_upto)
       as raw dynamic facts.  These are machinery, not user-facing rule sets, and
       recur for every codatatype, so match them structurally on the base name. *)
    fun is_codatatype_cong name =
      let val base = Long_Name.base_name name
      in String.isPrefix "cong_" base orelse base = "coinduct_upto" end
    (* Beyond the blacklist/prefixes, drop collections the agent cannot cite by
       name, mirroring the is_infra_thm checks above: concealed/private-scope
       entries (e.g. Eisbach `method ... uses` parameter slots, declared concealed
       in a private scope) and shadowed names ("??." extern).  Such names also
       crash Universal_Key.key_of_theorem_collection: Name_Space.intern yields the
       "??."-hidden form and Name_Space.the_entry then fails with
       "Inaccessible fact".  Last, as for types, classes and locales: collections
       declared in a marked theory. *)
    fun is_infra_dynamic_fact name =
      Symtab.defined dynamic_fact_blacklist name
      orelse exists (fn pfx => String.isPrefix pfx name) infra_dynamic_thy_prefixes
      orelse is_codatatype_cong name
      orelse Name_Space.is_concealed fact_space name
      orelse is_hidden fact_space name
      orelse String.isPrefix "??." (Facts.extern ctxt facts name)
      orelse is_from_marked_theory fact_space name
      orelse is_search_invisible fact_space name

    (* Exactly the drops `is_infra_thm` adds that can arise after a theorem was
       cached -- from declarations (thm membership by proposition, the cascade of
       DECLARED infra constants) and from search_visibility (an invisible fact
       name, the cascade of invisible constants) -- and nothing else.  Used by the
       caller (make_entity_callbacks) to drop such entries from the persistent
       thm/rule caches, which the live KNN CACHED pass does not re-filter.  NONE
       when none of them can fire, so the caller's gate is this option.  The name
       is the fact's full name or the collection's. *)
    val is_declared_infra_thm =
      if has_thm_decls orelse has_infra_const_decls orelse any_search_invisible
      then SOME (fn (name, thm) =>
             decl_infra_thm thm
             orelse is_search_invisible fact_space name
             orelse Term.exists_Const (fn (c, _) =>
               is_declared_infra_const c orelse is_search_invisible const_space c)
               (Thm.prop_of thm))
      else NONE
  in
    {is_uninterpreted_const = is_uninterpreted_const, is_infra_thm = is_infra_thm,
     is_infra_induct_thm = is_infra_induct_thm,
     is_infra_type = fn name => Symtab.defined decl_types name
                                orelse Name_Space.is_concealed type_space name
                                orelse is_hidden type_space name
                                orelse is_from_marked_theory type_space name
                                orelse is_search_invisible type_space name,
     is_infra_class = fn name => Name_Space.is_concealed class_space name
                                 orelse is_hidden class_space name
                                 orelse is_from_marked_theory class_space name
                                 orelse is_search_invisible class_space name,
     is_infra_locale = fn name => Name_Space.is_concealed locale_space name
                                  orelse is_hidden locale_space name
                                  orelse is_from_marked_theory locale_space name
                                  orelse is_search_invisible locale_space name,
     is_infra_dynamic_fact = is_infra_dynamic_fact,
     is_infra_method = is_infra_method,
     is_declared_infra_thm = is_declared_infra_thm,
     infra_const_rule = infra_const_rule,
     infra_thm_rule = infra_thm_rule}
  end

end
