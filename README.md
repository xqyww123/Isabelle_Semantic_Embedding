# Isabelle Semantic Embedding

This library provides semantic search for Isabelle: it allows users retrieve, in natural language, the semantically closest entities — including constants, theorems, theorem collections (so-called `named_theorems`), types, type classes, locales, and tactics.

The process consists of two stages: semantic interpretation and embedding. In the interpretation stage, a Claude/Codex agent automatically explains each entity in an Isabelle theory into plain English and stores the obtained English explanations in a database. In the embedding stage, an embedding model (typically an LLM of several billion parameters) embeds each explanation into a vector (usually a few thousand dimensions), which is likewise stored in the local database.
At query time, the user's natural-language query is embedded into a vector by the same model. The system then ranks all stored entity vectors by their cosine similarity to the query vector and returns the top $k$ — the entities whose explanations are closest to the query under the model's semantic encoding.


## 1. Installation

This library ships as part of the Isabelle-AI package. If you already have Isabelle-AI installed, no further installation is needed; otherwise:
```bash
conda create -n <YOUR_ENV> -c https://conda.qiyuan.me -c conda-forge isabelle-ai
```

**Note**: this system currently supports Isabelle2026 only. 
Installing without the conda manager is possible, but is an expert-only path: detailed documentation is not ready for now; the author suggests asking Claude/Codex to work out a standalone installation.

## 2. Quick start

