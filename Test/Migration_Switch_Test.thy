(* The migration switch on the enumeration (ai-artifacts/CROSS_VERSION_MIGRATION_PLAN.md
   §3.1-3.2): with a migration context's handle, a persistent theory's entries carry
   their semantic digest and deps as a WIP theory's do, and the payload carries the
   handle; without one, a persistent theory's entries carry neither.  A WIP theory's
   payload never carries a handle.  Writes nothing to the database. *)
theory Migration_Switch_Test
  imports Semantic_Embedding.Semantic_Embedding
begin

ML \<open>
let
  val _ = Remote_Procedure_Calling.load ["Isabelle_Semantic_Embedding"]
  fun persistent thy = Theory_Hash.is_persistent (Theory_Hash.hash_of thy)
  fun has_digest (_, _, _, _, _, _, _, _, _, d, _, _) = is_some d
  fun has_deps (_, _, _, _, _, _, _, _, _, _, deps, _) = not (null deps)
  fun strip (_, nm, p, _, uk, _, _, _, _, _, _, _) = (nm, p, uk)

  (* a theory from the heap: persistent *)
  val heap = \<^theory>\<open>Product_Type\<close>
  val _ = \<^assert> (persistent heap)
  val off = Semantic_Store.enumerate_entries NONE (Context.Theory heap)
  val on = Semantic_Store.enumerate_entries (SOME 7) (Context.Theory heap)
  val _ = \<^assert> (is_none (#migration off))
  val _ = \<^assert> (not (exists has_digest (#entries off) orelse exists has_deps (#entries off)))
  val _ = \<^assert> (#migration on = SOME 7)
  val _ = \<^assert> (exists has_digest (#entries on) andalso exists has_deps (#entries on))
  (* the switch adds the two fields and changes neither the entries nor their keys *)
  val _ = \<^assert> (map strip (#entries off) = map strip (#entries on))

  (* A WIP theory: one that no session loads, begun here with one constant.  Not this
     theory: a batch build loads the theories of the session it builds, so this theory is
     persistent there (theory_hash.ML, hash_of) *)
  val wip_thy =
    Theory.begin_theory (\<^unchecked_name>\<open>Migration_Switch_WIP.Synthetic\<close>, Position.none)
      [\<^theory>]
    |> Sign.add_consts [(Binding.name "mst_wip_const", \<^typ>\<open>nat\<close>, NoSyn)]
  val _ = \<^assert> (not (persistent wip_thy))
  val wip = Semantic_Store.enumerate_entries (SOME 7) (Context.Theory wip_thy)
  val _ = \<^assert> (is_none (#migration wip))
  val _ = \<^assert> (exists has_digest (#entries wip))
in writeln "Migration_Switch_Test: OK" end
\<close>

end
