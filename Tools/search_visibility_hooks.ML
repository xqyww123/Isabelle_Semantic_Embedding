(* The search_visibility patch's API, filled in by Semantic_Embedding.thy when this Isabelle has
   it (a trial compile); NONE on stock Isabelle, where nothing is invisible. *)

structure Search_Visibility_Hooks =
struct

(*both on the Semantic side; a name is (name space kind, full name)*)
type hooks = {is_invisible: Context.generic -> string * string -> bool,
              any_invisible: Context.generic -> bool}

val semantic : hooks option Unsynchronized.ref = Unsynchronized.ref NONE

fun is_invisible context =
  (case ! semantic of SOME {is_invisible = f, ...} => f context | NONE => K false)

fun any_invisible context =
  (case ! semantic of SOME {any_invisible = f, ...} => f context | NONE => false)

end
