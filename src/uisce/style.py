"""Refuse new short names and dated-owner comments on the lines a branch changes.

Only added or changed lines are looked at, so the existing code is not held to
rules it predates. Exit 0 clean, 1 with findings, 2 when it could not look.
"""

import ast
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

COUNTERS = {"i", "j", "k"}
COORDINATES = {"x", "y", "xs", "ys"}
# Short words that read as what they are; everything else of two letters is a code.
TWO_LETTER_WORDS = {
    "db",
    "id",
    "ok",
    "lo",
    "hi",
    "km",
    "tz",
    "io",
    "os",
    "re",
    "ui",
    "to",
    "at",
    "on",
}
COORDINATE = re.compile(r"[a-z]\d")
DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")
PERSON = re.compile(r"\bowner\b|(?<![\w.])@[A-Za-z]", re.IGNORECASE)
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


class CouldNotLook(Exception):
    pass


def git(*args):
    result = subprocess.run(["git", *args], capture_output=True, text=True)
    if result.returncode:
        raise CouldNotLook(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def default_base():
    """The merge's first parent in a PR's CI run, else the merge-base with the newer main."""
    # only in CI: a branch here can have main merged into it, and HEAD^1 of that is no base
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        return "HEAD^1"
    mains = []
    for ref in ("main", "origin/main"):
        try:
            mains.append((int(git("log", "-1", "--format=%ct", ref)), ref))
        except CouldNotLook:
            continue
    if not mains:
        raise CouldNotLook("no main or origin/main to compare against")
    return git("merge-base", "HEAD", max(mains)[1]).strip()


def changed_lines(base):
    """{path: set of line numbers} for every .py line added or changed since base."""
    changed = {}
    path = None
    for line in git("diff", "-U0", "--no-color", base, "--", "*.py").splitlines():
        if line.startswith("+++ "):
            path = None if line == "+++ /dev/null" else line[len("+++ b/") :]
            if path:
                changed.setdefault(path, set())
        elif path and (hunk := HUNK.match(line)):
            start, count = int(hunk.group(1)), int(hunk.group(2) or 1)
            changed[path].update(range(start, start + count))
    for path in git("ls-files", "--others", "--exclude-standard", "--", "*.py").splitlines():
        changed[path] = set(range(1, len(Path(path).read_text().splitlines()) + 1))
    return changed


def is_cryptic(name):
    bare = name.lstrip("_")
    if bare in COORDINATES:
        return False
    if len(bare) == 1:
        return True
    return len(bare) == 2 and bare not in TWO_LETTER_WORDS and not COORDINATE.fullmatch(bare)


def bound_names(tree):
    """(line, name, kind) for every name the code binds outside a comprehension or lambda."""

    def targets(node):
        return [
            (n.lineno, n.id)
            for n in ast.walk(node)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        ]

    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                for line, name in targets(target):
                    if name not in COUNTERS:
                        yield line, name, "variable"
        elif isinstance(node, ast.NamedExpr):
            yield node.target.lineno, node.target.id, "variable"
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            for line, name in targets(node.target):
                if name not in COUNTERS:
                    yield line, name, "loop variable"
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            yield from ((line, name, "with target") for line, name in targets(node.optional_vars))
        elif isinstance(node, ast.ExceptHandler) and node.name:
            yield node.lineno, node.name, "exception"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.lineno, node.name, "function"
            arguments = node.args
            for arg in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
                yield arg.lineno, arg.arg, "parameter"
            for arg in (arguments.vararg, arguments.kwarg):
                if arg:
                    yield arg.lineno, arg.arg, "parameter"


def comments(source):
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield token.start[0], token.string


def findings_in(path, source, lines):
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as error:
        raise CouldNotLook(f"{path}: {error}") from error
    found = []
    for line, name, kind in bound_names(tree):
        if line in lines and is_cryptic(name):
            found.append((line, f"{kind} `{name}` is too short to say what it is"))
    for line, text in comments(source):
        if line in lines and DATE.search(text) and PERSON.search(text):
            found.append((line, "comment names a person and a date: that belongs in the commit"))
        if line in lines and "—" in text:
            found.append((line, "em dash in a comment: the house dash is a spaced hyphen"))
    return sorted(set(found))


def check(changed):
    report = []
    for path, lines in sorted(changed.items()):
        if not lines or not Path(path).exists():
            continue
        for line, message in findings_in(path, Path(path).read_text(), lines):
            report.append(f"{path}:{line}: {message}")
    return report


def from_hook():
    """The files a Claude Code edit hook names, formatted, with every changed line of each."""
    event = json.load(sys.stdin)
    path = (event.get("tool_input") or {}).get("file_path", "")
    if not path.endswith(".py"):
        return {}
    if not Path(path).resolve().is_relative_to(Path.cwd().resolve()):
        return {}
    subprocess.run(["uv", "run", "-q", "ruff", "format", path], capture_output=True)
    relative = str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    return {relative: changed_lines(default_base()).get(relative, set())}


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    caller_dir = os.getcwd()
    try:
        # git prints paths from the top of the repo, and they are opened from here
        os.chdir(git("rev-parse", "--show-toplevel").strip())
        if "--hook" in argv:
            changed = from_hook()
        else:
            base = argv[argv.index("--base") + 1] if "--base" in argv else default_base()
            changed = changed_lines(base)
        report = check(changed)
    except (CouldNotLook, IndexError, ValueError, OSError) as error:
        print(f"uisce-check-style could not look: {error}", file=sys.stderr)
        # In a hook, 2 would block the edit; 1 only shows the message.
        return 1 if "--hook" in argv else 2
    finally:
        os.chdir(caller_dir)
    for finding in report:
        print(finding, file=sys.stderr)
    if report:
        print("See docs/code-style.md.", file=sys.stderr)
        # A hook's exit 2 puts the message in front of the editing session.
        return 2 if "--hook" in argv else 1
    return 0


def main():
    sys.exit(run())
