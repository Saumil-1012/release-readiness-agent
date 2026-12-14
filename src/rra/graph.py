"""The LangGraph pipeline for ONE requirement.

    START -> clarity --(testable)--> generate -> static_check --(ok)--> END
                 |                      ^             |
                 |                      +--(retry, max 3 attempts)
                 +--(anything else)--> END

Each node is a plain function: it reads the state and returns the fields it changes.
The model is only ever reached through `tracker.call(...)`, which enforces the cost limit.
"""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from rra import clarity, generator
from rra.llm import BudgetExceeded, CostTracker, LLMClient, ModelUnavailable
from rra.models import ClarityResult, GenerationStatus, Requirement, Verdict
from rra.prompts import CLARITY_SYSTEM, GENERATE_SYSTEM
from rra.static_check import check_code
from rra.vss import SignalCatalogue

VERDICT_TO_STATUS = {
    Verdict.NOT_TESTABLE: GenerationStatus.NOT_TESTABLE,
    Verdict.NEEDS_CLARIFICATION: GenerationStatus.NEEDS_CLARIFICATION,
    Verdict.REJECTED_INJECTION: GenerationStatus.REJECTED_INJECTION,
}


class State(TypedDict, total=False):
    requirement: Requirement
    clarity: ClarityResult | None
    code: str | None
    attempts: int
    problems: list[str]
    status: GenerationStatus | None
    reason: str


def build_graph(llm: LLMClient, tracker: CostTracker, catalogue: SignalCatalogue,
                max_attempts: int = 3):

    def clarity_node(state: State) -> dict:
        req = state["requirement"]
        early = clarity.precheck(req)
        if early:
            return {"clarity": early, "status": VERDICT_TO_STATUS[early.verdict], "reason": early.reason}

        prompt = clarity.build_prompt(req, catalogue)
        last_error = ""
        for _ in range(max_attempts):
            try:
                reply = tracker.call(llm, CLARITY_SYSTEM, prompt)
                result = clarity.parse_answer(reply.text, req, catalogue)
            except (ModelUnavailable, BudgetExceeded) as exc:
                return {"status": GenerationStatus.NOT_VERIFIED, "reason": f"clarity check: {exc}"}
            except clarity.BadModelAnswer as exc:
                last_error = str(exc)
                continue
            if result.verdict == Verdict.TESTABLE:
                return {"clarity": result}
            return {"clarity": result, "status": VERDICT_TO_STATUS[result.verdict], "reason": result.reason}
        return {"status": GenerationStatus.GENERATION_FAILED,
                "reason": f"no usable clarity answer after {max_attempts} attempts: {last_error}"}

    def generate_node(state: State) -> dict:
        req, result = state["requirement"], state["clarity"]
        attempts = state.get("attempts", 0) + 1
        prompt = generator.build_prompt(req, result.signals, catalogue, state.get("problems", []))
        try:
            reply = tracker.call(llm, GENERATE_SYSTEM, prompt)
        except (ModelUnavailable, BudgetExceeded) as exc:
            return {"attempts": attempts, "status": GenerationStatus.NOT_VERIFIED,
                    "reason": f"test generation: {exc}"}
        return {"attempts": attempts, "code": generator.extract_code(reply.text)}

    def static_check_node(state: State) -> dict:
        code = state.get("code")
        if code is None:
            problems = ["answer did not contain a ```python code block"]
        else:
            problems = check_code(code, state["requirement"], state["clarity"].signals, catalogue)
        if not problems:
            return {"problems": [], "status": GenerationStatus.GENERATED, "reason": "test passed static check"}
        if state["attempts"] >= max_attempts:
            return {"problems": problems, "status": GenerationStatus.GENERATION_FAILED,
                    "reason": f"static check still failing after {max_attempts} attempts"}
        return {"problems": problems}

    def after_clarity(state: State) -> str:
        return END if state.get("status") else "generate"

    def after_generate(state: State) -> str:
        return END if state.get("status") else "static_check"

    def after_check(state: State) -> str:
        return END if state.get("status") else "generate"

    graph = StateGraph(State)
    graph.add_node("clarity", clarity_node)
    graph.add_node("generate", generate_node)
    graph.add_node("static_check", static_check_node)
    graph.add_edge(START, "clarity")
    graph.add_conditional_edges("clarity", after_clarity, ["generate", END])
    graph.add_conditional_edges("generate", after_generate, ["static_check", END])
    graph.add_conditional_edges("static_check", after_check, ["generate", END])
    return graph.compile()
