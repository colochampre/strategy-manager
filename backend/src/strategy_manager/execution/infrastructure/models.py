"""SQLAlchemy ORM model owned by ``execution``. Mirrors the
``execution_attempts`` table created by migration ``0005_ledger_execution``
and reshaped by ``0011_execution_attempt_quote_amount``,
``0012_closing_execution_attempts``, ``0021_execution_attempts_live_close``
and ``0025_signal_outcomes``.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from strategy_manager.shared.db import Base
from strategy_manager.signals.infrastructure.models import SignalDeliveryRow  # noqa: F401


class ExecutionAttemptRow(Base):
    """Mirrors the ``execution_attempts`` table created by migration
    ``0005`` and reshaped by ``0011``, ``0012`` and ``0021``."""

    __tablename__ = "execution_attempts"
    __table_args__ = (
        # Migration 0021: ``closes_allocation_id`` is no longer UNIQUE
        # system-wide -- a FAILED or FILLED closing attempt must not block
        # a later one on the same allocation (spec: trade-execution §
        # Retryable Close, Single In-Flight Attempt). At most one LIVE
        # (SUBMITTED) close may still exist per allocation, which this
        # partial index enforces the same way the column-level ``unique``
        # used to enforce it unconditionally.
        Index(
            "ux_execution_attempts_live_close",
            "closes_allocation_id",
            unique=True,
            postgresql_where=text(
                "closes_allocation_id IS NOT NULL AND status = 'SUBMITTED'"
            ),
        ),
        # The dropped unconditional UNIQUE was this column's only index --
        # ``latest_close_for`` and ``submitted_closing_allocations`` both
        # filter on it, so a plain index replaces the lookup the UNIQUE
        # used to provide as a side effect.
        Index("ix_execution_attempts_closes_allocation", "closes_allocation_id"),
        CheckConstraint(
            "cause IN ('SIGNAL', 'STOP', 'SAFETY_CLOSE', 'MANUAL', 'RECONCILED')",
            name="ck_execution_attempts_cause",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    # Exactly one of these is set, enforced by ``ck_execution_attempts_one_origin``
    # (migration ``0012``). ``reservation_id`` stays UNCONDITIONALLY UNIQUE:
    # one opening order per reservation, full stop. ``closes_allocation_id``
    # is no longer column-level ``unique`` (migration ``0021`` relaxed it to
    # a partial index over LIVE closes only -- see ``__table_args__``),
    # because a closing order's own idempotency rule now has an exception a
    # reservation's never needs: a FAILED or FILLED close must not block a
    # later one on the same allocation. PostgreSQL allows many NULLs in a
    # UNIQUE column, so nullability costs neither guarantee.
    # Migration ``0030``: the attempt's owner, the user of the reservation it
    # spends or unwinds (multi-user design AD2). Not part of the composite
    # pool FK: an attempt names no pool by id.
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_execution_attempts_user"),
        nullable=False,
        index=True,
    )
    reservation_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("reservations.id"), nullable=True, unique=True
    )
    closes_allocation_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("reservations.id"), nullable=True
    )
    # ``0025_signal_outcomes`` (decision 25). ``NULL`` for every attempt
    # written before PR 5c, which is the first to populate it: an opening
    # attempt already reaches ``signal_id`` through its reservation
    # (``reservation.signal_id``), but a closing attempt has no such route,
    # so this column threads it in directly (design.md § C).
    signal_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("signals.id"), nullable=True
    )
    # Migration ``0032``: the delivery this attempt serves, backfilled from its
    # signal or its reservation. Nothing writes it until C.8.
    delivery_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("signal_deliveries.id", name="fk_execution_attempts_delivery"),
        nullable=True,
    )
    exchange: Mapped[str] = mapped_column(Text, nullable=False)
    venue: Mapped[str] = mapped_column(Text, nullable=False)
    settlement_currency: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)
    side: Mapped[str] = mapped_column(Text, nullable=False)
    # Exactly one of these is set, enforced by the CHECK constraint
    # ``ck_execution_attempts_one_size`` (migration ``0011``): ``quantity``
    # is a sell's base size, ``quote_amount`` a buy's quote amount. Whichever
    # is populated is the number that actually went on the wire.
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    quote_amount: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)

    # ``ck_execution_attempts_leverage_positive`` (migration ``0015``):
    # set for a futures order, NULL for a spot one.
    leverage: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    # ``ck_execution_attempts_origin`` (migration ``0022``): ``SYSTEM`` for
    # every attempt this system submitted itself, ``VENUE`` for a booked
    # close the venue reported and ``ApproveBooking`` matched and approved.
    # The DB default backfills every pre-0022 row as ``SYSTEM`` and stays --
    # the ORM ``Mapped`` type carries no default of its own on purpose, so
    # every constructor names it (design.md § 2).
    origin: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'SYSTEM'"))
    # Migration ``0043``: what asked for the attempt (SIGNAL, STOP, SAFETY_CLOSE, MANUAL,
    # and, since ``0050``, RECONCILED).
    # The DB default only lets an older raw INSERT land; every writer names it.
    cause: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'SIGNAL'"))
    client_order_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    exchange_order_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProtectiveStopRow(Base):
    """Mirrors the ``protective_stops`` table created by migration ``0041``
    (subscriber-safety SS.5): one row per opening attempt, written with the attempt and
    before the order is sent."""

    __tablename__ = "protective_stops"
    __table_args__ = (
        UniqueConstraint("execution_attempt_id", name="uq_protective_stops_attempt"),
        UniqueConstraint("client_stop_id", name="uq_protective_stops_client_stop_id"),
        CheckConstraint(
            "status IN ('PENDING', 'RESTING', 'FIRED', 'FAILED', 'GONE', 'VOID', 'SIMULATED')",
            name="ck_protective_stops_status",
        ),
        CheckConstraint(
            "position_side IN ('LONG', 'SHORT')", name="ck_protective_stops_position_side"
        ),
        CheckConstraint(
            "stop_loss_pct BETWEEN 1 AND 50", name="ck_protective_stops_stop_loss_pct_range"
        ),
        CheckConstraint(
            "trigger_price IS NULL OR trigger_price > 0",
            name="ck_protective_stops_trigger_price_positive",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_protective_stops_user"),
        nullable=False,
        index=True,
    )
    execution_attempt_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("execution_attempts.id", name="fk_protective_stops_attempt"),
        nullable=False,
    )
    # The reservation that funded the opening: the id its fills carry in the ledger.
    allocation_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("reservations.id", name="fk_protective_stops_allocation"),
        nullable=False,
        index=True,
    )
    exchange: Mapped[str] = mapped_column(Text, nullable=False)
    venue: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)
    position_side: Mapped[str] = mapped_column(Text, nullable=False)
    stop_loss_pct: Mapped[Decimal] = mapped_column(Numeric(4, 2), nullable=False)
    trigger_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    venue_stop_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Binance's ``clientAlgoId``, recorded before the stop is sent (migration 0042, SS.6).
    client_stop_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
