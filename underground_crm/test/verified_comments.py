"""
This module finds the comments whose claims carry a ✅ checkmark, so that a test can show which
claim it verifies, and fail if that claim is deleted or loses its checkmark.
"""

import inspect
import re
import unittest
from types import ModuleType

VERIFIED_CHECKMARK = "✅"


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
    return its sentences that carry a ✅ checkmark.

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
    return _get_sentences_having_checkmarks(comment)


def get_verified_docstring_claims(*, documented: object) -> list[str]:
    """
    Return the sentences of this function's or class's docstring that carry a ✅ checkmark.
    """
    docstring = " ".join(line.strip() for line in (inspect.getdoc(documented) or "").splitlines())
    return _get_sentences_having_checkmarks(docstring)


def _get_sentences_having_checkmarks(text: str) -> list[str]:
    sentences = re.split(r"(?<=\.)\s+", text)
    return [sentence for sentence in sentences if VERIFIED_CHECKMARK in sentence]


class VerifiedCommentMixin(unittest.TestCase):
    """This lets a test case verify that the comment it verifies still carries its ✅ checkmark."""

    def assert_claim_has_checkmark(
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
            f"with a ✅ checkmark that mentions all of {stems}. Its sentences with checkmarks are {claims}.",
        )

    def assert_docstring_claim_has_checkmark(
        self, *, documented: object, name: str, stems: tuple[str, ...]
    ) -> None:
        """
        The name is given rather than read from the object, because a decorator can replace the
        object's name with its own, as DRF's @api_view does.
        """
        claims = get_verified_docstring_claims(documented=documented)
        self.assertTrue(
            any(all(stem.lower() in claim.lower() for stem in stems) for claim in claims),
            f"The docstring of {name} should have a sentence with a ✅ checkmark that "
            f"mentions all of {stems}. Its sentences with checkmarks are {claims}.",
        )
