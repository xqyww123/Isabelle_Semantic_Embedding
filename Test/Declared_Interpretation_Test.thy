(* Tests of the declared interpretations (Tools/declared_interpretation.ML,
   ai-artifacts/DECLARED_INTERPRETATION_PLAN.md): the six attributes at theory level, in
   blocks and in proofs, and each refusal of its section 3.4.  What a declaration did is
   read through Declared_Interpretation.declared, as the interpretation run reads it.
   A declaration that is refused is applied from ML, so that the theory stays free of
   errors.  Every check fails the theory when it is wrong.  Two more theories continue:
   Declared_Interpretation_Import_Test and Declared_Interpretation_Third_Test. *)
theory Declared_Interpretation_Test
  imports Semantic_Embedding.Semantic_Embedding
begin

ML \<open>
structure Declared_Interpretation_Test =
struct

fun check what expected actual =
  if expected = actual then ()
  else error (what ^ ": expected " ^ expected ^ ", got " ^ actual)

val print_texts = commas o map (fn SOME text => quote text | NONE => "no text")

(*the text of each theorem of a fact*)
fun check_facts thy cases =
  let
    val declared = Declared_Interpretation.declared thy
    val texts = map (declared o Universal_Key.Theorem) o Global_Theory.get_thms thy
  in cases |> List.app (fn (name, expected) => check name (print_texts expected) (print_texts (texts name))) end

(*the text of each named entity*)
fun check_entities thy cases =
  let val declared = Declared_Interpretation.declared thy in
    cases |> List.app (fn (entity, expected) =>
      check (\<^make_string> entity) (print_texts [expected]) (print_texts [declared entity]))
  end

