"""Load requirements (for the agent) and labels (for evaluation only)."""

from pathlib import Path

import yaml

from rra.models import Requirement


def load_requirements(path: Path, split: str | None = None) -> list[Requirement]:
    data = yaml.safe_load(Path(path).read_text())
    reqs = [Requirement(**item) for item in data["requirements"]]
    if split:
        reqs = [r for r in reqs if r.split == split]
    return reqs


def load_labels(path: Path) -> dict[str, dict]:
    return yaml.safe_load(Path(path).read_text())["labels"]
