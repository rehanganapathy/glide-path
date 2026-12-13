"""The Stripe surface Glidepath uses, as one interface with two backends.

* ``SimStripe`` (sim.py): an in-memory model of the parts of Stripe Billing we
  touch, for tests and for rehearsing the demo with no network.
* ``LiveStripe`` (live.py): the real thing, via the stripe SDK, for a sandbox.

Both return the same normalized dicts:

Subscription: {id, customer, status, items: [{id, price, quantity}],
               coupons: [coupon_id], current_period_start, current_period_end,
               schedule, cancel_at_period_end}
Invoice:      {id, customer, subscription, status, total, currency,
               billing_reason, created, lines: [{price, amount, discount, quantity,
               description, discountable}]}
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

EventHandler = Callable[[dict], None]


class Gateway(ABC):
    mode: str = "abstract"
    workers: int = 1  # how many Stripe calls it's useful to make at once
    on_event: EventHandler | None = None  # sim only: synchronous webhook delivery

    # catalog
    @abstractmethod
    def create_meter(self, event_name: str, display_name: str) -> str: ...
    @abstractmethod
    def create_price(self, name: str, unit_amount: int, currency: str,
                     metered: bool = False, meter: str | None = None,
                     one_time: bool = False) -> str: ...
    @abstractmethod
    def create_coupon(self, percent_off: float, name: str) -> str: ...

    # clocks
    @abstractmethod
    def create_clock(self, name: str, frozen_time: int | None = None) -> str: ...
    @abstractmethod
    def clock_time(self, clock_id: str) -> int: ...
    @abstractmethod
    def advance_clock(self, clock_id: str, to_time: int) -> None: ...
    @abstractmethod
    def now(self) -> int: ...

    # customers and subscriptions
    @abstractmethod
    def create_customer(self, name: str, email: str, currency: str,
                        clock: str | None = None, metadata: dict | None = None) -> str: ...
    @abstractmethod
    def make_card_decline(self, customer: str) -> None:
        """Swap the default card for one that attaches but declines on charge."""
    @abstractmethod
    def create_subscription(self, customer: str, items: list[dict],
                            coupon: str | None = None) -> dict: ...
    @abstractmethod
    def get_subscription(self, sub_id: str) -> dict: ...
    @abstractmethod
    def naive_switch(self, sub_id: str, new_prices: list[str]) -> dict:
        """What a hurried migration script does: swap the price, forget quantity."""
    @abstractmethod
    def set_cancel_at_period_end(self, sub_id: str) -> None: ...
    @abstractmethod
    def cancel_subscription(self, sub_id: str) -> None: ...

    # schedules
    @abstractmethod
    def schedule_switch(self, sub_id: str, new_items: list[dict], switch_at: int,
                        coupons: list[str]) -> str: ...
    @abstractmethod
    def release_schedule(self, schedule_id: str) -> None: ...

    # usage, credits, invoices
    @abstractmethod
    def report_usage(self, event_name: str, customer: str, value: int, timestamp: int,
                     identifier: str | None = None) -> None:
        """Events sharing an identifier are counted once."""
    @abstractmethod
    def create_credit_grant(self, customer: str, amount: int, currency: str,
                            effective_at: int | None, expires_at: int | None,
                            name: str) -> str: ...
    @abstractmethod
    def void_credit_grant(self, grant_id: str) -> None: ...
    @abstractmethod
    # Invoice dicts: "total" is before billing credits, "amount_due" is after them.
    def metered_credit_balance(self, customer: str, currency: str) -> int: ...
    @abstractmethod
    def add_invoice_item(self, invoice_id: str, customer: str, amount: int,
                         currency: str, description: str, idempotency_key: str) -> None: ...
    @abstractmethod
    def get_invoice(self, invoice_id: str) -> dict: ...
    @abstractmethod
    def list_invoices(self, subscription: str, status: str | None = None) -> list[dict]: ...
    @abstractmethod
    def preview_switch(self, sub_id: str, new_items: list[dict]) -> int:
        """Stripe's own preview of the next invoice if the switch happened now."""

    # Glidepath's own revenue
    @abstractmethod
    def create_checkout(self, customer: str, amount: int, currency: str,
                        description: str, success_url: str, cancel_url: str) -> str: ...

    @abstractmethod
    def nth_renewal(self, sub: dict, n: int) -> int:
        """Timestamp of the n-th renewal from now (1 = current_period_end)."""

    def settle(self, seconds: float = 0) -> None:
        """Give asynchronous Stripe work (webhooks, meter aggregation) time to land."""

    # webhooks
    def normalize_event(self, event: dict) -> dict:
        """Turn a raw event into {type, object, previous} with normalized object."""
        return {"type": event["type"], "object": event["data"]["object"],
                "previous": event["data"].get("previous_attributes") or {}}
