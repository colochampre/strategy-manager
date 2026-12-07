"""ORM rows for the balance and its ledger (migration ``0057``, paid-plans PP.5a, D20).

Declared here as well as in the migration, by the same names, because the integration
tests build their schema with ``create_all``. The migration remains the schema's source of
truth, and holds what ``create_all`` cannot: the append-only guard on the ledger.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from strategy_manager.identity.infrastructure.models import UserRow  # noqa: F401
from strategy_manager.shared.db import Base


class BillingAccountRow(Base):
    """One user's balance, renewal settings and armed purchase."""

    __tablename__ = "billing_accounts"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", name="pk_billing_accounts"),
        CheckConstraint("balance >= 0", name="ck_billing_accounts_balance"),
        CheckConstraint(
            "renewal_period IN ('MONTH', 'YEAR')", name="ck_billing_accounts_renewal_period"
        ),
        CheckConstraint(
            "renewal_plan IS NULL OR renewal_plan IN ('PRO', 'PREMIUM')",
            name="ck_billing_accounts_renewal_plan",
        ),
        CheckConstraint(
            "(armed_plan IS NULL) = (armed_period IS NULL)",
            name="ck_billing_accounts_armed_together",
        ),
        CheckConstraint(
            "armed_plan IS NULL OR armed_plan IN ('PRO', 'PREMIUM')",
            name="ck_billing_accounts_armed_plan",
        ),
        CheckConstraint(
            "armed_period IS NULL OR armed_period IN ('MONTH', 'YEAR')",
            name="ck_billing_accounts_armed_period",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_billing_accounts_user", ondelete="CASCADE"),
        nullable=False,
    )
    balance: Mapped[Decimal] = mapped_column(Numeric(38, 18), server_default="0", nullable=False)
    auto_renew: Mapped[bool] = mapped_column(Boolean, server_default=false(), nullable=False)
    renewal_period: Mapped[str] = mapped_column(Text, server_default="MONTH", nullable=False)
    renewal_plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    armed_plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    armed_period: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DepositAddressRow(Base):
    """The address derived for one user on one network. Never changed once written.

    The index is BIP32's non-hardened child index below ``0/`` of the network's account
    key; the address is stored so it is read, never derived again (D21)."""

    __tablename__ = "deposit_addresses"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_deposit_addresses"),
        CheckConstraint("network IN ('TRON', 'BSC')", name="ck_deposit_addresses_network"),
        CheckConstraint('"index" >= 0 AND "index" < 2147483648', name="ck_deposit_addresses_index"),
        UniqueConstraint("user_id", "network", name="uq_deposit_addresses_user_network"),
        UniqueConstraint("network", "index", name="uq_deposit_addresses_network_index"),
        UniqueConstraint("network", "address", name="uq_deposit_addresses_network_address"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_deposit_addresses_user"),
        nullable=False,
    )
    network: Mapped[str] = mapped_column(Text, nullable=False)
    index: Mapped[int] = mapped_column(BigInteger, nullable=False)
    address: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DepositScanCursorRow(Base):
    """The last block of a network the deposit scan read (migration ``0059``, D22)."""

    __tablename__ = "deposit_scan_cursors"
    __table_args__ = (
        PrimaryKeyConstraint("network", name="pk_deposit_scan_cursors"),
        CheckConstraint("network IN ('TRON', 'BSC')", name="ck_deposit_scan_cursors_network"),
        CheckConstraint("last_block >= 0", name="ck_deposit_scan_cursors_block"),
    )

    network: Mapped[str] = mapped_column(Text, nullable=False)
    last_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BillingEntryRow(Base):
    """One movement of the balance. Never changed once written."""

    __tablename__ = "billing_entries"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_billing_entries"),
        CheckConstraint(
            "kind IN ('PAYMENT', 'PURCHASE', 'MOVE_UP', 'RENEWAL_NOT_DONE')",
            name="ck_billing_entries_kind",
        ),
        CheckConstraint(
            "(kind = 'PAYMENT' AND amount > 0) OR (kind = 'PURCHASE' AND amount < 0)"
            " OR (kind = 'MOVE_UP' AND amount = 0) OR (kind = 'RENEWAL_NOT_DONE' AND amount = 0)",
            name="ck_billing_entries_amount_sign",
        ),
        CheckConstraint("balance_after >= 0", name="ck_billing_entries_balance_after"),
        CheckConstraint(
            "plan IS NULL OR plan IN ('PRO', 'PREMIUM')", name="ck_billing_entries_plan"
        ),
        CheckConstraint(
            "period IS NULL OR period IN ('MONTH', 'YEAR')", name="ck_billing_entries_period"
        ),
        CheckConstraint(
            "kind = 'PAYMENT' OR (plan IS NOT NULL AND period IS NOT NULL)",
            name="ck_billing_entries_plan_bought",
        ),
        CheckConstraint(
            "(network IS NULL) = (tx_id IS NULL) AND (network IS NULL OR kind = 'PAYMENT')",
            name="ck_billing_entries_payment_tx",
        ),
        CheckConstraint(
            "armed_price IS NULL OR (kind IN ('PAYMENT', 'RENEWAL_NOT_DONE') "
            "AND plan IS NOT NULL AND period IS NOT NULL AND armed_price > 0)",
            name="ck_billing_entries_armed_price",
        ),
        UniqueConstraint("seq", name="uq_billing_entries_seq"),
        UniqueConstraint("network", "tx_id", name="uq_billing_entries_network_tx"),
        Index("ix_billing_entries_user_created_at", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_billing_entries_user"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    balance_after: Mapped[Decimal] = mapped_column(Numeric(38, 18), nullable=False)
    plan: Mapped[str | None] = mapped_column(Text, nullable=True)
    period: Mapped[str | None] = mapped_column(Text, nullable=True)
    armed_price: Mapped[Decimal | None] = mapped_column(Numeric(38, 18), nullable=True)
    plan_until_before: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    plan_until_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    automatic: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), nullable=False)
    network: Mapped[str | None] = mapped_column(Text, nullable=True)
    tx_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
