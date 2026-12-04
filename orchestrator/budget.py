"""有限予算の予約と使用量をSQLiteで管理する。"""

import json

from registry.store import _identifier, _json, _now


def _amounts(values, allow_unknown=False):
    if not isinstance(values, dict) or not values:
        raise ValueError("amounts must be a non-empty object")
    for name, value in values.items():
        _identifier(name, "resource name")
        if allow_unknown and value is None:
            continue
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    return values


class Budget:
    def __init__(self, registry):
        self.connection = registry.connection
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS budget_limits (
                campaign_id TEXT PRIMARY KEY, limits_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS budget_reservations (
                reservation_id TEXT PRIMARY KEY,
                campaign_id TEXT NOT NULL REFERENCES budget_limits(campaign_id),
                reserved_json TEXT NOT NULL, actual_json TEXT, created_at TEXT NOT NULL
            );
        """)

    def configure(self, campaign_id, limits):
        _identifier(campaign_id, "campaign_id")
        encoded = _json(_amounts(limits))
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute("SELECT limits_json FROM budget_limits WHERE campaign_id = ?", (campaign_id,)).fetchone()
            if row:
                if row[0] != encoded:
                    raise ValueError("campaign budget already configured differently")
            else:
                self.connection.execute("INSERT INTO budget_limits VALUES (?, ?)", (campaign_id, encoded))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def remaining(self, campaign_id):
        row = self.connection.execute("SELECT limits_json FROM budget_limits WHERE campaign_id = ?", (campaign_id,)).fetchone()
        if row is None:
            raise ValueError("unknown campaign budget")
        remaining = json.loads(row[0])
        for reserved_json, actual_json in self.connection.execute(
            "SELECT reserved_json, actual_json FROM budget_reservations WHERE campaign_id = ?", (campaign_id,)
        ):
            reserved = json.loads(reserved_json)
            actual = json.loads(actual_json) if actual_json is not None else {}
            for name, amount in reserved.items():
                used = actual.get(name)
                remaining[name] -= amount if used is None else used
        return remaining

    def reserve(self, campaign_id, reservation_id, amounts):
        _identifier(reservation_id, "reservation_id")
        encoded = _json(_amounts(amounts))
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            existing = self.connection.execute(
                "SELECT campaign_id, reserved_json FROM budget_reservations WHERE reservation_id = ?", (reservation_id,)
            ).fetchone()
            if existing:
                if existing != (campaign_id, encoded):
                    raise ValueError("reservation ID already has different content")
            else:
                remaining = self.remaining(campaign_id)
                if not set(amounts).issubset(remaining):
                    raise ValueError("reservation contains an unknown resource")
                if any(value < 0 for value in remaining.values()) or any(amount > remaining[name] for name, amount in amounts.items()):
                    raise ValueError("budget exceeded")
                self.connection.execute("INSERT INTO budget_reservations VALUES (?, ?, ?, NULL, ?)",
                                        (reservation_id, campaign_id, encoded, _now()))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise

    def settle(self, reservation_id, actual):
        _amounts(actual, allow_unknown=True)
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            row = self.connection.execute(
                "SELECT reserved_json, actual_json FROM budget_reservations WHERE reservation_id = ?", (reservation_id,)
            ).fetchone()
            if row is None:
                raise ValueError("unknown reservation")
            reserved = json.loads(row[0])
            if set(actual) != set(reserved):
                raise ValueError("actual usage must include exactly the reserved resources")
            previous = json.loads(row[1]) if row[1] is not None else {}
            if any(previous.get(name) is not None and previous[name] != value for name, value in actual.items()):
                raise ValueError("known usage cannot be changed")
            self.connection.execute("UPDATE budget_reservations SET actual_json = ? WHERE reservation_id = ?",
                                    (_json(actual), reservation_id))
            self.connection.execute("COMMIT")
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