This library is not normally used directly. A typical entry point is [AoA](https://github.com/xqyww123/Isa-Mini/blob/main/IsaMini/AoA/Readme.md).

## 3. Fetching the prebuilt database

The author provides pre-computed semantic interpretations covering the libraries of Isabelle2026 and the AFP `afp-2026-10-26`, and the Qwen3-8B embeddings of the entities of Isabelle's own libraries. Isabelle-AI installs them as the conda package `isabelle-semantic-data`. Without conda, download them with
```bash
isabelle-semantics pull      # download or update the prebuilt database
```
In either case `isabelle-semantics status` shows what is installed.

### 3.1 The embeddings of the AFP

The embeddings of the AFP's entities are not included. A search computes those that it needs and does not find, through your embedding API, and keeps them. So the first search in a context that loads AFP theories takes longer: about a minute for most AFP sessions, about 12 minutes for the largest one. An update of the prebuilt database deletes the embeddings computed from its texts, so the first search after it takes longer again.

To have them all from the start (about 9 GB to download, 17 GB on disk), install them as well:
```bash
conda install -c https://conda.qiyuan.me -c conda-forge isabelle-semantic-data isabelle-semantic-data-vec-afp
isabelle-semantics pull --afp-vectors     # without conda
```
To go back, run `conda remove isabelle-semantic-data-vec-afp`, or without conda delete `system/vec-afp` in the database directory (§6).

`isabelle-semantic-data` up to 2026.12.13.1540 contained the embeddings of the AFP. An update drops them unless `isabelle-semantic-data-vec-afp` is installed with it.

### 3.2 Updating

```bash
conda update -c https://conda.qiyuan.me -c conda-forge isabelle-semantic-data                                  # without the embeddings of the AFP
conda update -c https://conda.qiyuan.me -c conda-forge isabelle-semantic-data isabelle-semantic-data-vec-afp   # with them: name both
isabelle-semantics pull                                                                                        # without conda, either case
```
With the embeddings of the AFP installed, some versions of conda update nothing when only one of the two packages is named.

After an update, or after installing `isabelle-semantic-data-vec-afp`, restart Isabelle, and any RPC host or REPL server that you started yourself: a running process keeps using the old database. pixi does not run the packages' link scripts, so there run `isabelle-semantics post-install-system-db` after the update; it deletes the embeddings computed from the old texts. If you moved the database with `SEMANTIC_DB_DIR`, see §6 for how to run these commands.

### 3.3 When an entity is found

An entity is found in the prebuilt database only when its theory comes from a heap (a session built with `isabelle build`, not a theory an editor loads from source) and its theory file, and the file of every theory it imports, is byte-identical to the one the database was built from: the files of Isabelle2026 as released, and for the AFP `afp-2026-10-26` with a local patch, which removes `nitpick` calls from 111 theory files of 28 entries (AnselmGod, AOT, AxiomaticCategoryTheory, Axiom_Free_Ontological_Trinity, Boolos_Curious_Inference_Automated, CondNormReasHOL, Correctness_Algebras, FaithfulPMLinHOL, GewirthPGCProof, GoedelGod, KAT_and_DRA, Lowe_Ontological_Argument, Mereology, MSOinHOL, Multirelations, Multirelations_Heterogeneous, Notes_On_Goedels_Ontological_Argument, PAL, PLM, Regular_Algebras, Relational_Cardinality, Relational_Divisibility, Relational_Paths, SimplifiedOntologicalArgument, Stellar_Quorums, Subset_Boolean_Algebras, Topological_Semantics, Types_Tableaus_and_Goedels_God) and comments out one `instantiation` in Rank_Nullity_Theorem. With an unmodified `afp-2026-10-26`, the theories of those 29 entries and the theories that import them (Gauss_Jordan, Smith_Normal_Form and others) are not found. The conda package `isabelle-afp` 2026.10.26 is exactly this AFP: `conda install -c https://conda.qiyuan.me isabelle-afp` registers its sessions in the environment, and the conda package `isabelle-semantic-data` depends on it (`isabelle-semantics pull` does not install it). Another AFP registered in the same environment makes every command that loads sessions fail with "Duplicate session"; unregister it with `isabelle components -x <that AFP>/thys`.


## 4. Running semantic interpretation on your own theories

The prebuilt database covers only the libraries of Isabelle2026 and `afp-2026-10-26`. To interpret and embed your own theories, use the `run_semantic_interpretation` command:

```isabelle
theory My_Wonderful_Theory
  imports "Semantic_Embedding.Semantic_Embedding" (* DONT'T FORGET ME ;-) *)
          Some_Wonderful_Dependencies
begin

(* A lot of wonderful formalizations here *)

run_semantic_interpretation                           (* interpret and embed the current theory and its ancestors *)
run_semantic_interpretation Theory_Name1 Theory_Name2 (* interpret and embed exactly these two theories, not My_Wonderful_Theory itself *)

end
```

Be aware that interpretation and embedding together can take a long time; please let the run finish. If you do interrupt it, most intermediate results are saved, and the next run resumes rather than starting from scratch.

The command also computes the embeddings that are still missing for the entities interpreted on your machine, but not those of the prebuilt database, which a search computes when it needs them (§3.1). To complete the whole database, run `isabelle-semantics embed Qwen/Qwen3-Embedding-8B`, which asks before it starts.


## 5. Configuring the embedding provider

By default, the system uses Claude Code with the Claude Code CLI's own default model for semantic interpretation, and `Qwen/Qwen3-Embedding-8B` for embedding.

The interpreter is chosen with a single setting naming the backend and, optionally, its model:
```isabelle
declare [[Semantic_Embedding.interpretation_driver = "ClaudeCode.claude-opus-5-5"]]
```
Written without a model (just `"ClaudeCode"`), the backend's own default model is used. The same value can be given as the `INTERPRETATION_DRIVER` environment variable, or, for a batch run, as `semantics_manage collect --driver`; the command line takes precedence over the Isabelle option, which takes precedence over the environment variable. Three backends exist: `ClaudeCode` (the Claude Code CLI on Anthropic's API; with no model, the CLI's own default, not a model set in your Claude Code settings, which the sessions do not read), `Codex[.model]` (the OpenAI Codex SDK, default `gpt-5.6-sol`), and `DeepSeek[.model]` (the same Claude Code CLI pointed at DeepSeek's Anthropic-compatible endpoint, default `deepseek-v4-pro`; the shorthands `DeepSeek.V4-pro` and `DeepSeek.V4-flash` are also accepted).

The embedding model can be changed through three settings — the driver, the endpoint, and the model name:
```isabelle
declare [[Semantic_Embedding.embedding_driver   = "OpenAI_Embedding_Provider",   (* most embedding providers speak the OpenAI-compatible protocol, so you will rarely need to change this *)
          Semantic_Embedding.embedding_base_url = "https://api.fireworks.ai/inference/v1",
          Semantic_Embedding.embedding_model    = "Qwen/Qwen3-Embedding-8B"]]
```
Alternatively, the same three settings can be given as environment variables in `$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings`:
```
EMBEDDING_DRIVER=...
EMBEDDING_BASE_URL=...
EMBEDDING_MODEL=...
```
The Isabelle options take precedence: an environment variable is consulted only where the corresponding option is unset.

