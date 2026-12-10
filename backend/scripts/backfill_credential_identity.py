"""Gives the keys stored before account uniqueness what the rule compares.

Account uniqueness (S2) refuses a key when another user holds an active key for
the same exchange account, comparing a fingerprint of the API key and, on Bybit,
the account's own id. A key sealed before that rule carries neither, so the rule
would not hold against it (S3, D4). This script fills them in.

For every ACTIVE credential missing a fingerprint, or, on Bybit, missing the
account id, it opens the key from the vault with the master key (as the probes
do), computes the fingerprint, and on Bybit reads the account id from the same
read-only ``GET /v5/user/query-api`` the save path uses. A column that is already
filled is never overwritten.

**It previews by default and only writes with ``--confirm``.** A preview still
opens each key and asks Bybit (read-only), because that is how it knows whether a
row would collide; it writes nothing.

**A row that would collide with another user's active key is skipped**, in both
modes, and counted: two users who saved one key before the rule cannot both hold
it, and which of them keeps it is the owner's decision, not this script's. A Bybit
account id that cannot be read still gets its fingerprint; the id is retried by
the next run.

**It prints counts per exchange and nothing else.** Never an id, a key, a
fingerprint, an account id, an e-mail or a last-4.

Usage — run it yourself, on the server:
    cd backend
    uv run python scripts/backfill_credential_identity.py             # preview
    uv run python scripts/backfill_credential_identity.py --confirm   # writes

It needs ``MASTER_ENCRYPTION_KEY`` and ``CREDENTIAL_FINGERPRINT_KEY`` in the
environment, the same ones the API and the worker run with.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from strategy_manager.accounts.domain.errors import KeyRejected, VenueUnreachable
from strategy_manager.accounts.domain.exchange_credential import ExchangeCredential
from strategy_manager.accounts.infrastructure.credential_vault import (
    SqlAlchemyCredentialVault,
    refuses_exchange_account,
)
from strategy_manager.accounts.infrastructure.key_inspectors.bybit import BybitKeyInspector
from strategy_manager.accounts.infrastructure.models import ExchangeCredentialRow
from strategy_manager.shared.config import get_settings
from strategy_manager.shared.db import engine, session_factory
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.infrastructure.bybit import EXCHANGE as BYBIT
from strategy_manager.shared.infrastructure.clock import SystemClock
from strategy_manager.shared.infrastructure.crypto import (
    DecryptionFailed,
    EnvelopeCipher,
    KeyFingerprinter,
)

AccountIdReader = Callable[[ExchangeCredential], Awaitable[str | None]]
"""Reads the venue's account id for a key; ``None`` when the venue names none. Raises
``KeyRejected`` or ``VenueUnreachable`` when it cannot be asked."""


@dataclass
class ExchangeReport:
    """Counts for one exchange. ``would_write`` is what a preview found it would
    write; ``written`` is what ``--confirm`` wrote."""

    pending: int = 0
    would_write: int = 0
    written: int = 0
    collisions: int = 0
    account_id_unavailable: int = 0
    unopenable: int = 0


@dataclass
class Report:
    confirmed: bool
    by_exchange: dict[str, ExchangeReport] = field(default_factory=dict)

    def of(self, exchange: str) -> ExchangeReport:
        return self.by_exchange.setdefault(exchange, ExchangeReport())


async def run(
    *,
    confirm: bool,
    sessions: async_sessionmaker[AsyncSession],
    cipher: EnvelopeCipher,
    fingerprinter: KeyFingerprinter,
    read_account_id: AccountIdReader,
) -> Report:
    """Backfills every active credential that lacks what the rule compares. With
    ``confirm`` false nothing is written."""
    report = Report(confirmed=confirm)
    async with sessions() as session:
        vault = SqlAlchemyCredentialVault(session, cipher, SystemClock())
        pending = (
            await session.execute(
                select(ExchangeCredentialRow.id, ExchangeCredentialRow.user_id)
                .where(
                    ExchangeCredentialRow.is_active.is_(True),
                    or_(
                        ExchangeCredentialRow.api_key_fingerprint.is_(None),
                        (ExchangeCredentialRow.exchange == BYBIT)
                        & ExchangeCredentialRow.exchange_account_id.is_(None),
                    ),
                )
                .order_by(ExchangeCredentialRow.exchange, ExchangeCredentialRow.created_at)
            )
        ).all()

        for row_id, user_id in pending:
            row = await session.get(ExchangeCredentialRow, row_id)
            assert row is not None
            counts = report.of(row.exchange)
            counts.pending += 1
            try:
                credential = await vault.load(user_id, row.exchange)
            except DecryptionFailed:
                counts.unopenable += 1
                continue

            fingerprint = row.api_key_fingerprint or fingerprinter.fingerprint(credential.api_key)
            account_id = row.exchange_account_id
            if account_id is None and row.exchange == BYBIT:
                try:
                    account_id = await read_account_id(credential)
                except (KeyRejected, VenueUnreachable):
                    account_id = None
                if account_id is None:
                    counts.account_id_unavailable += 1

            if fingerprint == row.api_key_fingerprint and account_id == row.exchange_account_id:
                continue  # nothing new to write for this row
            if await _would_collide(session, row, fingerprint, account_id):
                counts.collisions += 1
                continue
            if not confirm:
                counts.would_write += 1
                continue
            if await _write(session, row_id, fingerprint, account_id):
                counts.written += 1
            else:
                counts.collisions += 1
        if confirm:
            await session.commit()
    return report


async def _would_collide(
    session: AsyncSession, row: ExchangeCredentialRow, fingerprint: str, account_id: str | None
) -> bool:
    """Whether another ACTIVE key on the exchange already holds this fingerprint or
    account id: what the unique indexes would refuse."""
    same_account = ExchangeCredentialRow.api_key_fingerprint == fingerprint
    if account_id is not None:
        same_account = same_account | (ExchangeCredentialRow.exchange_account_id == account_id)
    other = await session.execute(
        select(ExchangeCredentialRow.id)
        .where(
            ExchangeCredentialRow.is_active.is_(True),
            ExchangeCredentialRow.exchange == row.exchange,
            ExchangeCredentialRow.id != row.id,
            same_account,
        )
        .limit(1)
    )
    return other.first() is not None


async def _write(
    session: AsyncSession, row_id: object, fingerprint: str, account_id: str | None
) -> bool:
    """Writes the two columns in a SAVEPOINT, so a race with a save that took the
    value first undoes only this row. ``False`` when the database refused it.
    ``updated_at`` is left alone: the key itself did not change."""
    values: dict[str, str] = {"api_key_fingerprint": fingerprint}
    if account_id is not None:
        values["exchange_account_id"] = account_id
    try:
        async with session.begin_nested():
            await session.execute(
                update(ExchangeCredentialRow)
                .where(ExchangeCredentialRow.id == row_id)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
    except IntegrityError as error:
        if refuses_exchange_account(error):
            return False
        raise
    return True


def exit_code(report: Report) -> int:
    """1 when a key could not be opened: the owner has something to look at."""
    return 1 if any(counts.unopenable for counts in report.by_exchange.values()) else 0


def print_report(report: Report) -> None:
    """Counts per exchange, and nothing that names a user, a key or an account."""
    if not report.by_exchange:
        print("Nothing to do: every active key already carries its identity.")
    for exchange, counts in sorted(report.by_exchange.items()):
        wrote = (
            f"written={counts.written}" if report.confirmed else f"would_write={counts.would_write}"
        )
        print(
            f"{exchange}: pending={counts.pending} {wrote} collisions={counts.collisions} "
            f"account_id_unavailable={counts.account_id_unavailable} "
            f"unopenable={counts.unopenable}"
        )
    if not report.confirmed:
        print("\nPREVIEW ONLY. Nothing was written.\n  Re-run with --confirm to write it.")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="actually write the fingerprints and account ids. Without it this only previews.",
    )
    args = parser.parse_args()

    settings = get_settings()
    try:
        cipher = EnvelopeCipher.from_base64(settings.master_encryption_key)
        fingerprinter = KeyFingerprinter.from_base64(settings.credential_fingerprint_key)
    except InvariantViolation as exc:
        print(f"REFUSING: {exc}", file=sys.stderr)
        return 1

    inspector = BybitKeyInspector.from_settings(settings, SystemClock())

    async def read_account_id(credential: ExchangeCredential) -> str | None:
        return (await inspector.inspect(credential)).account_id

    try:
        report = await run(
            confirm=args.confirm,
            sessions=session_factory,
            cipher=cipher,
            fingerprinter=fingerprinter,
            read_account_id=read_account_id,
        )
    finally:
        await engine.dispose()
    print_report(report)
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
