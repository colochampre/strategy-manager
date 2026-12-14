"""``OkxFuturesExchangeAdapter``: the live ``ExchangePort`` for USDT-margined perpetuals on
OKX.

It is Bybit's shape, because on OKX too the stop rides on the opening order
(``attachAlgoOrds``): a position never exists without it, and nothing is placed after the
fill. Everything below that is not venue-specific is inherited from the Bybit adapter's
reasoning and is not repeated at length.

**Only failures the venue demonstrably decided become ``ExchangeError``.** A refusal
carrying a business code means OKX saw the order and said no (``50123``: the key does not
trade that coin, D3), so ``PlaceOrder`` may release the reservation. A server error, a
timeout, a rate limit, a timestamp-window rejection or a transport failure means we do not
know, and a request that timed out may well have opened a leveraged position. Those
propagate as ``OkxApiError``, the job retries, and the settle job resolves the truth by
client order id.

**Sizes stay in the base coin everywhere but at the venue (D1).** ``FuturesMarketOrder``,
the ledger and every ``Fill`` carry base units, as on Bybit and Binance. OKX counts
CONTRACTS (``ctVal`` of the base coin each: STX 10, SOL 1, BTC 0.01), so the conversion
happens here through the instrument: ``contracts_for`` on the way out (floored to the lot),
``base_for`` on the way back. The order built carries ``base_for(contracts)``, the exact
base amount of whole contracts, so the number committed to ``PlaceOrder``'s transaction is
what the venue will fill, and a close sized from the ledger is whole contracts again.

**The account's modes are read, never switched.** Futures mode (``acctLv`` ``2``) and
one-way positions (``posMode`` ``net_mode``) are account-wide, as Bybit's margin mode is:
switching either would change every position the user holds. Anything else refuses the
opening, and a hedged account is refused because ``reduceOnly`` only works one-way, so a
close could open a fresh position on the other side. Margin, on the other hand, is
per order (``tdMode`` isolated) and the leverage is per instrument and is set, then read
back (decision 38).

**Two id spellings (D2).** This system keeps the attempt's dashed UUID; OKX takes up to 32
alphanumerics and refuses the dashed 36 with ``51000``. The adapter sends the UUID's 32 hex
digits and maps back on the answer.

**The stop is found again from the opening's id alone.** Its ``attachAlgoClOrdId`` is the
opening's 32 hex digits XOR a fixed mask (``_STOP_ID_MASK``): deterministic, so a retry or a
stop watcher that has only the opening's id derives the same one, injective, so two
openings never share a stop id, and never equal to the opening's own id, since the mask is
not zero. It stays 32 hex digits, which the trade client requires of every id it sends.

**A missing order is ``OrderNotFound``, and the caller decides what that means.** OKX's
lookup lags its own write on other venues (Binance, 2026-11-14); ``SettleExecution`` holds
the grace period, this adapter only reports what OKX answered.
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from strategy_manager.execution.application.ports import (
    CloseOrderSpec,
    ExchangeError,
    LeverageConflict,
    LeverageNotApplied,
    MarginNotIsolated,
    OpenOrderSpec,
    OrderNotFound,
    OrderNotPlaceable,
    PlacedOrder,
    PositionAlreadyFlat,
    RestingStop,
    StopFired,
    StopNotResting,
    StopReading,
    StopRests,
)
from strategy_manager.execution.domain.fill import Fill
from strategy_manager.execution.domain.futures_order import (
    FuturesMarketOrder,
    close_futures_order,
    futures_position_size,
    protective_stop_price,
)
from strategy_manager.execution.domain.market_symbol import (
    base_currency_of,
    strip_contract_marker,
)
from strategy_manager.execution.domain.placeable import PlaceableOrder
from strategy_manager.execution.domain.protective_stop import ProtectiveStop
from strategy_manager.execution.infrastructure.no_after_fill_stop import NoAfterFillStop
from strategy_manager.shared.domain.errors import InvariantViolation
from strategy_manager.shared.domain.money import Exchange, Venue
from strategy_manager.shared.infrastructure.okx.errors import OkxApiError, OkxRuleRefusal
from strategy_manager.shared.infrastructure.okx.instrument import OkxInstrument
from strategy_manager.shared.infrastructure.okx.trade_client import (
    OkxAlgoOrder,
    OkxFill,
    OkxPosition,
    OkxTradeClient,
)

logger = logging.getLogger(__name__)

_EPOCH = datetime.fromtimestamp(0, UTC)

# The only account state an opening runs under: futures mode, one-way positions.
FUTURES_ACCOUNT_LEVEL = "2"
ONE_WAY_POSITION_MODE = "net_mode"

SETTLEMENT_CURRENCY = "USDT"

# The stop's id is the opening's 128-bit id XOR this constant. Any nonzero 128-bit value
# keeps the two ids apart; this one is arbitrary and must never change, because a stop
# placed under the old mask could no longer be found by the new one.
_STOP_ID_MASK = 0x5709C0DE5709C0DE5709C0DE5709C0DE

# Venue codes that leave an order's fate unknown: the service is unavailable, timed out,
# busy or throttling, the request's timestamp is outside the window, or an order "timed
# out, please try again" (51149). Nothing here says OKX refused anything.
AMBIGUOUS_CODES = frozenset(
    {"50001", "50004", "50011", "50013", "50026", "50102", "50112", "51149"}
)

# HTTP statuses that mean the venue answered, but not with a decision about this order.
AMBIGUOUS_STATUSES = frozenset({408, 429})

# The refusal of a reduce-only order whose position is zero ("you don't have any positions
# in this contract that can be closed"). *Assumption*, taken from OKX's reference and not
# seen live: the stop firing under a close in flight has not happened on OKX yet.
_POSITION_ALREADY_FLAT_CODE = "51169"

# The states of a conditional order that read as ended without firing. ``live`` rests and
# ``effective`` fired; every other state is one the adapter cannot answer for.
_LIVE = "live"
_FIRED = "effective"
_ENDED_UNFIRED = frozenset({"canceled", "order_failed"})


class OkxFuturesExchangeAdapter(NoAfterFillStop):
    """Implements ``execution.application.ports.ExchangePort`` against OKX USDT-margined
    linear perpetuals."""

    is_live = True

    exchange = Exchange.OKX.value

    # USDT-M only: one trading account backs every product in futures mode, so OKX has one
    # USDT pool (CLAUDE.md rule 5), and the instrument refuses anything not USDT-settled.
    venues = frozenset({Venue.USDT_M.value})

    def __init__(self, client: OkxTradeClient) -> None:
        self._client = client

    async def build_open_order(self, spec: OpenOrderSpec) -> PlaceableOrder:
        """Sizes a position from reserved margin at the subscription's leverage, then makes
        the venue hold it.

        Every read comes first and every write last: the account's modes, the instrument's
        rules, the mark price and the held position are read, the size is floored to whole
        contracts and checked against the instrument's limits at that size, the stop's
        level is worked out, and only then is the leverage written and read back. An
        opening that cannot be placed therefore changes nothing on the account.

        The price is the venue's mark price, never the alert's (``spec.price``, decision
        35): an author who posted a tenth of the market would otherwise open every live
        subscriber at ten times the margin granted.
        """
        inst_id = venue_symbol(spec.symbol)
        await self._require_futures_one_way_account()
        instrument = await self._instrument_or_refuse(inst_id)
        price = await self._client.mark_price(inst_id)
        position = await self._client.position(inst_id)
        leverage = Decimal(spec.leverage.value)

        raw = futures_position_size(granted=spec.granted, leverage=leverage, price=price)
        contracts = instrument.contracts_for(raw)
        if contracts <= 0:
            raise _not_placeable(
                f"{inst_id} floors a size of {raw} to {contracts} contracts at a lot of "
                f"{instrument.lot_size} ({instrument.ct_val} per contract); the granted "
                f"{spec.granted} is too small to open a position at {leverage}x",
                instrument,
                contracts,
            )
        try:
            instrument.assert_tradable(contracts)
        except OkxRuleRefusal as exc:
            # The venue's own catalogue already decided, definitively, unlike a read that
            # merely failed above. Retrying re-asks a question it has answered.
            raise _not_placeable(str(exc), instrument, contracts) from exc

        # The stop rides on the opening, from the same mark price the order is sized
        # against and the level the leverage cap was checked for (SS.5). Worked out before
        # anything is written, so a level the venue could not rest refuses the opening as
        # an unplaceable size does.
        try:
            stop_price = protective_stop_price(
                side=spec.side,
                entry=price,
                stop_loss_pct=spec.stop_loss_pct,
                tick=instrument.tick_size,
            )
        except InvariantViolation as exc:
            raise _not_placeable(str(exc), instrument, contracts) from exc

        # Only now, with an order known to be placeable, is anything written.
        await self._apply_leverage(inst_id, position, spec.leverage.value, spec.client_order_id)

        return FuturesMarketOrder(
            client_order_id=spec.client_order_id,
            symbol=inst_id,
            side=spec.side,
            base_size=instrument.base_for(contracts),
            leverage=leverage,
            reduce_only=False,
            stop_price=stop_price,
        )

    async def _require_futures_one_way_account(self) -> None:
        """Refuses an account that is not in futures mode and one-way, and never switches it.

        Account-wide, so read on every opening: a spot-mode account cannot trade
        perpetuals at all (``51010``, OKX.1), and a hedged one cannot make ``reduceOnly``
        mean what a close needs. An unread mode propagates and the job retries; it is not a
        refusal.
        """
        modes = await self._client.account_modes()
        if modes.account_level != FUTURES_ACCOUNT_LEVEL:
            raise MarginNotIsolated(
                f"the OKX account is in account mode {modes.account_level or 'unknown'}, "
                f"not futures mode ({FUTURES_ACCOUNT_LEVEL}); this system only opens in "
                "futures mode and never switches the account's mode"
            )
        if modes.position_mode != ONE_WAY_POSITION_MODE:
            raise MarginNotIsolated(
                f"the OKX account is in position mode {modes.position_mode or 'unknown'}, "
                f"not {ONE_WAY_POSITION_MODE} (one-way); a hedged account is refused "
                "because a reduce-only close needs one-way positions, and this system "
                "never switches the account's mode"
            )

    async def _instrument_or_refuse(self, inst_id: str) -> OkxInstrument:
        """The instrument, or ``OrderNotPlaceable`` when this system does not serve it
        (inverse, not USDT-settled, a contract not worth the base coin, not live): the
        catalogue's answer, which no retry changes. A read that failed propagates."""
        try:
            return await self._client.instrument(inst_id)
        except OkxRuleRefusal as exc:
            raise OrderNotPlaceable(
                str(exc),
                symbol=inst_id,
                size=Decimal(0),
                minimum=Decimal(0),
                step=Decimal(0),
            ) from exc

    async def _apply_leverage(
        self, inst_id: str, position: OkxPosition, chosen: int, order_id: str
    ) -> None:
        """Sets the chosen isolated leverage, then reads it back (decision 38).

        A position the user already holds that is not isolated and one-way is refused: its
        margin is not the margin this order would add to. The leverage is written only when
        it differs, and never under an open position, because it would change the risk of
        that position. A definitive refusal ends the opening; an unknown outcome
        propagates unchanged and the job retries, and the retry reads the leverage again.
        """
        if not position.is_flat and not position.is_isolated_net:
            raise MarginNotIsolated(
                f"{inst_id} is held on {position.margin_mode or 'unknown'} margin in "
                f"{position.position_side or 'unknown'} mode; this system only opens on "
                "isolated, one-way positions and never changes one underneath its holder"
            )
        current = await self._client.isolated_leverage(inst_id)
        wanted = Decimal(chosen)
        if current == wanted:
            return
        if not position.is_flat:
            raise LeverageConflict(
                f"{inst_id} is held at {current}x and this opening asks {chosen}x; "
                "changing the leverage would change the position already open"
            )
        try:
            await self._client.set_isolated_leverage(inst_id, wanted)
        except OkxApiError as exc:
            if _is_definitive_rejection(exc):
                raise LeverageNotApplied(
                    f"OKX refused {chosen}x on {inst_id} ({_reason(exc)}): {exc}"
                ) from exc
            raise
        applied = await self._client.isolated_leverage(inst_id)
        if applied != wanted:
            raise LeverageNotApplied(
                f"{inst_id} read back at {applied}x after being set to {chosen}x"
            )
        # A change on the user's account, confirmed by the venue: who changed the pair, and
        # why, must be answerable from the log.
        logger.info(
            "OKX %s leverage set from %sx to %sx before order %s",
            inst_id,
            current,
            applied,
            order_id,
        )

    async def build_close_order(self, spec: CloseOrderSpec) -> PlaceableOrder:
        """Builds the reduce-only order that flattens what the ledger holds.

        Both directions are supported: a short is closed by buying back. The size is the
        ledger's, converted to contracts, and it must come out whole. D1 says it always does,
        because its opening was; when it does not, the ledger and the venue disagree about
        what was opened, and rounding would hide that. It is refused loudly instead, so the
        position is looked at by a person rather than part-closed.
        """
        inst_id = venue_symbol(spec.symbol)
        instrument = await self._instrument_or_refuse(inst_id)
        contracts = instrument.contracts_for(spec.base_size)
        if instrument.base_for(contracts) != spec.base_size:
            raise _not_placeable(
                f"{inst_id} holds {spec.base_size} in the ledger, which is {contracts} "
                f"whole contracts ({instrument.base_for(contracts)}) of "
                f"{instrument.ct_val} at a lot of {instrument.lot_size}; a close is "
                "never rounded, so the position cannot be closed by an order",
                instrument,
                contracts,
            )
        try:
            instrument.assert_tradable(contracts)
        except OkxRuleRefusal as exc:
            raise _not_placeable(str(exc), instrument, contracts) from exc

        return close_futures_order(
            side=spec.side,
            client_order_id=spec.client_order_id,
            symbol=inst_id,
            base_size=instrument.base_for(contracts),
        )

    async def place(self, order: PlaceableOrder) -> PlacedOrder:
        """Sends the order exactly as it was built, in contracts and in OKX's id spelling."""
        if not isinstance(order, FuturesMarketOrder):
            # Routing should never send a spot order here: this adapter declares only the
            # usdt-m venue and the composition root maps venue to adapter. Refused loudly
            # rather than mis-sent, because the failure it guards is an order sized against
            # one wallet and placed against another.
            raise ExchangeError(
                f"{type(order).__name__} is not a futures order; this adapter "
                f"trades {', '.join(sorted(self.venues))} only"
            )
        client_id = _to_venue_id(order.client_order_id)
        try:
            instrument = await self._client.instrument(order.symbol)
        except OkxRuleRefusal as exc:
            raise ExchangeError(str(exc)) from exc
        contracts = instrument.contracts_for(order.base_size)
        if instrument.base_for(contracts) != order.base_size:
            raise ExchangeError(
                f"{order.symbol} was built at {order.base_size}, which is not whole "
                f"contracts of {instrument.ct_val} at a lot of {instrument.lot_size}; "
                "nothing was sent"
            )

        try:
            ack = await self._client.place_market(
                order.symbol,
                side=order.side.value.lower(),
                contracts=contracts,
                client_order_id=client_id,
                reduce_only=order.reduce_only,
                stop_trigger=order.stop_price,
                stop_client_order_id=(
                    None if order.stop_price is None else _stop_id_for(client_id)
                ),
            )
        except OkxApiError as exc:
            if _is_definitive_rejection(exc):
                if order.reduce_only and _POSITION_ALREADY_FLAT_CODE in _reasons(exc):
                    raise PositionAlreadyFlat(_describe(exc)) from exc
                raise ExchangeError(_describe(exc)) from exc
            # Ambiguous: re-raised as-is so PlaceOrder does NOT release the reservation.
            # This branch is the difference between retrying and forgetting a live
            # leveraged position.
            raise

        return PlacedOrder(
            exchange_order_id=ack.order_id,
            client_order_id=_from_venue_id(ack.client_order_id),
        )

    async def fetch_fills(self, client_order_id: str, symbol: str) -> list[Fill]:
        """Two reads: the order by our own id, then its fills by OKX's.

        An empty fill list is NOT read as "no such order". That question is the order
        lookup's, and only OKX's ``51603`` produces ``OrderNotFound``, which
        ``SettleExecution`` acts on once its grace period has passed. An order that exists
        and has published no fill yet answers an empty list, and the settle job retries
        rather than concluding anything (the port has no separate "not ready" signal; the
        caller reads an empty list as not settled yet).

        Fees are charged in USDT on both legs (OKX.6). OKX writes a charge as a negative
        number and the ledger, as on Bybit, as a positive one, so the sign is flipped here.
        """
        inst_id = venue_symbol(symbol)
        order = await self._client.order(inst_id, client_order_id=_to_venue_id(client_order_id))
        if order is None:
            raise OrderNotFound(
                f"OKX has no order {client_order_id} on {inst_id}; the lookup answered "
                "'order does not exist'"
            )
        fills = await self._client.fills(inst_id, order.order_id)
        if not fills:
            return []
        instrument = await self._client.instrument(inst_id)
        return [to_domain_fill(fill, instrument) for fill in fills]

    async def find_resting_stop(self, client_order_id: str, symbol: str) -> RestingStop | None:
        """The stop that rode on the opening placed under ``client_order_id``: found by
        the id derived from it. ``None`` only when OKX answered and holds none that rests.

        A stop that already FIRED is still returned. The position it protected is flat, and
        closing it for a "missing" stop would only hit an empty account; ``read_stop`` is
        where the stop watcher learns what became of it. A cancelled stop reads exactly
        like one that never existed (OKX.4) and is ``None``.

        Same rule as ``place``: a refusal the venue decided is an ``ExchangeError`` (the
        stop cannot be found, and the position is closed for it); a failure whose outcome is
        unknown propagates unchanged and the job retries, because closing a protected
        position over a timeout is the failure this prevents.
        """
        del symbol  # the lookup is by the stop's own client id, whichever market
        try:
            stop = await self._client.algo_order(_stop_id_for(_to_venue_id(client_order_id)))
        except OkxApiError as exc:
            if _is_definitive_rejection(exc):
                raise ExchangeError(str(exc)) from exc
            raise
        if stop is None or stop.state not in (_LIVE, _FIRED):
            return None
        return RestingStop(venue_stop_id=stop.algo_id)

    async def read_stop(self, stop: ProtectiveStop, parent_client_order_id: str) -> StopReading:
        """What became of a stop found resting (SS.7), read by the id derived from the
        opening's, then, once fired, by the fills of each order it placed (OKX.6b).

        ``live`` rests. ``effective`` fired: its ``ordIdList`` names the reduce-only
        market orders it placed and their fills are the stop's. No such stop, or one that
        ended ``canceled`` or ``order_failed``, is ``StopNotResting``: a normal close removes
        the stop and reads ``51603`` (OKX.6), which the client returns as ``None``. Any other
        state (a stop paused, partly effective, or one this adapter has not seen) raises
        ``ExchangeError``, because the port says a state the adapter cannot answer for is not
        guessed.

        A fired stop whose fills are not published yet is still ``StopFired`` with what is
        there: the algo order itself says it fired, and an empty list means "not yet".

        Failures follow ``find_resting_stop``: a refusal the venue decided is an
        ``ExchangeError`` and a failure whose outcome is unknown propagates, so the stop
        stays ``RESTING`` and the next tick asks again.
        """
        inst_id = venue_symbol(stop.symbol)
        try:
            algo = await self._client.algo_order(_stop_id_for(_to_venue_id(parent_client_order_id)))
            if algo is None or algo.state in _ENDED_UNFIRED:
                return StopNotResting()
            if algo.state == _LIVE:
                return StopRests()
            if algo.state != _FIRED:
                raise ExchangeError(
                    f"stop {stop.id} on {inst_id} is in state {algo.state!r}, which this "
                    "adapter does not read as resting, fired or gone"
                )
            return await self._fired(inst_id, algo, stop)
        except OkxApiError as exc:
            if _is_definitive_rejection(exc):
                raise ExchangeError(str(exc)) from exc
            raise

    async def _fired(self, inst_id: str, algo: OkxAlgoOrder, stop: ProtectiveStop) -> StopFired:
        instrument = await self._client.instrument(inst_id)
        fills: list[Fill] = []
        for order_id in algo.order_ids:
            fills.extend(
                to_domain_fill(fill, instrument)
                for fill in await self._client.fills(inst_id, order_id)
            )
        placed = algo.order_ids[0] if algo.order_ids else stop.venue_stop_id or algo.algo_id
        return StopFired(exchange_order_id=placed, fills=fills)


