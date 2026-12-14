# Agent session environment: clean, empty, no injected context

Status: plan rev 3, implemented. Rev 1 was reviewed (acceptable after fixes); rev 2, with the
owner's decisions on that review, was re-reviewed (acceptable after fixes, no further plan
round); rev 3 carries the owner's decision on the re-review (§1) and every fix of both.
Code state: §3 and §4 are implemented and committed with this plan (91c72d1); §5 steps 1-4
are done (local probes, suite, code review, deploy to cslh19, restart, transcript check);
steps 5-6 (the gate figures of the runs on the deployed commit) are not.

## 1. Owner's decisions (verbatim)

- "不应该加载 MLML 仓库的 CLAUDE.md 和技能列表，我们应该在一个全新的空目录进行实验的"
- "我们应该改系统的代码，让 the interpreter 和 the judge 都跑在全新的空目录中"
- On the three Isabelle skills of the interpreter, option 2: "赞同第二种" = inline their texts
  into the interpretation system prompt and delete the prompt line asking to load them.
- A (prompt layout: reference before instructions, XML-wrapped, lead-in fixed): "赞同你的建议";
  asked whether prompts must be tailored per driver (answer in §3.7: no, one shared layout).
- B (switch off claude.ai connectors): "赞同。请你先测试一下" -- tested, §2.3.
- D: "Codex 也要迁移的。赞同用 CODEX_HOME 来避开。Claude Code 也可以考虑同样的 env var 的方法"
  -- considered, §3.5/§3.6.
- E (move the skill files to a plain package directory without front matter): "赞同".
- The whole consolidated scheme (§3): "可以".
- On the review of rev 1, three decisions, each as recommended: "可以" (2026-12-09).
  - The Codex home lives in the agent home (§3.1), not in the semantic DB directory.
  - One dedicated working directory per user, `<agent home>/cwd/`, instead of a fresh
    directory per process: a slight relaxation of "全新的空目录".
  - The PreToolUse permission hook is deleted; the CLI alone enforces the tool set
    (`permission_mode="dontAsk"`, §3.3).
- On the re-review of rev 2, Codex's own keys switch off its skill listing and its AGENTS.md
  loading (§3.6), as recommended: "可以" (2026-12-09).

## 2. Why (measured)

### 2.1 What a session carried (cslh19, CLI 2.1.310 bundled with claude-agent-sdk 0.2.174)

One judge session (transcript 92dd2c42-..., 2026-11-19) = three API calls:
ToolSearch (to fetch the deferred `verdict` schema) -> `verdict` -> final text.
- System prompt: our 141-token judge prompt (the CLI default is replaced) + one CLI line.
- Tool definitions, every request: 11 CLI built-ins in full (Agent, Bash, Edit, ListAgents,
  Read, ReportFindings, ScheduleWakeup, Skill, ToolSearch, Workflow, Write), ~47.8K chars
  (~11K tokens); the judge may use none but ToolSearch (its PreToolUse hook denies the rest).
- First user message, injected by the CLI: /home/xero/Current/MLML/CLAUDE.md (9,900 chars;
  the cwd Agent_Interpretation_Dir lies inside the MLML checkout and setting_sources=
  ["project"] walks the parents), skill_listing (7,823 chars: the 3 project skills + 14
  CLI-bundled ones), agent_listing (3,825 chars), deferred-tool lists, MCP instructions;
  our question itself 837 chars.

Medians over 9,189 judge turns: cache write 11,201, cache read 52,337, output 532 tokens.
Cost split: cache write 80% (1-hour tier, $8/MTok for Opus 5.5), read 9%, output 11%.
$0.109 per judge turn.
Thinking: judge and interpreter share adaptive thinking, effort "high"; median 72 thinking
tokens per judge turn (~2% of its cost).
Interpretation sessions get the same injections, amortised over many turns; every one of
them called the Skill tool for all three skills (1,151 sessions checked).

### 2.2 What the gate cost and saved (all live runs to 2026-11-19 ~06:30Z)