(*the attributes of a source text applied to a theorem, as a command in this context applies them*)
fun apply_to th ctxt source =
  let
    val src = filter Token.is_proper (Token.explode (Thy_Header.get_keywords' ctxt) Position.none source)
  in snd (Thm.apply_attribute (Attrib.attribute_cmd ctxt src) th (Context.Proof ctxt)) end

(*the text of the run's entry for each entity, found by its key; the entry's kind and name go
  their own way*)
fun check_entries thy cases =
  let
    val context = Context.Theory thy
    val {entries, ...} = Semantic_Store.enumerate_entries NONE context
    fun print_entry entity =
      let val key = Universal_Key.key_of NONE context entity in
        (case find_first (fn entry => #5 entry = key) entries of
          SOME entry => print_texts [#12 entry]
        | NONE => "no entry")
      end
  in
    cases |> List.app (fn (entity, expected) =>
      check ("the entry of " ^ \<^make_string> entity) (print_texts [expected]) (print_entry entity))
  end

fun error_of f =
  (case Exn.result f () of
    Exn.Exn (ERROR msg) => Protocol_Message.clean_output msg
  | Exn.Exn exn => Exn.reraise exn
  | Exn.Res _ => "no error")

fun check_refused_for th ctxt source msg =
  check source msg (error_of (fn () => apply_to th ctxt source))

(*without a theorem, as in "declare [[...]]"*)
val check_refused = check_refused_for Drule.dummy_thm

val empty_text = "The interpretation is empty."

val head =
  "An interpretation cannot be declared here. For an assumption in the header of a locale or class, \
  \write the declaration in the block, with \"declare\"."

fun not_of_locale x loc =
  quote x ^ " is not declared by the locale " ^ quote loc ^ " itself. Write the declaration outside \
  \the block of " ^ quote loc ^ "."

fun local_in_locale x loc =
  quote x ^ " is not a constant that the locale " ^ quote loc ^ " itself declares. For a constant of \
  \another locale, write the declaration outside this block. A constant that the command \
  \\"interpretation\" or \"sublocale\" makes inside a block cannot be given a text."

fun local_in_context x c =
  quote x ^ " is local to this block: the theory has no constant " ^ quote c ^ ". A constant that the \
  \command \"interpretation\" makes inside a block cannot be given a text."

fun local_in_class x class =
  quote x ^ " is local to the block of the class " ^ quote class ^ " or to a block inside it. For a \
  \constant defined in a block inside the class, write the declaration in the block of the class, \
  \after that block. A constant that the command \"interpretation\" makes inside a block cannot be \
  \given a text."

end;

open Declared_Interpretation_Test
\<close>


section \<open>Theory level\<close>

definition zed where "zed = (0::nat)"
typedecl thing
class pointed = fixes point :: 'a
locale plain = fixes n :: nat assumes n0: "n = 0"
named_theorems rules

lemma zed_add [theorem_semantics \<open>zed_add\<close>]: "zed + 1 = 1" by (simp add: zed_def)
lemma zed_two [theorem_semantics \<open>zed_two\<close>]: "zed + 2 = 2" "zed + 3 = 3" by (simp_all add: zed_def)
lemma zed_undeclared: "zed + 4 = 4" by (simp add: zed_def)
declare zed_def [theorem_semantics \<open>zed_def\<close>]
declare [[constant_semantics zed \<open>zed\<close>, type_semantics thing \<open>thing\<close>, class_semantics pointed \<open>pointed\<close>]]
declare [[locale_semantics plain \<open>plain\<close>]] [[named_theorems_semantics rules \<open>rules\<close>]]

ML \<open>
val _ = check_facts \<^theory>
  [("zed_add", [SOME "zed_add"]), ("zed_two", [SOME "zed_two", SOME "zed_two"]),
   ("zed_undeclared", [NONE]), ("zed_def", [SOME "zed_def"])]
(*the locale and its predicate have one name; so have the class and its locale*)
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>zed\<close>, SOME "zed"),
   (Universal_Key.Constant \<^const_name>\<open>point\<close>, NONE),
   (Universal_Key.Type \<^type_name>\<open>thing\<close>, SOME "thing"),
   (Universal_Key.Class \<^class>\<open>pointed\<close>, SOME "pointed"),
   (Universal_Key.Locale \<^locale>\<open>pointed\<close>, NONE),
   (Universal_Key.Locale \<^locale>\<open>plain\<close>, SOME "plain"),
   (Universal_Key.Constant \<^const_name>\<open>plain\<close>, NONE),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>rules\<close>, SOME "rules"),
   (*no text for a method and for an entity that carries a name where a theorem belongs*)
   (Universal_Key.Method \<^method>\<open>simp\<close>, NONE),
   (Universal_Key.Named_Theorem "Declared_Interpretation_Test.zed_def", NONE)]
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
\<close>

text \<open>A later declaration replaces an earlier one.\<close>

declare [[constant_semantics zed \<open>zed, again\<close>]]
declare zed_def [theorem_semantics \<open>zed_def, again\<close>]
ML \<open>
val _ = check_facts \<^theory> [("zed_def", [SOME "zed_def, again"]), ("zed_add", [SOME "zed_add"])]
val _ = check_entities \<^theory> [(Universal_Key.Constant \<^const_name>\<open>zed\<close>, SOME "zed, again")]
\<close>

text \<open>A collection made without \<open>named_theorems\<close>.\<close>

setup \<open>Global_Theory.add_thms_dynamic (\<^binding>\<open>dynamic\<close>, fn context =>
  Global_Theory.get_thms (Context.theory_of context) "zed_two")\<close>
declare [[named_theorems_semantics dynamic \<open>dynamic\<close>]]
ML \<open>
val _ = check_entities \<^theory>
  [(Universal_Key.Theorem_Collection "Declared_Interpretation_Test.dynamic", SOME "dynamic")]
\<close>

text \<open>Refused: no text, an unknown name, no theorem, a static fact; the name is read before the text.\<close>

lemma three: "zed + 5 = 5" "zed + 6 = 6" "zed + 7 = 7" by (simp_all add: zed_def)

ML \<open>
local
  val ctxt = Named_Target.theory_init \<^theory>
  val global_ctxt = \<^context>
  (*Isabelle's own error for the unknown name "nix"*)
  fun unknown read = error_of (fn () => read ctxt)
  val flags = {proper = true, strict = false}
in

val _ = check_refused_for @{thm zed_def} ctxt "theorem_semantics \<open>\<close>" empty_text
val _ = check_refused_for @{thm zed_def} ctxt "theorem_semantics \<open> \n \<close>" empty_text
val _ = check_refused ctxt "constant_semantics zed \<open> \<close>" empty_text
val _ = check_refused ctxt "theorem_semantics \<open> \<close>" empty_text

val no_constant = unknown (fn ctxt => Proof_Context.read_const flags ctxt "nix")
val _ = \<^assert> (no_constant <> "no error")
val _ = check_refused ctxt "constant_semantics nix \<open>x\<close>" no_constant
val _ = check_refused ctxt "constant_semantics nix \<open> \<close>" no_constant
val _ = check_refused ctxt "type_semantics nix \<open>x\<close>"
  (unknown (fn ctxt => Proof_Context.read_type_name flags ctxt "nix"))
val _ = check_refused ctxt "class_semantics nix \<open>x\<close>"
  (unknown (fn ctxt => Proof_Context.read_class ctxt "nix"))
val _ = check_refused ctxt "locale_semantics nix \<open>x\<close>"
  (unknown (fn ctxt => Locale.check ctxt ("nix", Position.none)))
val _ = check_refused ctxt "named_theorems_semantics nix \<open>x\<close>"
  (unknown (fn ctxt => Proof_Context.get_thms ctxt "nix"))

val _ = check_refused ctxt "theorem_semantics \<open>x\<close>"
  "theorem_semantics needs a theorem: write \"declare <fact> [theorem_semantics \<open>\<dots>\<close>]\"."

val _ = check_refused ctxt "named_theorems_semantics zed_def \<open> \<close>"
  "\"zed_def\" is an ordinary fact, not a collection such as \"named_theorems\" makes. For its \
  \theorem, write \"declare zed_def [theorem_semantics \<open>\<dots>\<close>]\"."
val _ = check_refused ctxt "named_theorems_semantics three \<open>x\<close>"
  "\"three\" is an ordinary fact of 3 theorems, not a collection such as \"named_theorems\" makes. \
  \\"declare three [theorem_semantics \<open>\<dots>\<close>]\" gives the text to each of them."

(*a head, for all six attributes; the place is tested before the name is read*)
val _ =
  ["constant_semantics zed \<open>x\<close>", "constant_semantics nix \<open>x\<close>", "type_semantics thing \<open>x\<close>",
   "class_semantics pointed \<open>x\<close>", "locale_semantics plain \<open>x\<close>",
   "named_theorems_semantics rules \<open>x\<close>", "theorem_semantics \<open>x\<close>"]
  |> List.app (fn source => check_refused global_ctxt source head)

(*the header of a locale itself*)
val _ = check "a locale's header" head (error_of (fn () =>
  \<^theory> |> Expression.add_locale_cmd \<^binding>\<open>headed\<close> Binding.empty [] ([], [])
    [Element.Assumes
      [((\<^binding>\<open>a\<close>, @{attributes [theorem_semantics \<open>x\<close>]}), [("(0::nat) = 0", [])])]]))

end
\<close>


section \<open>In a proof nothing is recorded, and nothing but an unknown name is refused\<close>

lemma "zed + 1 = 1"
proof -
  have a [theorem_semantics \<open>in a proof\<close>]: "zed + 8 = 8" by (simp add: zed_def)
  have b [theorem_semantics \<open> \<close>]: "zed + 9 = 9" by (simp add: zed_def)
  note zed_undeclared [theorem_semantics \<open>in a proof\<close>]
  note [[theorem_semantics \<open>in a proof\<close>]]
  note [[constant_semantics point \<open>in a proof\<close>]] and [[constant_semantics Suc \<open>in a proof\<close>]]
  note [[named_theorems_semantics refl \<open>in a proof\<close>]] and [[type_semantics nat \<open>\<close>]]
  ML_val \<open>
    check_refused \<^context> "constant_semantics nix \<open>x\<close>"
      (error_of (fn () => Proof_Context.read_const {proper = true, strict = false} \<^context> "nix"))\<close>
  show ?thesis by (rule zed_add)
qed

lemma in_proof: "zed + 8 = 8" "zed + 9 = 9" by (simp_all add: zed_def)
ML \<open>
val _ = check_facts \<^theory> [("in_proof", [NONE, NONE]), ("zed_undeclared", [NONE])]
val _ = check_entities \<^theory> [(Universal_Key.Constant \<^const_name>\<open>point\<close>, NONE)]
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
\<close>


section \<open>A rule attribute before and after the declaration, at theory level\<close>

lemma changed_first [symmetric, theorem_semantics \<open>changed_first\<close>]: "zed + 10 = 10" by (simp add: zed_def)
lemma changed_last [theorem_semantics \<open>changed_last\<close>, symmetric]: "zed + 11 = 11" by (simp add: zed_def)
ML \<open>val _ = check_facts \<^theory> [("changed_first", [SOME "changed_first"]), ("changed_last", [NONE])]\<close>


section \<open>The block of a locale\<close>

locale other = fixes h :: nat
begin
definition other_const where "other_const = h"
typedecl other_type
named_theorems other_rules
end

locale L = fixes f :: "nat \<Rightarrow> nat" assumes f0: "f 0 = 0"
begin

lemma bar [theorem_semantics \<open>bar\<close>]: "f (f 0) = 0" by (simp add: f0)
lemma several [theorem_semantics \<open>several\<close>]: "f 0 + 1 = 1" "f 0 + 2 = 2" by (simp_all add: f0)
lemma undeclared: "f 0 + 3 = 3" by (simp add: f0)
lemma declared_later: "f 0 + 4 = 4" by (simp add: f0)
declare declared_later [theorem_semantics \<open>declared_later\<close>]
declare f0 [theorem_semantics \<open>f0\<close>]

definition foo where [theorem_semantics \<open>foo_def\<close>]: "foo = f 1"
definition foo_undeclared where "foo_undeclared = f 1"
abbreviation short where "short \<equiv> f 2"
datatype colour = Red | Green
named_theorems block_rules
declare [[constant_semantics foo \<open>foo\<close>, constant_semantics short \<open>short\<close>, constant_semantics Red \<open>Red\<close>]]
declare [[type_semantics colour \<open>colour\<close>, named_theorems_semantics block_rules \<open>block_rules\<close>]]
declare [[locale_semantics L \<open>L\<close>, constant_semantics L \<open>L, the predicate\<close>]]

context fixes m :: nat
begin
lemma nested [theorem_semantics \<open>nested\<close>]: "f 0 + m = m" by (simp add: f0)
definition nested_const where [theorem_semantics \<open>nested_const_def\<close>]: "nested_const = f m"
declare [[constant_semantics nested_const \<open>nested_const\<close>]]
end

inductive ev where
  ev_base [theorem_semantics \<open>ev_base\<close>]: "ev (f 0)"
| ev_step: "ev k \<Longrightarrow> ev (k + f 2)"

lemma changed_first_in_L [symmetric, theorem_semantics \<open>changed_first_in_L\<close>]: "f 0 + 5 = 5"
  by (simp add: f0)
lemma changed_last_in_L [theorem_semantics \<open>changed_last_in_L\<close>, symmetric]: "f 0 + 6 = 6"
  by (simp add: f0)

text \<open>Refused: what this block does not declare, a constant that is only local, and the general cases.\<close>

ML \<open>
local val ctxt = \<^context> in
val _ = check_refused ctxt "constant_semantics zed \<open>x\<close>" (not_of_locale "zed" "L")
val _ = check_refused ctxt "constant_semantics Suc \<open>x\<close>" (not_of_locale "Suc" "L")
val _ = check_refused ctxt "constant_semantics other.other_const \<open>x\<close>" (not_of_locale "other.other_const" "L")
val _ = check_refused ctxt "type_semantics thing \<open>x\<close>" (not_of_locale "thing" "L")
val _ = check_refused ctxt "type_semantics other.other_type \<open>x\<close>" (not_of_locale "other.other_type" "L")
val _ = check_refused ctxt "class_semantics pointed \<open>x\<close>" (not_of_locale "pointed" "L")
val _ = check_refused ctxt "locale_semantics other \<open>x\<close>" (not_of_locale "other" "L")
val _ = check_refused ctxt "named_theorems_semantics rules \<open>x\<close>" (not_of_locale "rules" "L")
val _ = check_refused ctxt "constant_semantics foo \<open> \<close>" empty_text
val _ = check_refused_for @{thm bar} ctxt "theorem_semantics \<open> \<close>" empty_text
val _ = check_refused ctxt "theorem_semantics \<open>x\<close>"
  "theorem_semantics needs a theorem: write \"declare <fact> [theorem_semantics \<open>\<dots>\<close>]\"."
val _ = check_refused ctxt "named_theorems_semantics foo_def \<open>x\<close>"
  "\"foo_def\" is an ordinary fact, not a collection such as \"named_theorems\" makes. For its \
  \theorem, write \"declare foo_def [theorem_semantics \<open>\<dots>\<close>]\"."
end
\<close>

end

lemma (in L) by_lemma_in [theorem_semantics \<open>by_lemma_in\<close>]: "f 0 + 7 = 7" by (simp add: f0)

ML \<open>
val _ = check_facts \<^theory>
  [("L.bar", [SOME "bar"]), ("L.several", [SOME "several", SOME "several"]), ("L.undeclared", [NONE]),
   ("L.declared_later", [SOME "declared_later"]), ("L.f0", [SOME "f0"]), ("L.foo_def", [SOME "foo_def"]),
   ("L.foo_undeclared_def", [NONE]), ("L.nested", [SOME "nested"]),
   ("L.nested_const_def", [SOME "nested_const_def"]), ("L.by_lemma_in", [SOME "by_lemma_in"]),
   (*Isabelle gives a locale's theory-level fact no attributes: it is the lemma as it was stated*)
   ("L.changed_first_in_L", [SOME "changed_first_in_L"]), ("L.changed_last_in_L", [NONE])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, SOME "foo"),
   (Universal_Key.Constant \<^const_name>\<open>L.foo_undeclared\<close>, NONE),
   (Universal_Key.Constant \<^const_abbrev>\<open>L.short\<close>, SOME "short"),
   (Universal_Key.Constant \<^const_name>\<open>L.Red\<close>, SOME "Red"),
   (Universal_Key.Constant \<^const_name>\<open>L.nested_const\<close>, SOME "nested_const"),
   (Universal_Key.Constant \<^const_name>\<open>L\<close>, SOME "L, the predicate"),
   (Universal_Key.Type \<^type_name>\<open>L.colour\<close>, SOME "colour"),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>L.block_rules\<close>, SOME "block_rules"),
   (Universal_Key.Locale \<^locale>\<open>L\<close>, SOME "L")]

(*a rule entry carries its theorem, and takes the theorem's text*)
val (base, step) = (case @{thms L.ev.intros} of [base, step] => (base, step) | _ => raise Match)
val _ =
  [Universal_Key.Theorem, Universal_Key.Introduction_Rule, Universal_Key.Elimination_Rule,
   Universal_Key.Induction_Rule, Universal_Key.Case_Split_Rule]
  |> List.app (fn rule => check_entities \<^theory> [(rule base, SOME "ev_base"), (rule step, NONE)])
\<close>


section \<open>An heir of the locale\<close>

locale heir = L + assumes f1: "f 1 = 1"
begin

lemma heir_own [theorem_semantics \<open>heir_own\<close>]: "f 1 + f 0 = 1" by (simp add: f0 f1 del: One_nat_def)
lemma restates_bar: "f (f 0) = 0" by (rule bar)
declare undeclared [theorem_semantics \<open>undeclared, in the heir's block\<close>]
declare several [theorem_semantics \<open>several, in the heir's block\<close>]
interpretation inside: other 3 .

ML \<open>
local val ctxt = \<^context> in
val _ = check_refused ctxt "constant_semantics foo \<open>x\<close>" (local_in_locale "foo" "heir")
val _ = check_refused ctxt "constant_semantics L.foo \<open>x\<close>" (not_of_locale "L.foo" "heir")
val _ = check_refused ctxt "constant_semantics inside.other_const \<open>x\<close>"
  (local_in_locale "inside.other_const" "heir")
val _ = check_refused ctxt "locale_semantics L \<open>x\<close>" (not_of_locale "L" "heir")
end
\<close>

end

ML \<open>
val _ = check_facts \<^theory>
  [("heir.heir_own", [SOME "heir_own"]), ("heir.restates_bar", [NONE]), ("L.bar", [SOME "bar"]),
   ("L.undeclared", [NONE]), ("L.several", [SOME "several", SOME "several"])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, SOME "foo"),
   (Universal_Key.Locale \<^locale>\<open>L\<close>, SOME "L"), (Universal_Key.Locale \<^locale>\<open>heir\<close>, NONE)]
\<close>


section \<open>Several notes for one statement\<close>

text \<open>Of two notes of one locale the later one counts. A rule attribute keeps the two texts apart in the
  locale's context.\<close>

locale twice = fixes f :: "nat \<Rightarrow> nat" assumes f0: "f 0 = 0"
begin
lemma a1 [symmetric, theorem_semantics \<open>a1\<close>]: "f 0 + 1 = 1" by (simp add: f0)
lemma a2 [theorem_semantics \<open>a2\<close>]: "f 0 + 1 = 1" by (simp add: f0)
lemma b1 [theorem_semantics \<open>b1\<close>]: "f 0 + 2 = 2" by (simp add: f0)
lemma b2 [symmetric, theorem_semantics \<open>b2\<close>]: "f 0 + 2 = 2" by (simp add: f0)
end
ML \<open>
val _ = check_facts \<^theory>
  [("twice.a1", [SOME "a2"]), ("twice.a2", [SOME "a2"]), ("twice.b1", [SOME "b2"]), ("twice.b2", [SOME "b2"])]
\<close>

text \<open>Of two locales the first in the run's list counts.\<close>

locale one_side = fixes f :: nat
begin
lemma same [theorem_semantics \<open>one_side\<close>]: "zed + 12 = 12" by (simp add: zed_def)
end
locale the_other_side = fixes f :: nat
begin
lemma same [theorem_semantics \<open>the_other_side\<close>]: "zed + 12 = 12" by (simp add: zed_def)
end
ML \<open>
val first =
  Theory_Structure.get_locales_with_positions (Context.Theory \<^theory>)
  |> map (Long_Name.base_name o #1) |> filter (member (op =) ["one_side", "the_other_side"]) |> hd
val _ = check_facts \<^theory> [("one_side.same", [SOME first]), ("the_other_side.same", [SOME first])]
\<close>


section \<open>A locale joined with itself under another instance\<close>

locale ordered = fixes le :: "'a \<Rightarrow> 'a \<Rightarrow> bool" (infix \<open>\<sqsubseteq>\<close> 50)
  assumes refl: "x \<sqsubseteq> x"
begin
sublocale dual: ordered "\<lambda>x y. y \<sqsubseteq> x" by unfold_locales (rule refl)
lemma ex_above [theorem_semantics \<open>ex_above\<close>]: "\<exists>y. x \<sqsubseteq> y" using refl by blast
definition top where "top x \<longleftrightarrow> (\<forall>y. y \<sqsubseteq> x)"
declare [[constant_semantics top \<open>top\<close>]]
end

context ordered
begin
lemma ex_below: "\<exists>y. y \<sqsubseteq> x" by (rule dual.ex_above)
end

locale renamed = ordered le' for le' :: "'b \<Rightarrow> 'b \<Rightarrow> bool" (infix \<open>\<unlhd>\<close> 50)
begin
lemma ex_above' [theorem_semantics \<open>ex_above'\<close>]: "\<exists>y. x \<unlhd> y \<and> True" using refl by blast
lemma ex_below': "\<exists>y. y \<unlhd> x \<and> True" using refl by blast
end

ML \<open>
val _ = check_facts \<^theory>
  [("ordered.ex_above", [SOME "ex_above"]), ("ordered.ex_below", [NONE]),
   ("renamed.ex_above'", [SOME "ex_above'"]), ("renamed.ex_below'", [NONE])]
val _ = check_entities \<^theory> [(Universal_Key.Constant \<^const_name>\<open>ordered.top\<close>, SOME "top")]
\<close>


section \<open>A text inside the argument of another attribute\<close>

attribute_setup with_facts = \<open>Attrib.thms >> K (Thm.declaration_attribute (K I))\<close>

locale inside_argument = fixes f :: "nat \<Rightarrow> nat" assumes f0: "f 0 = 0"
begin
lemma a [with_facts f0 [theorem_semantics \<open>inside an argument\<close>]]: "f 0 + 1 = 1" by (simp add: f0)
end
ML \<open>val _ = check_facts \<^theory> [("inside_argument.f0", [NONE]), ("inside_argument.a", [NONE])]\<close>


section \<open>The theory level counts before a locale's block, whatever the order of writing\<close>

locale both = fixes f :: "nat \<Rightarrow> nat" assumes f0: "f 0 = 0"
begin
definition c1 where "c1 = f 1"
definition c2 where "c2 = f 2"
lemma l1: "f 0 + 1 = 1" by (simp add: f0)
lemma l2: "f 0 + 2 = 2" by (simp add: f0)
declare l1 [theorem_semantics \<open>block\<close>] [[constant_semantics c1 \<open>block\<close>]]
end
declare both.l1 [theorem_semantics \<open>theory level\<close>] [[constant_semantics both.c1 \<open>theory level\<close>]]
declare both.l2 [theorem_semantics \<open>theory level\<close>] [[constant_semantics both.c2 \<open>theory level\<close>]]
context both
begin
declare l2 [theorem_semantics \<open>block\<close>] [[constant_semantics c2 \<open>block\<close>]]
end
ML \<open>
val _ = check_facts \<^theory> [("both.l1", [SOME "theory level"]), ("both.l2", [SOME "theory level"])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>both.c1\<close>, SOME "theory level"),
   (Universal_Key.Constant \<^const_name>\<open>both.c2\<close>, SOME "theory level")]
\<close>


section \<open>The theorems of an interpretation take no text\<close>

interpretation I: L "\<lambda>x. x" by unfold_locales simp
global_interpretation G: L "\<lambda>x. x * 2" defines g_foo = G.foo by unfold_locales simp
locale joined = fixes g :: "nat \<Rightarrow> nat" assumes g0: "g 0 = 0"
sublocale joined \<subseteq> J: L g by unfold_locales (rule g0)
interpretation K: joined "\<lambda>x. x * 3" by unfold_locales simp
ML \<open>
val _ = check_facts \<^theory>
  [("I.bar", [NONE]), ("I.several", [NONE, NONE]), ("I.foo_def", [NONE]), ("G.bar", [NONE]),
   ("G.foo_def", [NONE]), ("K.J.bar", [NONE]), ("K.J.several", [NONE, NONE])]
val _ = check_entities \<^theory> [(Universal_Key.Constant \<^const_name>\<open>g_foo\<close>, NONE)]
\<close>
text \<open>Written for them at theory level, a text reaches them.\<close>
declare I.bar [theorem_semantics \<open>I.bar\<close>]
declare [[constant_semantics I.foo \<open>I.foo\<close>]]
ML \<open>
val _ = check_facts \<^theory> [("I.bar", [SOME "I.bar"]), ("L.bar", [SOME "bar"])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_abbrev>\<open>I.foo\<close>, SOME "I.foo"),
   (Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, SOME "foo")]
\<close>


section \<open>The block of a class\<close>

class C = fixes c :: "'a \<Rightarrow> 'a" assumes cc: "c (c x) = c x"
begin

definition d where "d x = c (c x)"
declare [[constant_semantics d \<open>d\<close>, class_semantics C \<open>C\<close>]]
lemma dd [theorem_semantics \<open>dd\<close>]: "d x = c x" by (simp add: d_def cc)
lemma changed_first_in_C [symmetric, theorem_semantics \<open>changed_first_in_C\<close>]: "c (c (c x)) = c x"
  by (simp add: cc)
interpretation inside: other 4 .

context fixes y :: 'a
begin
definition inner where "inner = c y"
ML \<open>val _ = check_refused \<^context> "constant_semantics inner \<open>x\<close>" (local_in_class "inner" "C")\<close>
end
declare [[constant_semantics inner \<open>inner\<close>]]

ML \<open>
val _ = check_refused \<^context> "constant_semantics inside.other_const \<open>x\<close>"
  (local_in_class "inside.other_const" "C")
val _ = check_refused \<^context> "constant_semantics d \<open> \<close>" empty_text
\<close>

end

lemma (in C) by_lemma_in_C [theorem_semantics \<open>by_lemma_in_C\<close>]: "c (d x) = c x" by (simp add: d_def cc)

interpretation at_nat: C "\<lambda>x::nat. x" by standard simp

ML \<open>
val _ = check_facts \<^theory>
  [("C_class.dd", [SOME "dd"]), ("C_class.changed_first_in_C", [SOME "changed_first_in_C"]),
   ("C_class.by_lemma_in_C", [SOME "by_lemma_in_C"]),
   (*the locale form takes a text only when it is named*)
   ("C.dd", [NONE]), ("at_nat.dd", [NONE]), ("at_nat.by_lemma_in_C", [NONE])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>C_class.d\<close>, SOME "d"), (Universal_Key.Constant \<^const_name>\<open>C.d\<close>, NONE),
   (Universal_Key.Constant \<^const_name>\<open>C_class.inner\<close>, SOME "inner"),
   (Universal_Key.Class \<^class>\<open>C\<close>, SOME "C"), (Universal_Key.Locale \<^locale>\<open>C\<close>, NONE)]
