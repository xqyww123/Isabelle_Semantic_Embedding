(*
  The Semantic side of the search_visibility patch (MLML's
  ai-artifacts/SEARCH_VISIBILITY_PLAN.md §5, §6 item 8): an entity set invisible
  there is not retrievable, an invisible constant cascades, the persistent-cache
  pass drops both, and no link comes from an invisible locale or template.
  Needs an Isabelle with the patch.  Main is imported because is_infra_method drops
  every method of a theory that Main is not below.
*)
theory Semantic_Search_Visibility_Test
  imports Semantic_Embedding.Semantic_Embedding Main
begin

ML \<open>
structure SV_Test =
struct

fun check msg b = if b then () else error ("Semantic_Search_Visibility_Test: " ^ msg);

fun invisible sides kind name = Search_Visibility.make_invisible sides (kind, name);
val semantic = invisible [Search_Visibility.Semantic];

fun filters ctxt = Infra_Filter.gen_infra_filters (Context.Proof ctxt);

fun target thy loc = Named_Target.init [] loc thy;

(*the note names of the links from source S in a context; S is empty for block lemmas*)
fun link_notes ctxt S =
  Link_Finder.links ctxt
  |> map_filter (fn (_, l: Link_Finder.link) =>
       if #source l = S then SOME (#1 (#note l)) else NONE)
  |> sort_distinct string_ord;

(*the theorems of the local facts in a context whose names end in one of the
  suffixes, each with whether semantic search lists it*)
fun local_listing ctxt suffixes =
  let
    val thy = Proof_Context.theory_of ctxt;
    val {is_infra_thm, ...} = filters ctxt;
  in
    Facts.dest_static false [Global_Theory.facts_of thy] (Proof_Context.facts_of ctxt)
    |> filter (fn (name, _) => exists (fn s => String.isSuffix s name) suffixes)
    |> maps (fn (name, ths) => map (fn th => not (is_infra_thm (name, th))) ths)
  end;

end
\<close>

ML \<open>
local
  val name = (Markup.factN, "hidden")
  val subject = Theory.begin_theory ("Subject", Position.none) [\<^theory>\<open>Main\<close>]
    |> Search_Visibility.make_invisible [Search_Visibility.Semantic] name
in
  val _ = SV_Test.check "subject without the library"
    (Search_Visibility_Hooks.any_invisible (Context.Theory subject) andalso
      Search_Visibility_Hooks.is_invisible (Context.Proof (Proof_Context.init_global subject)) name)
  val _ = SV_Test.check "not hidden in the library"
    (not (Search_Visibility_Hooks.is_invisible (Context.Theory \<^theory>) name))
end
\<close>

definition sv_c :: "nat \<Rightarrow> nat" where "sv_c n = n"
definition sv_d :: "nat \<Rightarrow> nat" where "sv_d n = n"
definition sv_e :: "nat \<Rightarrow> nat" where "sv_e n = n"
lemma sv_c_lemma: "sv_c n = n" by (simp add: sv_c_def)
lemma sv_d_lemma: "sv_d n = n" by (simp add: sv_d_def)
lemma sv_e_lemma: "sv_e n = n" by (simp add: sv_e_def)
lemma sv_named: "sv_d (sv_d n) = n" by (simp add: sv_d_def)
typedecl sv_type
class sv_class = fixes sv_op :: "'a \<Rightarrow> 'a"
named_theorems sv_coll "a collection"
method_setup sv_meth = \<open>Scan.succeed (K (SIMPLE_METHOD all_tac))\<close> "a method"

locale SV_L = fixes f :: "'a \<Rightarrow> 'a"
begin
lemma sv_l1: "f x = f x" by (rule refl)
lemma sv_l2: "f (f x) = f (f x)" by (rule refl)
end

class sv_k = fixes sv_g :: "'a \<Rightarrow> 'a"
sublocale sv_k \<subseteq> s: SV_L "\<lambda>x. sv_g (sv_g x)" .

ML \<open>
fun sv_name base = Long_Name.qualify (Context.theory_base_name \<^theory>) base
fun sv_fact base = (sv_name base, Proof_Context.get_thm \<^context> (sv_name base))
val sv_l = \<^locale>\<open>SV_L\<close> and sv_k = \<^class>\<open>sv_k\<close>
\<close>

text \<open>Nothing invisible: none of the rules fires, and there is no cache pass.\<close>

ML \<open>
local
  val {is_uninterpreted_const, is_infra_thm, is_infra_type, is_infra_class, is_infra_locale,
       is_infra_dynamic_fact, is_infra_method, is_declared_infra_thm, ...} =
    SV_Test.filters \<^context>
in
  val _ = SV_Test.check "no cache pass" (is_none is_declared_infra_thm)
  val _ = SV_Test.check "baseline constants"
    (not (exists is_uninterpreted_const
      [\<^const_name>\<open>sv_c\<close>, \<^const_name>\<open>sv_d\<close>, \<^const_name>\<open>sv_e\<close>]))
  val _ = SV_Test.check "baseline theorems"
    (not (exists (is_infra_thm o sv_fact)
      ["sv_c_lemma", "sv_d_lemma", "sv_e_lemma", "sv_named"]))
  val _ = SV_Test.check "baseline type, class, locale, collection, method"
    (not (is_infra_type \<^type_name>\<open>sv_type\<close> orelse is_infra_class \<^class>\<open>sv_class\<close>
      orelse is_infra_locale sv_l orelse is_infra_dynamic_fact \<^named_theorems>\<open>sv_coll\<close>
      orelse is_infra_method \<^method>\<open>sv_meth\<close>))
  val _ = SV_Test.check "baseline links: both templates of SV_L"
    (SV_Test.link_notes (SV_Test.target \<^theory> sv_k) sv_l = ["sv_l1", "sv_l2"])
  val _ = SV_Test.check "baseline: both local facts of sv_k listed"
    (SV_Test.local_listing (SV_Test.target \<^theory> sv_k) ["sv_l1", "sv_l2"] = [true, true])
end
\<close>

text \<open>The \<open>Find\<close> side alone leaves the Semantic side untouched.\<close>

setup \<open>
  SV_Test.invisible [Search_Visibility.Find] Markup.constantN \<^const_name>\<open>sv_d\<close> #>
  SV_Test.invisible [Search_Visibility.Find] Markup.factN (sv_name "sv_named")
\<close>

ML \<open>
local
  val {is_uninterpreted_const, is_infra_thm, is_declared_infra_thm, ...} =
    SV_Test.filters \<^context>
in
  val _ = SV_Test.check "Find side: no cache pass" (is_none is_declared_infra_thm)
  val _ = SV_Test.check "Find side: sv_d kept" (not (is_uninterpreted_const \<^const_name>\<open>sv_d\<close>))
  val _ = SV_Test.check "Find side: theorems kept"
    (not (exists (is_infra_thm o sv_fact) ["sv_d_lemma", "sv_named"]))
end
\<close>

text \<open>A constant declared \<open>uninterpreted_constant\<close>, then set invisible: the new rule
  comes first, so it cascades.\<close>

declare [[uninterpreted_constant sv_e]]

ML \<open>
local
  val {infra_const_rule, is_infra_thm, ...} = SV_Test.filters \<^context>
in
  val _ = SV_Test.check "declared sv_e: uninterpreted, no cascade"
    (infra_const_rule \<^const_name>\<open>sv_e\<close> = Infra_Filter.Uninterpreted "declared"
      andalso not (is_infra_thm (sv_fact ("sv_e_lemma"))))
end
\<close>

setup \<open>
  SV_Test.semantic Markup.constantN \<^const_name>\<open>sv_c\<close> #>
  SV_Test.semantic Markup.constantN \<^const_name>\<open>sv_e\<close> #>
  SV_Test.semantic Markup.factN (sv_name "sv_named") #>
  SV_Test.semantic Markup.type_nameN \<^type_name>\<open>sv_type\<close> #>
  SV_Test.semantic Markup.classN \<^class>\<open>sv_class\<close> #>
  SV_Test.semantic Markup.factN \<^named_theorems>\<open>sv_coll\<close> #>
  SV_Test.semantic Markup.methodN \<^method>\<open>sv_meth\<close>
\<close>

ML \<open>
local
  val {is_uninterpreted_const, infra_const_rule, is_infra_thm, infra_thm_rule, is_infra_type,
       is_infra_class, is_infra_locale, is_infra_dynamic_fact, is_infra_method,
       is_declared_infra_thm, ...} =
    SV_Test.filters \<^context>
  val invisible = Infra_Filter.Infra "search_invisible"
  val cache_pass = the is_declared_infra_thm
in
  val _ = SV_Test.check "constants: sv_c and sv_e invisible, sv_d kept"
    (infra_const_rule \<^const_name>\<open>sv_c\<close> = invisible
      andalso infra_const_rule \<^const_name>\<open>sv_e\<close> = invisible
      andalso is_uninterpreted_const \<^const_name>\<open>sv_c\<close>
      andalso not (is_uninterpreted_const \<^const_name>\<open>sv_d\<close>))
  val _ = SV_Test.check "cascade: sv_c_lemma and sv_e_lemma dropped, sv_d_lemma kept"
    (infra_thm_rule (sv_fact ("sv_c_lemma")) = SOME ("const:" ^ \<^const_name>\<open>sv_c\<close>)
      andalso infra_thm_rule (sv_fact ("sv_e_lemma")) = SOME ("const:" ^ \<^const_name>\<open>sv_e\<close>)
      andalso not (is_infra_thm (sv_fact ("sv_d_lemma"))))
  val _ = SV_Test.check "an invisible fact name"
    (infra_thm_rule (sv_fact ("sv_named")) = SOME "search_invisible")
  val _ = SV_Test.check "cache pass: the invisible name and the cascade dropped, sv_d_lemma kept"
    (cache_pass (sv_fact ("sv_c_lemma")) andalso cache_pass (sv_fact ("sv_e_lemma"))
      andalso cache_pass (sv_fact ("sv_named"))
      andalso not (cache_pass (sv_fact ("sv_d_lemma"))))
  val _ = SV_Test.check "type, class, collection, method invisible; SV_L not yet"
    (is_infra_type \<^type_name>\<open>sv_type\<close> andalso is_infra_class \<^class>\<open>sv_class\<close>
      andalso is_infra_dynamic_fact \<^named_theorems>\<open>sv_coll\<close>
      andalso is_infra_method \<^method>\<open>sv_meth\<close>
      andalso not (is_infra_locale sv_l))
end
\<close>

text \<open>In the body of the class \<open>sv_k\<close>, built on \<open>SV_L\<close>: one template invisible, its
  locale not, and only the links using that template go.\<close>

setup \<open>SV_Test.semantic Markup.factN (sv_l ^ ".sv_l1")\<close>

ML \<open>
  val _ = SV_Test.check "template sv_l1 invisible: the link of sv_l2 only"
    (SV_Test.link_notes (SV_Test.target \<^theory> sv_k) sv_l = ["sv_l2"])
\<close>

text \<open>The locale invisible too: no link from it, and the local facts are still listed.\<close>

setup \<open>SV_Test.semantic Markup.localeN sv_l\<close>

ML \<open>
local
  val {is_infra_locale, ...} = SV_Test.filters \<^context>
in
  val _ = SV_Test.check "SV_L invisible" (is_infra_locale sv_l)
  val _ = SV_Test.check "SV_L invisible: no link from it"
    (null (SV_Test.link_notes (SV_Test.target \<^theory> sv_k) sv_l))
  val _ = SV_Test.check "SV_L and sv_l1 invisible: both local facts of sv_k still listed"
    (SV_Test.local_listing (SV_Test.target \<^theory> sv_k) ["sv_l1", "sv_l2"] = [true, true])
end
\<close>

text \<open>A lemma of an unnamed block: its link to the exported global fact goes once that
  fact is invisible; the local lemma is still listed.\<close>

context fixes x :: nat
begin

lemma sv_block: "x + 0 = x" by simp

ML \<open>
  val _ = SV_Test.check "block lemma: its link at baseline"
    (SV_Test.link_notes \<^context> "" = ["sv_block"])
\<close>

local_setup \<open>Local_Theory.background_theory (SV_Test.semantic Markup.factN (sv_name "sv_block"))\<close>

ML \<open>
  val _ = SV_Test.check "block lemma: no link once the exported fact is invisible"
    (null (SV_Test.link_notes \<^context> ""))
  val _ = SV_Test.check "block lemma: the local lemma still listed"
    (SV_Test.local_listing \<^context> ["sv_block"] = [true])
\<close>

end

end
