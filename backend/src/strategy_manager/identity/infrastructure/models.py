"""ORM row for ``users`` (migration ``0029``; multi-user design AD1).

The constraints are declared here as well as in the migration, by the same
names, because the integration tests build their schema with ``create_all`` and
``SqlAlchemyUserRepository`` relies on the e-mail's unique index for its
``ON CONFLICT``. The migration remains the schema's source of truth.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from strategy_manager.shared.db import Base

PLAN_CHECK = "plan IN ('FREE', 'PRO', 'PREMIUM')"
# Free has no end date; any other plan has one.
PLAN_UNTIL_CHECK = "(plan = 'FREE') = (plan_until IS NULL)"


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="ux_users_email"),
        CheckConstraint(
            "email = lower(email) AND email !~ '[[:space:]]'", name="ck_users_email_normalized"
        ),
        CheckConstraint("mode IN ('LIVE', 'SIMULATION')", name="ck_users_mode"),
        CheckConstraint(
            "display_name = btrim(display_name) AND char_length(display_name) BETWEEN 3 AND 30 "
            "AND position('@' in display_name) = 0",
            name="ck_users_display_name_shape",
        ),
        Index("ux_users_display_name_lower", text("lower(display_name)"), unique=True),
        Index("ux_users_cuit", "cuit", unique=True),
        CheckConstraint(
            "deleted_at IS NULL OR (display_name IS NULL "
            "AND email = 'deleted-' || id::text || '@invalid' "
            "AND first_name IS NULL AND last_name IS NULL AND cuit IS NULL)",
            name="ck_users_deleted_names_nobody",
        ),
        CheckConstraint(
            "(first_name IS NOT NULL AND last_name IS NOT NULL AND cuit IS NOT NULL "
            "AND country IS NOT NULL AND adult_declared_at IS NOT NULL "
            "AND truthful_declared_at IS NOT NULL) OR (first_name IS NULL AND last_name IS NULL "
            "AND cuit IS NULL AND country IS NULL AND adult_declared_at IS NULL "
            "AND truthful_declared_at IS NULL)",
            name="ck_users_profile_whole",
        ),
        CheckConstraint("cuit ~ '^[0-9]{11}$'", name="ck_users_cuit_shape"),
        CheckConstraint("country = 'AR'", name="ck_users_country_served"),
        CheckConstraint(PLAN_CHECK, name="ck_users_plan"),
        CheckConstraint(PLAN_UNTIL_CHECK, name="ck_users_plan_until"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    email: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Added by migration 0035. A new user starts in simulation (decision 6).
    mode: Mapped[str] = mapped_column(Text, nullable=False, server_default="SIMULATION")
    # Added by migration 0036. None until the user chooses one (decision 27).
    display_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Added by migration 0045. Set when the user deleted their account, which
    # anonymises the row instead of removing it (account-deletion S3).
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Added by migration 0046: the identity given at sign-up (public-site LS3),
    # whole or absent, and erased with the account until LQ6 says otherwise.
    first_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    cuit: Mapped[str | None] = mapped_column(Text, nullable=True)
    country: Mapped[str | None] = mapped_column(Text, nullable=True)
    adult_declared_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    truthful_declared_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Added by migration 0047: when the admin suspended the account (public-site
    # LS9). The date alone; None while the account is not suspended.
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Added by migration 0053 (paid-plans PP.3a): the plan, and the date a plan other
    # than Free runs until. Free has no date.
    plan: Mapped[str] = mapped_column(Text, nullable=False, server_default="FREE")
    plan_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PlanAssignmentRow(Base):
    """One plan the admin assigned by hand (migration 0053, paid-plans D6): to whom,
    which plan, until when, by whom and when. A move back to Free has no date."""

    __tablename__ = "plan_assignments"
    __table_args__ = (
        CheckConstraint(PLAN_CHECK, name="ck_plan_assignments_plan"),
        CheckConstraint(PLAN_UNTIL_CHECK, name="ck_plan_assignments_plan_until"),
        Index("ix_plan_assignments_user_assigned_at", "user_id", "assigned_at"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_plan_assignments_user"),
        nullable=False,
    )
    plan: Mapped[str] = mapped_column(Text, nullable=False)
    plan_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assigned_by: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_plan_assignments_assigned_by"),
        nullable=False,
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UserSeatRow(Base):
    """What the last seat survey stored of one user (migration 0055, paid-plans D8):
    whether they hold an Access seat, the sign-in Cloudflare reported, and for a seat
    lost, when and why. A date and a reason come together; a held seat has neither."""

    __tablename__ = "user_seats"
    __table_args__ = (
        PrimaryKeyConstraint("user_id", name="pk_user_seats"),
        CheckConstraint("lost_reason IN ('MARGIN', 'EXPIRED')", name="ck_user_seats_lost_reason"),
        CheckConstraint(
            "(lost_at IS NULL) = (lost_reason IS NULL)", name="ck_user_seats_lost_whole"
        ),
        CheckConstraint("NOT held OR lost_at IS NULL", name="ck_user_seats_held_has_no_loss"),
    )

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", name="fk_user_seats_user"), nullable=False
    )
    held: Mapped[bool] = mapped_column(Boolean, nullable=False)
    last_sign_in: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lost_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lost_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SeatSurveyRow(Base):
    """The seat survey as a whole, one row (migration 0055): when it was observed and
    how many seats Cloudflare reported held."""

    __tablename__ = "seat_surveys"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_seat_surveys"),
        CheckConstraint("id = 1", name="ck_seat_surveys_single_row"),
        CheckConstraint("held >= 0", name="ck_seat_surveys_held"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    held: Mapped[int] = mapped_column(Integer, nullable=False)


class LegalAcceptanceRow(Base):
    """One acceptance of the terms and the privacy policy (migration 0046, LS3).

    Append-only: the migration's triggers refuse UPDATE, DELETE and TRUNCATE. The
    ORM-built test schema has no trigger, so ``tests/migrations`` proves that rule.
    """

    __tablename__ = "legal_acceptances"
    __table_args__ = (Index("ix_legal_acceptances_user_accepted", "user_id", "accepted_at"),)

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", name="fk_legal_acceptances_user"),
        nullable=False,
    )
    terms_version: Mapped[str] = mapped_column(Text, nullable=False)
    privacy_version: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
