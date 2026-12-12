(*
  The hook of the search_visibility patch (MLML's ai-artifacts/SEARCH_VISIBILITY_PLAN.md
  §5, §6 item 7) is set exactly when this Isabelle has the patch; with nothing invisible
  and nothing declared, the persistent-cache pass stays off.  Runs on any Isabelle.
*)
theory Search_Visibility_Hook_Test
  imports Semantic_Embedding.Semantic_Embedding
begin

ML \<open>
  val has_patch =
    (ML_Context.eval_source_in (SOME \<^context>) ML_Compiler.flags
      (Input.string "Search_Visibility.any_invisible"); true)
    handle ERROR _ => false
  val _ = \<^assert> (is_some (! Search_Visibility_Hooks.semantic) = has_patch)
  val {is_declared_infra_thm, ...} = Infra_Filter.gen_infra_filters (Context.Proof \<^context>)
  val _ = \<^assert> (is_none is_declared_infra_thm)
\<close>

end
