"""The reconciled close (manual-trading MT.5a) is only real if the composition root builds it,
hands it the pool lock and a PER-USER venue reader, and tells the admin's readers about its
grace. Structural, in the style of ``test_booking_prepare_wiring.py``: a ``ReconciledClose``
nobody builds would look identical to a deployment with nothing to close, and nothing would say
so.
"""

import inspect

from annotated_types import Gt

from strategy_manager import main
from strategy_manager.shared.config import Settings


def _prepare_booking_body() -> str:
    source = inspect.getsource(main.build_worker_runner)
    body = source[source.index("async def handle_reconciliation_prepare_booking") :]
    return body[: body.index("async def handle_jobs_purge")]


def test_the_prepare_booking_job_builds_the_reconciled_close_with_the_real_adapters() -> None:
    body = _prepare_booking_body()

    assert "reconciled_close=ReconciledClose(" in body
    assert "locks=PoolLockAdapter(session)" in body
    assert "venue_positions=UserVenuePositionReaders(position_registries)" in body
    assert "PublicReconciledClosePrices.from_settings(settings)" in body
    assert "SqlAlchemyBookingWriter(session)" in body
    assert (
        "grace_seconds=settings.reconciliation_reconciled_close_grace_seconds" in body
    )
    assert "dry_run=settings.dry_run" in body


def test_the_position_readers_are_built_per_user_with_their_own_key_and_never_under_dry_run() -> (
    None
):
    body = _prepare_booking_body()

    assert "position_registries[user_id] = VenuePositionReaderRegistry(" in body
    assert "_user_position_readers(" in body
    assert "if not settings.dry_run:" in body


def test_every_reader_of_who_must_act_knows_the_grace() -> None:
    from strategy_manager.notifications.infrastructure import sources
    from strategy_manager.reconciliation.infrastructure import router

    assert "reconciled_close_grace_seconds=(" in inspect.getsource(main.build_worker_runner)
    assert "reconciled_close_grace_seconds" in inspect.getsource(router)
    assert "reconciled_close_grace_seconds" in inspect.getsource(sources)


def test_the_grace_defaults_to_an_hour_and_refuses_zero() -> None:
    """Read from the field's own declaration: no ``Settings`` is built (it would read the
    developer's ``.env``) and none is changed."""
    field = Settings.model_fields["reconciliation_reconciled_close_grace_seconds"]

    assert field.default == 3600
    assert any(isinstance(meta, Gt) and meta.gt == 0 for meta in field.metadata)
