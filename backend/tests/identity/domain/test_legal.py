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


def test_the_privacy_version_names_the_key_fingerprint_and_the_exchange_account() -> None:
    """Account uniqueness AU.2: the policy now says a key's fingerprint and, on Bybit, the
    id of the account the key belongs to are kept so one exchange account is linked to one
    user, so every user accepts it again. (draft-15 named the payments on public networks,
    who reads those networks, and the balance's movements; draft-14 each automatic renewal
    not done; draft-11 the access seat survey; draft-10 the plan and its record.)"""
    assert CURRENT_VERSIONS.privacy == "2026-12-09-draft-16"


def test_the_terms_version_says_one_account_per_person_and_one_user_per_exchange_account() -> (
    None
):
    """Account uniqueness AU.2: the terms now say a person holds one account and an
    exchange account is linked to one user only, so every user accepts them again.
    (draft-2 set out the plans and payments.)"""
    assert CURRENT_VERSIONS.terms == "2026-12-09-draft-3"