If you self-host an embedding model (e.g. via vLLM or TGI), set `embedding_base_url` to your server's address, with the version segment its API has (§5.2), and `embedding_model` to the model name it serves. If the server limits the number of texts in one request, also set `max_request_size` (§7.1): searches send up to 2,048 texts at once.

The system guarantees that the query and the stored entities are embedded by the same model. If you change `embedding_model`, all contextual entities will therefore be re-embedded with the new model before the next semantic search — this typically costs little. Changing only `embedding_base_url` while keeping `embedding_model` unchanged triggers no re-embedding.

The embedding model also serves interpretation runs: when a re-run finds that an entity's definition changed, the semantic change gate re-interprets it and compares the old and new interpretations (an LLM judge, backed by the cosine similarity of the two embeddings), and re-interprets the entity's dependents only if the meaning changed — so if the embedding service is not configured, the run says so once and the judge decides alone.

The following subsections cover each configuration option and its available choices in turn.

### 5.1 `embedding_driver`

Two drivers are currently available:
- `OpenAI_Embedding_Provider` (default) — speaks to any OpenAI-compatible /v1/embeddings endpoint: Fireworks, OpenAI, Mistral, Aliyun DashScope, ….
- `Gemini_Embedding` — the native Google Gemini API.

### 5.2 `embedding_base_url`

The endpoint the embedding driver contacts, given **with** its API version segment, as in the OpenAI SDK (the driver appends only `/embeddings`). Examples:

- `https://api.fireworks.ai/inference/v1` (default)
- `https://api.openai.com/v1`
- `https://api.mistral.ai/v1`

For the hosted endpoints listed in the embedding config file (§7.1), a URL without the version segment is refused with an error.

### 5.3 `embedding_model`

The **canonical** model name — the HuggingFace name where one exists, else the provider's model id. The following are configured out of the box:

| Canonical name | Endpoint |
|---|---|
| `Qwen/Qwen3-Embedding-8B` (default) | Fireworks |
| `harrier-oss-v1-27b`, `llama-nv-embed-reasoning-3b` | Fireworks |
| `text-embedding-3-large`, `text-embedding-3-small` | OpenAI |
| `codestral-embed` | Mistral |
| `gemini-embedding-2-preview` | Gemini |

Other models can be added through the embedding config file (§7.1).

### 5.4 API key

The embedding API key is read from the single environment variable `EMBEDDING_API_KEY`, whatever the endpoint. Add the line
```
EMBEDDING_API_KEY=...
```
to `$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings`, then restart Isabelle.

The `Gemini_Embedding` driver additionally falls back to `GEMINI_API_KEY`.

### 5.5 Embedding text cache

Every embedded text is cached on disk (`embed_cache` under the semantic DB directory), so a text is sent to the embedding endpoint once. The cache's size cap is set in the same settings file by
```
EMBEDDING_CACHE_SIZE_GIB=6  # size cap of the embedding text cache, in GiB
```
(default 6; decimals allowed). Entity texts stay for 3 days, the derived vectors of the local facts the link layer links at query time for 7 days; when the cap is reached, the least recently stored entries are evicted first, whatever their age, and are re-embedded when next needed.

### 5.6 Reranker

A reranker is a second model, which reads the query together with each of the best results of the vector search and puts them in a better order. It is off by default, and naming a model turns it on. There are two kinds: a ChatGPT model reached through Codex, which costs nothing beyond a ChatGPT plan, and a rerank endpoint, which is paid per use. What they bring is measured in §7.4.

#### Through Codex

1. Install OpenAI's Codex, for example with `npm install -g @openai/codex` or `conda install -c conda-forge codex`. We tested version 0.179.0; an older one may not know the model.
2. Run `codex login` and log in with your ChatGPT account.
3. Add this line to `$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings`, then restart Isabelle:
```
RERANKER_MODEL=Codex.gpt-6-luna
```
`RERANKER_MODEL=Codex` means the same. Another model that your plan offers can be named in place of `gpt-6-luna`; only `gpt-6-luna` was measured.

An Isabelle that is started from the desktop may not find a `codex` that your terminal finds, because your shell adds its directory (nvm, conda, `~/.local/bin`). Then add that directory (`dirname "$(command -v codex)"` prints it) in the same settings file:
```
PATH="$PATH:<directory of codex>"
```

