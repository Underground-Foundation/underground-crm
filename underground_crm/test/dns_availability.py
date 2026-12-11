"""
Some tests check email addresses and domain names against real DNS records, which a machine
without network access (such as a sandbox) cannot look up. Without DNS, every lookup fails: the
tests that expect a lookup to succeed then fail for the wrong reason, and the tests that expect
it to fail pass for the wrong reason. Both kinds are skipped instead.
"""

import functools
import unittest

import dns.exception
import dns.resolver

# The tests' deliverable addresses are at this domain, so it is the one that must resolve.
DELIVERABLE_DOMAIN = "fusionparty.org.au"


@functools.cache
def is_dns_available() -> bool:
    try:
        dns.resolver.resolve(DELIVERABLE_DOMAIN, "MX")
    except dns.exception.DNSException:
        return False
    return True


def skip_without_dns(test):
    return unittest.skipUnless(
        is_dns_available(),
        f"DNS is unavailable: the MX record of {DELIVERABLE_DOMAIN} cannot be looked up.",
    )(test)
