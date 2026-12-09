"""
This module finds the comments whose claims are marked with ✅, so that a test can show which
claim it verifies, and fail if that claim is deleted or loses its mark.
"""

import inspect
import re
import unittest
from types import ModuleType

VERIFIED_MARK = "✅"


def _find_the_only_line(
    lines: list[str], module: ModuleType, beginning: str, after_position: int = -1
) -> int:
    positions = [
        index
        for index, line in enumerate(lines)
        if index > after_position and line.startswith(beginning)
    ]
    if after_position < 0 and len(positions) != 1:
        raise ValueError(
            f"Expected one line of {module.__name__} to start with {beginning!r}, "
            f"but found {len(positions)}."
        )
    if not positions:
        raise ValueError(
            f"Expected a line of {module.__name__} to start with {beginning!r} after line "
            f"{after_position + 1}, but found none."
        )
    return positions[0]


def get_verified_claims(
    *, module: ModuleType, declaration: str, after: str | None = None
) -> list[str]:
    """
    Read the block of comments directly above the line that starts with this declaration, and
    return its sentences that are marked with ✅.

    The declaration must begin only one line of the module, unless it is given with `after`,
    the beginning of a line that is unique in the module, such as "def report(". The
    declaration is then the first line to start with it below that one, so that a comment
    can be found above an ordinary statement inside a function, such as "try:".
    """
    lines = [line.strip() for line in inspect.getsource(module).splitlines()]
    if after is None:
        position = _find_the_only_line(lines, module, declaration)
    else:
        anchor = _find_the_only_line(lines, module, after)
        position = _find_the_only_line(lines, module, declaration, after_position=anchor)
    start = end = position
    while start > 0 and lines[start - 1].startswith("#"):
        start -= 1
    comment = " ".join(line.lstrip("#").strip() for line in lines[start:end])
    sentences = re.split(r"(?<=\.)\s+", comment)
    return [sentence for sentence in sentences if VERIFIED_MARK in sentence]


class VerifiedCommentMixin(unittest.TestCase):
    """This lets a test case check that the comment it verifies still carries its ✅."""

    def assert_claim_is_marked(
        self,
        *,
        module: ModuleType,
        declaration: str,
        stems: tuple[str, ...],
        after: str | None = None,
    ) -> None:
        claims = get_verified_claims(module=module, declaration=declaration, after=after)
        location = f"{declaration!r}" if after is None else f"{declaration!r} after {after!r}"
        self.assertTrue(
            any(all(stem.lower() in claim.lower() for stem in stems) for claim in claims),
            f"The comment above {location} in {module.__name__} should have a sentence "
            f"marked with ✅ that mentions all of {stems}. Its marked sentences are {claims}.",
        )
