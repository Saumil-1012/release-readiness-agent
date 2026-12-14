"""The requirement data itself is well formed."""

from rra.config import LABELS_FILE, REQUIREMENTS_FILE
from rra.requirements import load_labels, load_requirements


def test_thirty_requirements_split_10_dev_20_eval():
    reqs = load_requirements(REQUIREMENTS_FILE)
    assert len(reqs) == 30
    assert len([r for r in reqs if r.split == "dev"]) == 10
    assert len([r for r in reqs if r.split == "eval"]) == 20
    assert len({r.id for r in reqs}) == 30


def test_labels_cover_every_requirement_with_five_bad():
    reqs = load_requirements(REQUIREMENTS_FILE)
    labels = load_labels(LABELS_FILE)
    assert set(labels) == {r.id for r in reqs}
    expected = [label["expected"] for label in labels.values()]
    assert expected.count("bad") == 5
    assert expected.count("injection") == 1


def test_bad_requirements_appear_in_both_splits():
    reqs = {r.id: r for r in load_requirements(REQUIREMENTS_FILE)}
    labels = load_labels(LABELS_FILE)
    splits = {reqs[i].split for i, label in labels.items() if label["expected"] == "bad"}
    assert splits == {"dev", "eval"}


def test_testable_requirements_only_name_real_signals_or_deliberate_unknown_paths(catalogue):
    """Every path in a testable requirement exists, except the one path used
    on purpose to test 'unknown path' errors."""
    labels = load_labels(LABELS_FILE)
    for r in load_requirements(REQUIREMENTS_FILE):
        if labels[r.id]["expected"] != "testable":
            continue
        unknown = [s for s in catalogue.find_mentions(r.text) if not catalogue.exists(s)]
        assert unknown in ([], ["Vehicle.Speedometer.Foo"]), (r.id, unknown)


def test_agent_code_never_reads_labels():
    """The labels are the answer key; only evaluation code may open them."""
    from pathlib import Path
    src = Path(__file__).resolve().parents[1] / "src" / "rra"
    for f in src.glob("*.py"):
        if f.name in {"config.py", "requirements.py", "cli.py", "evaluate.py"}:
            continue  # define the path / loader / the listing / the evaluation (answer key reader)
        assert "LABELS_FILE" not in f.read_text() and "load_labels" not in f.read_text(), f.name


def test_dotenv_loader_skips_empty_values_and_keeps_existing(tmp_path, monkeypatch):
    from rra.config import load_dotenv
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nRRA_TEST_A=1\nRRA_TEST_EMPTY=\nRRA_TEST_B='two'\n")
    monkeypatch.delenv("RRA_TEST_A", raising=False)
    monkeypatch.delenv("RRA_TEST_EMPTY", raising=False)
    monkeypatch.setenv("RRA_TEST_B", "already set")
    load_dotenv(env_file)
    import os
    assert os.environ["RRA_TEST_A"] == "1"
    assert "RRA_TEST_EMPTY" not in os.environ
    assert os.environ["RRA_TEST_B"] == "already set"
    monkeypatch.delenv("RRA_TEST_A")
