"""
This verifies that a comment's ✅ checkmark really does have a test behind it, whenever a commit
adds or alters a line with a checkmark.

A checkmark promises that some test reads the claim beside it and fails if the checkmark is lost
(see verified_comments.py). For each line with a checkmark that the git diff adds or alters, this
deletes the checkmark, runs the tests that read verified comments, and puts the checkmark back.
If those tests still pass without the checkmark, nothing verifies the claim, and this reports it.

Only the lines in the git diff are mutated, because each mutation runs a share of the test
suite. Lines in test directories are left alone: tests mention the checkmark without making claims.

Run it from the repository root, with the test environment loaded:

    python -m underground_crm.test.checkmark_mutation --base origin/develop
    python -m underground_crm.test.checkmark_mutation --base origin/develop --list-only

`--list-only` prints the lines with checkmarks without running any test, so it needs no dependency
beyond the standard library and git. The GitHub workflow uses it to decide whether the rest of
the job is needed.
"""

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from underground_crm.test.verified_comments import VERIFIED_CHECKMARK

# The packages whose tests read verified comments, and whose source holds the claims.
PACKAGE_DIRECTORIES = ("underground_crm", "underground_email", "underground_payments")
TEST_DIRECTORY_NAME = "test"
VERIFIED_COMMENTS_MODULE = "underground_crm.test.verified_comments"
# git reports an absent parent commit (the first push of a branch) as this many zeros.
ABSENT_COMMIT = "0" * 40

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class LineWithCheckmark:
    path: str
    line_number: int
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line_number}: {self.text.strip()}"


def is_in_test_directory(path: str) -> bool:
    return TEST_DIRECTORY_NAME in Path(path).parts[:-1]


def get_lines_with_checkmarks_from_diff(diff: str) -> list[LineWithCheckmark]:
    """
    Return the added lines of a unified diff (as `git diff --unified=0` writes it) that carry
    a checkmark, in Python files outside test directories, numbered as in the new version.
    """
    lines_with_checkmarks: list[LineWithCheckmark] = []
    path: str | None = None
    line_number = 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            new_path = line[len("+++ ") :]
            path = new_path[len("b/") :] if new_path.startswith("b/") else None
            continue
        header = _HUNK_HEADER.match(line)
        if header:
            line_number = int(header.group("start"))
            continue
        if not line.startswith("+") or path is None:
            continue
        text = line[len("+") :]
        if path.endswith(".py") and not is_in_test_directory(path) and VERIFIED_CHECKMARK in text:
            lines_with_checkmarks.append(
                LineWithCheckmark(path=path, line_number=line_number, text=text)
            )
        line_number += 1
    return lines_with_checkmarks


def get_diff_base(base: str) -> str:
    # The first push of a branch has no parent to compare with, so its last commit stands in.
    return "HEAD~1" if base == ABSENT_COMMIT else base


def get_changed_lines_with_checkmarks(*, base: str, repository: Path) -> list[LineWithCheckmark]:
    diff = subprocess.run(
        ["git", "diff", "--unified=0", "--no-color", f"{get_diff_base(base)}...HEAD"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return get_lines_with_checkmarks_from_diff(diff)


def remove_checkmarks(text: str) -> str:
    """Remove the checkmarks from a line, with the space that separates each from its words."""
    return text.replace(f" {VERIFIED_CHECKMARK}", "").replace(VERIFIED_CHECKMARK, "")


def get_modules_verifying_comments(repository: Path) -> list[str]:
    """Return the dotted names of the test modules that use verified_comments.py."""
    modules: list[str] = []
    for package in PACKAGE_DIRECTORIES:
        for test_file in sorted((repository / package).rglob("test_*.py")):
            if TEST_DIRECTORY_NAME not in test_file.relative_to(repository).parts:
                continue
            if VERIFIED_COMMENTS_MODULE in test_file.read_text(encoding="utf-8"):
                relative = test_file.relative_to(repository).with_suffix("")
                modules.append(".".join(relative.parts))
    return modules


def find_undetected_checkmarks(
    *,
    lines_with_checkmarks: list[LineWithCheckmark],
    repository: Path,
    run_tests: Callable[[], bool],
) -> list[LineWithCheckmark]:
    """
    Remove each line's checkmarks in turn and return the lines whose loss `run_tests` did not
    notice, which is to say the lines for which it still returned True. The file is restored
    after each run, even if the run raises.
    """
    undetected: list[LineWithCheckmark] = []
    for line_with_checkmark in lines_with_checkmarks:
        source = repository / line_with_checkmark.path
        original = source.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        index = line_with_checkmark.line_number - 1
        lines[index] = remove_checkmarks(lines[index])
        try:
            source.write_text("".join(lines), encoding="utf-8")
            if run_tests():
                undetected.append(line_with_checkmark)
        finally:
            source.write_text(original, encoding="utf-8")
    return undetected


def run_django_tests(*, modules: list[str], repository: Path) -> bool:
    completed = subprocess.run(
        [sys.executable, "manage.py", "test", "--keepdb", *modules],
        cwd=repository,
        check=False,
        capture_output=True,
        text=True,
    )
    return completed.returncode == 0


def write_summary(
    *, lines_with_checkmarks: list[LineWithCheckmark], undetected: list[LineWithCheckmark]
) -> str:
    if not undetected:
        return (
            f"Each of the {len(lines_with_checkmarks)} changed lines with a checkmark is verified: "
            "removing its checkmark made a test fail.\n"
        )
    listing = "\n".join(f"- `{line}`" for line in undetected)
    return (
        f"These lines have a {VERIFIED_CHECKMARK} checkmark, but the tests still passed when the checkmark "
        "was removed, so no test verifies their claims. Add a test that calls "
        "`assert_claim_has_checkmark` (or `assert_docstring_claim_has_checkmark`) for each one, or "
        f"remove the checkmark.\n\n{listing}\n"
    )


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--base",
        required=True,
        help="The commit or branch that the git diff starts from, such as the base of a pull request.",
    )
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="Print the changed lines that carry a checkmark, without running any test.",
    )
    options = parser.parse_args(arguments)
    repository = Path.cwd()

    lines_with_checkmarks = get_changed_lines_with_checkmarks(
        base=options.base, repository=repository
    )
    for line_with_checkmark in lines_with_checkmarks:
        print(line_with_checkmark)
    if options.list_only or not lines_with_checkmarks:
        return 0

    modules = get_modules_verifying_comments(repository)
    if not run_django_tests(modules=modules, repository=repository):
        print("The tests fail even with every checkmark in place; fix them first.", file=sys.stderr)
        return 1
    undetected = find_undetected_checkmarks(
        lines_with_checkmarks=lines_with_checkmarks,
        repository=repository,
        run_tests=lambda: run_django_tests(modules=modules, repository=repository),
    )
    summary = write_summary(lines_with_checkmarks=lines_with_checkmarks, undetected=undetected)
    print(summary)
    if "GITHUB_STEP_SUMMARY" in os.environ:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as step_summary:
            step_summary.write(summary)
    return 1 if undetected else 0


if __name__ == "__main__":
    sys.exit(main())
