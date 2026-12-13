"""Tiny JSON-backed state store. One process, one lock; fine for a demo."""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any


class Store:
    def __init__(self, path: str | None = None):
        self.path = path
        self.lock = threading.RLock()
        self.data: dict[str, Any] = {
            "catalog": {},          # price/meter/coupon ids by role
            "customers": {},        # customer_id -> snapshot used by the preview
            "clocks": {},           # role -> clock id
            "migration": None,      # current migration (see service.py)
            "adjusted_invoices": {},  # invoice_id -> adjustment dict
            "crash_tests": [],
            "log": [],
        }
        if path and os.path.exists(path):
            with open(path) as f:
                self.data.update(json.load(f))

    def save(self) -> None:
        if not self.path:
            return
        with self.lock:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self.data, f, indent=1)
            os.replace(tmp, self.path)

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def log(self, kind: str, message: str, **extra) -> None:
        with self.lock:
            entry = {"seq": len(self.data["log"]) + 1, "at": time.time(),
                     "kind": kind, "message": message, **extra}
            self.data["log"].append(entry)
            self.data["log"] = self.data["log"][-500:]
            self.save()
