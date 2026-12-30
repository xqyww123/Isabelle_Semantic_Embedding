(*  Title:      Tools/declared_interpretation.ML
    Author:     Qiyuan Xu

Declared interpretations (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md §3-§5.1):
six attributes with which a theory gives entities their English interpretation,
and the look-up of the declared texts for the interpretation run.

Isabelle applies one attribute many times: to scratch contexts, to every level
of a block, and again wherever a locale is activated.  What a declaration does
is therefore decided once, by the place where its text is read from the source
(§3.2), and the attribute made there is kept in the token.  A later application
carries the kept attribute and reaches no check, so no check can fail an
interpretation or a block that is opened again.
*)

signature DECLARED_INTERPRETATION =
sig
  (*the declared texts of a theory's entries, built once for a scan (§5.1)*)
  val declared: theory -> Universal_Key.entity -> string option
  (*the texts a theory declares for named entities of other theories (§5.7)*)
  val declared_for_others: theory -> (Universal_Key.entity * string) list
end;

structure Declared_Interpretation: DECLARED_INTERPRETATION =
struct


(*** Entities ***)

(*the internal name of an entity of the five named kinds*)
fun name_of (Universal_Key.Constant c) = SOME c
  | name_of (Universal_Key.Type c) = SOME c
  | name_of (Universal_Key.Class c) = SOME c
  | name_of (Universal_Key.Locale c) = SOME c
  | name_of (Universal_Key.Theorem_Collection c) = SOME c
  | name_of _ = NONE;

(*the theorem of an entity that carries one*)
fun theorem_of (Universal_Key.Theorem th) = SOME th
  | theorem_of (Universal_Key.Introduction_Rule th) = SOME th
  | theorem_of (Universal_Key.Elimination_Rule th) = SOME th
  | theorem_of (Universal_Key.Induction_Rule th) = SOME th
  | theorem_of (Universal_Key.Case_Split_Rule th) = SOME th
  | theorem_of _ = NONE;

(*whether the theory itself declares a named entity (§3.5)*)
fun declares thy entity =
  let
    fun own space c = Name_Space.theory_name {long = true} space c = Context.theory_long_name thy;
  in
    (case entity of
      Universal_Key.Constant c => own (Consts.space_of (Sign.consts_of thy)) c
    | Universal_Key.Type c => own (Sign.type_space thy) c
    | Universal_Key.Class c => own (Sign.class_space thy) c
    | Universal_Key.Locale c => own (Locale.locale_space thy) c
    | Universal_Key.Theorem_Collection c => own (Facts.space_of (Global_Theory.facts_of thy)) c
    | _ => false)
  end;

(*whether a named entity is the locale, its predicate, or made in its block (§3.4 item 7)*)
fun belongs_to loc entity =
  (case name_of entity of
    SOME c => is_prefix (op =) (Long_Name.explode loc) (Long_Name.explode c)
  | NONE => false);



(*** Data ***)

structure Entities = Table
(
  type key = Universal_Key.entity;
  val ord =
    prod_ord int_ord (option_ord fast_string_ord) o
      apply2 (fn entity => (Universal_Key.entity_kind_int entity, name_of entity));
);

(*by home (§0) and proposition: the ordering identifies what Thm.eq_thm_prop does*)
structure Theorems = Table
(
  type key = string option * term;
  val ord = prod_ord (option_ord fast_string_ord) Term_Ord.fast_term_ord;
);

type items = string Entities.table * string Theorems.table;

val empty_items: items = (Entities.empty, Theorems.empty);

(*the first argument's items count*)
fun merge_items ((named1, theorems1), (named2, theorems2)) : items =
  (Entities.merge (K true) (named1, named2), Theorems.merge (K true) (theorems1, theorems2));

structure Data = Generic_Data
(
  type T = items;
  val empty = empty_items;
  val merge = merge_items;
);

(*a theory's data holds what is applied in that theory, nothing of its ancestors (§3.5)*)
val _ = Theory.setup (Theory.at_begin (fn thy =>
  let val (named, theorems) = Data.get (Context.Theory thy) in
    if Entities.is_empty named andalso Theorems.is_empty theorems then NONE
    else SOME (Context.theory_map (Data.put empty_items) thy)
  end));



(*** The place of a declaration (§3.2) ***)

datatype place =
  In_Proof |
  Locale_Block of string |  (*of a locale that is not a class*)
  Class_Block of string |
  Theory_Level;

fun place_of (Context.Theory _) = Theory_Level
  | place_of (Context.Proof ctxt) =
      if Variable.is_body ctxt then In_Proof
      else if Local_Theory.level ctxt = 0 then
        error "An interpretation cannot be declared here. For an assumption in the header of a \
          \locale or class, write the declaration in the block, with \"declare\"."
      else
        (case Named_Target.bottom_locale_of ctxt of
          NONE => Theory_Level
        | SOME loc =>
            let val thy = Proof_Context.theory_of ctxt in
              if Class.is_class thy loc then Class_Block loc
              else if declares thy (Universal_Key.Locale loc) then Locale_Block loc
              else
                error ("The locale " ^ quote (Long_Name.base_name loc) ^ " is declared in theory " ^
                  quote (Name_Space.theory_name {long = true} (Locale.locale_space thy) loc) ^
                  ", so no interpretation can be declared in its block here. Write the declaration \
                  \after the block, with the qualified name. For a theorem that this theory does \
                  \not state, state it again there: \"lemmas <name> = <qualified name> \
                  \[theorem_semantics \<open>\<dots>\<close>]\".")
            end);

(*a locale's notes are applied under every instance of it, one that a sublocale of the
  locale itself gives included; under its own, each parameter is itself*)
fun is_own_instance thy loc phi =
  eq_list (op aconv)
    (Locale.instance_of thy loc phi, map (Free o #1) (Locale.params_of thy loc));

(*the registration every class has of its own: each parameter is the class's constant*)
fun is_class_registration thy class phi =
  let val consts = map (fn (x, (_, (c, _))) => (x, c)) (Class.these_params thy [class]) in
    ListPair.all
      (fn (((x, _), _), Const (c, _)) => member (op =) consts (x, c) | _ => false)
      (Locale.params_of thy class, Locale.instance_of thy class phi)
  end;

(*whether a declaration read at a place is recorded in the context it is applied to*)
fun is_recorded _ In_Proof _ = false
  | is_recorded phi (Locale_Block loc) (Context.Proof ctxt) =
      is_own_instance (Proof_Context.theory_of ctxt) loc phi
  | is_recorded _ (Locale_Block _) (Context.Theory _) = false
  | is_recorded _ (Class_Block _) (Context.Proof _) = true
  | is_recorded phi (Class_Block class) (Context.Theory thy) = is_class_registration thy class phi
  | is_recorded _ Theory_Level (Context.Proof _) = true
  | is_recorded _ Theory_Level (Context.Theory thy) = Context_Position.is_visible_global thy;

(*the attribute kept for a place; item records the text, given the home and the theorem*)
fun kept_attribute place item =
  let val home = (case place of Locale_Block loc => SOME loc | _ => NONE) in
    Morphism.entity (fn phi => Thm.declaration_attribute (fn th => fn context =>
      context |> is_recorded phi place context ? Data.map (item home th)))
  end;



(*** Reading a declaration (§3.3, §3.4) ***)

(* names *)

(*the theory's constant that a name local to a block stands for: the block's definition
  has declared it under the block's naming.  In a class's block a local name never stands
  for the class-level constant*)
fun constant_of_block place ctxt x =
  let
    val full_name = Local_Theory.full_name ctxt (Binding.qualified_name x);
    val consts = Sign.consts_of (Proof_Context.theory_of ctxt);
  in
    (case (place, Name_Space.declared (Consts.space_of consts) full_name) of
      (Class_Block class, _) =>
        error (quote x ^ " is local to the block of the class " ^
          quote (Long_Name.base_name class) ^ " or to a block inside it. For a constant defined \
          \in a block inside the class, write the declaration in the block of the class, after \
          \that block. A constant that the command \"interpretation\" makes inside a block cannot \
          \be given a text.")
    | (_, true) => full_name
    | (Locale_Block loc, false) =>
        error (quote x ^ " is not a constant that the locale " ^ quote (Long_Name.base_name loc) ^
          " itself declares. For a constant of another locale, write the declaration outside this \
          \block. A constant that the command \"interpretation\" or \"sublocale\" makes inside a \
          \block cannot be given a text.")
    | (_, false) =>
        error (quote x ^ " is local to this block: the theory has no constant " ^
          quote full_name ^ ". A constant that the command \"interpretation\" makes inside a block \
          \cannot be given a text."))
  end;

val name_flags = {proper = true, strict = false};

fun read_constant place ctxt tok =
  let
    val name =
      dest_Const_name (Proof_Context.read_const name_flags ctxt (Token.inner_syntax_of tok));
  in
    (case Long_Name.dest_local name of
      SOME x => if place = In_Proof then name else constant_of_block place ctxt x
    | NONE => name)
  end;

fun read_type _ ctxt =
  dest_Type_name o Proof_Context.read_type_name name_flags ctxt o Token.inner_syntax_of;

fun read_class _ ctxt = Proof_Context.read_class ctxt o Token.inner_syntax_of;

fun read_locale _ ctxt = Locale.check ctxt o Input.source_content o Token.input_of;

(*Isabelle's look-up names a fact exactly when it is dynamic*)
fun read_collection place ctxt tok =
  let
    val (x, pos) = Input.source_content (Token.input_of tok);
    val declaration = "\"declare " ^ x ^ " [theorem_semantics \<open>\<dots>\<close>]\"";
  in
    (case Proof_Context.get_fact_generic (Context.Proof ctxt) (Facts.Named ((x, pos), NONE)) of
      (SOME name, _) => name
    | (NONE, ths) =>
        if place = In_Proof then x
        else if length ths = 1 then
          error (quote x ^ " is an ordinary fact, not a collection such as \"named_theorems\" \
            \makes. For its theorem, write " ^ declaration ^ ".")
        else
          error (quote x ^ " is an ordinary fact of " ^ string_of_int (length ths) ^
            " theorems, not a collection such as \"named_theorems\" makes. " ^ declaration ^
            " gives the text to each of them."))
  end;

(*the entity a name stands for; the name is kept in its token, as Token.check_src keeps one*)
fun read_entity (constructor, read) place ctxt tok =
  let
    val x = Token.content_of tok;
    fun name_value name = Token.name_value {name = name, kind = "", print = K ([], x)};
    val entity = constructor (Token.evaluate name_value (read place ctxt) tok);
    val _ =
      (case place of
        Locale_Block loc =>
          if belongs_to loc entity then ()
          else
            let val L = quote (Long_Name.base_name loc) in
              error (quote x ^ " is not declared by the locale " ^ L ^
                " itself. Write the declaration outside the block of " ^ L ^ ".")
            end
      | _ => ());
  in entity end;


(* attributes *)

fun read_text place item =
  Token.evaluate Token.Attribute (fn tok =>
    let val text = Token.content_of tok in
      if place <> In_Proof andalso forall Symbol.is_blank (Symbol.explode text)
      then error "The interpretation is empty."
      else kept_attribute place (item text)
    end);

fun named_semantics kind =
  Scan.peek (fn context =>
    Args.internal_name |-- Args.internal_attribute ||
    Parse.token Parse.embedded -- Parse.token Parse.cartouche >> (fn (name, text) =>
      let
        val place = place_of context;
        val entity = read_entity kind place (Context.proof_of context) name;
      in read_text place (fn s => fn _ => fn _ => apfst (Entities.update (entity, s))) text end))
  >> Morphism.form;

(*the parser does not see the theorem: that there is one is checked at the application that
  follows the reading, by an attribute that is not kept (§3.4 item 3)*)
val theorem_semantics =
  let
    fun item text home th = apsnd (Theorems.update ((home, Thm.full_prop_of th), text));
    fun require_theorem (_, th) =
      if Thm.is_dummy th then
        error "theorem_semantics needs a theorem: write \"declare <fact> \
          \[theorem_semantics \<open>\<dots>\<close>]\"."
      else ();
  in
    Scan.peek (fn context =>
      Args.internal_attribute >> Morphism.form ||
      Parse.token Parse.cartouche >> (fn text =>
        let
          val place = place_of context;
          val att = Morphism.form (read_text place item text);
        in if place = In_Proof then att else att o tap require_theorem end))
  end;

(*the internal names of the six attributes*)
val attribute_names =
  Theory.setup_result (fold_map
    (fn (binding, scan, comment) =>
      Attrib.define_global binding (Attrib.attribute_syntax scan) comment)
    [(\<^binding>\<open>constant_semantics\<close>,
        named_semantics (Universal_Key.Constant, read_constant),
        "declare the English interpretation of a constant"),
     (\<^binding>\<open>type_semantics\<close>,
        named_semantics (Universal_Key.Type, read_type),
        "declare the English interpretation of a type"),
     (\<^binding>\<open>class_semantics\<close>,
        named_semantics (Universal_Key.Class, read_class),
        "declare the English interpretation of a class"),
     (\<^binding>\<open>locale_semantics\<close>,
        named_semantics (Universal_Key.Locale, read_locale),
        "declare the English interpretation of a locale"),
     (\<^binding>\<open>named_theorems_semantics\<close>,
        named_semantics (Universal_Key.Theorem_Collection, read_collection),
        "declare the English interpretation of a collection of theorems"),
     (\<^binding>\<open>theorem_semantics\<close>,
        theorem_semantics,
        "declare the English interpretation of a theorem")]);



(*** The look-up (§5.1) ***)

fun named_items P context =
  Entities.dest (#1 (Data.get context)) |> filter (P o #1);

(*whether a note of the locale carries one of the six attributes: most locales need no
  Locale.init*)
fun has_declaration thy loc =
  let
    fun is_declaration src = member (op =) attribute_names (#1 (Token.name_of_src src));
    fun in_note ((_, atts), thms) =
      exists is_declaration atts orelse exists (exists is_declaration o #2) thms;
  in exists (exists in_note o #2) (Locale.locale_notes thy loc) end;

(*what a locale's block declares, as items of the theory level: the text of a note's theorem
  goes to the same-numbered theorem of the theory-level fact made from the note; of two notes
  that lead to one statement the later one counts*)
fun items_of_block thy loc : items =
  let
    val context = Context.Proof (Locale.init loc thy);
    val theorems = #2 (Data.get context);
    fun transfer_text th global_th =
      (case Theorems.lookup theorems (SOME loc, Thm.full_prop_of th) of
        SOME text => Theorems.update ((NONE, Thm.full_prop_of global_th), text)
      | NONE => I);
    fun transfer_note {template_name, replayed, ...} =
      (case Link_Finder.template_global_fact thy template_name of
        SOME ths => length ths = length replayed ? fold2 transfer_text replayed ths
      | NONE => I);
  in
    (Entities.make (named_items (belongs_to loc) context),
     Theorems.build (fold transfer_note (Link_Finder.replay_notes thy loc Morphism.identity)))
  end;

(*the theory level counts before the blocks, and of the blocks the first in the list*)
fun declared thy =
  let
    val context = Context.Theory thy;
    val theory_level = (Entities.make (named_items (declares thy) context), #2 (Data.get context));
    val blocks =
      map #1 (Theory_Structure.get_locales_with_positions context)
      |> filter (fn loc => not (Class.is_class thy loc) andalso has_declaration thy loc)
      |> map (items_of_block thy);
    val (named, theorems) = Library.foldl merge_items (theory_level, blocks);
  in
    fn entity =>
      (case theorem_of entity of
        SOME th => Theorems.lookup theorems (NONE, Thm.full_prop_of th)
      | NONE => Entities.lookup named entity)
  end;

fun declared_for_others thy = named_items (not o declares thy) (Context.Theory thy);

end;