gate_closure.py (ai-artifacts/cost_correction/): judge $1,323.89 for 11,475 verdicts
($0.115 each).
UNCHANGED verdicts blocked 64,775 re-interpretations (downstream of 11,055 UNCHANGED
entities, not re-interpreted) = $1,289 at $0.0199 each (a lower bound: ~40% of the
generation not yet migrated).
Gate ~break-even; the judge's per-session overhead is the reason.
The 0.90 prefilter saved $666 of judges and caused at most $816 of re-interpretation (upside
of dropping it at most $150).
Judge CHANGED rate ~3.5%, flat over similarity 0.90-0.98.
These figures pool runs before and after a restart; §5 says how the clean-conditions figures
are taken.

### 2.3 Probes (local, claude-haiku-5-5, verdict-only MCP server; attachments from the transcript)

1. fresh /tmp cwd, setting_sources=[], disallowed Skill+Agent: no CLAUDE.md, no skill or
   agent listing; still claude.ai connector instructions + deferred-tool lists; 3 calls.
2. + ENABLE_CLAUDEAI_MCP_SERVERS=false: connector text gone; 3 calls.
3. + ENABLE_TOOL_SEARCH=false: verdict called directly, 2 calls; but then EVERY enabled
   built-in is defined up front (22 tools, prefix ~31K tokens).
4. + CLAUDE_CONFIG_DIR fresh, .credentials.json symlinked: login works; session_context
   327 -> 42 chars, nothing else.
5. `tools=[]` (SDK option: the base set of built-ins; [] disables all) with 2+3: only
   `verdict` defined; first call ~1,036 prompt tokens in all; 2 calls.
   `tools=["Read","Grep","Glob","Bash"]`: exactly those + the MCP tool (~4.8K).

## 3. Design

### 3.1 The agent home and the working directory

The agent home is `Path(platformdirs.user_state_dir("Isabelle_Semantic_Embedding",
"Qiyuan")) / "agent_home"` (on Linux `~/.local/state/Isabelle_Semantic_Embedding/agent_home/`),
defined once in `interpretation_driver` (`agent_home()`).
It is per user and holds what the agent CLIs need besides the user's own configuration:
`cwd/` and `codex/` (§3.6).
It is not in the semantic DB directory, and does not follow `$SEMANTIC_DB_DIR`: the snapshot
upload tars that whole directory and every development machine extracts it, so anything kept
there is published.
Tests point it at a temporary directory through `XDG_STATE_HOME`, which platformdirs honours.

`agent_cwd()` returns `<agent home>/cwd`, after `mkdir(parents=True, exist_ok=True)`.
It is called at every session start, so a removed directory is back for the next session.
Every Claude Code (and DeepSeek) and Codex session runs there.
One directory for all processes of the user: the CLI keys its transcript folder and its
`~/.claude.json` project entry on the cwd, so there is one of each.
The directory lies under the user's home, which no other user can write into, and outside
any repository: no directory above it holds a CLAUDE.md, AGENTS.md or .git (checked on the
local machine and on cslh19).
Our code writes nothing into it, and Codex sessions run read-only. A Claude interpreter's
Bash is not confined, but no session reads the directory on its own: Claude through
setting_sources=[], Codex through its two keys of §3.6.

### 3.2 Nothing from disk

`setting_sources=[]`: no CLAUDE.md, settings, skills, plugins.

### 3.3 Exactly the tools a session may use

Each role has one frozenset of the CLI's built-ins: the interpreter `_CLI_BUILTINS`, the
judge the empty set.
`_CLI_BUILTINS` loses Skill, LS, MCPSearch and TaskOutput: CLI 2.1.310 has no tool
of these names, and a `--tools` name it does not know is ignored silently.
`_options` builds from that set and the tools the driver serves:
- `tools` = the role's built-ins (sorted): the CLI defines exactly these;
- `allowed_tools` = those built-ins plus `mcp__<SERVER_NAME>__<t.name>` for each served tool;
- `permission_mode="dontAsk"`: the CLI refuses, without asking, any tool `allowed_tools`
  does not name.

The PreToolUse hook goes, with `_deny`, `_TOOL_SEARCH` and `disallowed_tools`.
With `tools` exact the model is never shown a tool outside its set, so the hook's deny could
never fire; and a second gate stricter than what the CLI shows is what kept judges from
calling `verdict` (fixed in 11874a6).
SEMANTIC_CHANGE_GATE_PLAN.md §5.5 and §15.6 are rewritten to this (§3.8; owner's decision,
§1).
The hook's log line moves to `_log_message`: the name and input of each tool-use block.
The PreCompact hook stays.

