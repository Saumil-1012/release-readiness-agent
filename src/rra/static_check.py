"""Step 3: check generated test code WITHOUT running it (failure modes 1, 2 and 6).

We parse the code into a syntax tree (Python's `ast` module) and walk it.
Nothing from the generated file is executed here.
"""

import ast

from rra.kuksa_api import ALLOWED_METHODS, SUBSCRIPTION_METHODS
from rra.models import Requirement
from rra.vss import SIGNAL_PATTERN, SignalCatalogue

MAX_LINES = 150
MAX_SLEEP_S = 2

ALLOWED_IMPORTS = {"pytest", "math", "time"}
ALLOWED_FROM_IMPORTS = {("rra.kuksa_api", "KuksaError")}

# Built-ins that could read files, run code or hide behaviour.
BANNED_NAMES = {"eval", "exec", "compile", "open", "__import__", "globals", "locals",
                "getattr", "setattr", "delattr", "vars", "input", "breakpoint"}

# Ways to make a test "pass" without checking anything.
BANNED_PYTEST = {"skip", "xfail", "importorskip", "skipif"}


def check_code(code: str, req: Requirement, required_signals: list[str],
               catalogue: SignalCatalogue) -> list[str]:
    """Return a list of problems. An empty list means the code passed."""
    problems: list[str] = []

    if len(code.splitlines()) > MAX_LINES:
        problems.append(f"file is longer than {MAX_LINES} lines")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg} (line {exc.lineno})"]

    mentioned = set(catalogue.find_mentions(req.text))
    signals_used: set[str] = set()
    subscription_names = _subscription_names(tree)

    for node in ast.walk(tree):
        # --- imports ---
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in ALLOWED_IMPORTS:
                    problems.append(f"import not allowed: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (node.module, alias.name) not in ALLOWED_FROM_IMPORTS:
                    problems.append(f"import not allowed: from {node.module} import {alias.name}")

        # --- dangerous names and dunder access ---
        elif isinstance(node, ast.Name) and node.id in BANNED_NAMES:
            problems.append(f"use of '{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                problems.append(f"dunder attribute '{node.attr}' is not allowed")
            if node.attr in BANNED_PYTEST:
                problems.append(f"pytest.{node.attr} is not allowed (would hide a failure)")
            if isinstance(node.value, ast.Name) and node.value.id == "kuksa" \
                    and node.attr not in ALLOWED_METHODS:
                problems.append(f"unknown KUKSA method: kuksa.{node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id in subscription_names \
                    and node.attr not in SUBSCRIPTION_METHODS:
                problems.append(f"unknown subscription method: {node.value.id}.{node.attr}")

        # --- signal names in string constants ---
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if SIGNAL_PATTERN.fullmatch(node.value):
                signals_used.add(node.value)
                if not catalogue.exists(node.value) and node.value not in mentioned:
                    problems.append(f"unknown VSS signal: {node.value}")

        # --- error handlers that swallow failures ---
        elif isinstance(node, ast.ExceptHandler):
            broad = node.type is None or (isinstance(node.type, ast.Name)
                                          and node.type.id in {"Exception", "BaseException"})
            if broad:
                problems.append("broad 'except' is not allowed (it can hide failures)")
            if all(isinstance(stmt, ast.Pass) for stmt in node.body):
                problems.append("'except: pass' is not allowed (it hides failures)")

        # --- long sleeps ---
        elif isinstance(node, ast.Call) and _is_call_to(node, "time", "sleep"):
            arg = node.args[0] if node.args else None
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, (int, float))
                    and arg.value <= MAX_SLEEP_S):
                problems.append(f"time.sleep must use a number <= {MAX_SLEEP_S}")

    problems += _check_test_functions(tree)

    if required_signals and not any(s in signals_used for s in required_signals):
        problems.append(f"test does not use any of the requirement's signals: {required_signals}")
    return problems


def _subscription_names(tree: ast.Module) -> set[str]:
    """Names bound by `with kuksa.subscription(...) as NAME`."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With):
            for item in node.items:
                call = item.context_expr
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) \
                        and call.func.attr == "subscription" and isinstance(item.optional_vars, ast.Name):
                    names.add(item.optional_vars.id)
    return names


def _is_call_to(node: ast.Call, module: str, func: str) -> bool:
    f = node.func
    return isinstance(f, ast.Attribute) and f.attr == func \
        and isinstance(f.value, ast.Name) and f.value.id == module


def _check_test_functions(tree: ast.Module) -> list[str]:
    problems = []
    tests = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    if not tests:
        return ["no test function (name must start with test_)"]

    for fn in tests:
        if "kuksa" not in [a.arg for a in fn.args.args]:
            problems.append(f"{fn.name}: must take the 'kuksa' fixture")

        asserts = [n for n in ast.walk(fn) if isinstance(n, ast.Assert)]
        raises = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                  and _is_call_to(n, "pytest", "raises")]
        if not asserts and not raises:
            problems.append(f"{fn.name}: has no assert and no pytest.raises")
        for a in asserts:
            if isinstance(a.test, ast.Constant):
                problems.append(f"{fn.name}: 'assert {a.test.value!r}' always gives the same result")

        uses_kuksa = any(isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                         and n.value.id == "kuksa" for n in ast.walk(fn))
        if not uses_kuksa:
            problems.append(f"{fn.name}: never calls the broker")
    return problems
