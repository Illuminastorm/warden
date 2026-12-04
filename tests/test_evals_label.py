"""``warden-eval label ID on|off|clear`` and ``warden-eval accept --json`` (Chunk 21): what
the window's Labels tab runs. Temp files only: the user's real candidates are never read."""

import json
from pathlib import Path

import pytest

from warden.evals.candidates import set_label
from warden.evals.cases import CaseApp, CaseTab, JudgeCase, dump_case, load_cases
from warden.evals.cli import main

CASES = [
    JudgeCase(
        id="hollow-peak-1a2b3c4d",
        task="statistics homework",
        app=CaseApp(name="Hollow Peak", cpu_pct=88.0, is_game_likely=True, game_markers=["proton"]),
        label=None,
        source="db:3c9e5a10",
    ),
    JudgeCase(
        id="videos-example-com-5e6f7a8b",
        task="statistics homework",
        tab=CaseTab(domain="videos.example.com", title="Ten cat videos"),
        label="off",
        source="db:3c9e5a10",
        note="a video site",
    ),
    JudgeCase(
        id="zathura-9c0d1e2f",
        task="statistics homework",
        app=CaseApp(name="zathura", title="chapter4.pdf"),
        label=None,
        source="recording:example",
    ),
]


@pytest.fixture
def candidates(tmp_path: Path) -> Path:
    path = tmp_path / "candidates.jsonl"
    path.write_text("".join(dump_case(c) + "\n" for c in CASES), encoding="utf-8")
    return path


def _labels(path: Path) -> dict[str, str | None]:
    return {c.id: c.label for c in load_cases(path, labelled=False)}


def _label(path: Path, case_id: str, label: str) -> int:
    return main(["label", case_id, label, "--candidates", str(path)])


def test_label_on_and_off(candidates, capsys):
    assert _label(candidates, "hollow-peak-1a2b3c4d", "off") == 0
    assert "Labelled hollow-peak-1a2b3c4d off." in capsys.readouterr().out
    assert _label(candidates, "zathura-9c0d1e2f", "on") == 0
    assert _labels(candidates) == {
        "hollow-peak-1a2b3c4d": "off",
        "videos-example-com-5e6f7a8b": "off",
        "zathura-9c0d1e2f": "on",
    }


def test_label_clear(candidates, capsys):
    assert _label(candidates, "videos-example-com-5e6f7a8b", "clear") == 0
    assert "Cleared the label of videos-example-com-5e6f7a8b." in capsys.readouterr().out
    assert _labels(candidates)["videos-example-com-5e6f7a8b"] is None
    # cleared, the line still says so: the candidates file always shows the label
    line = candidates.read_text(encoding="utf-8").splitlines()[1]
    assert json.loads(line)["label"] is None


def test_an_unknown_id_fails_and_changes_nothing(candidates, capsys):
    before = candidates.read_bytes()
    assert _label(candidates, "no-such-case", "on") == 1
    assert "no candidate no-such-case" in capsys.readouterr().err
    assert candidates.read_bytes() == before
    assert not set_label(candidates, "no-such-case", None)


def test_a_missing_file_has_no_candidates_and_is_not_created(tmp_path, capsys):
    path = tmp_path / "candidates.jsonl"
    assert _label(path, "hollow-peak-1a2b3c4d", "on") == 1
    assert "no candidate hollow-peak-1a2b3c4d" in capsys.readouterr().err
    assert not path.exists()


def test_a_bad_label_is_refused(candidates):
    with pytest.raises(SystemExit) as stop:
        _label(candidates, "hollow-peak-1a2b3c4d", "maybe")
    assert stop.value.code == 2


def test_labelling_rewrites_the_file_whole(candidates, tmp_path):
    assert set_label(candidates, "zathura-9c0d1e2f", "on")
    lines = candidates.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(CASES)
    after = load_cases(candidates, labelled=False)
    # every case kept, in order, and only the one label changed
    assert [c.id for c in after] == [c.id for c in CASES]
    for was, now in zip(CASES, after, strict=True):
        expected = "on" if was.id == "zathura-9c0d1e2f" else was.label
        assert now.model_copy(update={"label": was.label}) == was
        assert now.label == expected
    assert [p.name for p in tmp_path.iterdir()] == ["candidates.jsonl"]  # no .partial left


def test_a_bad_line_stops_the_label_and_keeps_the_file(candidates, capsys):
    candidates.write_text(candidates.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
    before = candidates.read_bytes()
    assert _label(candidates, "hollow-peak-1a2b3c4d", "on") == 2
    assert "candidates.jsonl:4" in capsys.readouterr().err
    assert candidates.read_bytes() == before


def test_accept_json_says_how_many_moved_and_are_left(candidates, tmp_path, capsys):
    judge = tmp_path / "judge.jsonl"
    assert _label(candidates, "hollow-peak-1a2b3c4d", "off") == 0
    capsys.readouterr()
    args = ["accept", "--json", "--candidates", str(candidates), "--judge", str(judge)]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"moved": 2, "left": 1}
    assert [c.id for c in load_cases(judge)] == [
        "hollow-peak-1a2b3c4d",
        "videos-example-com-5e6f7a8b",
    ]
    assert list(_labels(candidates)) == ["zathura-9c0d1e2f"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"moved": 0, "left": 1}


def test_accept_without_json_still_prints_a_sentence(candidates, tmp_path, capsys):
    judge = tmp_path / "judge.jsonl"
    assert main(["accept", "--candidates", str(candidates), "--judge", str(judge)]) == 0
    assert "Moved 1 labelled case(s)" in capsys.readouterr().out