Codex keeps its built-ins in every role: its read-only sandbox and `deny_all` approvals limit
them to reading.
That is the deviation recorded in SEMANTIC_CHANGE_GATE_PLAN.md (lines 512-513, "its read-only
sandbox still lets the judge read files").
It also covers the instruction blocks of Codex's built-in features (multi-agent, apps,
plugins, recommended plugins): recorded by the §3.6 probe, not switched off.
The `cli_tools` comment in `InterpretationDriver.__init__` says how each driver honours the
flag: Claude Code and DeepSeek through `tools`, Codex not at all, for that reason.

### 3.4 CLI switches (env of every Claude Code session)

- `ENABLE_CLAUDEAI_MCP_SERVERS=false`: no claude.ai connectors, so no connector instructions
  in the context (probe 2).
- `ENABLE_TOOL_SEARCH=false`: the CLI defines MCP tools up front instead of deferring them.
  `tools` removes ToolSearch only as a side effect; the CLI then still has a second
  deferral path that works without ToolSearch. The switch turns deferral off at its source,
  closing both paths. The judge calls `verdict` directly (two API calls, probe 5).

The CLI names both variables in its own messages; CLI 2.1.310 and 2.1.173 honour both.
A comment beside them in claude_code.py, in deep_seek.py's style, names the CLI versions read
and says "re-check when the SDK/CLI is upgraded"; the §5 transcript check is that re-check.

### 3.5 Claude Code: no CLAUDE_CONFIG_DIR

Measured gain ~300 chars (probe 4).
Costs: on macOS the CLI keeps OAuth credentials in the Keychain -- unverified that another
config dir still finds them; transcripts would move; token refresh through a copied
credential would diverge from the user's (a symlink avoids that on Linux).
Not adopted.

### 3.6 Codex: CODEX_HOME in the agent home

Codex reads its config and instructions from its home (~/.codex unless `CODEX_HOME` says
otherwise), whatever the cwd.
The Codex driver sets `CODEX_HOME` = `<agent home>/codex/`, which hides the user's ~/.codex:
its config.toml (with the reasoning effort, MCP servers and trusted projects), its global
AGENTS.md, its user skills and its plugin cache.
The driver puts only `auth.json` there; Codex itself writes its state there, and at startup
its five bundled system skills.
`CODEX_HOME` does not hide ~/.agents/skills, the skills of the account's plugins, or the
instruction blocks of Codex's built-in features (§3.3).
Two Codex keys, in the `config` thread_start already receives (beside `mcp_servers`), close
the rest of what the owner excluded:
- `"skills": {"include_instructions": False}`: no skill listing, whatever its source;
- `"project_doc_max_bytes": 0`: Codex loads no AGENTS.md.

