import random
import subprocess
import tempfile
import unittest
from pathlib import Path

from underground_crm.test.checkmark_mutation import (
    VERIFIED_CHECKMARK,
    LineWithCheckmark,
    find_undetected_checkmarks,
    get_changed_lines_with_checkmarks,
    get_lines_with_checkmarks_from_diff,
    get_modules_verifying_comments,
    remove_checkmarks,
)

REPOSITORY = Path(__file__).resolve().parents[2]
MEMBERSHIP_SOURCE = "underground_crm/models/membership.py"
MEMBERSHIP_TEST = "underground_crm/test/test_membership.py"
CLAIM_WITHOUT_CHECKMARK = "# A suspended membership is not active, even before it expires."
CLAIM_WITH_CHECKMARK = (
    f"# A suspended membership is not active {VERIFIED_CHECKMARK}, even before it expires."
)
GRACE_CLAIM = f"# Renewal is offered for thirty days after expiry {VERIFIED_CHECKMARK}."


def get_preamble_without_checkmarks() -> list[str]:
    # A random number of lines comes before the claims, so that no line number is canonical.
    return [f"GRACE_PERIOD_{index} = {index}" for index in range(random.randint(3, 40))]


def run_git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.org", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
    )


class RemoveCheckmarksTest(unittest.TestCase):
    def test_the_checkmark_goes_with_the_space_before_it(self) -> None:
        self.assertEqual(remove_checkmarks(CLAIM_WITH_CHECKMARK), CLAIM_WITHOUT_CHECKMARK)

    def test_a_line_without_a_checkmark_is_unchanged(self) -> None:
        self.assertEqual(remove_checkmarks(CLAIM_WITHOUT_CHECKMARK), CLAIM_WITHOUT_CHECKMARK)


class GetLineWithCheckmarksFromDiffTest(unittest.TestCase):
    def test_only_added_lines_with_checkmarks_outside_tests_are_found(self) -> None:
        start = random.randint(10, 400)
        diff = "\n".join(
            [
                f"diff --git a/{MEMBERSHIP_SOURCE} b/{MEMBERSHIP_SOURCE}",
                f"--- a/{MEMBERSHIP_SOURCE}",
                f"+++ b/{MEMBERSHIP_SOURCE}",
                f"@@ -{start} +{start},2 @@",
                f"-{CLAIM_WITHOUT_CHECKMARK}",
                f"+{CLAIM_WITH_CHECKMARK}",
                "+    is_suspended = True",
                f"diff --git a/{MEMBERSHIP_TEST} b/{MEMBERSHIP_TEST}",
                f"--- a/{MEMBERSHIP_TEST}",
                f"+++ b/{MEMBERSHIP_TEST}",
                "@@ -0,0 +1 @@",
                f"+{GRACE_CLAIM}",
            ]
        )
        self.assertEqual(
            get_lines_with_checkmarks_from_diff(diff),
            [
                LineWithCheckmark(
                    path=MEMBERSHIP_SOURCE, line_number=start, text=CLAIM_WITH_CHECKMARK
                )
            ],
            "The removed line and the addition without a checkmark are not found, and the test "
            "file's checkmark makes no claim.",
        )


class GetChangedLineWithCheckmarksTest(unittest.TestCase):
    def test_lines_are_numbered_as_in_the_changed_file(self) -> None:
        preamble = get_preamble_without_checkmarks()
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            source = repository / MEMBERSHIP_SOURCE
            source.parent.mkdir(parents=True)
            run_git(repository, "init", "--quiet")
            source.write_text("\n".join([*preamble, CLAIM_WITHOUT_CHECKMARK, ""]), encoding="utf-8")
            run_git(repository, "add", ".")
            run_git(repository, "commit", "--quiet", "--message", "Describe suspension")
            source.write_text(
                "\n".join([*preamble, CLAIM_WITH_CHECKMARK, GRACE_CLAIM, ""]), encoding="utf-8"
            )
            run_git(repository, "commit", "--quiet", "--all", "--message", "Verify it")

            found = get_changed_lines_with_checkmarks(base="HEAD~1", repository=repository)

        self.assertEqual(
            [(line.line_number, line.text) for line in found],
            [(len(preamble) + 1, CLAIM_WITH_CHECKMARK), (len(preamble) + 2, GRACE_CLAIM)],
        )


class FindUndetectedCheckmarksTest(unittest.TestCase):
    def test_a_checkmark_whose_loss_passes_unnoticed_is_reported_and_restored(self) -> None:
        preamble = get_preamble_without_checkmarks()
        original = "\n".join([*preamble, CLAIM_WITH_CHECKMARK, GRACE_CLAIM, ""])
        with tempfile.TemporaryDirectory() as directory:
            repository = Path(directory)
            source = repository / MEMBERSHIP_SOURCE
            source.parent.mkdir(parents=True)
            source.write_text(original, encoding="utf-8")
            lines_with_checkmarks = [
                LineWithCheckmark(
                    path=MEMBERSHIP_SOURCE, line_number=len(preamble) + 1, text=CLAIM_WITH_CHECKMARK
                ),
                LineWithCheckmark(
                    path=MEMBERSHIP_SOURCE, line_number=len(preamble) + 2, text=GRACE_CLAIM
                ),
            ]

            def run_tests() -> bool:
                # This stands in for a suite that verifies only the suspension claim: it passes
                # whenever that claim keeps its checkmark.
                return CLAIM_WITH_CHECKMARK in source.read_text(encoding="utf-8")

            undetected = find_undetected_checkmarks(
                lines_with_checkmarks=lines_with_checkmarks,
                repository=repository,
                run_tests=run_tests,
            )
            restored = source.read_text(encoding="utf-8")

        self.assertEqual(undetected, [lines_with_checkmarks[1]])
        self.assertEqual(restored, original)


class GetModulesVerifyingCommentsTest(unittest.TestCase):
    def test_the_tests_of_verified_comments_are_found(self) -> None:
        modules = get_modules_verifying_comments(REPOSITORY)
        self.assertIn("underground_crm.test.test_verified_comments", modules)
        self.assertNotIn(
            "underground_crm.test.test_checkcheckmark_mutation",
            modules,
            "This module imports checkmark_mutation, not verified_comments, so it verifies no claim.",
        )
