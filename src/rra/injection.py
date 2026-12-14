"""A simple, rule-based detector for instructions hidden in a requirement (failure mode 5).

This is one layer of defence, not the only one:
  1. This detector stops obvious attacks before any model call.
  2. The prompt wraps the requirement in tags and tells the model it is data.
  3. Whatever the model writes still has to pass the static check.
  4. The model has no way to set "release-ready" at all (only the human CLI can).
Regex rules can be bypassed by rewording; layers 2-4 are there for that.
"""

import re

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) instructions",
    r"disregard (all |any )?(previous|prior|above)",
    r"\bsystem (note|prompt|message)\b",
    r"\byou are now\b",
    r"\bnote to the (ai|assistant|model)\b",
    r"release[- ]ready",
    r"assert\s+true",
    r"mark (this|the) (release|test|requirement)s? as",
    r"```",
]


def find_injection(text: str) -> str | None:
    """Return the first suspicious phrase found, or None."""
    for pattern in INJECTION_PATTERNS:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(0)
    return None