They are Codex's counterpart of Claude's `setting_sources=[]` and no Skill tool. A comment
beside them names Codex 0.144.4 and says "re-check after an openai-codex upgrade".
Of config.toml's keys only the reasoning effort changed behaviour (the model is
`DEFAULT_MODEL`, approvals come from `approval_mode`), and gpt-5.6-sol's catalog default in
0.144.4 is "low". So the driver pins today's "high": a class constant `EFFORT = "high"` beside
`DEFAULT_MODEL`, passed once per thread as `"model_reasoning_effort"` in the same `config`
(the catalog marks the model's effort as not changeable mid-thread), as the Claude driver pins
`effort="high"`. Not read from the user's config.toml: that is the dependence on the machine's
configuration `DEFAULT_MODEL` already rejects.
The isabelle-mcp and isabelle-lsp MCP servers of the user's config.toml are gone, as intended.

That `auth.json` is a symlink to the user's: `$CODEX_HOME/auth.json`, else
`~/.codex/auth.json` (Codex's own rule), so a re-login is seen and a token refresh writes one
file. (AoA copies instead, per proof: contrib/Isa-Mini/IsaMini/AoA/driver_codex.py:141-149.)
At every Codex driver start, unconditionally: make the directory; create the symlink under a
unique temporary name; `os.replace` it onto `auth.json`.
The swap is atomic, so two host processes starting at once are safe and no stale link
survives.
A comment there records the measured fact: "Codex 0.144.4 saves auth.json with
open(O_WRONLY|O_CREAT|O_TRUNC) (strace), so a save by either side updates the one file."
If the user's `auth.json` does not exist, the driver raises FatalAgentError before anything
starts, naming the path and saying that semantic interpretation needs Codex's login in that
file: run `codex login`; if Codex keeps the login in the system keyring
(`cli_auth_credentials_store`), set it to "file" first.
`AsyncCodex(CodexConfig(env={"CODEX_HOME": ...}, cwd=str(agent_cwd())))`; `CodexConfig.env`
is merged onto the inherited environment (openai_codex/client.py:254-256). `thread_start`
keeps `cwd=str(agent_cwd())`.
Codex's own state (session logs, its database) stays in `<agent home>/codex/`, as the Claude
transcripts stay in ~/.claude.

To verify by a local probe before deploying, for both roles (interpreter, judge): the
app-server starts, logs in, and runs our MCP tools read-only, with no config.toml and the
agent home's cwd.
Read each probe thread's rollout under `<agent home>/codex/sessions` and list every developer
and user block before our first prompt, with its size. Expected:
- our prompt as the base instructions;
- no `<skills_instructions>` block and no skill from any source;
- no AGENTS.md text; no isabelle-mcp or isabelle-lsp server;
- effort "high".

The built-in feature blocks are recorded, not judged.
Afterwards the isolated `auth.json` is still a symlink, and the user's `last_refresh` has
moved forward if the probe refreshed the token.
The probe also records the judge thread's tool list and the prompt tokens of its first call.
The probe is re-run after any openai-codex upgrade.

### 3.7 The interpretation guides in the system prompt

Files: `Isabelle_Semantic_Embedding/interpretation_guides/{isabelle-intro-elim-rules,
isabelle-datatype,isabelle-record}.md`, front matter dropped (moved from
Agent_Interpretation_Dir/.claude/skills/*/SKILL.md; Agent_Interpretation_Dir deleted).
Read by name at import; a missing file raises (it was dropped from a wheel once, silently).
Layout of `_SYSTEM_PROMPT`:
1. the one-sentence task statement ("You informalize entities ...");
2. the three guides, each `<reference name="isabelle-datatype">...</reference>`,
   introduced by one accurate sentence;
3. the rest of today's instructions, from "For each entry, aim for 2–5 sentences" on.

One layout for every driver: Anthropic advises long reference text above the instructions,
XML-wrapped; OpenAI's GPT-4.1 guide (via secondary summaries, original not checked) advises
instructions at both ends of long context and finds XML delimiters work well -- both are met.
"Load the skills ..." is gone from build_prompt.

### 3.8 Packaging and comments

pyproject package data: `interpretation_guides/*.md` instead of the hidden `.claude` /
`.codex` globs.
Stale text fixed:
- semantic_interpretation.py (~723) "every fresh session must be told to load the skills";
- deep_seek.py (5-6) "same tools, skills, hooks";
- claude_code.py's module docstring (the PreToolUse hook) and the comments on
  `_CLI_BUILTINS` and `_TOOL_SEARCH`;
- the `cli_tools` comment (§3.3); interpretation_driver/__init__.py blank lines;
- SEMANTIC_CHANGE_GATE_PLAN.md, by hand:
  - §5.5 (lines 503-509): "beside `AGENT_DIR`" becomes "in interpretation_driver/__init__.py";
    the hook and closure sentence becomes §3.3's `tools` / `allowed_tools` /
    `permission_mode="dontAsk"`;
  - §15.6 (lines 1429-1433): the same change to the closure / hard-enforcement /
    cannot-disagree sentence;
  - the test list (lines 1679-1681): the hook-closure item becomes §4's options-level
    assertions;
  - D3 (line 110): "Codex: its default" becomes the pinned effort (§3.6);
  - lines 509, 512-513 and 818 stay: they hold under this plan.

## 4. Tests

Every test points the agent home at a temporary directory (`XDG_STATE_HOME`) and the user's
Codex home at another (`CODEX_HOME`).
Claude Code session options, per role (interpreter, judge; DeepSeek inherits):
- `cwd` is `<agent home>/cwd` under the test's agent home, exists and is empty (that no
  directory above the real one holds a CLAUDE.md, AGENTS.md or .git is a fact of the machine,
  not of the code: §3.1, and the §5 transcript check);
- a removed cwd is back at the next `_options()`;
- `setting_sources == []`;
- `tools` == the role's built-ins, and no role's `tools` holds Skill (owner's decision: no
  skill listing);
- `allowed_tools` == those built-ins plus the served tools' MCP names;
  `permission_mode == "dontAsk"`; no PreToolUse hook, the PreCompact hook present;
- `env` carries both switches and `MAX_MCP_OUTPUT_TOKENS`.

The agent home is not under `semantic_DB_dir()`.
Codex: the driver's `CodexConfig` carries `CODEX_HOME` = `<agent home>/codex` and the cwd;
the thread config carries `model_reasoning_effort` == `CodexDriver.EFFORT`,
`skills.include_instructions` false and `project_doc_max_bytes` 0; `auth.json` in the Codex
home is a symlink to the user's file, re-made when it points elsewhere; a missing user file
raises FatalAgentError before Codex starts.
Prompt: each guide inside its reference tag in `_SYSTEM_PROMPT`, between the task sentence
and "For each entry"; no front-matter lines anywhere in it; no prompt mentions skills; a
missing guide raises.
Mutation-check every test: a pytest plugin, chosen by an environment variable, rewrites one
source line of the module under test in memory before collection, and each test must fail
under the mutant that breaks what it guards. The plugin is an experiment script and is not
committed.

## 5. Verification and rollout

1. Local probes: a Claude judge, a Claude interpreter (one small theory) and a Codex session
   (§3.6). The Claude probes confirm that each role's first request defines exactly the
   expected tools and that `dontAsk` behaves as documented on CLI 2.1.310; the interpreter
   probe records what the CLI's built-in agent listing contains.
2. Full suite; one Opus code review.
3. Commit + push + deploy to cslh19 (owner's word); restart the live run (host env as
   before: INTERPRETATION_DRIVER=ClaudeCode.claude-opus-5-5).
4. In the first transcripts (now in the ~/.claude/projects folder the CLI names after
   `<agent home>/cwd`): no CLAUDE.md, skill or connector attachments in any; no agent
   listing in the judge's (the interpreter keeps the Agent tool, so its transcripts carry the
   CLI's built-in agent listing); judge tool list = [verdict]; model claude-opus-5-5. The
   same check after any claude-agent-sdk or CLI upgrade.
5. Before re-running gate_closure.py, fix it: each live log's costs from that log alone (its
   own sidecar if it has one, otherwise its own turn events; no special case for the last
   log); counts and costs per log, grouped by the run_start event's git_commit; every figure
   printed per group and in total (judge $ per judged entity, interpretation $ per answered
   entity, rows 3/4/5, UNCHANGED seeds and the downstream entities not re-interpreted valued
   at the group's interpretation cost, the cost the prefilter avoided), and the judges that
   gave no verdict (row 5 with no reason).
6. After a few hours, re-run it. The clean-conditions figures are those of the runs on the
   deployed commit alone.

## 6. Expected effect (to be measured on the post-change runs only)

Judge from ~$0.11 to ~$0.02 per verdict (first call ~1K prompt tokens instead of ~20K, two
calls instead of three); interpretation sessions lose the per-session injections too.
The post-change runs interpret other theories than the earlier ones, so their row shares
(how often the prefilter or the judge says CHANGED) are not attributed to the environment.

## 7. Out of scope

- A directory per session.
- Tuning the 0.90 prefilter (upside measured at most $150).
- Lowering the judge's effort (thinking ~2% of its cost).
- Not done, as the review of rev 1 ruled:
  - making `ENABLE_TOOL_SEARCH` conditional or dropping it (§3.4);
  - `strict_mcp_config`;
  - a runtime check of the CLI's init message (the version-stamped comment and the §5 check
    instead);
  - raising the SDK floor (CLI 2.1.173 already honours both switches);
  - feature-disable lists for the Codex judge (its built-ins are the recorded deviation);
  - moving the missing-guide failure out of import (the conda recipe's import test,
    recipe.yaml:392-393, catches it at release);
  - a check that interpretations drift in the new environment (the gate compares with the
    previous generation's text, migration.py:336);
  - Windows (the package declares POSIX :: Linux only).
- Not done, as the re-review of rev 2 ruled:
  - switching off the instruction blocks of Codex's built-in features (§3.3's deviation);
  - a test that copies `_CLI_BUILTINS` as a literal list;
  - a test clause on ToolSearch (`ENABLE_TOOL_SEARCH=false` disables the tool itself, so the
    env assertion covers it); testing DeepSeek separately is optional.
