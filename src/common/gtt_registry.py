"""
GTT Registry module.
Tracks Kite GTT stop-loss orders created by the agent in data/gtt_registry_{mode}.json.
Ensures the agent only manages, modifies, or deletes its own GTT orders, and leaves foreign
(manual or long-term investment) GTTs untouched.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytz

from src.common.agent_logger import guard_live_state_in_paper

IST = pytz.timezone("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"


class GTTRegistry:
    def __init__(self, mode: str = "PAPER"):
        self.mode = mode.upper()
        self.registry_file = DATA_DIR / f"gtt_registry_{self.mode.lower()}.json"
        guard_live_state_in_paper("GTTRegistry", self.mode, self.registry_file)
        self._ensure_file()

    def _ensure_file(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if not self.registry_file.exists():
            self._save({})

    def load(self) -> dict[str, dict[str, Any]]:
        """Loads GTT registry from disk."""
        try:
            if self.registry_file.exists():
                with open(self.registry_file, encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"[Warning] Failed to load GTT registry ({self.mode}): {e}")
        return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        """Atomically saves GTT registry to disk."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            temp_file = self.registry_file.with_suffix(".tmp")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            temp_file.replace(self.registry_file)
        except Exception as e:
            print(f"[Error] Failed to save GTT registry ({self.mode}): {e}")

    def add_gtt(
        self,
        gtt_id: str | int,
        symbol: str,
        quantity: int,
        trigger_price: float,
        limit_price: float,
        status: str = "active",
    ) -> dict[str, Any]:
        """Registers a newly placed GTT order."""
        gid = str(gtt_id)
        data = self.load()
        now_iso = datetime.now(IST).isoformat()
        record = {
            "gtt_id": gid,
            "symbol": symbol.upper().strip(),
            "quantity": int(quantity),
            "trigger_price": float(trigger_price),
            "limit_price": float(limit_price),
            "status": status,
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        data[gid] = record
        self._save(data)
        return record

    def update_gtt(
        self,
        gtt_id: str | int,
        trigger_price: float | None = None,
        limit_price: float | None = None,
        quantity: int | None = None,
        status: str | None = None,
    ) -> bool:
        """Updates an existing GTT order in the registry."""
        gid = str(gtt_id)
        data = self.load()
        if gid not in data:
            return False
        record = data[gid]
        if trigger_price is not None:
            record["trigger_price"] = float(trigger_price)
        if limit_price is not None:
            record["limit_price"] = float(limit_price)
        if quantity is not None:
            record["quantity"] = int(quantity)
        if status is not None:
            record["status"] = status
        record["updated_at"] = datetime.now(IST).isoformat()
        self._save(data)
        return True

    def remove_gtt(self, gtt_id: str | int) -> bool:
        """Removes a GTT order from the registry."""
        gid = str(gtt_id)
        data = self.load()
        if gid in data:
            del data[gid]
            self._save(data)
            return True
        return False

    def is_registered(self, gtt_id: str | int) -> bool:
        """Returns True if GTT id was created by this agent."""
        return str(gtt_id) in self.load()

    def get_gtt(self, gtt_id: str | int) -> dict[str, Any] | None:
        return self.load().get(str(gtt_id))
