"""Device asks, without a database: where an ask may come from, which screens
are near enough to answer, what a device is, and the mark's parts."""

from __future__ import annotations

import pytest

from backend import device_asks


@pytest.mark.parametrize(
    "address",
    ["192.168.50.23", "10.1.2.3", "172.16.0.9", "172.31.255.1", "169.254.10.10",
     "fd00::1", "fe80::1%en0", "::ffff:192.168.1.20", "[fd00::2]"],
)  # fmt: skip
def test_the_local_network_may_ask(address):
    assert device_asks.on_local_network(address)
    assert device_asks.nearby(address)


@pytest.mark.parametrize(
    "address",
    ["8.8.8.8", "203.0.113.9", "100.64.0.1", "172.32.0.1", "2001:db8::1", "127.0.0.1", "::1",
     "::ffff:127.0.0.1", "testclient", "unknown", "", "192.168.1.300"],
)  # fmt: skip
def test_nothing_else_may_ask(address):
    assert not device_asks.on_local_network(address)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
def test_this_machine_may_answer_but_not_ask(address):
    assert device_asks.nearby(address) and not device_asks.on_local_network(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "100.64.0.1", "unknown", ""])
def test_a_screen_far_away_may_not_answer(address):
    assert not device_asks.nearby(address)


def test_kind_from_the_standard_mobile_token_only():
    assert device_asks.kind_from_agent("Mozilla/5.0 (Linux) Mobile Mobi") == "phone"
    assert device_asks.kind_from_agent("Mozilla/5.0 (X11)") == "computer"
    assert device_asks.kind_from_agent("") == "computer"


def test_every_mark_splits_into_two_colours_and_a_shape():
    seen = {device_asks.split_mark(m) for m in range(216)}
    assert len(seen) == 216
    assert all(0 <= t < 6 and 0 <= b < 6 and 0 <= s < 6 for t, b, s in seen)
