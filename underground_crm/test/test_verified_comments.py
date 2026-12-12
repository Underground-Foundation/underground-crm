"""Tests for finding the comments whose claims carry a checkmark, showing that they are verified."""

import unittest

from underground_crm.models import filter as filter_module
from underground_crm.test.verified_comments import get_verified_claims

# filter.py imports Person inside several methods, so this line begins more than one line.
REPEATED_DECLARATION = "from .person import Person"


class GetVerifiedClaimsTest(unittest.TestCase):
    def test_a_repeated_declaration_is_refused_without_an_anchor(self) -> None:
        with self.assertRaises(
            ValueError,
            msg="Picking one of several matching lines would verify a claim at random.",
        ):
            get_verified_claims(module=filter_module, declaration=REPEATED_DECLARATION)

    def test_an_anchor_picks_the_first_matching_line_below_it(self) -> None:
        claims_below_none_logic = get_verified_claims(
            module=filter_module, declaration=REPEATED_DECLARATION, after="if logic == LOGIC_NONE:"
        )
        claims_below_not_exact = get_verified_claims(
            module=filter_module, declaration=REPEATED_DECLARATION, after='if op == "not_exact":'
        )

        self.assertTrue(
            claims_below_none_logic and claims_below_not_exact,
            "Both comments above these imports carry a claim with a checkmark.",
        )
        self.assertNotEqual(
            claims_below_none_logic,
            claims_below_not_exact,
            "Each anchor should lead to the comment in its own branch, not to the same one.",
        )

    def test_a_declaration_missing_below_its_anchor_is_refused(self) -> None:
        # PeopleFilter is declared above the permission models, never below them.
        with self.assertRaises(ValueError):
            get_verified_claims(
                module=filter_module,
                declaration="class PeopleFilter(",
                after="class PeopleFilterGroupPermission(",
            )