def venue_symbol(symbol: str) -> str:
    """What OKX calls this market. Public because the reconciliation readers ask the
    venue in the same spelling the adapter orders in.

    A TradingView alert charted on OKX sends ``STXUSDT.P``: the ``.P`` is TradingView's
    perpetual suffix and the market is concatenated. OKX lists it as ``STX-USDT-SWAP``, a
    fourth spelling beside Pionex's ``STXUSDT_PERP``; the pool's settlement currency is the
    quote that resolves the split. Normalised at the boundary rather than at ingress on
    purpose: the signal record keeps what the alert actually said.
    """
    market = strip_contract_marker(symbol).upper()
    return f"{base_currency_of(market, SETTLEMENT_CURRENCY)}-{SETTLEMENT_CURRENCY}-SWAP"


def _to_venue_id(client_order_id: str) -> str:
    """The attempt's dashed UUID as the 32 hex digits OKX takes (D2)."""
    try:
        return UUID(client_order_id).hex
    except ValueError:
        raise ExchangeError(
            f"client order id {client_order_id!r} is not a UUID, so it has no 32-digit "
            "spelling for OKX; nothing was sent"
        ) from None


def _from_venue_id(venue_id: str) -> str:
    """OKX's 32 hex digits back to the dashed UUID this system keys the attempt by."""
    try:
        return str(UUID(venue_id))
    except ValueError:
        return venue_id


