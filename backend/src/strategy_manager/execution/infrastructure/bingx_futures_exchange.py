"""``BingxFuturesExchangeAdapter``: the live ``ExchangePort`` for USDT-margined perpetuals on
BingX (BX.6.2).

It is Bybit's and OKX's shape, because on BingX too the stop rides on the opening order
(``stopLoss``, D3): a position never exists without it, and nothing is placed after the
fill. What is not venue-specific is inherited from those adapters' reasoning and is not
repeated at length. It is built and tested but registered nowhere: nothing trades on BingX
until BX.6.5.

**Only failures the venue demonstrably decided become ``ExchangeError`` (D8).** A refusal
carrying a business code means BingX saw the order and said no, so ``PlaceOrder`` may
release the reservation. A server error, a timeout, a rate limit, the busy codes or a
transport failure means we do not know, and a request that timed out may well have opened a
leveraged position. Those propagate as ``BingxApiError``, the job retries, and the settle job
resolves the truth by client order id. ``refusals.is_definitive_refusal`` decides, never this
module. No code is read as "already flat" (D8): the answer to a reduce-only close of a flat
position has not been seen, so a refused close is an ordinary ``ExchangeError``.

**Sizes are in the base coin everywhere (D1).** BingX needs no conversion: the quantity is
floored to ``10^-quantityPrecision`` through ``BingxContract`` and must meet both minimums
before anything is written. The order built carries the floored size, so the number committed
to ``PlaceOrder``'s transaction is what the venue will fill, and a close sized from the
ledger is on the step already.

**The account's mode is read, never switched (D7).** One-way mode is account-wide: switching
it would change every position the user holds, and ``reduceOnly`` only means what a close
needs there. A hedged account refuses the opening and says where to change it. Margin type
and leverage, on the other hand, are per symbol and ARE set, then read back (decision 38): the
margin type made ``ISOLATED`` first, as on Binance, then the leverage. A symbol the user
already holds at other settings is never changed underneath the position. Both writes are not
verified live (BX.5 found SOL-USDT isolated at 2x already).

**The client order id is the attempt's dashed UUID, as it is (D2).** BingX lower-cases a
client id and a UUID4's text already is lower case, so it round-trips unchanged.

**The resting stop carries no client order id (BX.5, D4)**, so it cannot be found from the
opening's id as on Bybit and OKX. It is found by symbol, type and side among the open orders,
and its order id is what ``read_stop`` reads from then on. More than one match is an error
naming the count, never a guess.

**A missing order is ``OrderNotFound``, and the caller decides what that means.** BingX's
lookup can lag its own write as Binance's did (CLAUDE.md); ``SettleExecution`` holds the grace
period, this adapter only reports what BingX answered.

**Not verified live (BX.7):** how a fired stop reads (its status, the order that fills it, its
fills), whether one order can produce several fills, and the busy codes. ``read_stop`` is
built on the stop being an ordinary order that ends ``FILLED``.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final, NoReturn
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
from strategy_manager.shared.infrastructure.bingx.errors import BingxApiError, BingxRuleRefusal
from strategy_manager.shared.infrastructure.bingx.instrument import (
    SETTLEMENT_CURRENCY,
    BingxContract,
)
from strategy_manager.shared.infrastructure.bingx.refusals import is_definitive_refusal
from strategy_manager.shared.infrastructure.bingx.trade_client import (
    BUY,
    ISOLATED,
    MAX_FILL_WINDOW_MS,
    SELL,
    STOP_MARKET,
    BingxFill,
    BingxLeverage,
    BingxPosition,
    BingxTradeClient,
)

logger = logging.getLogger(__name__)

_EPOCH = datetime.fromtimestamp(0, UTC)

# ``allFillOrders`` refuses a window longer than 7 days. The window ends now and starts an
# hour short of the limit, so a clock a little off BingX's cannot push it over.
_FILL_WINDOW_MS: Final = MAX_FILL_WINDOW_MS - 60 * 60 * 1000

# The statuses of an order that read as a stop still waiting, one that fired, and one that
# ended without firing. Every other status is one the adapter cannot answer for. Not verified
# live (BX.7): BX.5 saw only ``FILLED`` on a market order.
_RESTING_STATUSES: Final = frozenset({"NEW", "PENDING"})
_FIRED_STATUS: Final = "FILLED"
_ENDED_UNFIRED_STATUSES: Final = frozenset({"CANCELED", "CANCELLED", "EXPIRED"})


class BingxFuturesExchangeAdapter(NoAfterFillStop):
    """Implements ``execution.application.ports.ExchangePort`` against BingX USDT-margined
    perpetuals."""

    is_live = True

    exchange = Exchange.BINGX.value

    # USDT-M only: the perpetual wallet is one USDT pool (BX.3), and the contract refuses
    # anything not USDT-settled (D10).
    venues = frozenset({Venue.USDT_M.value})

    def __init__(
        self, client: BingxTradeClient, *, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._client = client
        self._clock = clock or _utc_now

    async def build_open_order(self, spec: OpenOrderSpec) -> PlaceableOrder:
        """Sizes a position from reserved margin at the subscription's leverage, then makes
        the venue hold it.

        Every read comes first and every write last: the account's mode, the contract's
        rules, the mark price and the symbol's position, margin type and leverage are read,
        the size is floored to the step and checked against both minimums at that size, the
        stop's level is worked out, and only then are the margin type and the leverage
        written and read back. An opening that cannot be placed therefore changes nothing on
        the account.

        The price is the venue's mark price, never the alert's (``spec.price``, decision
        35): an author who posted a tenth of the market would otherwise open every live
        subscriber at ten times the margin granted.
        """
        symbol = venue_symbol(spec.symbol)
        await self._require_one_way_account()
        contract = await self._client.contract(symbol)
        try:
            contract.assert_can_open()
        except BingxRuleRefusal as exc:
            # The venue's own catalogue already decided, definitively, unlike a read that
            # merely failed. Retrying re-asks a question it has answered.
            raise _not_placeable(str(exc), contract, Decimal(0)) from exc
        price = await self._client.mark_price(symbol)
        positions = await self._client.positions(symbol)
        margin_type = await self._client.margin_type(symbol)
        current = await self._client.leverage(symbol)
        leverage = Decimal(spec.leverage.value)

        raw = futures_position_size(granted=spec.granted, leverage=leverage, price=price)
        quantity = contract.floor_quantity(raw)
        if quantity <= 0:
            raise _not_placeable(
                f"{symbol} floors a size of {raw} to {quantity} at {contract.quantity_precision} "
                f"decimals; the granted {spec.granted} is too small to open a position at "
                f"{leverage}x",
                contract,
                quantity,
            )
        try:
            contract.assert_tradable(quantity, price)
        except BingxRuleRefusal as exc:
            raise _not_placeable(str(exc), contract, quantity) from exc

        # The stop rides on the opening, from the same mark price the order is sized
        # against and the level the leverage cap was checked for (SS.5). Worked out before
        # anything is written, so a level the venue could not rest refuses the opening as
        # an unplaceable size does.
        try:
            stop_price = protective_stop_price(
                side=spec.side,
                entry=price,
                stop_loss_pct=spec.stop_loss_pct,
                tick=_price_step(contract),
            )
        except InvariantViolation as exc:
            raise _not_placeable(str(exc), contract, quantity) from exc

        # Only now, with an order known to be placeable, is anything written.
        await self._apply_settings(
            symbol, positions, margin_type, current, spec.leverage.value, spec.client_order_id
        )

        return FuturesMarketOrder(
            client_order_id=spec.client_order_id,
            symbol=symbol,
            side=spec.side,
            base_size=quantity,
            leverage=leverage,
            reduce_only=False,
            stop_price=stop_price,
        )

    async def _require_one_way_account(self) -> None:
        """Refuses a hedged account and never switches it (D7).

        Account-wide, so read on every opening: a hedged one cannot make ``reduceOnly``
        mean what a close needs, and switching it would change every position the user
        holds. An unread mode propagates and the job retries; it is not a refusal.
        """
        if await self._client.dual_side_position():
            raise MarginNotIsolated(
                "the BingX account is in hedge mode; this system only opens in one-way "
                "mode, because a reduce-only close needs it, and never switches the "
                "account's mode. Switch it to one-way in BingX's interface (BingX allows it "
                "only with no position and no open order) and the next signal will open"
            )

    async def _apply_settings(  # noqa: PLR0913 -- what the opening read, then the choice
        self,
        symbol: str,
        positions: list[BingxPosition],
        margin_type: str,
        current: BingxLeverage,
        chosen: int,
        order_id: str,
    ) -> None:
        """Makes the symbol ISOLATED at the chosen leverage, then reads both back
        (decision 38, the PNUT incident of 2026-11-05).

        Nothing is written when the symbol already holds both. A symbol the user already
        holds is never changed underneath its position: another leverage or margin type
        would change the risk of a position this opening was never asked to touch. Margin
        goes before leverage, so a leverage is never set on a cross-margin symbol.

        A definitive refusal ends the opening as the setting it refused. An outcome nobody
        knows (a timeout, a 5xx, a rate limit) propagates unchanged and the job retries: the
        next attempt reads the symbol again and finds whatever the venue actually did.
        """
        wanted = Decimal(chosen)
        isolated = margin_type.upper() == ISOLATED
        at_leverage = current.long == wanted and current.short == wanted
        if positions:
            if not isolated or any(position.isolated is not True for position in positions):
                raise MarginNotIsolated(
                    f"{symbol} is held on {margin_type} margin; this system only opens on "
                    f"{ISOLATED}, and switching would change the position already open"
                )
            if not at_leverage:
                raise LeverageConflict(
                    f"{symbol} is held at {_describe_leverage(current)} and this opening asks "
                    f"{chosen}x; changing the leverage would change the position already open"
                )
        if isolated and at_leverage:
            return

        if not isolated:
            try:
                await self._client.set_margin_type(symbol, ISOLATED)
            except BingxApiError as exc:
                if is_definitive_refusal(exc):
                    raise MarginNotIsolated(
                        f"BingX refused {ISOLATED} margin on {symbol}: {_describe(exc)}"
                    ) from exc
                raise
        if not at_leverage:
            try:
                await self._client.set_leverage(symbol, wanted)
            except BingxApiError as exc:
                if is_definitive_refusal(exc):
                    raise LeverageNotApplied(
                        f"BingX refused {chosen}x on {symbol}: {_describe(exc)}"
                    ) from exc
                raise

        applied_margin = await self._client.margin_type(symbol)
        applied = await self._client.leverage(symbol)
        if applied_margin.upper() != ISOLATED:
            raise MarginNotIsolated(
                f"{symbol} read back as {applied_margin} margin after being set to {ISOLATED}"
            )
        if applied.long != wanted or applied.short != wanted:
            raise LeverageNotApplied(
                f"{symbol} read back at {_describe_leverage(applied)} after being set to {chosen}x"
            )
        # A change on the user's account, confirmed by the venue: who changed the symbol, and
        # why, must be answerable from the log.
        logger.info(
            "BingX %s leverage set from %s to %s and margin type from %s to %s before order %s",
            symbol,
            _describe_leverage(current),
            _describe_leverage(applied),
            margin_type,
            applied_margin,
            order_id,
        )

    async def build_close_order(self, spec: CloseOrderSpec) -> PlaceableOrder:
        """Builds the reduce-only order that flattens what the ledger holds.

        Both directions are supported: a short is closed by buying back. The size is the
        ledger's, floored to the step (D1: it is on the step already, because its opening
        was). No account setting and no price is read, and the contract's opening flags are
        not checked: a close must stay possible on a symbol that stopped taking new
        positions, and one that fails over a descriptive field leaves a real position open.
        """
        symbol = venue_symbol(spec.symbol)
        contract = await self._client.contract(symbol)
        quantity = contract.floor_quantity(spec.base_size)
        if quantity <= 0:
            raise _not_placeable(
                f"{symbol} holds {spec.base_size} in the ledger, which floors to {quantity} at "
                f"{contract.quantity_precision} decimals, so the position cannot be closed by "
                "an order",
                contract,
                quantity,
            )
        return close_futures_order(
            side=spec.side,
            client_order_id=spec.client_order_id,
            symbol=symbol,
            base_size=quantity,
        )

    async def place(self, order: PlaceableOrder) -> PlacedOrder:
        """Sends the order exactly as it was built, the id as it is and the stop as text."""
        if not isinstance(order, FuturesMarketOrder):
            # Routing should never send a spot order here: this adapter declares only the
            # usdt-m venue and the composition root maps venue to adapter. Refused loudly
            # rather than mis-sent, because the failure it guards is an order sized against
            # one wallet and placed against another.
            raise ExchangeError(
                f"{type(order).__name__} is not a futures order; this adapter "
                f"trades {', '.join(sorted(self.venues))} only"
            )
        _require_client_id(order.client_order_id)
        try:
            contract = await self._client.contract(order.symbol)
            if contract.floor_quantity(order.base_size) != order.base_size:
                raise ExchangeError(
                    f"{order.symbol} was built at {order.base_size}, which is not on the "
                    f"step of {_quantity_step(contract)}; nothing was sent"
                )
            stop_price = (
                None if order.stop_price is None else contract.format_price(order.stop_price)
            )
            ack = await self._client.place_market(
                order.symbol,
                side=order.side.value,
                quantity=order.base_size,
                client_order_id=order.client_order_id,
                reduce_only=order.reduce_only,
                stop_price=stop_price,
            )
        except BingxApiError as exc:
            # Ambiguous: re-raised as-is so PlaceOrder does NOT release the reservation.
            # This branch is the difference between retrying and forgetting a live
            # leveraged position.
            _raise_decided(exc)
        return PlacedOrder(exchange_order_id=ack.order_id, client_order_id=ack.client_order_id)

    async def fetch_fills(self, client_order_id: str, symbol: str) -> list[Fill]:
        """Two reads: the order by our own id, then its fills by BingX's (D5).

        An empty fill list is NOT read as "no such order". That question is the order
        lookup's, and only BingX's ``109421`` produces ``OrderNotFound``, which
        ``SettleExecution`` acts on once its grace period has passed (an attempt carrying
        an order id is never released on it). An order that exists and has published no fill
        yet answers an empty list, and the settle job retries rather than concluding
        anything: nothing here raises ``FillsNotReady``, the caller reads the empty list.

        A fill's own client order id is EMPTY (BX.5), which is why the order is read first.
        The fee is the client's positive charge (BingX writes it negative) and is not
        flipped again.
        """
        venue = venue_symbol(symbol)
        order = await self._client.order(venue, client_order_id=client_order_id)
        if order is None:
            raise OrderNotFound(
                f"BingX has no order {client_order_id} on {venue}; the lookup answered "
                "'order not exist'"
            )
        return await self._fills_of(venue, order.order_id)

    async def _fills_of(self, symbol: str, order_id: str) -> list[Fill]:
        """The order's fills over the last 7 days (the window ``allFillOrders`` serves)."""
        end_ms = _to_millis(self._clock())
        fills = await self._client.fills(
            symbol, order_id, start_ms=end_ms - _FILL_WINDOW_MS, end_ms=end_ms
        )
        return [to_domain_fill(fill) for fill in fills]

    async def find_resting_stop(self, client_order_id: str, symbol: str) -> RestingStop | None:
        """The stop that rode on the opening placed under ``client_order_id`` (D4): the one
        ``STOP_MARKET`` order resting on the symbol on the side opposite the opening's.
        ``None`` only when BingX answered and holds none.

        The stop has no client id of its own (BX.5), so the opening is read first for its
        side. An opening the lookup cannot see is NOT answered "no stop": its side is
        unknown and a lookup can lag its own write, so it propagates as an unknown outcome
        and the job retries; an ``ExchangeError`` would close a position that may be
        protected. In one-way mode a symbol holds one position, so one stop; two are an
        error naming the count, never a guess.

        Same rule as ``place``: a refusal the venue decided is an ``ExchangeError`` and a
        failure whose outcome is unknown propagates unchanged and the job retries.
        """
        venue = venue_symbol(symbol)
        try:
            opening = await self._client.order(venue, client_order_id=client_order_id)
            if opening is None:
                raise BingxApiError(
                    f"BingX does not show the opening {client_order_id} on {venue} yet, so "
                    "its stop cannot be looked for"
                )
            stop_side = _opposite(opening.side)
            resting = await self._client.open_orders(venue)
        except BingxApiError as exc:
            _raise_decided(exc)
        stops = [
            order for order in resting if order.type == STOP_MARKET and order.side == stop_side
        ]
        if not stops:
            return None
        if len(stops) > 1:
            raise ExchangeError(
                f"{venue} has {len(stops)} resting {STOP_MARKET} orders on the {stop_side} "
                "side; the opening's stop cannot be told from the rest"
            )
        return RestingStop(venue_stop_id=stops[0].order_id)

    async def read_stop(self, stop: ProtectiveStop, parent_client_order_id: str) -> StopReading:
        """What became of a stop found resting (SS.7), read by the order id recorded when it
        was found (D4), then, once filled, by the fills of the order it created (D5).

        ``NEW`` and ``PENDING`` rest. ``FILLED`` fired. No such order that ``openOrders``
        does not list either, or one ``CANCELED`` or ``EXPIRED``, is ``StopNotResting``: a
        normal close removes the stop and it stops resting (BX.5). Any other status raises
        ``ExchangeError``, because the port says a state the adapter cannot answer for is
        not guessed.

        Verified live in BX.7: a fired stop reads ``FILLED`` by its own id, but its fills
        are booked under the order it created, and its own id holds none. That order names
        the stop as its ``triggerOrderId`` and is found in ``allOrders``
        (``_order_created_by``). It is the ``exchange_order_id`` returned, and its fills are
        the stop's.

        A stop with no id recorded cannot be looked up and is an ``ExchangeError``, as on
        Bybit; the parent's id is of no use because the stop carries none of its own. A fired
        stop whose fills are not published yet is still ``StopFired`` with what is there.

        Failures follow ``find_resting_stop``.
        """
        del parent_client_order_id  # the resting stop carries no client id (D4)
        if stop.venue_stop_id is None:
            raise ExchangeError(
                f"protective stop {stop.id} has no venue stop id recorded, so what became "
                "of it cannot be looked up"
            )
        venue = venue_symbol(stop.symbol)
        try:
            order = await self._client.order(venue, order_id=stop.venue_stop_id)
            if order is None:
                # Not verified live that the lookup serves an untriggered conditional stop
                # (BX.7). A miss is believed only if open orders do not list it either, or a
                # resting stop would read as gone and stop being watched.
                resting = await self._client.open_orders(venue)
                if any(row.order_id == stop.venue_stop_id for row in resting):
                    return StopRests()
                return StopNotResting()
            status = order.status.upper()
            if status in _RESTING_STATUSES:
                return StopRests()
            if status in _ENDED_UNFIRED_STATUSES:
                return StopNotResting()
            if status != _FIRED_STATUS:
                raise ExchangeError(
                    f"stop {stop.id} on {venue} is in status {order.status!r}, which this "
                    "adapter does not read as resting, fired or gone"
                )
            # The fills sit under the order the stop created, not under the stop (BX.7).
            fired_order_id = await self._order_created_by(venue, order.order_id)
            fills = await self._fills_of(venue, fired_order_id)
        except BingxApiError as exc:
            _raise_decided(exc)
        return StopFired(exchange_order_id=fired_order_id, fills=fills)

    async def _order_created_by(self, symbol: str, stop_order_id: str) -> str:
        """The order a fired stop created: the one ``allOrders`` lists naming the stop as its
        ``triggerOrderId`` (BX.7). The stop's OWN ``triggerOrderId`` is never followed: live,
        it named another order, and its fills would be booked as the stop's.

        Not listed yet, it is the stop itself, whose fills read as not published yet, so the
        watcher books nothing and looks again. Two orders naming the stop are an error, never
        a guess between them."""
        end_ms = _to_millis(self._clock())
        orders = await self._client.orders_in_window(
            symbol, start_ms=end_ms - _FILL_WINDOW_MS, end_ms=end_ms
        )
        created = [row.order_id for row in orders if row.trigger_order_id == stop_order_id]
        if len(created) > 1:
            raise ExchangeError(
                f"{len(created)} orders on {symbol} name the same fired stop as their trigger, "
                "so which one holds its fills is not guessed"
            )
        return created[0] if created else stop_order_id


