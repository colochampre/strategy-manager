"""Whether a user may go on: a profile given, and the versions in force accepted
(openspec/changes/public-site, LS2, LS4, LS6)."""

from strategy_manager.identity.domain.legal import (
    CURRENT_VERSIONS,
    LegalVersions,
    ProfileStatus,
    profile_status,
)
from strategy_manager.identity.domain.profile import Profile

PROFILE = Profile(first_name="Ana", last_name="Pérez", cuit="20123456786", country="AR")


def test_a_profile_and_the_versions_in_force_are_complete() -> None:
    assert profile_status(PROFILE, CURRENT_VERSIONS) is ProfileStatus.COMPLETE


def test_no_profile_is_missing_whatever_was_accepted() -> None:
    assert profile_status(None, CURRENT_VERSIONS) is ProfileStatus.MISSING
    assert profile_status(None, None) is ProfileStatus.MISSING


def test_a_profile_with_no_acceptance_is_outdated() -> None:
    assert profile_status(PROFILE, None) is ProfileStatus.ACCEPTANCE_OUTDATED


def test_a_change_of_either_version_asks_again() -> None:
    older_terms = LegalVersions(terms="older", privacy=CURRENT_VERSIONS.privacy)
    older_privacy = LegalVersions(terms=CURRENT_VERSIONS.terms, privacy="older")

    assert profile_status(PROFILE, older_terms) is ProfileStatus.ACCEPTANCE_OUTDATED
    assert profile_status(PROFILE, older_privacy) is ProfileStatus.ACCEPTANCE_OUTDATED


def test_the_versions_in_force_are_named() -> None:
    assert CURRENT_VERSIONS.terms
    assert CURRENT_VERSIONS.privacy


def test_the_privacy_version_names_the_payments_on_public_networks() -> None:
    """Paid plans PP.6: the policy now says payments are public on their networks, names
    who reads those networks, and keeps the balance's movements, so every user accepts it
    again. (draft-14 named each automatic renewal not done among the balance's movements;
    draft-11 the access seat survey; draft-10 the plan and its record.)"""
    assert CURRENT_VERSIONS.privacy == "2026-12-09-draft-15"


def test_the_terms_version_sets_out_the_plans_and_payments() -> None:
    """Paid plans PP.6: the terms replace "the service is free today" with the plans, the
    payment in USDT, the balance that is not refunded, and what deleting an account or
    closing the service does to it, so every user accepts them again."""
    assert CURRENT_VERSIONS.terms == "2026-12-09-draft-2"
