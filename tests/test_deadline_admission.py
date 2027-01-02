"""Deadline admission must agree across runners without relying on real sleeps."""

import asyncio
from types import SimpleNamespace

import pytest

from redress import (
    AsyncPolicy,
    AsyncRetry,
    CircuitBreaker,
    CircuitState,
    ErrorClass,
    Policy,
    Retry,
    RetryExhaustedError,
    StopReason,
)
from redress.policy import AttemptDecision


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("method", ["call", "execute"])
@pytest.mark.parametrize("expire", ["before", "start", "sleep", "end", "retry_start", "in_flight"])
def test_deadline_admission(monkeypatch, is_async, method, expire):
    now = 0.0
    # Keep the event loop and its timeout clock independent of the policy clock.
    monkeypatch.setattr("redress.policy.state.time", SimpleNamespace(monotonic=lambda: now))
    starts, ends, events, calls = [], [], [], []
    error = TimeoutError("unavailable")

    def start(ctx):
        nonlocal now
        starts.append(ctx.attempt)
        if expire == "start" or (expire == "retry_start" and ctx.attempt == 2):
            now = 2.0

    def end(ctx):
        nonlocal now
        ends.append(ctx)
        if expire == "end":
            now = 1.0

    def sleep(delay):
        nonlocal now
        if expire == "sleep":
            now += delay

    def operation():
        nonlocal now
        calls.append(now)
        if expire == "in_flight":
            now = 2.0
        if len(calls) == 1 and expire in ("sleep", "end"):
            raise error
        if len(calls) == 1 and expire == "retry_start":
            return "busy"
        return "ok"

    async def async_operation():
        return operation()

    retry_type = AsyncRetry if is_async else Retry
    policy_type = AsyncPolicy if is_async else Policy
    policy = policy_type(
        retry=retry_type(
            classifier=lambda exc: ErrorClass.TRANSIENT,
            result_classifier=lambda result: ErrorClass.TRANSIENT if result == "busy" else None,
            strategy=lambda ctx: 3.0,
            deadline_s=0.0 if expire == "before" else 1.0,
            attempt_timeout_s=5.0 if expire == "start" else None,
            sleeper=sleep,
        ),
    )

    def invoke():
        kwargs = {
            "on_metric": lambda event, attempt, delay, tags: events.append((event, attempt)),
            "on_attempt_start": start,
            "on_attempt_end": end,
        }
        if method == "execute":
            kwargs["capture_timeline"] = True
        value = getattr(policy, method)(async_operation if is_async else operation, **kwargs)
        return asyncio.run(value) if is_async else value

    if expire == "in_flight":
        value = invoke()
        assert (value.value if method == "execute" else value) == "ok"
        assert events == [("success", 1)]
        return

    attempts = 0 if expire in ("before", "start") else 1
    if method == "execute":
        outcome = invoke()
        assert not outcome.ok
        assert outcome.stop_reason is StopReason.DEADLINE_EXCEEDED
        assert outcome.attempts == attempts
        assert outcome.last_exception is (error if expire in ("sleep", "end") else None)
        assert outcome.last_result == ("busy" if expire == "retry_start" else None)
        assert outcome.timeline.events[-1].stop_reason is StopReason.DEADLINE_EXCEEDED
    elif expire in ("sleep", "end"):
        with pytest.raises(TimeoutError) as caught:
            invoke()
        assert caught.value is error
    else:
        with pytest.raises(RetryExhaustedError) as caught:
            invoke()
        assert caught.value.stop_reason is StopReason.DEADLINE_EXCEEDED
        assert caught.value.attempts == attempts
        assert caught.value.last_result == ("busy" if expire == "retry_start" else None)

    assert calls == [0.0] * attempts
    assert events == ([("retry", 1)] if attempts else []) + [("deadline_exceeded", attempts)]
    assert starts == [ctx.attempt for ctx in ends]
    if expire == "before":
        assert starts == []
    elif expire == "end":
        assert starts == [1]
        assert ends[-1].decision is AttemptDecision.RETRY
    else:
        assert starts == ([1, 2] if expire == "retry_start" else [1])
        assert ends[-1].decision is AttemptDecision.RAISE
        assert ends[-1].stop_reason is StopReason.DEADLINE_EXCEEDED


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("method", ["call", "execute"])
def test_expired_deadline_releases_half_open_probe(is_async, method):
    now = 0.0
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout_s=1.0, clock=lambda: now)
    breaker.record_failure(ErrorClass.TRANSIENT)
    now = 1.0

    def operation():
        pytest.fail("the probe must not run")

    async def async_operation():
        operation()

    retry_type = AsyncRetry if is_async else Retry
    policy_type = AsyncPolicy if is_async else Policy
    policy = policy_type(
        circuit_breaker=breaker,
        retry=retry_type(
            classifier=lambda exc: ErrorClass.TRANSIENT,
            strategy=lambda ctx: 0.0,
            deadline_s=0.0,
        ),
    )

    def invoke():
        result = getattr(policy, method)(async_operation if is_async else operation)
        return asyncio.run(result) if is_async else result

    if method == "call":
        with pytest.raises(RetryExhaustedError) as caught:
            invoke()
        assert caught.value.attempts == 0
    else:
        assert invoke().attempts == 0
    assert breaker.state is CircuitState.HALF_OPEN
    assert breaker.allow().allowed
