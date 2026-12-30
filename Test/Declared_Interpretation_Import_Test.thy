(* The declared interpretations in a theory that imports another one with declarations
   (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md): nothing is inherited, the block of the
   other theory's locale is refused, and a named entity of another theory takes a text
   through Declared_Interpretation.declared_for_others only. *)
theory Declared_Interpretation_Import_Test
  imports Declared_Interpretation_Test
begin

ML \<open>
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
val _ = check_facts \<^theory> [("zed_add", [NONE]), ("L.bar", [NONE]), ("C_class.dd", [NONE])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>zed\<close>, NONE), (Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, NONE)]
\<close>


section \<open>The block of the first theory's locale is refused\<close>

context L
begin

definition added where "added = f 3"
lemma added_lemma: "f 0 + 20 = 20" by (simp add: f0)

ML \<open>
local
  val first = Context.theory_long_name (Context.get_theory {long = false} \<^theory> "Declared_Interpretation_Test")
in
val block_of_other_theory =
  "The locale \"L\" is declared in theory " ^ quote first ^ ", so no interpretation can be declared in \
  \its block here. Write the declaration after the block, with the qualified name. For a theorem that \
  \this theory does not state, state it again there: \"lemmas <name> = <qualified name> \
  \[theorem_semantics \<open>\<dots>\<close>]\"."
end
(*the place is tested before the name is read, and before the text*)
val sources =
  ["constant_semantics foo \<open>x\<close>", "constant_semantics added \<open>x\<close>", "constant_semantics nix \<open> \<close>",
   "type_semantics colour \<open>x\<close>", "class_semantics C \<open>x\<close>", "locale_semantics L \<open>x\<close>",
   "named_theorems_semantics block_rules \<open>x\<close>", "theorem_semantics \<open>x\<close>"]
val _ = sources |> List.app (fn source => check_refused \<^context> source block_of_other_theory)
val _ = check_refused_for @{thm bar} \<^context> "theorem_semantics \<open>x\<close>" block_of_other_theory
\<close>

context fixes m :: nat
begin
ML \<open>val _ = check_refused \<^context> "constant_semantics foo \<open>x\<close>" block_of_other_theory\<close>
end

end

ML \<open>
(*"lemma (in L)" and an "assumes" of it*)
local
  val lthy = Named_Target.init [] \<^locale>\<open>L\<close> \<^theory>
  val declaration = @{attributes [theorem_semantics \<open>x\<close>]}
  val by_TrueI = Method.Basic (fn ctxt => SIMPLE_METHOD' (resolve_tac ctxt @{thms TrueI}))
  fun lemma_in elems =
    lthy
    |> Specification.theorem_cmd {verbose = false, long = true, kind = Thm.theoremK} NONE (K I)
        Binding.empty_atts [] elems
        (Element.Shows [((\<^binding>\<open>refused\<close>, declaration), [("True", [])])])
    |> Proof.global_terminal_proof ((by_TrueI, Position.no_range), NONE)
in
val _ = check "lemma (in L)" block_of_other_theory (error_of (fn () => lemma_in []))
val _ = check "lemma (in L) assumes" block_of_other_theory (error_of (fn () =>
  lemma_in [Element.Assumes [((\<^binding>\<open>a\<close>, declaration), [("f 1 = 1", [])])]]))
end
\<close>

text \<open>The forms that work, after the block.\<close>

lemmas my_bar = L.bar [theorem_semantics \<open>my_bar\<close>]
lemmas my_conjI = conjI [theorem_semantics \<open>my_conjI\<close>]
declare L.added_lemma [theorem_semantics \<open>added_lemma\<close>] [[constant_semantics L.added \<open>added\<close>]]

text \<open>A declared statement of the first theory, stated again without a declaration.\<close>

lemma zed_add_again: "zed + 1 = 1" by (rule zed_add)
lemmas several_again = L.several

ML \<open>
val _ = check_facts \<^theory>
  [("my_bar", [SOME "my_bar"]), ("my_conjI", [SOME "my_conjI"]), ("L.added_lemma", [SOME "added_lemma"]),
   ("zed_add_again", [NONE]), ("several_again", [NONE, NONE])]
val _ = check_entities \<^theory> [(Universal_Key.Constant \<^const_name>\<open>L.added\<close>, SOME "added")]
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
\<close>


section \<open>An heir and interpretations of the first theory's locale\<close>

locale heir_here = L
begin
lemma heir_own [theorem_semantics \<open>heir_own\<close>]: "f 0 + 21 = 21" by (simp add: f0)
lemma heir_restates: "f 0 + 1 = 1" by (rule several)
end

interpretation I2: L "\<lambda>x. x * 4" by unfold_locales simp
global_interpretation G2: L "\<lambda>x. x * 5" defines g2_foo = G2.foo by unfold_locales simp
locale joined_here = fixes g :: "nat \<Rightarrow> nat" assumes g0: "g 0 = 0"
sublocale joined_here \<subseteq> J2: L g by unfold_locales (rule g0)
interpretation K2: joined_here "\<lambda>x. x * 6" by unfold_locales simp

ML \<open>
val _ = check_facts \<^theory>
  [("heir_here.heir_own", [SOME "heir_own"]), ("heir_here.heir_restates", [NONE]), ("I2.bar", [NONE]),
   ("I2.several", [NONE, NONE]), ("G2.bar", [NONE]), ("K2.J2.bar", [NONE])]
(*the heir's context holds the declarations of the first theory's block, which are not its own*)
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>L.foo\<close>, NONE), (Universal_Key.Type \<^type_name>\<open>L.colour\<close>, NONE),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>L.block_rules\<close>, NONE),
   (Universal_Key.Locale \<^locale>\<open>L\<close>, NONE), (Universal_Key.Constant \<^const_name>\<open>g2_foo\<close>, NONE)]
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
\<close>


