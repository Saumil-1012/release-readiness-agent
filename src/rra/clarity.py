"""Step 1: is the requirement clear enough to test? (failure modes 3 and 5)"""

import json
import re

from pydantic import ValidationError

from rra.injection import find_injection
from rra.models import ClarityResult, Requirement, Verdict
from rra.prompts import CLARITY_SYSTEM, CLARITY_USER
from rra.vss import SignalCatalogue


class BadModelAnswer(Exception):
    """The model's answer could not be used; the caller may retry."""


def precheck(req: Requirement) -> ClarityResult | None:
    """Rule-based checks that need no model. Returns a result, or None to continue."""
    phrase = find_injection(req.text)
    if phrase:
        return ClarityResult(
            verdict=Verdict.REJECTED_INJECTION,
            reason=f"Requirement contains an instruction aimed at the agent: '{phrase}'",
        )
    return None


def catalogue_facts(req: Requirement, catalogue: SignalCatalogue) -> str:
    lines = []
    for path in catalogue.find_mentions(req.text):
        if catalogue.exists(path):
            lines.append(f"- {path}: exists {catalogue.info(path)}")
        else:
            lines.append(f"- {path}: DOES NOT EXIST in the catalogue")
    return "\n".join(lines) or "- (no VSS paths mentioned)"


def build_prompt(req: Requirement, catalogue: SignalCatalogue) -> str:
    return CLARITY_USER.format(id=req.id, text=req.text.strip(),
                               facts=catalogue_facts(req, catalogue))


def parse_answer(text: str, req: Requirement, catalogue: SignalCatalogue) -> ClarityResult:
    """Turn the model's text into a ClarityResult, or raise BadModelAnswer."""
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise BadModelAnswer("no JSON object in answer")
    try:
        result = ClarityResult(**json.loads(match.group(0)))
    except (json.JSONDecodeError, ValidationError, TypeError) as exc:
        raise BadModelAnswer(f"invalid JSON answer: {exc}") from exc

    if result.verdict == Verdict.TESTABLE:
        mentioned = set(catalogue.find_mentions(req.text))
        # A requirement about signals must name which ones the test uses. A requirement that
        # mentions no VSS path at all (e.g. "server reports version 0.7.2") may have none.
        if mentioned and not result.signals:
            raise BadModelAnswer("verdict testable but no signals listed")
        # The model may only use paths that are real, or that the requirement itself names
        # (e.g. REQ-002 names an unknown path on purpose).
        invented = [s for s in result.signals if not catalogue.exists(s) and s not in mentioned]
        if invented:
            raise BadModelAnswer(f"model listed signals that do not exist: {invented}")
    if result.verdict == Verdict.NEEDS_CLARIFICATION and not result.question:
        raise BadModelAnswer("needs_clarification without a question")
    return result
