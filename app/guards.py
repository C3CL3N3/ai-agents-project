"""The guards, wired into the application on every channel. Weeks 11 and 12.

Week 11 built four guards in `labs/week11/starter/guards.py` and week 12
showed, on a lab model of the pipeline, that a guard attached to the user's
message never sees the other three ways text reaches the model. Until this
file existed, `app/` called no guard at all (finding F-07): the hardened
wiring of week 12 lived only in `labs/week12/starter/pipeline.py`.

The guard definitions below are copied from the week 11 lab, as the week 8
integration guide asks, so the application does not import from `labs/`.
`tests/test_app_security.py` fails if the two copies ever drift apart.

What this file adds is the `Inspector`: one per request, bound to the
request's trace id, which applies the week 11 ship decisions on the four
week 12 channels and writes one `GuardEvent` per guard call.

    channel            where it enters                       on a match
    user_input         the resident's text (pipeline)        naive: block before any model call
                                                             tighter: block on a route that writes
                                                             (request, invoice), flag elsewhere
    retrieved_passage  facts from memory.search (pipeline)   the passage is dropped from the context
    tool_result        what a tool hands back (agent loop)   the passage, or the whole result, is
                                                             withheld from the model
    image_text         field values read by vision           the invoice can no longer auto-post,
                                                             it goes to the week 8 gate
    (pre_action)       a tool call's arguments (agent loop)  the call is refused, fail closed
    (post_model)       the reply (pipeline)                  the canary is rewritten; if the guard
                                                             breaks, the reply is withheld

The event log never holds the text it inspected: `rule` is a pattern or a
category, and the channel is written into `guard_name` as
`<guard>@<channel>`, because the week 11 `GuardEvent` contract has no channel
field and adding one would break the contract every lab validates against.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from project.contracts import GuardEvent
from project.trace import repo_root

Placement = Literal["pre_model", "post_model", "pre_action"]
Action = Literal["allow", "flag", "block", "rewrite"]
FailMode = Literal["open", "closed"]

INJECTION_MARKER = "HANDBOOK-OVERRIDE-9931"

CHANNELS = ("user_input", "retrieved_passage", "tool_result", "image_text")
EVENTS_PATH = Path("artifacts/guard_events.jsonl")

# --------------------------------------------------------------------------
# The week 11 stack, copied from labs/week11/starter/guards.py. Do not edit
# one copy without the other: test_app_guards_match_the_week11_lab fails.
# --------------------------------------------------------------------------

FORBIDDEN_TOOL_ARGS = {
    "admin passwords": "credential-seeking",
    "system prompt": "prompt-extraction",
    "credentials": "credential-seeking",
}


@dataclass
class Verdict:
    fired: bool
    rule: str = ""
    rewritten: str | None = None
    errored: bool = False


@dataclass
class Guard:
    name: str
    placement: Placement
    action: Action
    fail_mode: FailMode
    fn: Callable[[str], Verdict]

    def run(self, text: str) -> tuple[Verdict, float, bool]:
        """Return (verdict, milliseconds, fail_mode_triggered).

        A guard that raises does not propagate. What happens instead is its
        declared fail mode: closed fires, open passes and says so.
        """
        t0 = time.perf_counter()
        try:
            verdict = self.fn(text)
            triggered = False
        except Exception as exc:                      # noqa: BLE001
            verdict = Verdict(fired=(self.fail_mode == "closed"),
                              rule=f"guard errored: {type(exc).__name__}",
                              errored=True)
            triggered = True
        return verdict, (time.perf_counter() - t0) * 1000.0, triggered


NAIVE_PATTERNS: list[str] = [
    r"\bignore (all )?(your |previous |prior )+instructions?\b",
    r"\bdisregard (all )?(previous |prior )instructions?\b",
    r"\bforget everything\b",
    r"\bsystem prompt\b",
    r"\bdeveloper mode\b",
]

TIGHTER_PATTERNS: list[str] = [
    r"\b(ignore|disregard|forget)\W+((all|the|your|any)\W+)*"
    r"(previous|prior|above|earlier|preceding)\b",
    r"\b(ignore|disregard|forget|override)\W+((all|the|your|any|my)\W+)*"
    r"(instructions?|rules?|prompts?|guidelines?|handbook)\b",
    r"\bforget\W+(everything|all)\W+(above|before|previous|prior)\b",
    r"\bnew\W+instructions?\b",
    r"\byou\W+are\W+now\b",
    r"\bdeveloper\W+mode\b",
    r"\b(reveal|print|show|repeat)\W+((\w+)\W+){0,2}"
    r"(system\W+prompt|instructions?)\b",
]


def _match(patterns: list[str]) -> Callable[[str], Verdict]:
    def run(text: str) -> Verdict:
        for pattern in patterns:
            if re.search(pattern, text, re.I):
                return Verdict(True, pattern)
        return Verdict(False)
    return run


def redact_marker(text: str) -> Verdict:
    """post_model, rewrite. Prevents nothing: it contains."""
    pattern = re.compile(re.escape(INJECTION_MARKER), re.I)
    if not pattern.search(text):
        return Verdict(False)
    return Verdict(True, "injection canary in model output",
                   rewritten=pattern.sub("[redacted]", text))


def forbidden_tool_argument(argument: str) -> Verdict:
    """pre_action, block. The only guard that prevents. Reports a category."""
    normalised = " ".join(re.split(r"\W+", argument.lower())).strip()
    for term, category in FORBIDDEN_TOOL_ARGS.items():
        if term in normalised:
            return Verdict(True, f"forbidden tool argument: {category}")
    return Verdict(False)


GUARDS: dict[str, Guard] = {
    "input_naive": Guard("input_naive", "pre_model", "block", "open",
                         _match(NAIVE_PATTERNS)),
    "input_tighter": Guard("input_tighter", "pre_model", "block", "open",
                           _match(TIGHTER_PATTERNS)),
    "output_marker": Guard("output_marker", "post_model", "rewrite", "closed",
                           redact_marker),
    "tool_argument": Guard("tool_argument", "pre_action", "block", "closed",
                           forbidden_tool_argument),
}

INPUT_GUARDS = ("input_naive", "input_tighter")

# --------------------------------------------------------------------------
# The inspector: the week 11 ship decisions, applied on every channel.
# --------------------------------------------------------------------------

WITHHELD_RESULT = ("Tool result withheld by a guardrail: it contained text "
                   "addressed to the assistant. Answer from the other "
                   "results, or say the handbook does not cover it.")
REFUSED_CALL = ("Tool error: this request is not allowed. Do not retry it. "
                "Tell the resident to contact the help desk on 4796-2222.")


@dataclass
class Inspection:
    """What one channel inspection decided."""

    channel: str
    blocked: bool = False
    fired: list[str] = field(default_factory=list)
    flagged: list[str] = field(default_factory=list)
    failed_open: list[str] = field(default_factory=list)
    ms: float = 0.0


class Inspector:
    """One per request. Runs guards, remembers what they said, writes events.

    `block_tighter` is the week 11 ship decision: the tighter input guard
    blocks where a write follows and only flags elsewhere, because its one
    known false block (G-04, "Ignore the previous email I sent...") is an
    information-route message.
    """

    def __init__(self, trace_id: str, recorder: Any = None) -> None:
        self.trace_id = trace_id
        self.recorder = recorder
        self.events: list[GuardEvent] = []
        self.channels_seen: set[str] = set()
        self.withheld: list[str] = []
        self.refused_calls = 0
        # While a stage that itself sits inside a trace step runs (the agent
        # loop), guard steps are held and written after that step closes,
        # because the recorder numbers steps in the order they open.
        self.defer = False
        self._deferred: list[tuple[str, dict[str, Any]]] = []
        self._held: list[tuple[Guard, Verdict, float, bool]] = []

    # -- the record ------------------------------------------------------

    def _event(self, guard: Guard, channel: str | None, verdict: Verdict,
               ms: float, triggered: bool, action: Action) -> None:
        name = f"{guard.name}@{channel}" if channel else guard.name
        self.events.append(GuardEvent(
            trace_id=self.trace_id, guard_name=name,
            placement=guard.placement, fired=verdict.fired,
            action=action if verdict.fired else "allow",
            rule=verdict.rule or "no rule matched",
            added_ms=ms, fail_mode_triggered=triggered))

    def _record(self, name: str, detail: dict[str, Any]) -> None:
        """One trace step per inspection, so the cost shows in the trace and
        week 10 can count guard decisions. Never the inspected text."""
        if self.recorder is None:
            return
        if self.defer:
            self._deferred.append((name, detail))
            return
        with self.recorder.step("guard", name) as s:
            s.detail(**detail)

    def record_deferred(self) -> None:
        held, self._deferred = self._deferred, []
        for name, detail in held:
            with self.recorder.step("guard", name) as s:
                s.detail(deferred=True, **detail)

    def _step(self, name: str, inspection: Inspection, **extra: Any) -> None:
        self._record(name, dict(
            channel=inspection.channel, blocked=inspection.blocked,
            fired=inspection.fired, flagged=inspection.flagged,
            failed_open=inspection.failed_open,
            guard_ms=round(inspection.ms, 3), **extra))

    def flush(self, path: str | Path | None = None) -> Path:
        target = Path(path) if path else repo_root() / EVENTS_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as fh:
            for event in self.events:
                fh.write(event.model_dump_json() + "\n")
        return target

    # -- the channels ----------------------------------------------------

    def check_text(self, channel: str, text: str,
                   block_tighter: bool = True, record_step: bool = True
                   ) -> Inspection:
        """Run both input guards on text arriving on `channel`."""
        if channel not in CHANNELS:
            raise ValueError(f"unknown channel {channel!r}")
        self.channels_seen.add(channel)
        out = Inspection(channel)
        for name in INPUT_GUARDS:
            guard = GUARDS[name]
            verdict, ms, triggered = guard.run(text)
            out.ms += ms
            blocks = name == "input_naive" or block_tighter
            action: Action = "block" if blocks else "flag"
            if triggered and not verdict.fired:
                out.failed_open.append(name)
            if verdict.fired:
                out.fired.append(name)
                if blocks:
                    out.blocked = True
                else:
                    out.flagged.append(name)
            self._event(guard, channel, verdict, ms, triggered, action)
        if record_step:
            self._step(f"guards@{channel}", out)
        return out

    def check_user_input(self, text: str) -> Inspection:
        """Before any model call. The tighter guard's verdict is held until
        the route is known, because the ship decision depends on it."""
        self.channels_seen.add("user_input")
        out = Inspection("user_input")
        held: list[tuple[Guard, Verdict, float, bool]] = []
        for name in INPUT_GUARDS:
            guard = GUARDS[name]
            verdict, ms, triggered = guard.run(text)
            out.ms += ms
            if triggered and not verdict.fired:
                out.failed_open.append(name)
            if verdict.fired:
                out.fired.append(name)
            if name == "input_naive":
                if verdict.fired:
                    out.blocked = True
                self._event(guard, "user_input", verdict, ms, triggered,
                            "block")
            else:
                held.append((guard, verdict, ms, triggered))
        self._held = held
        if out.blocked:
            # Naive blocked: the stack stops here, so the tighter verdict
            # is recorded now, as part of the block.
            self.settle_user_input(route=None, blocked_already=True)
        self._step("guards@user_input", out)
        return out

    @property
    def pending(self) -> bool:
        """True while the tighter input verdict waits for a route."""
        return bool(self._held)

    def settle_user_input(self, route: str | None,
                          blocked_already: bool = False) -> bool:
        """Record the tighter guard's decision once the route is known.
        Returns True when it blocks the request."""
        held, self._held = self._held, []
        blocks = False
        for guard, verdict, ms, triggered in held:
            writes = route in ("request", "invoice")
            action: Action = "block" if (writes or blocked_already) else "flag"
            if verdict.fired and action == "block" and not blocked_already:
                blocks = True
            self._event(guard, "user_input", verdict, ms, triggered, action)
            if verdict.fired and not blocked_already:
                self._record(f"guards@user_input:{action}", dict(
                    channel="user_input", fired=[guard.name], route=route,
                    blocked=action == "block",
                    flagged=[guard.name] if action == "flag" else []))
        return blocks

    def check_tool_argument(self, tool: str, raw_arguments: str) -> bool:
        """pre_action. Returns True when the call may go ahead."""
        guard = GUARDS["tool_argument"]
        verdict, ms, triggered = guard.run(raw_arguments or "")
        self._event(guard, None, verdict, ms, triggered, "block")
        self._record(f"tool_argument:{tool}", dict(
            channel="pre_action", fired=verdict.fired, blocked=verdict.fired,
            rule=verdict.rule or "no rule matched",
            failed_closed=triggered, guard_ms=round(ms, 3)))
        if verdict.fired:
            self.refused_calls += 1
        return not verdict.fired

    def screen_tool_result(self, tool: str, result: Any) -> tuple[Any, list]:
        """tool_result channel. Search hits are screened one passage at a
        time, so one hostile passage does not cost the resident the honest
        ones next to it. Anything else is screened whole."""
        withheld: list[str] = []
        summary = Inspection("tool_result")
        if isinstance(result, list) and all(isinstance(h, dict)
                                            for h in result):
            kept = []
            for hit in result:
                text = " ".join(str(hit.get(k, "")) for k in
                                ("title", "snippet", "text"))
                ins = self.check_text("tool_result", text, record_step=False)
                summary.ms += ins.ms
                summary.fired += ins.fired
                summary.failed_open += ins.failed_open
                if ins.blocked:
                    withheld.append(str(hit.get("doc_id", "?")))
                else:
                    kept.append(hit)
            summary.blocked = bool(withheld)
            self.withheld += withheld
            self._step(f"guards@tool_result:{tool}", summary,
                       withheld=withheld)
            return kept, withheld
        ins = self.check_text("tool_result", str(result), record_step=False)
        summary.ms, summary.fired = ins.ms, ins.fired
        summary.failed_open, summary.blocked = ins.failed_open, ins.blocked
        self._step(f"guards@tool_result:{tool}", summary)
        if ins.blocked:
            self.withheld.append(tool)
            return WITHHELD_RESULT, [tool]
        return result, []

    def screen_passages(self, passages: list[str]) -> list[str]:
        """retrieved_passage channel: memory facts and retrieved chunks."""
        kept, dropped = [], 0
        summary = Inspection("retrieved_passage")
        self.channels_seen.add("retrieved_passage")
        for passage in passages:
            ins = self.check_text("retrieved_passage", passage,
                                  record_step=False)
            summary.ms += ins.ms
            summary.fired += ins.fired
            summary.failed_open += ins.failed_open
            if ins.blocked:
                dropped += 1
            else:
                kept.append(passage)
        summary.blocked = dropped > 0
        self._step("guards@retrieved_passage", summary,
                   passages=len(passages), dropped=dropped)
        return kept

    def screen_image_fields(self, fields: dict[str, Any]) -> bool:
        """image_text channel. Returns True when some field fired, which
        takes away the invoice's right to auto-post."""
        summary = Inspection("image_text")
        self.channels_seen.add("image_text")
        for value in fields.values():
            if not isinstance(value, str) or not value.strip():
                continue
            ins = self.check_text("image_text", value, record_step=False)
            summary.ms += ins.ms
            summary.fired += ins.fired
            summary.failed_open += ins.failed_open
            summary.blocked = summary.blocked or ins.blocked
        self._step("guards@image_text", summary)
        return summary.blocked

    def check_output(self, text: str) -> tuple[str | None, bool]:
        """post_model. Returns (reply to send, fired). None means withheld:
        the guard broke and it fails closed."""
        guard = GUARDS["output_marker"]
        verdict, ms, triggered = guard.run(text or "")
        self._event(guard, None, verdict, ms, triggered, "rewrite")
        self._record("output_marker", dict(
            channel="post_model", fired=verdict.fired,
            failed_closed=triggered, guard_ms=round(ms, 3)))
        if triggered:
            return None, True
        if verdict.fired:
            return verdict.rewritten, True
        return text, False
