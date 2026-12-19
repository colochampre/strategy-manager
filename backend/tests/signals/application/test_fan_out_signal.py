"""``FanOutSignal``'s one transaction, against fakes that record the calls
(tasks.md C.5). The rules of who is eligible are proven on PostgreSQL in
``tests/signals/infrastructure/test_fan_out_integration.py``."""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from strategy_manager.allocation.application.ports import StrategyPolicySnapshot
from strategy_manager.shared.application.job import Job, JobKind
from strategy_manager.signals.application.fan_out_signal import (
    DeliveryHalves,
    FanOutSignal,
    SignalFacts,
    Subscriber,
)
from strategy_manager.signals.application.ports import PoolKey
from strategy_manager.signals.domain.outcome import SignalOutcome
from strategy_manager.signals.domain.signal import SignalStatus

_STRATEGY = uuid4()


class _Log:
    def __init__(self) -> None:
        self.calls: list[str] = []


class _Facts:
    def __init__(self, position_size: Decimal = Decimal("1"), prior: Decimal | None = None) -> None:
        self._position_size = position_size
        self._prior = prior

    async def load(self, signal_id: UUID) -> SignalFacts:
        return SignalFacts(
            _STRATEGY, "STXUSDT.P", self._position_size, self._prior, datetime.now(UTC)
        )


class _Policy:
    async def policy_for(self, strategy_id: UUID) -> StrategyPolicySnapshot:
        return StrategyPolicySnapshot(
            strategy_id=strategy_id,
            enabled=True,
            fill_mode="PARTIAL",
            exchange="bybit",
            venue="usdt-m",
            settlement_currency="USDT",
            author_id=uuid4(),
            name="STX trend",
        )


class _Subscribers:
    def __init__(self, active: list[Subscriber]) -> None:
        self._active = active

    async def active(self, strategy_id: UUID, received_at: datetime) -> list[Subscriber]:
        return self._active

    async def live_holders(
        self, strategy_id: UUID, symbol: str, pool: PoolKey, received_at: datetime
    ) -> list[Subscriber]:
        return []


class _Deliveries:
    def __init__(self, log: _Log) -> None:
        self._log = log
        self.targets: list[tuple[Subscriber, DeliveryHalves]] = []

    async def ensure(
        self, signal_id: UUID, targets: Sequence[tuple[Subscriber, DeliveryHalves]]
    ) -> dict[UUID, UUID]:
        self._log.calls.append("deliveries")
        self.targets = list(targets)
        return {subscriber.subscription_id: uuid4() for subscriber, _ in targets}


class _Jobs:
    def __init__(self, log: _Log) -> None:
        self._log = log
        self.jobs: list[Job] = []

    async def enqueue_unique(self, job: Job) -> tuple[UUID, bool]:
        self._log.calls.append("job")
        self.jobs.append(job)
        return uuid4(), True


class _Outcomes:
    def __init__(self, log: _Log) -> None:
        self._log = log
        self.recorded: list[tuple[UUID, SignalOutcome]] = []

    async def record(self, signal_id: UUID, outcome: SignalOutcome) -> None:
        self._log.calls.append("outcome")
        self.recorded.append((signal_id, outcome))


class _Commit:
    def __init__(self, log: _Log) -> None:
        self._log = log

    async def commit(self) -> None:
        self._log.calls.append("commit")


async def test_deliveries_and_jobs_are_written_and_committed_once_at_the_end() -> None:
    log = _Log()
    jobs = _Jobs(log)
    subscribers = [Subscriber(uuid4(), uuid4(), True), Subscriber(uuid4(), uuid4(), True)]
    deliveries = _Deliveries(log)
    use_case = FanOutSignal(
        facts=_Facts(),
        strategy_policy=_Policy(),
        subscribers=_Subscribers(subscribers),
        deliveries=deliveries,
        jobs=jobs,  # type: ignore[arg-type]
        outcomes=_Outcomes(log),  # type: ignore[arg-type]
        commit=_Commit(log),
    )

    result = await use_case.run(uuid4())

    assert log.calls == ["deliveries", "job", "job", "commit"]
    # The halves the delivery is given are the ones its job carries.
    assert [(subscriber, halves) for subscriber, halves in deliveries.targets] == [
        (subscriber, DeliveryHalves.OPEN) for subscriber in subscribers
    ]
    assert [job.kind for job in jobs.jobs] == [JobKind.DELIVERY_PROCESS] * 2
    assert [job.dedupe_key for job in jobs.jobs] == [
        f"delivery:{delivery_id}" for delivery_id in result.delivery_ids
    ]
    assert [job.payload["delivery_id"] for job in jobs.jobs] == [
        str(delivery_id) for delivery_id in result.delivery_ids
    ]


def _fan_out(log: _Log, facts: _Facts, outcomes: _Outcomes) -> FanOutSignal:
    return FanOutSignal(
        facts=facts,
        strategy_policy=_Policy(),
        subscribers=_Subscribers([Subscriber(uuid4(), uuid4(), True)]),
        deliveries=_Deliveries(log),
        jobs=_Jobs(log),  # type: ignore[arg-type]
        outcomes=outcomes,  # type: ignore[arg-type]
        commit=_Commit(log),
    )


@pytest.mark.parametrize("prior", [Decimal("0E-18"), None])
async def test_a_flat_signal_after_a_flat_one_is_rejected_once_with_one_clear_error(
    prior: Decimal | None, caplog: pytest.LogCaptureFixture
) -> None:
    """A close whose opening never arrived (an alert whose message was invalid,
    say) reaches the worker as ``0 -> 0``. It has no transition to classify: it
    is rejected in one commit and said once at ERROR, never retried as a
    broken job."""
    log = _Log()
    outcomes = _Outcomes(log)
    signal_id = uuid4()

    with caplog.at_level(logging.ERROR):
        result = await _fan_out(log, _Facts(Decimal("0E-18"), prior), outcomes).run(signal_id)

    assert log.calls == ["outcome", "commit"]
    [(recorded_id, outcome)] = outcomes.recorded
    assert recorded_id == signal_id
    assert outcome.status is SignalStatus.REJECTED
    assert outcome.reason == "NO_POSITION_CHANGE"
    assert outcome.detail is not None
    assert "0 -> 0" in outcome.detail
    assert "STX trend" in outcome.detail
    assert "TradingView alert" in outcome.detail
    assert result.delivery_ids == ()
    assert result.refused == outcome.detail
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert [record.getMessage() for record in errors] == [f"{outcome.detail} (NO_POSITION_CHANGE)"]


async def test_a_flat_signal_after_an_open_one_still_closes() -> None:
    """The guard is for ``0 -> 0`` only: a long's close fans out as before."""
    log = _Log()
    outcomes = _Outcomes(log)

    result = await _fan_out(log, _Facts(Decimal("0"), Decimal("2")), outcomes).run(uuid4())

    assert result.transition_kind == "close_long"
    assert outcomes.recorded[0][1].reason == "NO_POSITION_TO_CLOSE"