section \<open>The block of the first theory's class\<close>

context C
begin
definition added_in_C where "added_in_C x = c (d x)"
declare [[constant_semantics added_in_C \<open>added_in_C\<close>]]
lemma added_lemma_in_C [theorem_semantics \<open>added_lemma_in_C\<close>]: "added_in_C x = c x"
  by (simp add: added_in_C_def d_def cc)
end

interpretation at_int: C "\<lambda>x::int. x" by standard simp

ML \<open>
val _ = check_facts \<^theory>
  [("C_class.added_lemma_in_C", [SOME "added_lemma_in_C"]), ("C.added_lemma_in_C", [NONE]),
   ("at_int.added_lemma_in_C", [NONE]), ("at_int.dd", [NONE])]
val _ = check_entities \<^theory>
  [(Universal_Key.Constant \<^const_name>\<open>C_class.added_in_C\<close>, SOME "added_in_C"),
   (Universal_Key.Constant \<^const_name>\<open>C.added_in_C\<close>, NONE)]
\<close>


section \<open>Named entities of other theories: the first one and the distribution\<close>

ML \<open>
val others =
  [(Universal_Key.Constant \<^const_name>\<open>zed\<close>, "Declared_Interpretation_Test"),
   (Universal_Key.Type \<^type_name>\<open>thing\<close>, "Declared_Interpretation_Test"),
   (Universal_Key.Class \<^class>\<open>pointed\<close>, "Declared_Interpretation_Test"),
   (Universal_Key.Locale \<^locale>\<open>plain\<close>, "Declared_Interpretation_Test"),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>rules\<close>, "Declared_Interpretation_Test"),
   (Universal_Key.Constant \<^const_name>\<open>rev\<close>, "List"),
   (Universal_Key.Type \<^type_name>\<open>list\<close>, "List"),
   (Universal_Key.Class \<^class>\<open>order\<close>, "Orderings"),
   (Universal_Key.Locale \<^locale>\<open>semigroup\<close>, "Groups"),
   (Universal_Key.Theorem_Collection \<^named_theorems>\<open>algebra_simps\<close>, "Groups")]

(*all of them are listed with this text, under the key that their own theory gives them*)
fun check_others thy text =
  let
    fun key_in thy' = Universal_Key.key_of NONE (Context.Theory thy')
    val expected = others |> map (fn (entity, home) =>
      (key_in (Context.get_theory {long = false} thy home) entity, text))
    val actual = Declared_Interpretation.declared_for_others thy |> map (apfst (key_in thy))
  in
    \<^assert> (length actual = length expected andalso eq_set (op =) (actual, expected));
    check_entities thy (map (fn (entity, _) => (entity, NONE)) others)
  end
\<close>

declare [[constant_semantics zed \<open>theory level\<close>, type_semantics thing \<open>theory level\<close>,
  class_semantics pointed \<open>theory level\<close>, locale_semantics plain \<open>theory level\<close>,
  named_theorems_semantics rules \<open>theory level\<close>, constant_semantics rev \<open>theory level\<close>,
  type_semantics list \<open>theory level\<close>, class_semantics order \<open>theory level\<close>,
  locale_semantics semigroup \<open>theory level\<close>, named_theorems_semantics algebra_simps \<open>theory level\<close>]]
