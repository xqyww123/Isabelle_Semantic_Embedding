"""The Claude Code interpretation driver (the original, and still the default).

Everything Claude-Code-specific lives here: the session's tools and permissions
(derived from the tools a driver serves), the PreCompact hook that resets the desugar tool's dedup set,
the message-stream classifier that turns an SDK message into one of
``semantic_interpretation``'s failure classes, and the usage accounting.
"""

from __future__ import annotations

import logging
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLINotFoundError,
    HookMatcher,
    ThinkingConfigAdaptive,
    create_sdk_mcp_server,
)
try:
    from claude_agent_sdk import RateLimitEvent
except ImportError:
    RateLimitEvent = None
from claude_agent_sdk.types import (
    AssistantMessage,
    HookContext,
    HookInput,
    HookJSONOutput,
    ResultMessage,
    SystemMessage,
    ToolUseBlock,
)

from ..semantic_interpretation import (
    FatalAgentError,
    PoisonedSessionError,
    RateLimitError,
    ReachLimitError,
    TransientAgentError,
)
from . import (
    SERVER_NAME,
    InterpretationDriver,
    accumulate_usage,
    agent_cwd,
    register_interpretation_driver,
)

_log = logging.getLogger(__name__)

#: model names already reported as having billed unexpectedly.  Process-wide
#: on purpose: a driver is rebuilt per recycle and per theory, so an
#: instance-scoped flag would repeat the same line thousands of times in one
#: collection run -- which is how a sentinel becomes wallpaper.
_UNEXPECTED_BILLING_WARNED: set[str] = set()

#: The running counters of a `model_usage` entry: the four token counts (with
#: our names for them), the cost, the web searches and the thinking tokens --
#: optional, and already inside `outputTokens`, so recorded but never summed.
_TOKEN_COUNTERS = {"inputTokens": "input_tokens",
                   "cacheCreationInputTokens": "cache_creation_tokens",
                   "cacheReadInputTokens": "cache_read_tokens",
                   "outputTokens": "output_tokens"}
_OPTIONAL_COUNTERS = {"thinkingTokens": 0}
_USAGE_COUNTERS = (*_TOKEN_COUNTERS, "costUSD", "webSearchRequests", *_OPTIONAL_COUNTERS)


# --- Tools ---

#: The CLI's own tools an agent with `cli_tools` has; a judge has none.  They
#: are the only built-ins the CLI defines for the session (`tools`), and the
#: interpretation tools are added to the allowed set in `_options` from the
#: tools the driver serves, so a judge cannot inherit the interpretation
#: agent's reach.  No Skill: the agent's Isabelle guides are in its system
#: prompt.
_CLI_BUILTINS = frozenset({
    "Read",
    "Grep",
    "Glob",
    "Bash",
    "Agent",
    "TaskCreate",
    "TaskGet",
    "TaskList",
    "TaskUpdate",
    "TaskStop",
    "WebFetch",
    "WebSearch",
    "ExitPlanMode",
})

#: Read from CLI 2.1.310 (2.1.173 honours both too); re-check when the SDK/CLI
#: is upgraded.  No claude.ai connectors, so no connector instructions; MCP
#: tools defined up front: the switch turns the CLI's deferral of MCP tools off
#: at its source, including the deferral path that needs no ToolSearch.
_CLI_SWITCHES = {"ENABLE_CLAUDEAI_MCP_SERVERS": "false", "ENABLE_TOOL_SEARCH": "false"}


# --- Message helpers (pure: no driver state) ---

def _model_error_text(message: Any) -> str:
    """The model's own words for a failure, e.g.
    'Failed to authenticate. API Error: 403 ...'.

    Worth surfacing verbatim: the SDK's error enum is coarse -- it reports a 403
    out-of-quota as `authentication_failed` -- so our summary of it can be actively
    misleading, while this text says exactly what went wrong."""
    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return ""
    texts = [t for b in content
             if isinstance(t := getattr(b, "text", None), str) and t.strip()]
    return " ".join(texts).strip()


def _log_message(message: Any) -> None:
    """Log model output, tool calls and thinking from a response message."""
    content = getattr(message, "content", None)
    if not isinstance(content, list):
        return
    for block in content:
        if isinstance(block, ToolUseBlock):
            _log.info("tool call: %s %s", block.name, block.input)
        text = getattr(block, "text", None)
        if isinstance(text, str) and text:
            _log.info("[model] %s", text)
        thinking = getattr(block, "thinking", None)
        if isinstance(thinking, str) and thinking:
            _log.debug("[thinking] %s", thinking)


