"""``GET /api/openings/pools/{exchange}/{venue}/{ccy}``: the openings the signed-in user's
subscriptions in one pool did and did not make (skipped-openings SO.2, owner approval L6).

Behind the same sign-in as the performance routes. The pool must be the caller's, found
the way ``pool_performance`` finds it: another user's pool on the same market, or one
that does not exist, is the same 404, so its existence is not disclosed.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from strategy_manager.identity.domain.user import User
from strategy_manager.identity.infrastructure.dependencies import current_user
from strategy_manager.performance.infrastructure.pool_lookup import SqlAlchemyPoolLookup
from strategy_manager.shared.db import get_session
from strategy_manager.signals.application.read_skipped_openings import (
    OpeningCounts,
    ReadSkippedOpenings,
)
from strategy_manager.signals.infrastructure.decided_openings_source import (
    SqlAlchemyDecidedOpenings,
)

router = APIRouter(
    prefix="/openings",
    tags=["openings"],
    dependencies=[Depends(current_user)],
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class OpeningCountsBody(BaseModel):
    """``total`` counts the decided openings; ``skipped`` is the refused ones, which
    ``capital``, ``below_minimum``, ``overlap`` and ``other`` split."""

    total: int
    skipped: int
    capital: int
    below_minimum: int
    overlap: int
    other: int

    @classmethod
    def of(cls, counts: OpeningCounts) -> "OpeningCountsBody":
        return cls(
            total=counts.total,
            skipped=counts.skipped,
            capital=counts.capital,
            below_minimum=counts.below_minimum,
            overlap=counts.overlap,
            other=counts.other,
        )


@router.get("/pools/{exchange}/{venue}/{ccy}", response_model=OpeningCountsBody)
async def pool_openings(
    exchange: str,
    venue: str,
    ccy: str,
    session: SessionDep,
    user: Annotated[User, Depends(current_user)],
) -> OpeningCountsBody:
    pool = await SqlAlchemyPoolLookup(session).find(user.id, exchange, venue, ccy)
    if pool is None:
        raise HTTPException(status_code=404, detail="no such pool")
    counts = await ReadSkippedOpenings(SqlAlchemyDecidedOpenings(session)).read(user.id, pool)
    return OpeningCountsBody.of(counts)
