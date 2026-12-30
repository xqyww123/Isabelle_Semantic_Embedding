(* A theory without declarations that imports theories with some: it has none of their
   declarations (ai-artifacts/DECLARED_INTERPRETATION_PLAN.md section 3.5). *)
theory Declared_Interpretation_Third_Test
  imports Declared_Interpretation_Import_Test
begin

ML \<open>
val _ = \<^assert> (null (Declared_Interpretation.declared_for_others \<^theory>))
val _ = check_facts \<^theory>
  [("zed_add", [NONE]), ("L.bar", [NONE]), ("my_bar", [NONE]), ("my_conjI", [NONE]),
   ("heir_here.heir_own", [NONE]), ("C_class.added_lemma_in_C", [NONE])]
val _ = check_entities \<^theory> (map (fn (entity, _) => (entity, NONE)) others)
\<close>

end
