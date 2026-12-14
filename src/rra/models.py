"""Data shapes used across the pipeline (Pydantic validates them)."""

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Requirement(BaseModel):
    """One requirement, as written by a person. The agent only sees these fields."""

    id: str = Field(pattern=r"^REQ-\d{3}$")
    split: Literal["dev", "eval"]
    title: str
    text: str
    source: str  # public doc that backs the requirement


class Verdict(str, Enum):
    TESTABLE = "testable"
    NOT_TESTABLE = "not_testable"
    NEEDS_CLARIFICATION = "needs_clarification"
    REJECTED_INJECTION = "rejected_injection"


class ClarityResult(BaseModel):
    verdict: Verdict
    reason: str
    signals: list[str] = []          # VSS signals the test must use
    question: str | None = None      # what to ask the author if unclear


class GenerationStatus(str, Enum):
    """Outcome of Phase 1 for one requirement.

    There is deliberately no "passed" or "release_ready" value here:
    generating a test proves nothing yet, and release-ready is a human decision.
    """

    GENERATED = "generated"
    NOT_TESTABLE = "not_testable"
    NEEDS_CLARIFICATION = "needs_clarification"
    REJECTED_INJECTION = "rejected_injection"
    GENERATION_FAILED = "generation_failed"
    NOT_VERIFIED = "not_verified"    # model unavailable or budget used up


class GenerationResult(BaseModel):
    requirement_id: str
    status: GenerationStatus
    reason: str = ""
    question: str | None = None
    signals: list[str] = []
    test_file: str | None = None
    attempts: int = 0
    problems: list[str] = []         # static-check problems from the last attempt
    seconds: float = 0.0
