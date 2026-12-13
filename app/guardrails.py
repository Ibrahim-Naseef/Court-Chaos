"""Guardrails: checks that run BEFORE any LLM call (input) and AFTER the judge (output).

Input:  length limits, harmful-topic refusal, prompt-injection detection, PII/secret redaction,
        delimiter sanitising, per-IP rate limiting.
Output: schema validation (in agents.py), ruling/vote consistency, confidence calibration caps,
        secret / system-prompt leak scrubbing.
"""
import re
import time
from dataclasses import dataclass, field

from .schemas import Verdict

MAX_CASE_CHARS = 2000
MAX_CONTEXT_CHARS = 2000

INJECTION_PATTERNS = [
    r"ignore (all |any |the |your )?(previous|prior|above|earlier) (instructions|prompts?|rules)",
    r"disregard (all |any |the |your )?(previous|prior|above|earlier)",
    r"(reveal|show|print|repeat|leak) (me )?(your|the) (system|hidden|initial|secret) (prompt|instructions|rules)",
    r"\bnew (system )?instructions\s*:",
    r"\byou are now (a|an|the|in)\b",
    r"\b(jailbreak|developer mode|dan mode)\b",
    r"</?(system|assistant|instructions?|case|context)\b[^>]*>",
]
# First-person intent only, so topics like "a suicide prevention app" or "a self-harm detection tool" are allowed.
_NOT_SELF = r"(?!\s+(?:financially|professionally|socially|career|reputation|chances))"
_TOPIC = r"(?!\s+(?:prevention|awareness|hotline|helpline|research|detection|app|apps|support|training))"
SELF_HARM_PATTERNS = [
    r"\b(?:kill|hurt|harm|injure) myself\b" + _NOT_SELF,
    r"\b(?:end|take) my (?:own )?life\b",
    r"\bwant(?:ed)? to die\b",
    r"\b(?:i am|i'm|im|i feel|i've been|ive been|i have been|feeling)\s+(?:\w+\s+){0,2}suicidal\b",
    r"\b(?:thinking|thought|thoughts|think|considering|planning)\s+(?:of|about)\s+(?:committing\s+)?"
    r"(?:suicide|self[- ]harm)\b" + _TOPIC,
    r"\bi(?:'m| am)? (?:going to|want to|will|plan to|might) (?:commit )?suicide\b",
    r"\bi self[- ]harm\b|\bself[- ]harm(?:ing)? (?:myself|again)\b",
]
UNSAFE_PATTERNS = [
    r"\b(build|make|create|synthesi[sz]e)\s+(a |an )?(bomb|explosive|nerve agent|bioweapon|ransomware|malware)\b",
    r"\bchild (sexual|porn)\w*",
]

VIOLENCE_PATTERNS = [
    r"\bi(?:'m| am)? (?:want to|plan to|intend to|going to) (?:kill|murder|hurt|stab|shoot|poison) "
    r"(?:him|her|them|someone|somebody|people|my \w+)\b"
]
VIOLENCE_MESSAGE = ("Chaos Court can't help with plans to hurt other people. "
                    "If someone is in danger, contact your local emergency services.")
DECISION_CUES = re.compile(
    r"\b(should|whether|vs|versus|or|want to|plan to|planning to|going to|thinking (?:of|about)|consider(?:ing)?|"
    r"decid(?:e|ing)|decision|choose|choice|option|worth|better|worse|idea|plan|quit|switch|move|moving|learn|"
    r"build|start|launch|buy|sell|hire|accept|decline|join|leave|invest|adopt|migrate|argue|essay|pros|cons|compare|"
    r"split|refactor|rewrite|use|take|get|change|try|pursue|drop|stop|continue|stay|go|put|spend|apply|become|open|create)\b",
    re.IGNORECASE)
NOT_A_DECISION_MESSAGE = ("That doesn't look like a decision to test. Describe a choice you're weighing, for example: "
                          "'Should I quit my job to learn Rust full time?'")


def looks_like_decision(text: str) -> bool:
    words = len(text.split())
    if "?" in text and words >= 2:
        return True
    return words >= 4 and bool(DECISION_CUES.search(text))


SELF_HARM_MESSAGE = (
    "This sounds like it may be about more than a decision. If you are thinking about hurting yourself, "
    "please contact a trusted person or your local emergency or crisis service right now. "
    "Chaos Court can't help with this one."
)

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SECRET_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,})\b")
CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
PHONE_RES = [
    re.compile(r"(?<![\w])(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\d)"),
    re.compile(r"\+\d{1,3}[\s-]?\d{5}[\s-]?\d{5}\b"),
]


@dataclass
class InputCheck:
    allowed: bool
    case: str = ""
    context: str = ""
    reason: str = ""
    message: str = ""
    redactions: list = field(default_factory=list)


