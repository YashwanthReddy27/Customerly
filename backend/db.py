"""In-memory CRM loaded from the synthetic dataset."""

from __future__ import annotations

import json
from pathlib import Path

DATA_PATH = Path(__file__).parent / "data" / "customers.json"


class CRM:
    def __init__(self):
        self.load()

    def load(self) -> None:
        """(Re)load the dataset from disk, discarding any in-memory changes."""
        raw = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        self.customers = {c["customer_id"]: c for c in raw["customers"]}
        self.orders = {}
        self.order_owner = {}
        for c in raw["customers"]:
            for o in c["orders"]:
                self.orders[o["order_id"]] = o
                self.order_owner[o["order_id"]] = c["customer_id"]

    def get_customer(self, customer_id: str) -> dict | None:
        return self.customers.get(customer_id)

    def get_order(self, order_id: str) -> dict | None:
        return self.orders.get(order_id)

    def owner_of(self, order_id: str) -> str | None:
        return self.order_owner.get(order_id)

    def orders_for(self, customer_id: str) -> list[dict]:
        c = self.customers.get(customer_id)
        return c["orders"] if c else []

    def mark_refunded(self, order_id: str) -> None:
        if order_id in self.orders:
            self.orders[order_id]["status"] = "refunded"


crm = CRM()