def _stop_id_for(opening_venue_id: str) -> str:
    """The ``attachAlgoClOrdId`` of the stop that rides on the opening ``opening_venue_id``
    (32 hex digits). See this module's docstring for why it is a mask and not a hash."""
    return format(int(opening_venue_id, 16) ^ _STOP_ID_MASK, "032x")


def _not_placeable(
    message: str, instrument: OkxInstrument, contracts: Decimal
) -> OrderNotPlaceable:
    """The venue's own rules make this order impossible. Its numbers are in the base coin,
    like every other size this system reports, converted through the instrument."""
    return OrderNotPlaceable(
        message,
        symbol=instrument.inst_id,
        size=instrument.base_for(contracts),
        minimum=instrument.base_for(instrument.min_size),
        step=instrument.base_for(instrument.lot_size),
    )


def _reasons(error: OkxApiError) -> list[str]:
    """The codes OKX gave, per item first. ``0`` is OKX's "success" and names no reason."""
    return [code for code in (error.item_code, error.code) if code and code != "0"]


def _reason(error: OkxApiError) -> str:
    reasons = _reasons(error)
    return f"code={reasons[0]}" if reasons else "no code"


def _describe(error: OkxApiError) -> str:
    """The error's message with the per-item code named once: OKX answers a refused order
    ``code 1`` with an empty ``msg``, and the code is what an operator searches for."""
    text = str(error)
    reasons = _reasons(error)
    if reasons and reasons[0] not in text:
        return f"{text} ({_reason(error)})"
    return text


