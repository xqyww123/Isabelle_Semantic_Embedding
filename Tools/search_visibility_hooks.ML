(*  Title:      Tools/search_visibility_hooks.ML

Resolve the Pure export here: the theory being searched need not import this library.
*)

structure Search_Visibility_Hooks =
struct

val {is_invisible, any_invisible} =
  @{optional_feature Search_Visibility.semantic ::
    \<open>{is_invisible: Context.generic -> string * string -> bool,
      any_invisible: Context.generic -> bool}\<close>} (Context.the_global_context ())
  |> the_default {is_invisible = K (K false), any_invisible = K false};

end;