\<close>
declare C.dd [theorem_semantics \<open>C.dd\<close>] [[constant_semantics C.d \<open>C.d\<close>]]
ML \<open>
val _ = check_facts \<^theory> [("C.dd", [SOME "C.dd"]), ("C_class.dd", [SOME "dd"])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>C.d\<close>, SOME "C.d"), (Universal_Key.Constant \<^const_name>\<open>C_class.d\<close>, SOME "d")]
\<close>

text \<open>A class's block is theory level: of it and the theory level the later writing counts.\<close>

context C
begin
definition e1 where "e1 x = c (c (d x))"
definition e2 where "e2 x = c (c (d x))"
lemma m1: "c (c (c (c x))) = c x" by (simp add: cc)
lemma m2: "c (c (c (c (c x)))) = c x" by (simp add: cc)
declare m1 [theorem_semantics \<open>block\<close>] [[constant_semantics e1 \<open>block\<close>]]
end
declare C_class.m1 [theorem_semantics \<open>theory level\<close>] [[constant_semantics C_class.e1 \<open>theory level\<close>]]
declare C_class.m2 [theorem_semantics \<open>theory level\<close>] [[constant_semantics C_class.e2 \<open>theory level\<close>]]
context C
begin
declare m2 [theorem_semantics \<open>block\<close>] [[constant_semantics e2 \<open>block\<close>]]
end
ML \<open>
val _ = check_facts \<^theory> [("C_class.m1", [SOME "theory level"]), ("C_class.m2", [SOME "block"])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>C_class.e1\<close>, SOME "theory level"),
   (Universal_Key.Constant \<^const_name>\<open>C_class.e2\<close>, SOME "block")]