def _is_definitive_rejection(error: OkxApiError) -> bool:
    """Did OKX decide about this order, or do we simply not know?

    A business code means it evaluated the request and refused it; the listed codes are
    the exceptions, and so are a 5xx, a 408, a 429 and a failure with no status or code at
    all (a timeout, a reset connection). The status is read first because OKX answers some
    server errors with a code that looks like a refusal. ``50123`` is at HTTP 401, a 4xx,
    and definitive (D3).
    """
    if isinstance(error, OkxRuleRefusal):
        return True
    status = error.http_status
    if status is not None and (status >= 500 or status in AMBIGUOUS_STATUSES):
        return False
    reasons = _reasons(error)
    if reasons:
        return not any(reason in AMBIGUOUS_CODES for reason in reasons)
    return status is not None and 400 <= status < 500


def to_domain_fill(fill: OkxFill, instrument: OkxInstrument) -> Fill:
    """An OKX fill reports its size in contracts and its fee as a negative charge.
    Public so the reconciliation fill reader books with the very same conversion."""
    return Fill(
        exchange_order_id=fill.order_id,
        exchange_fill_id=fill.trade_id,
        quantity=instrument.base_for(fill.contracts),
        price=fill.price,
        fee=-fill.fee,
        fee_currency=fill.fee_currency,
        filled_at=_from_millis(fill.timestamp_ms),
    )


def _from_millis(timestamp_ms: int) -> datetime:
    """Built by addition rather than ``fromtimestamp(ms / 1000)`` so no float division
    stands between the exchange's timestamp and a ledger row."""
    return _EPOCH + timedelta(milliseconds=timestamp_ms)