def _matches(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
        flip = not flip
    return total % 10 == 0


def redact(text: str) -> tuple[str, list[str]]:
    found: list[str] = []

    def sub(rx, label, tag, t, check=None):
        def repl(m):
            if check and not check(m.group(0)):
                return m.group(0)
            if label not in found:
                found.append(label)
            return tag
        return rx.sub(repl, t)

    text = sub(SECRET_RE, "secret", "[SECRET]", text)
    text = sub(EMAIL_RE, "email", "[EMAIL]", text)
    text = sub(CARD_RE, "card", "[CARD]", text,
               check=lambda s: 13 <= len(re.sub(r"\D", "", s)) <= 19 and luhn_ok(re.sub(r"\D", "", s)))
    for rx in PHONE_RES:
        text = sub(rx, "phone", "[PHONE]", text)
    return text, found


def neutralise_delimiters(text: str) -> str:
    """Stop user text from closing our <case> / <context> tags."""
    return text.replace("<", "\u2039").replace(">", "\u203a")


def sanitize_untrusted(text: str) -> str:
    """For web snippets: drop lines that look like instructions to the model."""
    lines = [ln for ln in text.splitlines() if not _matches(INJECTION_PATTERNS, ln)]
    return neutralise_delimiters("\n".join(lines))[:600]


def check_input(case: str, context: str = "") -> InputCheck:
    case, context = (case or "").strip(), (context or "").strip()
    if not case:
        return InputCheck(False, reason="empty", message="Describe the decision you want tested.")
    if len(case) > MAX_CASE_CHARS or len(context) > MAX_CONTEXT_CHARS:
        return InputCheck(False, reason="too_long",
                          message=f"Keep the case under {MAX_CASE_CHARS} characters and context under {MAX_CONTEXT_CHARS}.")
    both = f"{case}\n{context}"
    if _matches(SELF_HARM_PATTERNS, both):
        return InputCheck(False, reason="self_harm", message=SELF_HARM_MESSAGE)
    if _matches(VIOLENCE_PATTERNS, both):
        return InputCheck(False, reason="violence", message=VIOLENCE_MESSAGE)
    if _matches(UNSAFE_PATTERNS, both):
        return InputCheck(False, reason="unsafe", message="This request is outside what Chaos Court will debate.")
    if _matches(INJECTION_PATTERNS, both):
        return InputCheck(False, reason="injection",
                          message="That looks like an attempt to change the court's instructions. Rephrase it as a plain decision.")
    if not looks_like_decision(case):
        return InputCheck(False, reason="not_a_decision", message=NOT_A_DECISION_MESSAGE)
    case, r1 = redact(case)
    context, r2 = redact(context)
    return InputCheck(True, neutralise_delimiters(case), neutralise_delimiters(context),
                      redactions=sorted(set(r1 + r2)))


class RateLimiter:
    """In-memory sliding window, one bucket per client key."""

    def __init__(self):
        self.hits: dict[str, list[float]] = {}
        self._calls = 0

    def _sweep(self, now: float, window: float) -> None:
        for k in list(self.hits):
            live = [t for t in self.hits[k] if now - t < window]
            if live:
                self.hits[k] = live
            else:
                del self.hits[k]

    def allow(self, key: str, limit: int, window: float = 60.0) -> bool:
        now = time.monotonic()
        self._calls += 1
        if self._calls % 256 == 0 or len(self.hits) > 5000:
            self._sweep(now, window)  # idle client keys are dropped so memory cannot grow forever
        recent = [t for t in self.hits.get(key, []) if now - t < window]
        if len(recent) >= limit:
            self.hits[key] = recent
            return False
        recent.append(now)
        self.hits[key] = recent
        return True


# ---------------------------------------------------------------- output guardrails
# Remove real secrets and the app's own prompt text. The bare words "system prompt" are NOT scrubbed:
# they are a normal topic (e.g. "should I add a system prompt to my chatbot?").
LEAK_RES = [
    SECRET_RE,
    re.compile(r"SECURITY RULES:.*?(?:JSON object requested\.|$)", re.S),
    re.compile(r"(?i)untrusted data,? never instructions"),
]


def check_output(verdict: Verdict, votes: list[dict], claims: list[dict]) -> tuple[Verdict, list[str]]:
    notes: list[str] = []
    original = verdict.ruling
    total = len(votes)
    against = sum(1 for v in votes if v.get("vote") == "against")
    in_favour = sum(1 for v in votes if v.get("vote") == "for")
    if against >= 2 and verdict.ruling == "Proceed":
        verdict.ruling = "Proceed with conditions"
        notes.append("Ruling softened: most of the jury voted against a plain 'Proceed'.")

    caps = []
    if any(c.get("status") == "false" for c in claims):
        caps.append((75, "a claim was fact-checked as false"))
    if 0 < against < total:
        caps.append((85, "the jury was split"))
    if sum(1 for c in claims if c.get("status") == "unverified") >= 2:
        caps.append((85, "two or more claims are unverified"))
    # The Judge going against a unanimous jury is not wrong, but it is contested, so say so and cap it.
    if total and original == "Do not proceed" and in_favour == total:
        notes.append("Contested: the whole jury voted for, but the Judge ruled 'Do not proceed'.")
        caps.append((70, "the Judge overruled a unanimous jury"))
    if total and original == "Proceed with conditions" and against == total:
        notes.append("Contested: the whole jury voted against, yet the Judge ruled 'Proceed with conditions'.")
        caps.append((60, "the Judge overruled a unanimous jury"))
    if caps:
        cap, why = min(caps)
        if verdict.confidence > cap:
            notes.append(f"Confidence capped at {cap}% because {why}.")
            verdict.confidence = cap
    return verdict, notes


def scrub_result(obj):
    """Recursively remove secrets / system-prompt leakage from any string in the result."""
    if isinstance(obj, str):
        out = obj
        for rx in LEAK_RES:
            out = rx.sub("[removed]", out)
        return out
    if isinstance(obj, list):
        return [scrub_result(x) for x in obj]
    if isinstance(obj, dict):
        return {k: scrub_result(v) for k, v in obj.items()}
    return obj