async def _list_tools(client: ClaudeSDKClient) -> None:
    """Ask the model to list all available tools, for debugging."""
    await client.query("List all available tools you have access to.")
    async for message in client.receive_response():
        _log_message(message)


# --- The driver ---

@register_interpretation_driver("ClaudeCode")
class ClaudeCodeDriver(InterpretationDriver):
    """Runs the interpretation agent through the Claude Code CLI (Agent SDK).

    The five interpretation tools are served in-process
    (`create_sdk_mcp_server`), so their handlers keep their live Isabelle RPC
    connection; the CLI subprocess reaches them over the SDK's own transport.

    SUBCLASSED by deep_seek.py, which points the same CLI at another vendor's
    Anthropic-compatible endpoint.  Four things here are a redirected
    backend's business and are overridable: the MSG_* wording,
    `status_messages`, `billable_models` and `_turn_cost_usd`.  Three things
    are NOT, and a third backend must revisit them rather than assume they
    port: the two Anthropic-service text checks in `_handle_message` (the
    usage-cap and rate-limit wordings -- a fallback only, since the CLI
    classifies a 429 into the `rate_limit` enum vendor-agnostically), and the
    400 -> PoisonedSessionError reading."""

    # Empty = pass no model to the CLI, so the run uses the CLI's own default
    # model; the user's settings files, and a model chosen there, are not read
    # (setting_sources=[]; measured, CLI 2.1.310).  The model that actually
    # served the run is backfilled into task.model from the response stream
    # (see _handle_message), so provenance still records a real model name.
    DEFAULT_MODEL = ""
    REPORTS_CONTEXT_RESET = True          # the PreCompact hook below

    # ------------------------------------------------------------------
    # User-facing failure text.  Kept together so the wording can be reviewed
    # in one place rather than hunted through the control flow.  Class
    # attributes so a subclass can substitute its vendor's remedies.
    # ------------------------------------------------------------------

    # One message for both "never logged in" and "login expired".  They are NOT
    # distinguishable at the point we must raise: a live unauthenticated session
    # reports AssistantMessage.error = 'authentication_failed' before the terminal
    # ResultMessage (the only carrier of the "Not logged in" text) ever arrives.  The
    # remedy is identical either way, so guessing would add a wrong claim and no value.
    MSG_AUTH_FAILED = (
        "Semantic interpretation failed: Claude Code could not authenticate. "
        "Run 'claude' and use /login (it may not be logged in, or the login may have "
        "expired), then retry.")

    MSG_BILLING = (
        "Semantic interpretation failed: the Claude account has a billing problem. "
        "Check the account, then retry.")

    MSG_INVALID_REQUEST = (
        "Semantic interpretation failed: the request was rejected as invalid. "
        "This is a bug - please report it with the RPC host log.")

    def __init__(self, **kw: Any) -> None:
        super().__init__(**kw)
        self._client: ClaudeSDKClient | None = None
        #: Each CLI session's highest `model_usage` counters seen, per model.  They
        #: are the session's running totals (a compaction keeps them and the
        #: session id), so a turn uses their advance; never lowered, as a crash
        #: result may carry zeros.
        self._usage_by_session: dict[str, dict[str, dict[str, float]]] = {}

    @property
    def status_messages(self) -> dict[int, str]:
        """Statuses whose remedy is to STOP, and the words for each.  NEVER
        put a retryable status here: every entry raises FatalAgentError, so a
        429 entry would turn a throttle into a killed cone.

        Read on the inference path only (no SDK error enum: we are reading
        the api_retry trail and the terminal ResultMessage); a status absent
        here falls into the loud unrecognised bucket, deliberately.  A
        property, not a class-body dict: a dict literal would freeze the base
        wording and defeat a subclass's MSG_* override."""
        return {401: self.MSG_AUTH_FAILED}

    @property
    def billable_models(self) -> set[str] | None:
        """The models that may legitimately bill on one turn, or None when
        this backend does not constrain them.

        None here: the CLI reaches for auxiliary models of its own choosing
        (background classification, compaction summaries) that no option of
        ours names, so on Anthropic's own API any model may appear.  A driver
        that pins every model selector in the environment CAN name the one
        model that may bill -- and then the terminal message's per-model
        usage is a direct check that the pinning held."""
        return None

    # --- Message classification ---

    def _raise_for_agent_error(self,
                               err: str | None,
                               result_msg: Any,
                               model_text: str = "") -> None:
        """Classify a failure and raise.  Never returns.

        `err` is AssistantMessage.error when we have it; otherwise `result_msg` is a
        failed ResultMessage and the class is inferred from the api_retry trail plus
        its own fields.  `model_text` is the model's own description of the failure; it is
        appended to every recognised class because our own summary can be wrong -- the SDK
        reports an out-of-quota 403 as `authentication_failed`, so "log in again" would be
        exactly the wrong advice and only this text reveals it."""
        def fatal(summary: str) -> None:
            raise FatalAgentError(
                summary + (f'\nThe model reported: "{model_text}"' if model_text else ""))

        if err == "rate_limit":
            raise RateLimitError()
        if err == "server_error":
            raise TransientAgentError("agent reported a server error")
        if err == "authentication_failed":
            fatal(self.MSG_AUTH_FAILED)
        if err == "billing_error":
            fatal(self.MSG_BILLING)
        # model_not_found is the CLI's 404 (a model name this endpoint does
        # not serve) -- the same remedy, and MSG_INVALID_REQUEST is where a
        # backend names the models it does serve.
        if err in ("invalid_request", "model_not_found"):
            fatal(self.MSG_INVALID_REQUEST)

        # err is None or "unknown": infer from what the run left behind.
        statuses = {s for s, _ in self.task.api_retry_errors}
        kinds = {k for _, k in self.task.api_retry_errors}
        result_text = (getattr(result_msg, "result", None) or "") if result_msg else ""
        status = getattr(result_msg, "api_error_status", None) if result_msg else None

        # Never authenticated: the CLI fails locally in ~100 ms with no retries at all,
        # so an empty api_retry trail is itself part of the signature.
        if "not logged in" in result_text.lower():
            fatal(self.MSG_AUTH_FAILED)
        # The terminal status is the stronger evidence, so it is consulted
        # first; only then the trail, scanned in the table's own order (a set
        # holding both 401 and 402 would otherwise pick by hash order).
        named = self.status_messages.get(status) or next(
            (msg for s, msg in self.status_messages.items() if s in statuses), None)
        if named is not None:
            fatal(named)
        # Kind strings are SDK vocabulary, not vendor statuses -- no second table.
        if "authentication_failed" in kinds:
            fatal(self.MSG_AUTH_FAILED)

        # Unrecognised: there is no honest one-liner, so let the full traceback through.
        detail = f"error={err!r} api_error_status={status!r} result={result_text[:500]!r}"
        if model_text:
            detail += f" model_said={model_text[:500]!r}"
        if self.task.api_retry_errors:
            detail += f" api_retry={self.task.api_retry_errors[:10]!r}"
        errors = getattr(result_msg, "errors", None) if result_msg else None
        if errors:
            detail += f" errors={errors!r}"
        raise FatalAgentError(None, detail)

    def _handle_message(self, message: Any) -> None:
        """Process one message from a `receive_response` loop: log it, accumulate
        usage for ResultMessages, and raise ReachLimitError/RateLimitError on a
        usage-cap or rate-limit signal so `_run_agent`'s handlers apply the 20-min
        wait / backoff.

        Shared by BOTH the batch-0 turn and the missing-entry retry turns.  The
        retry loop used to inline only `_log_message` + the usage recorder,
        swallowing the limit/rate signals — so a usage cap hit during retries
        span instantly (thousands of "You've hit your limit" turns with no wait)
        instead of sleeping until the reset."""
        if RateLimitEvent is not None and isinstance(message, RateLimitEvent):
            if message.rate_limit_info.status == "rejected":
                raise ReachLimitError()
            return
        _log_message(message)

        # `api_retry` system messages are the ONLY place that distinguishes an expired
        # credential from an unreachable network: both terminate with an identical
        # ResultMessage (error_during_execution / aborted_streaming) whose `errors`
        # carry only an opaque [ede_diagnostic] string.  Record them as they stream by
        # so the terminal message can be classified.
        if isinstance(message, SystemMessage) and message.subtype == "api_retry":
            data = message.data or {}
            self.task.api_retry_errors.append(
                (data.get("error_status"), data.get("error")))
            return

        # The structured error enum (claude_agent_sdk.types.AssistantMessageError) is
        # the primary classification -- it is stable across CLI versions, unlike the
        # result text.
        if isinstance(message, AssistantMessage):
            # No model configured (DEFAULT_MODEL = "") means the CLI chose one;
            # record it so write_cost's provenance names the model that ran.
            # Which models actually BILLED is a separate, stronger question,
            # answered from the terminal message (see _record_turn_cost).
            if not self.task.model and isinstance(message.model, str) and message.model:
                self.task.model = message.model
            err = getattr(message, "error", None)
            if err is not None:
                self._raise_for_agent_error(err, None, _model_error_text(message))

        content = getattr(message, "content", None)
        if content is not None and isinstance(content, list) and content:
            block = content[0]
            text = getattr(block, "text", None)
            if isinstance(text, str):
                if text.startswith("You've hit your limit"):
                    raise ReachLimitError()
                if "Rate limit" in text:
                    raise RateLimitError()
        if isinstance(message, ResultMessage):
            status = getattr(message, "api_error_status", None)
            # A hard request-level rejection (e.g. 400 from a lone surrogate in the
            # transcript) carries its text in `errors`, NOT `result` (which is None
            # here), so the result-string checks below would miss it.  Detect via
            # the language-independent api_error_status, and raise BEFORE
            # _record_turn_cost so the poisoned turn does not flush cost.
            # NB a backend where 400 can also mean "malformed request, not
            # poisoned transcript" would need a discriminator here; none is
            # known for DeepSeek yet.
            if message.is_error and status == 400:
                raise PoisonedSessionError()
            self._record_turn_cost(message)
            if message.is_error and message.result:
                if message.result.startswith("You've hit your limit"):
                    raise ReachLimitError()
                if "Rate limit" in message.result:
                    raise RateLimitError()
            # FAIL-SAFE.  Everything above is a whitelist of conditions we recognise;
            # this is the catch-all that makes an unrecognised failure loud instead of
            # silent.  Without it, an is_error result we have no branch for -- which is
            # exactly what an unauthenticated CLI produces -- flows on as if the turn
            # had succeeded, the entries stay unanswered, and the theory ends up marked
            # interpreted with nothing in it.
            #
            # NB: do NOT branch on `subtype`.  It is 'success' even on an auth failure.
            if message.is_error:
                self._raise_for_agent_error(None, message)

    # --- Usage accounting ---

    def _turn_cost_usd(self, *, input_tokens: int, cache_creation_tokens: int,
                       cache_read_tokens: int, output_tokens: int,
                       reported_usd: float) -> float:
        """Dollars for one turn.  The CLI's own figure is correct for the
        Anthropic API it was built for; a subclass that redirects the CLI to
        another vendor's endpoint must reprice the tokens itself (the CLI
        would price them at Anthropic list prices)."""
        return reported_usd

    def _turn_usage(self, message: ResultMessage) -> dict[str, dict[str, float]]:
        """The advance of `message.model_usage` over its session's earlier results,
        for each model that advanced.  `model_usage`, not `usage`: the latter is
        the main agent loop's alone, without compactions and subagents."""
        seen = self._usage_by_session.setdefault(message.session_id, {})
        turn = {}
        for model, reported in (message.model_usage or {}).items():
            now = {**_OPTIONAL_COUNTERS, **reported}
            before = seen.get(model, dict.fromkeys(_USAGE_COUNTERS, 0))
            seen[model] = after = {k: max(before[k], now[k]) for k in _USAGE_COUNTERS}
            if after != before:
                turn[model] = {k: after[k] - before[k] for k in _USAGE_COUNTERS}
        return turn

    def _record_turn_cost(self, message: ResultMessage) -> None:
        turn = self._turn_usage(message)
        total = {k: sum(u[k] for u in turn.values()) for k in _USAGE_COUNTERS}
        tokens = {ours: int(total[cli]) for cli, ours in _TOKEN_COUNTERS.items()}
        cost = self._turn_cost_usd(**tokens, reported_usd=total["costUSD"])
        # Both figures on purpose: for a redirected backend the CLI figure is
        # Anthropic-priced, and how far above ours it lands depends on the
        # turn's cache-hit ratio (measured 4.8x on a cache-heavy DeepSeek
        # turn, ~100x on a cache-miss-dominated one).  A figure NEAR OURS is
        # the alarm -- it means the tokens really were Anthropic's.
        _log.info("turn usage: %s, cost: $%.6f (CLI reported $%.6f)",
                  turn, cost, total["costUSD"])
        self._check_billable_models(turn)
        accumulate_usage(self.task, **tokens, cost_usd=cost, session_id=message.session_id,
                         total_cost_usd=message.total_cost_usd, model_usage=turn)

    def _check_billable_models(self, turn: dict[str, dict[str, float]]) -> None:
        """Warn when a model this backend did not expect has billed.

        `turn` names every model the CLI called through its query pipeline on
        the turn (main loop, subagents, compaction; not its helper calls such as
        the permission classifier) -- which the single model field of an
        assistant message structurally cannot show.  For a
        backend that pins every model selector, an extra name here means a
        pin did not hold, which is the failure the whole redirect guards
        against.  Warn, never raise: a run that is billing correctly must not
        die because a sentinel disagrees."""
        expected = self.billable_models
        if expected is None:
            return
        for name in turn:
            if name in expected or name in _UNEXPECTED_BILLING_WARNED:
                continue
            _UNEXPECTED_BILLING_WARNED.add(name)
            _log.warning("model %r billed on this turn, but this backend runs "
                         "only %s -- check ANTHROPIC_BASE_URL and the ambient "
                         "environment", name, sorted(expected))

    # --- SDK session ---

    def _options(self) -> ClaudeAgentOptions:
        mcp = create_sdk_mcp_server(SERVER_NAME, tools=self.tools)
        builtins = _CLI_BUILTINS if self.cli_tools else frozenset()

        async def _on_compact(
            hook_input: HookInput,
            tool_use_id: str | None,
            context: HookContext,
        ) -> HookJSONOutput:
            self.on_context_reset()
            return {}

        return ClaudeAgentOptions(
            model=self.model or None,
            system_prompt=self.system_prompt,
            cwd=str(agent_cwd()),
            # Nothing from disk: no CLAUDE.md, settings or skills.
            setting_sources=[],
            # The CLI defines exactly these built-ins, and refuses without
            # asking any tool `allowed_tools` does not name: the one gate.
            tools=sorted(builtins),
            allowed_tools=sorted(builtins | {f"mcp__{SERVER_NAME}__{t.name}" for t in self.tools}),
            permission_mode="dontAsk",
            mcp_servers={SERVER_NAME: mcp},
            thinking=ThinkingConfigAdaptive(type="adaptive"),
            effort="high",
            # The answer tool hands the next batch of entries back in its
            # result; that payload is dense Isabelle Unicode (⟦⟧⟹…), which
            # tokenizes ~2x heavier per char than English, so a ~50KB batch
            # crosses the 25,000-token default MCP-output cap and gets
            # spilled to disk (forcing the agent to re-read it via Bash/jq).
            # Raise the cap so the batch is returned inline.  Merged onto the
            # inherited environment by the SDK, so other env vars are kept.
            env={"MAX_MCP_OUTPUT_TOKENS": "100000", **_CLI_SWITCHES},
            hooks={
                "PreCompact": [
                    HookMatcher(matcher="*", hooks=[_on_compact]),
                ],
            },
        )

    async def __aenter__(self) -> "ClaudeCodeDriver":
        client = ClaudeSDKClient(options=self._options())
        try:
            await client.__aenter__()
        except CLINotFoundError as e:
            # No CLI to run: deterministic, and no amount of recycling conjures
            # one.  ProcessError is deliberately NOT treated this way -- the SDK
            # raises it for EVERY non-zero exit (subprocess_cli.py:700-707),
            # including an OOM kill or a segfault mid-stream, which a fresh
            # subprocess recovers from; those keep falling to _run_agent's
            # bounded recycle handler.
            raise FatalAgentError(None, f"Claude Code CLI not found: {e}") from e
        self._client = client
        return self

    async def __aexit__(self, *exc: object) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.__aexit__(*exc)

    async def run_turn(self, prompt: str) -> None:
        assert self._client is not None, "run_turn outside the driver's context"
        await self._client.query(prompt)
        async for message in self._client.receive_response():
            self._handle_message(message)
