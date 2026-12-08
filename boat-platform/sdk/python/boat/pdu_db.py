# Copyright 2026 Alexander Günther
# SPDX-License-Identifier: Apache-2.0

"""PDU database loader.

Loads a pdu_db.json file (see config/pdu_db.schema.json) and provides
lookup by DbId, MessageName, or MessageName+Bus.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence


class MessageLookupError(LookupError):
    """A message name does not lead to exactly one database entry."""


class PduDatabase:
    def __init__(self, path: str | Path) -> None:
        with open(path) as f:
            raw = json.load(f)
        self._messages: Dict[int, dict]       = {}
        self._by_name:  Dict[str, list[dict]] = {}
        self._by_name_bus: Dict[str, dict]    = {}
        self._routes:   List[dict]            = raw.get("signal_routes", [])

        for msg in raw.get("messages", []):
            db_id = msg["DbId"]
            name  = msg["MessageName"]
            bus   = msg.get("Bus", "")
            self._messages[db_id] = msg
            self._by_name.setdefault(name, []).append(msg)
            self._by_name_bus[f"{name}\x1f{bus}"] = msg

    # ------------------------------------------------------------------

    def by_id(self, db_id: int) -> Optional[dict]:
        return self._messages.get(db_id)

    def by_name(self, name: str) -> Optional[list[dict]]:
        """Return all messages matching *name* (may appear on different buses).

        Use :meth:`find` when exactly one message is needed.
        """
        return self._by_name.get(name)

    def by_name_and_bus(self, name: str, bus: str) -> Optional[dict]:
        return self._by_name_bus.get(f"{name}\x1f{bus}")

    def find(
        self, name: str, bus: Optional[str] = None, bus_types: Sequence[str] = (),
    ) -> dict:
        """Return the one message called *name*.

        Args:
            bus: The message's ``Bus`` in the database. Only needed if *name*
                exists on several buses.
            bus_types: Accept only these ``BusType`` values (empty: any).

        Raises:
            MessageLookupError: If no message fits, or more than one does. The
                text says which, and names the buses to choose from.
        """
        entries = self._by_name.get(name)
        if not entries:
            raise MessageLookupError(f"Message '{name}' not found in the database.")
        if bus_types:
            found   = ", ".join(sorted({e["BusType"] for e in entries}))
            entries = [e for e in entries if e["BusType"] in bus_types]
            if not entries:
                raise MessageLookupError(
                    f"Message '{name}' has BusType {found}, expected {' or '.join(bus_types)}.")
        buses = ", ".join(sorted({e.get("Bus", "") for e in entries}))
        if bus:
            entries = [e for e in entries if e.get("Bus", "") == bus]
            if not entries:
                raise MessageLookupError(
                    f"Message '{name}' is not defined on bus '{bus}', only on: {buses}.")
        if len(entries) > 1:
            raise MessageLookupError(
                f"Message '{name}' exists {len(entries)} times, on: {buses}. Select one by its bus.")
        return entries[0]

    def signal_routes(self) -> List[dict]:
        return list(self._routes)

    def names(self) -> List[str]:
        return list(self._by_name.keys())

    def messages(self) -> List[dict]:
        return list(self._messages.values())