What to know about it:

- **Cost.** A search with 15 results takes about 2 s longer (3 to 5 s when it has to start the client) and about 10,500 input tokens, which count towards the usage limits of your ChatGPT plan. The client takes up to about 190 MB of memory (230 MB when installed with npm), and ends after 10 minutes without a search. On disk it keeps a log of about 45 KB a search; when it starts, it deletes what is older than 10 days.
- **Privacy.** The text of the search and the statements and descriptions of the candidates go to OpenAI.
- **Your Codex configuration is not used.** The client runs in a home of its own, which holds a link to your login. If Codex keeps the login in the system keyring, set `cli_auth_credentials_store = "file"` in your Codex configuration and log in again.
- **Not for large batches.** At about 100 searches a minute the service refused connections for a while, and the searches that this hit took about 10 s; at 35 a minute it refused none. Nothing between the two was tried.
- **Experimental.** Codex marks the interface that we use (`codex app-server`) as experimental, so a later version may change it.
- **When it does not work**, for example because the usage limit is reached, a warning gives the cause. Searches then go on without the reranker, and it is tried again after 10 minutes. The same cause is not reported again until a search has been reranked.

#### Through a rerank endpoint

With the default embedding provider, two lines in the same settings file configure both models:
```
EMBEDDING_API_KEY=...
RERANKER_MODEL=Qwen/Qwen3-Reranker-8B
```
Then restart Isabelle.

At Fireworks (0.20 dollars per million tokens, about 230 tokens a candidate), a search with 15 results costs about 0.0014 dollars more and takes about 0.5 s longer.

Any endpoint with a Cohere-style `/rerank` works: Fireworks, Cohere, Jina, vLLM, llama.cpp, Infinity. A model whose name at the endpoint differs from its canonical name needs an entry in the embedding config file (§7.1); `Qwen/Qwen3-Reranker-8B` at Fireworks has one.

#### All the settings

| Environment variable | Isabelle option | Value |
|---|---|---|
| `RERANKER_MODEL` | `Semantic_Embedding.reranker_model` | `Codex` or `Codex.<model>`, or the canonical name of an endpoint's model; no reranking when neither is set |
| `RERANKER_BASE_URL` | `Semantic_Embedding.reranker_base_url` | the endpoint, with its API version segment (default `https://api.fireworks.ai/inference/v1`); not used with Codex |
| `RERANKER_API_KEY` | none | the API key of the endpoint; not used with Codex |

As for the embedding settings, the Isabelle options take precedence. When `RERANKER_API_KEY` is unset and both models are served by the same service (the same scheme, host and port in the two base URLs), `EMBEDDING_API_KEY` is used; it is never sent to another service.

## 6. The database

All data lives in the following directory:
| OS | Database directory |
|---|---|
| Linux | `~/.cache/Isabelle_Semantic_Embedding` |
| macOS | `~/Library/Caches/Isabelle_Semantic_Embedding` |
| Windows | `C:\Users\<USER NAME>\AppData\Local\Qiyuan\Isabelle_Semantic_Embedding\Cache` |

The directory consists of the semantic database (`semantics.lmdb`), one vector store per embedding model (`vector_<model>.lmdb`), and local caches.

