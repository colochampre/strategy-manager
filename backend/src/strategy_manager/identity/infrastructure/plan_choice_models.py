"""ORM rows for the choice of what stays active when a plan lapses (migration ``0056``,
paid-plans PP.4, D9).

Declared here as well as in the migration, by the same names, because the integration
tests build their schema with ``create_all``. They live apart from ``models`` because the
items reference strategies and subscriptions, whose models import ``models`` themselves.
The migration remains the schema's source of truth.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    PrimaryKeyConstraint,
    UniqueConstraint,
    true,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from strategy_manager.identity.infrastructure.models import UserRow  # noqa: F401
from strategy_manager.shared.db import Base
from strategy_manager.strategies.infrastructure.models import StrategyRow  # noqa: F401
from strategy_manager.subscriptions.infrastructure.models import SubscriptionRow  # noqa: F401


class PlanChoiceRow(Base):
    """One user's choice, made for the plan date ``plan_until``: used only while it equals
    the user's current ``plan_until``."""

    __tablename__ = "plan_choices"
    __table_args__ = (PrimaryKeyConstraint("user_id", name="pk_plan_choices"),)

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", name="fk_plan_choices_user"), nullable=False
    )
    plan_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    chosen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PlanChoiceItemRow(Base):
    """One thing that was active when the choice was saved: exactly one strategy or one
    subscription, kept by the choice or left out of it."""

    __tablename__ = "plan_choice_items"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_plan_choice_items"),
        CheckConstraint(
            "(strategy_id IS NULL) <> (subscription_id IS NULL)",
            name="ck_plan_choice_items_one_target",
        ),
        UniqueConstraint("user_id", "strategy_id", name="uq_plan_choice_items_strategy"),
        UniqueConstraint("user_id", "subscription_id", name="uq_plan_choice_items_subscription"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "plan_choices.user_id", name="fk_plan_choice_items_choice", ondelete="CASCADE"
        ),
        nullable=False,
    )
    strategy_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("strategies.id", name="fk_plan_choice_items_strategy", ondelete="CASCADE"),
        nullable=True,
    )
    subscription_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "subscriptions.id", name="fk_plan_choice_items_subscription", ondelete="CASCADE"
        ),
        nullable=True,
    )
    kept: Mapped[bool] = mapped_column(Boolean, server_default=true(), nullable=False)
