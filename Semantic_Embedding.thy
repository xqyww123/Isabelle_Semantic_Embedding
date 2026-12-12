theory Semantic_Embedding
  imports HOL.Record Isabelle_RPC.Remote_Procedure_Calling
  keywords "run_semantic_interpretation" :: diag
begin

(*declare [[ML_debugger, ML_exception_debugger]]*)

ML_file \<open>Tools/pide_state.ML\<close>

ML_file \<open>Tools/Sledgehammer/sledgehammer_embedding_ctxt.ML\<close>
ML_file \<open>Tools/search_visibility_hooks.ML\<close>

\<comment> \<open>The search_visibility patch's table, when this Isabelle has the patch.\<close>
ML \<open>
  ML_Context.eval_source_in (SOME \<^context>) ML_Compiler.flags (Input.string
    "Search_Visibility_Hooks.semantic := SOME \
    \{is_invisible = fn context => \
    \   Search_Visibility.is_invisible context Search_Visibility.Semantic, \
    \ any_invisible = fn context => \
    \   Search_Visibility.any_invisible context Search_Visibility.Semantic}")
  handle ERROR _ => ()
\<close>

ML_file \<open>Tools/infra_filter.ML\<close>
ML_file \<open>Tools/explain_term.ML\<close>
ML_file \<open>Tools/entity_position.ML\<close>
ML_file \<open>Tools/theory_structure.ML\<close>
ML_file \<open>Tools/link_finder.ML\<close>
ML_file \<open>Tools/locale_instance.ML\<close>
ML_file \<open>Tools/semantic_digest.ML\<close>
ML_file \<open>Tools/semantic_store.ML\<close>
ML_file \<open>Tools/interpret_command.ML\<close>

(*
declare [[ML_print_depth = 1000]]
ML \<open>Semantic_Store.query_knn (Context.Proof \<^context>)
    {query_text="'strong/complete induction on natural numbers: to prove P(n) for all n, assume P(m) for all m<n'",
     k=200, kinds=[Universal_Key.InductionRuleK], domain=Semantic_Store.ContextAll,
     term_patterns=[], type_patterns=[],
     theories_include=[], name_contains=[], target_type="nat"}\<close>
*)

end
