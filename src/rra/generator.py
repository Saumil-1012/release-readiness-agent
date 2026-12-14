"""Step 2: ask the model for a pytest file."""

import re

from rra.models import Requirement
from rra.prompts import FEEDBACK, GENERATE_USER
from rra.vss import SignalCatalogue


def build_prompt(req: Requirement, signals: list[str], catalogue: SignalCatalogue,
                 problems: list[str]) -> str:
    lines = []
    for path in signals:
        data = catalogue.info(path) if catalogue.exists(path) else "NOT in catalogue (expected to be rejected)"
        lines.append(f"- {path}: {data}")
    feedback = FEEDBACK.format(problems="\n".join(f"- {p}" for p in problems)) if problems else ""
    return GENERATE_USER.format(id=req.id, text=req.text.strip(),
                                signals="\n".join(lines), feedback=feedback)


def extract_code(text: str) -> str | None:
    """Return the code inside the first ```python block, or None."""
    match = re.search(r"```python\s*\n(.*?)```", text, flags=re.DOTALL)
    return match.group(1).strip() + "\n" if match else None
