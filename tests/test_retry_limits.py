"""Mixed failure sequences from the core usage guide."""

import pytest

from redress import ErrorClass, RetryPolicy, StopReason, default_classifier
from redress.testing import instant_retries


@pytest.mark.parametrize(
    "max_attempts, transient_limit, unknown_limit, expected_calls, reason",
    [
        (2, 1, 1, 2, StopReason.MAX_ATTEMPTS_GLOBAL),
        (6, 1, 1, 3, StopReason.MAX_ATTEMPTS_PER_CLASS),
        (6, 2, 1, 4, StopReason.MAX_UNKNOWN_ATTEMPTS),
        (6, 0, 2, 1, StopReason.MAX_ATTEMPTS_PER_CLASS),
        (6, 2, 0, 2, StopReason.MAX_UNKNOWN_ATTEMPTS),
        (6, 2, 2, 5, StopReason.MAX_ATTEMPTS_PER_CLASS),
        (7, 3, 2, 6, StopReason.MAX_UNKNOWN_ATTEMPTS),
    ],
)
def test_mixed_failure_limits(
    max_attempts: int,
    transient_limit: int,
    unknown_limit: int,
    expected_calls: int,
    reason: StopReason,
) -> None:
    calls = 0

    def operation() -> None:
        nonlocal calls
        calls += 1
        if calls % 2:
            raise TimeoutError
        raise RuntimeError

    policy = RetryPolicy(
        classifier=default_classifier,
        strategy=instant_retries,
        max_attempts=max_attempts,
        per_class_max_attempts={ErrorClass.TRANSIENT: transient_limit},
        max_unknown_attempts=unknown_limit,
    )
    outcome = policy.execute(operation)
    assert not outcome.ok
    assert calls == outcome.attempts == expected_calls
    assert outcome.stop_reason is reason