**Warning**: the system uses [LMDB](http://www.lmdb.tech/) for its semantic and vector stores, and LMDB on a networked filesystem (NFS, Lustre) **can corrupt silently**. On compute clusters that use network filesystems, it is highly recommended to relocate the semantic database to a local disk by adding the line
```
SEMANTIC_DB_DIR=<PATH_ON_A_LOCAL_DISK>
```
to `$(isabelle getenv -b ISABELLE_HOME_USER)/etc/settings`. After changing this setting,
fully restart Isabelle. With `RPC_Host` unset (the default since Isabelle_RPC 0.4.0), the
RPC host is a per-session *attached* process that dies with its Isabelle automatically
and inherits the restarted Isabelle's environment — restarting Isabelle is all it takes.

If you run a shared **external** host (you set `RPC_Host` and started the host
yourself), you must kill and relaunch it too. Kill it however you started it:

- a daemon launched via `Isabelle_RPC_Host.fork_and_launch__()`:
  `pkill -f 'Isabelle_RPC_Host\.fork_and_launch__'`
- a host started with the `isabelle-rpc-host` console script: `pkill -f isabelle-rpc-host`
- a foreground host (e.g. `ai-artifacts/debug_launcher.py`): just Ctrl-C it.

(None of these patterns match the per-session attached hosts, whose command line says
`run_attached__` — those need no manual cleanup.)

Then relaunch it so that the **host's own process environment** carries the new
`SEMANTIC_DB_DIR`: the host reads it from `os.environ` only, and a plain shell does not
source `etc/settings`. Either export it in the launching shell, or launch through
Isabelle's environment, e.g.:
```bash
isabelle env isabelle-rpc-host 127.0.0.1:27182 /tmp/rpc.log
```

The same holds for the `isabelle-semantics` commands, and for the script that conda runs when it installs the prebuilt database. With `SEMANTIC_DB_DIR` in `etc/settings`, run the commands as `isabelle env isabelle-semantics ...`, and after each conda update of the database run `isabelle env isabelle-semantics post-install-system-db`.


## 7. Technical details

### 7.1 The embedding config file

To use a new embedding model or a new provider endpoint, you must supply the following settings in `$(isabelle getenv -b ISABELLE_HOME_USER)/etc/embedding_config`:

- `dimension` — the vector dimension, **required** for every model in use;
- `normalize` — whether to L2-normalize the vectors the endpoint returns (default `false`). Needed when the endpoint does not return unit vectors.
- `max_request_size`  — the maximum number of texts sent in one embedding request batch (default 2048). Some endpoints enforce hard caps (e.g. Aliyun DashScope allows only 10)
- `default_scores` — the fallback similarity scores `{score, local}` given to entities that have no embedding vector yet. `score` for ordinary entities, `local` for entities local to the current proof context. Default: `{0.0, 0.0}`.
- `templates`, `task_description` — templates, task_description — the model-specific prompts that instruction-aware embedding models expect around queries and documents; see the [model card]() for the convention.
- `providers.<domain>.normalization` — maps the canonical model name (i.e., the name seen in HugginFace) to the id that the endpoint expects, for the embedding models and the reranker. A model missing here is looked up in the bundled template;
- `providers.<domain>.batch` — its presence enables the OpenAI-style Batch API for that endpoint.

The bundled [template](Isabelle_Semantic_Embedding/embedding_config_template.yaml) is an example.

### 7.2 Excluding entities from retrieval

Some entities are internal infrastructure: they are not meant to be used outside their own formalization, and therefore should not surface in search results. Built-in heuristics already exclude most of them (hidden names, datatype/record internals, …); to mark more by hand:

```isabelle
declare [[infra_constant Foo.bar]]          (* a constant; cascades to theorems mentioning it *)
declare [[uninterpreted_constant Foo.bar]]  (* a constant; theorems mentioning it are unaffected *)
declare [[infra_type Foo.t]]                (* a type *)
declare some_lemma[infra_thm]               (* a theorem *)
declare [[infra_constant del Foo.bar]]      (* del undoes any of the above *)
```

`infra_constant` = `uninterpreted_constant` plus the cascade to theorems mentioning the constant. Use `uninterpreted_constant` for a constant that has nothing to interpret but appears in ordinary theorems (a numeral-like encoding, say). A constant has one verdict: a later declaration replaces an earlier one, and `del` on either attribute clears it.

### 7.3 Writing an interpretation yourself

Interpretations are written by an LLM. To give an entity a text of your own instead, declare it with one of six attributes:

```isabelle
definition foo :: "nat ⇒ nat" where "foo n = n + 1"
declare [[constant_semantics foo ‹The successor of a natural number.›]]

lemma foo_mono [theorem_semantics ‹The successor function is monotone.›]: "mono foo"
  by (simp add: foo_def mono_def)
declare some_lemma [theorem_semantics ‹…›]                   (* a lemma stated before *)
lemmas my_conjI = conjI [theorem_semantics ‹…›]              (* a theorem of another theory *)

declare [[type_semantics t ‹…›]]
declare [[class_semantics C ‹…›]]
declare [[locale_semantics L ‹…›]]
declare [[named_theorems_semantics my_simps ‹…›]]
```

The next interpretation of the theory (by `run_semantic_interpretation`, `collect`, or a search that interprets it) stores the text; the LLM is not asked for it, and later runs do not replace it while the declaration stands.

Where to write it:

- Write the declaration right after the lemma or the definition: a `by aoa` between the two asks the LLM for the entity. Declare an item once in a theory, and change its text by editing that declaration.
- Write it last in a list of attributes, since an attribute before it, such as `symmetric`, changes the theorem. Inside the argument of `concept_export` it does nothing.
- In the block of a locale or a class it goes to that lemma or constant of the locale or class, and never to what an interpretation produces from it. In a class it goes to the class-level entity (`C_class.d`); the locale form (`C.d`) takes a text only when you name it.
- In the block of a locale or class that extends another one, a declaration for an inherited lemma does nothing.
- In a proof and on an assumption it does nothing. In the header of a locale or class, and in the block of a locale of another theory, it is refused.
- An entity or a theorem excluded from retrieval (§7.2) has no interpretation, so a text for it does nothing.
- For a proof method there is no such attribute: its text is what Isa-Mini's `AoA_tactics` gives it.

Entities of other theories:

- A constant, type, class, locale or collection of another theory, a library's included, takes a text from any theory. The text holds on your whole machine and is shown in place of the one that the entity's own theory gives. Of several such texts the one written last is shown, an importing theory's after an imported one's. The entities that use the entity are not interpreted again.
- A theorem takes a text only in a theory that states it; `lemmas my_conjI = conjI [theorem_semantics ‹…›]` states it. The text belongs to the statement, wherever it is stated, a library included: it holds on your whole machine, and the later theory wins.
- When a theory declares a text for an entity of its own, the entities that use that entity are interpreted again only when the text changes.
- Two theories that you are editing and that have the same long name (two `Draft.Test`, say) count as one theory: each takes away what the other declared for entities of other theories.

Taking a text back:

- Delete the declaration. The text goes when the whole theory is next read, by a run in a theory that imports it or by `collect`, and not at the next `by aoa` inside the theory.
- An entity of another theory then shows its own theory's text again, or that of the prebuilt database. A text that a third theory still declares comes back when that theory is next interpreted.
- A theorem's statement goes back to the LLM, even where another theory still declares a text for it.
- To delete or change a lemma that has a text, first delete the declaration and let the theory be interpreted; otherwise the text stays with the old statement.

### 7.4 Reranker

The reranker (§5.6) orders the best candidates of the vector search anew, all of a search in one request, from the same texts that were embedded. It decides the order only: the score of a result is always its similarity. For `k` results a rerank endpoint is given `min(2k, 100)` candidates and Codex `min(4k, 100)`; from `k = 100` on, both are given `k`. At Fireworks the request also carries the task sentence of the embedding query (`task_description`, §7.1); the other servers have no common field for it. Codex is given an instruction of its own (`codex_reranker.py`), which names the kinds searched for and the number of results. The reranker's answers are not cached. When a request fails, the search keeps the order of the embeddings and a warning says so, with Codex only once for the same cause (§5.6).

We measured on 261 judged searches of proof agents, all of them for theorems, which share of the right results a search returns:

| | searches | 10 results | 15 results |
|---|---|---|---|
| no reranker | 261 | 0.70 | 0.76 |
| `Qwen/Qwen3-Reranker-8B`, twice as many candidates as results | 261 | 0.79 | 0.83 |
| no reranker | 131 | 0.69 | 0.75 |
| `Qwen/Qwen3-Reranker-8B`, 30 candidates | 131 | 0.80 | 0.82 |
| `Codex.gpt-6-luna`, 60 candidates, their names and statements only | 131 | 0.83 | 0.86 |
| no reranker | 130 | 0.71 | 0.76 |
| `Qwen/Qwen3-Reranker-8B`, 30 candidates | 130 | 0.81 | 0.85 |
| `Codex.gpt-6-luna`, 60 candidates | 130 | 0.85 | 0.87 |

The rows with 131 and 130 searches are for the two parts of the 261. In them 15 results were asked for, and the column for 10 counts the first 10 of these. 20 of the 130 searches had served to choose Codex's instruction. Without the task sentence, Qwen reaches 0.75 and 0.80 only on the 261 searches.

On 80 searches for constants, written for this measurement, Codex put the constant in question first in 86 % of the searches and among the first 10 in all; the order of the embeddings does so in 66 % and 98 %.
