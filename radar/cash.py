"""What the same ticket costs in cash (Kiwi, one-way, same cabin, same day), to value each mile."""
from __future__ import annotations

import datetime as dt
import logging
import os
import time

from .mcp import MCPClient, MCPError

log = logging.getLogger(__name__)
URL = os.getenv("KIWI_MCP_URL", "https://mcp.kiwi.com")
KIWI_CABIN = {"economy": "M", "premium": "W", "business": "C", "first": "F"}


class Cash:
    def __init__(self):
        self.calls, self._k = 0, None

    def one_way(self, o: str, d: str, day: dt.date, cabin: str) -> float | None:
        self.calls += 1
        try:
            if self._k is None:
                self._k = MCPClient(URL, retries=1)
            res = self._k.call("search-flight", {
                "flyFrom": o, "flyTo": d, "departureDate": day.strftime("%d/%m/%Y"),
                "departureDateTo": day.strftime("%d/%m/%Y"), "cabinClass": KIWI_CABIN.get(cabin, "C"),
                "currency": "EUR", "sort": "price", "max_sector_stopovers": 1, "allow_self_transfer": False})
        except MCPError as e:
            log.debug("kiwi failed: %s", e)
            return None
        finally:
            time.sleep(1.5)
        its = res.get("itineraries", []) if isinstance(res, dict) else []
        prices = [float(i["price"]) for i in its if not i.get("inbound") and i.get("price")]
        return min(prices) if prices else None
