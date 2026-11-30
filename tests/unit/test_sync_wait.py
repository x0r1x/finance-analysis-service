"""Ожидание фоновой работы короче дедлайна синхронного запроса."""

from __future__ import annotations

from finance_analysis.domain.deadline import (
    Deadline,
    bind_request_deadline,
    reset_request_deadline,
    sync_wait,
)


def test_without_a_request_deadline_the_wait_stays():
    assert sync_wait(20) == 20


def test_wait_stops_before_the_request_deadline():
    token = bind_request_deadline(Deadline.after_ms(10_000))
    try:
        assert sync_wait(20) < 10
        assert sync_wait(20) > 8
    finally:
        reset_request_deadline(token)


def test_an_expired_deadline_does_not_wait():
    token = bind_request_deadline(Deadline.after_ms(1))
    try:
        assert sync_wait(20) == 0
    finally:
        reset_request_deadline(token)