def venue_symbol(symbol: str) -> str:
    """What BingX calls this market (D9). Public because the reconciliation readers ask the
    venue in the same spelling the adapter orders in.

    A TradingView alert charted on BingX sends ``SOLUSDT.P``: the ``.P`` is TradingView's
    perpetual suffix and the market is concatenated. The ledger keeps the bare ``SOLUSDT``
    and BingX lists ``SOL-USDT``, a third spelling beside Pionex's ``SOLUSDT_PERP``; the
    pool's settlement currency is the quote that resolves the split. Normalised at the
    boundary rather than at ingress on purpose: the signal record keeps what the alert
    actually said.
    """
    market = strip_contract_marker(symbol).upper()
    return f"{base_currency_of(market, SETTLEMENT_CURRENCY)}-{SETTLEMENT_CURRENCY}"


def to_domain_fill(fill: BingxFill) -> Fill:
    """A BingX fill as the ledger books it. Public so the reconciliation fill reader books
    with the very same id (D5): BingX gives no fill id, so ``BingxFill.fill_id`` builds a
    stable one. The fee is already a positive charge; the quantity is in the base coin."""
    return Fill(
        exchange_order_id=fill.order_id,
        exchange_fill_id=fill.fill_id,
        quantity=fill.quantity,
        price=fill.price,
        fee=fill.fee,
        fee_currency=fill.fee_currency,
        filled_at=_EPOCH + timedelta(milliseconds=fill.filled_ms),
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _to_millis(moment: datetime) -> int:
    return (moment - _EPOCH) // timedelta(milliseconds=1)


def _require_client_id(client_order_id: str) -> None:
    """The id must be the lower-case dashed UUID, as it is (D2); the client refuses any
    other and a ``ValueError`` would escape as neither a refusal nor a retry."""
    try:
        canonical = str(UUID(client_order_id))
    except ValueError:
        canonical = ""
    if canonical != client_order_id:
        raise ExchangeError(
            f"client order id {client_order_id!r} is not a lower-case dashed UUID, which "
            "BingX takes as it is; nothing was sent"
        )


def _opposite(side: str) -> str:
    """The side of the order that closes a position opened by ``side``."""
    upper = side.upper()
    if upper == BUY:
        return SELL
    if upper == SELL:
        return BUY
    raise ExchangeError(f"the opening's side {side!r} is neither {BUY} nor {SELL}")


def _price_step(contract: BingxContract) -> Decimal:
    return Decimal(1).scaleb(-contract.price_precision)


def _quantity_step(contract: BingxContract) -> Decimal:
    return Decimal(1).scaleb(-contract.quantity_precision)


def _not_placeable(message: str, contract: BingxContract, quantity: Decimal) -> OrderNotPlaceable:
    """The venue's own rules make this order impossible. Its numbers are in the base coin,
    like every other size this system reports."""
    return OrderNotPlaceable(
        message,
        symbol=contract.symbol,
        size=quantity,
        minimum=contract.min_quantity,
        step=_quantity_step(contract),
    )


def _describe_leverage(leverage: BingxLeverage) -> str:
    if leverage.long == leverage.short:
        return f"{leverage.long}x"
    return f"{leverage.long}x long and {leverage.short}x short"


def _describe(error: BingxApiError) -> str:
    """The error's message with BingX's code named once: an operator searches for it."""
    text = str(error)
    if error.code and error.code not in text:
        return f"{text} (code={error.code})"
    return text


def _raise_decided(error: BingxApiError) -> NoReturn:
    """A refusal BingX decided is an ``ExchangeError`` (D8); anything else is re-raised as it
    came, so the reservation is kept and the job retries."""
    if is_definitive_refusal(error):
        raise ExchangeError(_describe(error)) from error
    raise error
