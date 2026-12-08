"""Rewrite the daily budgets that were stored while 0 still meant 不限 (2026-12-08).

Why this cannot be a lazy conversion: from this build on, 0 is 不可看 — the day has no time in it at
all, and the lock screen offers no quiz to earn any. Every existing `daily_by_weekday` is a mix of
that old 0 and real numbers (this household's Monday to Thursday are 0), so reading them as they are
would lock the television on the next start. `daily_by_weekday` has no way to say which reading a
number was written under, so the migration is one explicit pass, and it is written down here rather
than folded into `config_of()` — a reader that silently rewrites the number it read can never be
told apart from one that is wrong.

0 → 720 (NO_LIMIT_MINUTES). Every other number is left exactly as it is.

    python3 -m server.tools.migrate_daily_zero --dsn 'mysql://user@localhost/quiz?unix_socket=...'
    python3 -m server.tools.migrate_daily_zero --dsn … --apply

Without `--apply` it prints what it would change and writes nothing. The audit row it leaves behind
has source='migrate', so "why did this device's Monday go from 0 to 720" has an answer.
"""

from __future__ import annotations

import argparse
import json
import sys

from server.app import limits
from server.app.db import Database
from server.app.h5 import NO_LIMIT_MINUTES, WEEK_DAYS

SOURCE = "migrate"


def rewrite(config: dict) -> dict | None:
    """The config as it should read now, or None when there is nothing to change.

    `daily_minutes` is Monday's copy of `daily_by_weekday` and is kept equal to it, so it is
    rewritten from the same list rather than on its own.
    """
    week = config.get("daily_by_weekday")
    single = config.get("daily_minutes")
    if not isinstance(week, list) or len(week) != WEEK_DAYS:
        # No week stored: a device from before 2026-12-06. `config_of` spreads its single value over
        # the seven days and reads an old 0 as 不限 there, so nothing has to be written here.
        return None
    if not any(isinstance(item, int) and item == 0 for item in week):
        return None
    fixed = [NO_LIMIT_MINUTES if item == 0 else item for item in week]
    if single == fixed[0]:
        return {"daily_by_weekday": fixed}
    return {"daily_by_weekday": fixed, "daily_minutes": fixed[0]}


def run(db: Database, apply: bool) -> int:
    rows = db.query("SELECT device_id, version, config_json FROM device_config ORDER BY device_id")
    changed = 0
    for row in rows:
        try:
            stored = json.loads(row["config_json"])
        except (TypeError, ValueError):
            print(f"skip {row['device_id']}: config_json is not JSON")
            continue
        if not isinstance(stored, dict):
            print(f"skip {row['device_id']}: config_json is not an object")
            continue
        patch = rewrite(stored)
        if patch is None:
            continue
        changed += 1
        after = {**stored, **patch}
        print(f"{'apply' if apply else 'would change'} {row['device_id']}: "
              f"{stored.get('daily_by_weekday')} -> {after['daily_by_weekday']}")
        if not apply:
            continue
        now_iso = limits.to_iso(int(__import__("time").time() * 1000))
        db.execute(
            "UPDATE device_config SET config_json = ?, version = version + 1, updated_at = ?"
            " WHERE device_id = ?",
            (json.dumps(after), now_iso, row["device_id"]),
        )
        db.execute(
            "INSERT INTO config_audit (device_id, source, account_id, fields, old_json, new_json,"
            " created_at) VALUES (?, ?, NULL, ?, ?, ?, ?)",
            (row["device_id"], SOURCE, json.dumps(sorted(patch)),
             json.dumps(stored), json.dumps(after), now_iso),
        )
    print(f"{changed} config(s) {'migrated' if apply else 'to migrate'}")
    return changed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dsn", required=True,
                        help="mysql://user[:pass]@host/db?unix_socket=… — given explicitly, never "
                             "read from deploy.env")
    parser.add_argument("--apply", action="store_true", help="write the change (default: dry run)")
    args = parser.parse_args(argv)
    db = Database(args.dsn)
    db.connect()
    run(db, args.apply)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
