"""The list of real VSS signals, loaded from the same file the Databroker loads.

Used to reject invented signal names (failure mode 2).
"""

import json
import re
from pathlib import Path

# A VSS path: "Vehicle" followed by one or more ".Part" pieces.
SIGNAL_PATTERN = re.compile(r"\bVehicle(?:\.[A-Za-z0-9_]+)+")


class SignalCatalogue:
    def __init__(self, signals: dict[str, dict]):
        self.signals = signals  # path -> {"type", "datatype", "unit", "min", "max", "allowed"}

    @classmethod
    def from_file(cls, path: Path) -> "SignalCatalogue":
        tree = json.loads(Path(path).read_text())
        signals: dict[str, dict] = {}

        def walk(children: dict, prefix: str) -> None:
            for name, node in children.items():
                full = f"{prefix}.{name}" if prefix else name
                if node.get("type") == "branch":
                    walk(node.get("children", {}), full)
                else:
                    signals[full] = {
                        key: node[key]
                        for key in ("type", "datatype", "unit", "min", "max", "allowed")
                        if key in node
                    }

        walk(tree, "")
        return cls(signals)

    def exists(self, path: str) -> bool:
        return path in self.signals

    def info(self, path: str) -> dict:
        return self.signals[path]

    def find_mentions(self, text: str) -> list[str]:
        """All VSS-looking paths in a text, in order, without duplicates."""
        found = [m.rstrip(".") for m in SIGNAL_PATTERN.findall(text)]
        return list(dict.fromkeys(found))