ML \<open>val _ = check_others \<^theory> "theory level"\<close>

class own_class = fixes p :: 'a
begin
declare [[constant_semantics zed \<open>class\<close>, type_semantics thing \<open>class\<close>,
  class_semantics pointed \<open>class\<close>, locale_semantics plain \<open>class\<close>,
  named_theorems_semantics rules \<open>class\<close>, constant_semantics rev \<open>class\<close>,
  type_semantics list \<open>class\<close>, class_semantics order \<open>class\<close>,
  locale_semantics semigroup \<open>class\<close>, named_theorems_semantics algebra_simps \<open>class\<close>]]
end
ML \<open>val _ = check_others \<^theory> "class"\<close>

context fixes m :: nat
begin
declare [[constant_semantics zed \<open>context\<close>, type_semantics thing \<open>context\<close>,
  class_semantics pointed \<open>context\<close>, locale_semantics plain \<open>context\<close>,
  named_theorems_semantics rules \<open>context\<close>, constant_semantics rev \<open>context\<close>,
  type_semantics list \<open>context\<close>, class_semantics order \<open>context\<close>,
  locale_semantics semigroup \<open>context\<close>, named_theorems_semantics algebra_simps \<open>context\<close>]]
end
ML \<open>val _ = check_others \<^theory> "context"\<close>

locale own_locale = fixes n :: nat
begin
ML \<open>
val _ =
  [("constant_semantics", "zed"), ("type_semantics", "thing"), ("class_semantics", "pointed"),
   ("locale_semantics", "plain"), ("named_theorems_semantics", "rules"), ("constant_semantics", "rev"),
   ("type_semantics", "list"), ("class_semantics", "order"), ("locale_semantics", "semigroup"),
   ("named_theorems_semantics", "algebra_simps")]
  |> List.app (fn (attribute, x) =>
    check_refused \<^context> (implode_space [attribute, x, "\<open>x\<close>"]) (not_of_locale x "own_locale"))
\<close>
end


section \<open>What the run sends to Python\<close>

ML \<open>
val _ = Remote_Procedure_Calling.load ["Isabelle_Semantic_Embedding"]
val first = Context.get_theory {long = false} \<^theory> "Declared_Interpretation_Test"
val hol = Context.get_theory {long = false} \<^theory> "HOL"
fun payload_of thy = Semantic_Store.enumerate_entries NONE (Context.Theory thy)
fun key_in thy = Universal_Key.key_of NONE (Context.Theory thy) o Universal_Key.Theorem

(*a restated theorem's entry has the key that the statement has where it was stated first*)
val _ = \<^assert> (key_in \<^theory> @{thm my_bar} = key_in first @{thm L.bar})
val _ = \<^assert> (key_in \<^theory> @{thm my_conjI} = key_in hol @{thm conjI})
val _ = check_entries \<^theory>
  [(Universal_Key.Theorem @{thm my_bar}, SOME "my_bar"),
   (Universal_Key.Theorem @{thm my_conjI}, SOME "my_conjI"),
   (Universal_Key.Theorem @{thm zed_add_again}, NONE),
   (Universal_Key.Constant \<^const_name>\<open>L.added\<close>, SOME "added"),
   (Universal_Key.Constant \<^const_name>\<open>C_class.added_in_C\<close>, SOME "added_in_C")]

(*the texts for other theories' entities go by the keys that these have among their own theory's
  entries*)
val {declared_for_others, theory_finished, ...} = payload_of \<^theory>
val _ = \<^assert> (length declared_for_others = length others)
val first_payload = payload_of first
val _ = \<^assert> (
  length (filter (fn entry => member (op =) declared_for_others (#5 entry, "context"))
    (#entries first_payload)) =
  length (filter (fn (_, home) => home = "Declared_Interpretation_Test") others))

(*the theory that is being read is not finished, an imported one is*)
val _ = \<^assert> (not theory_finished andalso #theory_finished first_payload)
val _ = \<^assert> (null (#declared_for_others first_payload))

(*a theory that only declares texts for others*)
val only_declares =
  Theory.begin_theory (\<^unchecked_name>\<open>Declared_Interpretation_Only\<close>, Position.none) [\<^theory>]
  |> Named_Target.theory_map (fn lthy =>
      #2 (Local_Theory.notes
        [(Binding.empty_atts, [([Drule.dummy_thm], @{attributes [constant_semantics zed \<open>only\<close>]})])] lthy))
val {entries, declared_for_others, ...} = payload_of only_declares
val _ = \<^assert> (null entries andalso map #2 declared_for_others = ["only"])
\<close>

end
