"""``UserVenuePositionReaders``: one user's registry, or nothing (never another user's)."""

from uuid import uuid4

from strategy_manager.reconciliation.infrastructure.user_venue_position_readers import (
    UserVenuePositionReaders,
)
from strategy_manager.reconciliation.infrastructure.venue_position_reader_registry import (
    VenuePositionReaderRegistry,
)


def test_a_user_gets_their_own_registry() -> None:
    mine, theirs = uuid4(), uuid4()
    mine_registry = VenuePositionReaderRegistry([])
    theirs_registry = VenuePositionReaderRegistry([])
    readers = UserVenuePositionReaders({mine: mine_registry, theirs: theirs_registry})

    assert readers.for_user(mine) is mine_registry
    assert readers.for_user(theirs) is theirs_registry


def test_a_user_with_no_registry_gets_none_and_never_anothers() -> None:
    readers = UserVenuePositionReaders({uuid4(): VenuePositionReaderRegistry([])})

    assert readers.for_user(uuid4()) is None
