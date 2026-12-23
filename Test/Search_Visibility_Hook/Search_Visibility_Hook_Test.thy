(* With no invisible names the persistent-cache pass stays off on any Isabelle. *)
theory Search_Visibility_Hook_Test
  imports Semantic_Embedding.Semantic_Embedding
begin

ML \<open>
  val context = Context.Proof \<^context>
  val _ = \<^assert> (not (Search_Visibility_Hooks.any_invisible context))
  val _ = \<^assert> (not (Search_Visibility_Hooks.is_invisible context (Markup.factN, "dummy")))
  val {is_declared_infra_thm, ...} = Infra_Filter.gen_infra_filters context
  val _ = \<^assert> (is_none is_declared_infra_thm)
\<close>

end