\<close>


section \<open>A \<open>context\<close> block at theory level, an instantiation\<close>

context fixes g :: "nat \<Rightarrow> nat" assumes g0: "g 0 = 0"
begin
definition in_context where [theorem_semantics \<open>in_context_def\<close>]: "in_context = g 1"
declare [[constant_semantics in_context \<open>in_context\<close>]]
lemma exported [theorem_semantics \<open>exported\<close>]: "g 0 + 1 = 1" by (simp add: g0)
interpretation inside: other 5 .
ML \<open>
val _ = check_refused \<^context> "constant_semantics inside.other_const \<open>x\<close>"
  (local_in_context "inside.other_const" "Declared_Interpretation_Test.inside.other_const")
\<close>
end

instantiation nat :: C
begin
definition c_nat where [theorem_semantics \<open>c_nat_def\<close>]: "c = (\<lambda>x::nat. x)"
definition aux where "aux = (13::nat)"
declare [[constant_semantics aux \<open>aux\<close>]]
instance by standard (simp add: c_nat_def)
end

ML \<open>
val _ = check_facts \<^theory>
  [("in_context_def", [SOME "in_context_def"]), ("exported", [SOME "exported"]),
   ("c_nat_def", [SOME "c_nat_def"]), ("aux_def", [NONE])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>in_context\<close>, SOME "in_context"),
   (Universal_Key.Constant \<^const_name>\<open>aux\<close>, SOME "aux")]
