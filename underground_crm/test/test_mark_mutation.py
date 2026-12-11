import random
import subprocess
import tempfile
import unittest
from pathlib import Path

from underground_crm.test.mark_mutation import (
    VERIFIED_MARK,
    MarkedLine,
    find_undetected_marks,
    get_changed_marked_lines,
    get_marked_lines_from_diff,
    get_modules_verifying_comments,
    remove_marks,
)

REPOSITORY = Path(__file__).resolve().parents[2]
MEMBERSHIP_SOURCE = "underground_crm/models/membership.py"
MEMBERSHIP_TEST = "underground_crm/test/test_membership.py"
UNMARKED_CLAIM = "# A suspended membership is not active, even before it expires."
MARKED_CLAIM = f"# A suspended membership is not active {VERIFIED_MARK}, even before it expires."
GRACE_CLAIM = f"# Renewal is offered for thirty days after expiry {VERIFIED_MARK}."


def get_unmarked_preamble() -> list[str]:
    # A random number of lines comes before the claims, so that no line number is canonical.
    return [f"GRACE_PERIOD_{index} = {index}" for index in range(random.randint(3, 40))]


def run_git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
    )


class RemoveMarksTest(unittest.TestCase):
    def test_the_mark_goes_with_the_space_before_it(self) -> None:
        self.assertEqual(remove_marks(MARKED_CLAIM), UNMARKED_CLAIM)

    def test_a_line_without_a_mark_is_unchanged(self) -> None:
        self.assertEqual(remove_marks(UNMARKED_CLAIM), UNMARKED_CLAIM)


class GetMarkedLinesFromDiffTest(unittest.TestCase):
    def test_only_added_marked_lines_outside_tests_are_found(self) -> None:
        start = random.randint(10, 400)
        diff = "\n".join(
            [
                f"diff --git a/{MEMBERSHIP_SOURCE} b/{MEMBERSHIP_SOURCE}",
                f"--- a/{MEMBERSHIP_SOURCE}",
                f"+++ b/{MEMBERSHIP_SOURCE}",
                f"@@ -{start} +{start},2 @@",
                f"-{UNMARKED_CLAIM}",
                f"+{MARKED_CLAIM}",
                "+    is_suspended = True",
                f"diff --git a/{MEMBERSHIP_TEST} b/{MEMBERSHIP_TEST}",
                f"--- a/{MEMBERSHIP_TEST}",
                f"+++ b/{MEMBERSHIP_TEST}",
                "@@ -0,0 +1 @@",
                f"+{GRACE_CLAIM}",
            ]
        )
        self.assertEqual(
            get_marked_lines_from_diff(diff),
            [MarkedLine(path=MEMBERSHIP_SOURCE, line_number=start, text=MARKED_CLAIM)],
            "The removed line and the unmarked addition are not marks, and the test file's "
            "mark makes no claim.",
        )


class GetChangedMarkedLinesTest(unittest.TestCase):
    def test_lines_are_numbered_as_in_the_changed_file(self) -> None:
        preamble = get_unmarked_preamble()
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            source = repository / MEMBERSHIP_SOURCE
            source.parent.mkdir(parents=True)
            run_git(repository, "init", "--quiet")
            source.write_text("\n".join([*preamble, UNMARKED_CLAIM, ""]), encoding="utf-8")
            run_git(repository, "add", ".")
            run_git(repository, "commit", "--quiet", "--message", "Describe suspension")
            source.write_text(
                "\n".join([*preamble, MARKED_CLAIM, GRACE_CLAIM, ""]), encoding="utf-8"
            )
            run_git(repository, "commit", "--quiet", "--all", "--message", "Verify it")

            found = get_changed_marked_lines(base="HEAD~1", repository=repository)

        self.assertEqual(
            [(line.line_number, line.text) for line in found],
            [(len(preamble) + 1, MARKED_CLAIM), (len(preamble) + 2, GRACE_CLAIM)],
        )


class FindUndetectedMarksTest(unittest.TestCase):
    def test_a_mark_whose_loss_passes_unnoticed_is_reported_and_restored(self) -> None:
        preamble = get_unmarked_preamble()
        original = "\n".join([*preamble, MARKED_CLAIM, GRACE_CLAIM, ""])
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            source = repository / MEMBERSHIP_SOURCE
            source.parent.mkdir(parents=True)
            source.write_text(original, encoding="utf-8")
            marked_lines = [
                MarkedLine(
                    path=MEMBERSHIP_SOURCE, line_number=len(preamble) + 1, text=MARKED_CLAIM
                ),
                MarkedLine(path=MEMBERSHIP_SOURCE, line_number=len(preamble) + 2, text=GRACE_CLAIM),
            ]

            def run_tests() -> bool:
                # This stands in for a suite that verifies only the suspension claim: it passes
                # whenever that claim keeps its mark.
                return MARKED_CLAIM in source.read_text(encoding="utf-8")

            undetected = find_undetected_marks(
                marked_lines=marked_lines, repository=repository, run_tests=run_tests
            )
            restored = source.read_text(encoding="utf-8")

        self.assertEqual(undetected, [marked_lines[1]])
        self.assertEqual(restored, original)


class GetModulesVerifyingCommentsTest(unittest.TestCase):
    def test_the_tests_of_verified_comments_are_found(self) -> None:
        modules = get_modules_verifying_comments(REPOSITORY)
        self.assertIn("underground_crm.test.test_verified_comments", modules)
        self.assertNotIn(
            "underground_crm.test.test_mark_mutation",
            modules,
            "This module imports mark_mutation, not verified_comments, so it verifies no claim.",
        )
