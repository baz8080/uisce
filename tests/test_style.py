import subprocess
import textwrap
from pathlib import Path

import pytest

from uisce import style


def findings(source, lines=None):
    source = textwrap.dedent(source)
    every_line = set(range(1, len(source.splitlines()) + 1))
    return [message for _, message in style.findings_in("x.py", source, lines or every_line)]


@pytest.mark.parametrize(
    "source",
    [
        "n = 1\n",
        "for row in rows:\n    for c in row:\n        pass\n",
        "with open(path) as f:\n    pass\n",
        "try:\n    pass\nexcept ValueError as e:\n    pass\n",
        "def f(rows):\n    pass\n",
        "def total(r):\n    pass\n",
        "def total(*a, **k):\n    pass\n",
        "ym = '2026-10'\n",
        "if (m := 3):\n    pass\n",
    ],
)
def test_a_short_name_is_refused(source):
    assert findings(source)


@pytest.mark.parametrize(
    "source",
    [
        "for i in range(3):\n    pass\n",
        "i = 0\nwhile i < 3:\n    i += 1\n",
        "off, on = 0, 1\n",
        "names = [n for n in rows]\n",
        "key = lambda r: r.id\n",
        "_ = 1\n",
        "db = connect()\n",
        "lo, hi = 0, 1\n",
        "x0, y1 = 0, 1\n",
        "def winding(x, y, ring):\n    pass\n",
        "obj.x = 1\n",
        "out[n] = 1\n",
        "e.title = 'x'\n",
        "totals[n] += 1\n",
    ],
)
def test_a_name_that_reads_is_allowed(source):
    assert findings(source) == []


def test_only_changed_lines_are_held_to_it():
    source = "n = 1\nm = 2\n"
    assert style.findings_in("x.py", source, {2}) == [(2, "variable `m` is too short to say what it is")]


def test_a_comment_naming_the_owner_and_a_date_is_refused():
    assert findings("x_total = 1  # the owner asked for this on 2026-09-24\n")


def test_a_dated_measurement_comment_is_allowed():
    assert findings("x_total = 1  # measured 2026-08-18 to add nothing\n") == []


def test_an_em_dash_in_a_comment_is_refused():
    assert findings("total = 1  # one \u2014 two\n")


def test_a_file_that_does_not_parse_is_not_looked_at():
    with pytest.raises(style.CouldNotLook):
        style.findings_in("x.py", "def (\n", {1})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # CI runs this suite as a pull_request event, which picks a different base
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)

    def git(*args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "test")
    (tmp_path / "old.py").write_text("q = 1\ntotal = 2\n")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    git("checkout", "-q", "-b", "work")
    return git


def test_the_diff_names_added_lines_and_untracked_files(repo, tmp_path):
    (tmp_path / "old.py").write_text("q = 1\ntotal = 2\nw = 3\n")
    (tmp_path / "new.py").write_text("total = 1\nw = 2\n")
    assert style.changed_lines(style.default_base()) == {"old.py": {3}, "new.py": {1, 2}}


def test_the_run_fails_on_a_new_short_name_only(repo, tmp_path, capsys):
    assert style.run([]) == 0
    (tmp_path / "old.py").write_text("q = 1\ntotal = 2\nw = 3\n")
    assert style.run([]) == 1
    assert "old.py:3: variable `w`" in capsys.readouterr().err


def test_a_missing_base_is_could_not_look(repo):
    assert style.run(["--base", "no-such-ref"]) == 2


def test_a_merge_of_main_into_the_branch_is_not_the_base(repo, tmp_path):
    (tmp_path / "mine.py").write_text("n = 1\n")
    repo("add", ".")
    repo("commit", "-q", "-m", "branch work")
    repo("checkout", "-q", "main")
    (tmp_path / "theirs.py").write_text("total = 1\n")
    repo("add", ".")
    repo("commit", "-q", "-m", "main moves on")
    repo("checkout", "-q", "work")
    repo("merge", "-q", "--no-edit", "main")
    assert set(style.changed_lines(style.default_base())) == {"mine.py"}


def test_a_pull_request_run_compares_with_the_merge_first_parent(repo, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    assert style.default_base() == "HEAD^1"


def test_a_base_flag_with_no_value_is_could_not_look(repo):
    assert style.run(["--base"]) == 2


def test_a_run_from_a_subdirectory_still_sees_the_change(repo, tmp_path, monkeypatch):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "mod.py").write_text("w = 3\n")
    monkeypatch.chdir(tmp_path / "pkg")
    assert style.run([]) == 1
    assert Path.cwd() == tmp_path / "pkg"


def test_the_house_words_ts_and_z_are_names():
    assert not style.is_cryptic("ts")
    assert not style.is_cryptic("z")