\<close>


section \<open>A declaration applied to a theory out of sight records nothing\<close>

ML \<open>
local
  val sum = @{lemma "zed + 13 = 13" by (simp add: zed_def)}
  fun text_after thy =
    thy |> Attrib.global_notes ""
      [((\<^binding>\<open>sum\<close>, []), [([sum], @{attributes [theorem_semantics \<open>in sight\<close>]})])]
    |> #2 |> (fn thy' => Declared_Interpretation.declared thy' (Universal_Key.Theorem sum))
in
val _ = check "in sight" (print_texts [SOME "in sight"]) (print_texts [text_after \<^theory>])
val _ = check "out of sight" (print_texts [NONE])
  (print_texts [text_after (Context_Position.set_visible_global false \<^theory>)])
end
\<close>


section \<open>The entries of the run\<close>

text \<open>A member of a collection that no fact of this theory states.\<close>
declare conjI [rules, theorem_semantics \<open>member\<close>]

ML \<open>
val _ = Remote_Procedure_Calling.load ["Isabelle_Semantic_Embedding"]
val _ = check_entries \<^theory>
  [(Universal_Key.Theorem @{thm zed_add}, SOME "zed_add"),
   (Universal_Key.Theorem @{thm zed_undeclared}, NONE),
   (Universal_Key.Theorem @{thm conjI}, SOME "member"),
   (Universal_Key.Theorem @{thm L.bar}, SOME "bar"),
   (Universal_Key.Theorem @{thm L.undeclared}, NONE),
   (Universal_Key.Theorem base, SOME "ev_base"),
   (Universal_Key.Introduction_Rule base, SOME "ev_base"),
   (Universal_Key.Introduction_Rule step, NONE),
   (Universal_Key.Constant \<^const_name>\<open>zed\<close>, SOME "zed, again"),
   (Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, SOME "foo"),
   (Universal_Key.Constant \<^const_name>\<open>L.foo_undeclared\<close>, NONE),
   (Universal_Key.Type \<^type_name>\<open>thing\<close>, SOME "thing"),
   (Universal_Key.Class \<^class>\<open>C\<close>, SOME "C"),
   (Universal_Key.Locale \<^locale>\<open>L\<close>, SOME "L"),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>rules\<close>, SOME "rules")]
\<close>

end
