"""The numbers that decide how much watching time a day contains, and the counters that enforce them.

Every value here is a decision the household made, not a tuning knob. They live in one file so the
spec (docs/PARENTAL.md §做题换时长) and the code can be read side by side:

| value                    | meaning                                              | source |
|--------------------------|------------------------------------------------------|--------|
| PASS_RATIO 0.8           | 4 of 5 right passes; the award is the same either way| B2     |
| AWARD_MS 30 min          | what one passed group is worth                       | B3     |
| MAX_SUCCESS_PER_DAY 3    | passed groups per day                                | B4     |
| MAX_AWARD_MS_PER_DAY 90  | earned minutes per day, the same 3 × 30              | B4     |
| MAX_ATTEMPTS_PER_DAY 6   | started groups per day, pass or fail                 | B5     |
| COOLDOWN_MS 10 min       | wait after a failed group                            | B5     |
| SESSION_TTL_MS 10 min    | a group must be finished within this (C4)            | C4     |
| GROUP_SIZE 5, MIN 3      | questions per group; 4 or 3 only if the bank is thin | C2     |
| REPEAT_WINDOW_DAYS 7     | do not re-ask the same question within a week        | §6     |

The two caps are separate on purpose: 3 successes will always fit inside 90 minutes, but a future
change to the award (say a 20-minute group) must not silently raise the daily ceiling.

Nothing here is enforced on the TV. The TV keeps its own counters as a second line of defence, but the
server is what decides — a TV whose storage was rolled back still cannot spend a fourth group.
"""

from __future__ import annotations

import datetime
from math import ceil

PASS_RATIO = 0.8
AWARD_MS = 30 * 60_000
MAX_SUCCESS_PER_DAY = 3
MAX_AWARD_MS_PER_DAY = 90 * 60_000
MAX_ATTEMPTS_PER_DAY = 6
COOLDOWN_MS = 10 * 60_000
SESSION_TTL_MS = 10 * 60_000
GROUP_SIZE = 5
MIN_GROUP_SIZE = 3
REPEAT_WINDOW_DAYS = 7
DEFAULT_DIFFICULTY = 2
HARD_MIN_DIFFICULTY = 1
#: The third step, served only where it can actually move the level (see target_difficulty).
HARD_DIFFICULTY = 3

ISO = "%Y-%m-%d %H:%M:%S"


def pass_line(question_count: int) -> int:
    """How many must be right. Ceiling, not rounding: a 3-question group needs all three, because
    "2 of 3 is 66%" must not become a pass by rounding up the ratio instead of the requirement."""
    return ceil(PASS_RATIO * question_count)


def to_iso(now_ms: int) -> str:
    return datetime.datetime.fromtimestamp(now_ms / 1000).strftime(ISO)


def parse_iso(text: str | None) -> datetime.datetime | None:
    if not text:
        return None
    try:
        return datetime.datetime.strptime(text[:19], ISO)
    except ValueError:
        return None


def is_cooldown_active(row: dict, now_ms: int) -> int:
    """Seconds left on the cooldown, or 0. The TV shows this number, so it is returned rather than a
    bare boolean: "还差 4:32" is the whole point of the lock screen."""
    until = parse_iso(row.get("cooldown_until"))
    if until is None:
        return 0
    remaining = until - datetime.datetime.fromtimestamp(now_ms / 1000)
    return max(0, int(remaining.total_seconds()))


def award_groups(award_ms: int, max_award_ms: int) -> int:
    """How many passed groups the day's ceiling actually pays for.

    Three groups is the hard cap (`MAX_SUCCESS_PER_DAY`); the settings can make it smaller by
    lowering the ceiling or raising what a group is worth — 15 minutes a group against a 30-minute
    ceiling buys two, not three. Nothing here decides the *award*; it decides whether a group may
    start at all, which is what keeps the child from answering five questions for nothing.
    """
    if award_ms <= 0 or max_award_ms <= 0:
        return 0
    return min(MAX_SUCCESS_PER_DAY, max_award_ms // award_ms)


def award_policy(config: dict | None = None) -> dict:
    """The two settings that say what answering questions is worth (docs/PARENTAL.md, 答题加时).

    They live in the device's config next to the daily budget, so the phone and the television can
    change them; absent, the household's original numbers apply. 0 for either means the whole
    exchange is off — the lock screen then offers only the password.
    """
    config = config or {}
    award = int(config.get("quiz_award_minutes", AWARD_MS // 60_000) or 0)
    per_day = int(config.get("quiz_award_daily_minutes", MAX_AWARD_MS_PER_DAY // 60_000) or 0)
    award_ms = max(0, award) * 60_000
    max_award_ms = max(0, per_day) * 60_000
    return {
        "award_ms": award_ms,
        "max_award_ms": max_award_ms,
        "max_success": award_groups(award_ms, max_award_ms),
    }


def quota_state(row: dict, policy: dict | None = None, daily_ms: int | None = None) -> dict:
    """What is left today, in the shape both the API and the lock screen want.

    `daily_ms` is the day's configured budget with the award included: 0 means the parent set the
    day to 不可看 (2026-12-08), and then no group may start — answering questions to earn time on a
    day that is meant to have none would undo the setting. `None` keeps the old behaviour for a
    caller that does not know the day (the grade path reads it back from the TV's own state).
    """
    policy = policy or award_policy()
    award_ms = int(policy["award_ms"])
    max_award_ms = int(policy["max_award_ms"])
    max_success = int(policy["max_success"])
    success = int(row.get("success_count") or 0)
    awarded = int(row.get("awarded_ms") or 0)
    attempts = int(row.get("attempt_count") or 0)
    return {
        "success_count": success,
        "max_success": max_success,
        "awarded_ms": awarded,
        "max_award_ms": max_award_ms,
        "attempt_count": attempts,
        "max_attempts": MAX_ATTEMPTS_PER_DAY,
        "award_available": award_ms > 0 and success < max_success and awarded + award_ms <= max_award_ms
        and daily_ms != 0,
        "attempts_left": max(0, MAX_ATTEMPTS_PER_DAY - attempts),
    }


def get_or_create_daily(db, device_id: str, day_key: str, now_ms: int) -> dict:
    """Read today's row, creating it on first touch. Called inside the request's transaction so two
    concurrent first-groups cannot both insert."""
    row = db.query_one(
        "SELECT * FROM daily_state WHERE device_id = ? AND day_key = ?", (device_id, day_key)
    )
    if row is not None:
        return row
    db.execute(
        "INSERT INTO daily_state (device_id, day_key, success_count, awarded_ms, attempt_count,"
        " fail_count, cooldown_until, updated_at) VALUES (?, ?, 0, 0, 0, 0, NULL, ?)",
        (device_id, day_key, to_iso(now_ms)),
    )
    return db.query_one(
        "SELECT * FROM daily_state WHERE device_id = ? AND day_key = ?", (device_id, day_key)
    )


def target_difficulty(row: dict, *, need_hard: bool = False, hard_supply: int = 0) -> int:
    """C7: after three failures in a row, serve one level easier — and say nothing in the UI.
    The child should feel that the questions got easier, not be told that the system gave up.

    A node that has run out of runway gets a hard question instead: level 2 with accuracy above 0.8 and
    no hard question right yet. Without this, 3-拓展 would be unreachable — the gate needs a hard
    question answered right, and nothing else ever serves one. `hard_supply` keeps it honest: when the
    bank has no hard question for that node, it stays at 熟练 rather than pretending.
    """
    fail_count = int(row.get("fail_count") or 0)
    if fail_count >= 3:
        return max(HARD_MIN_DIFFICULTY, DEFAULT_DIFFICULTY - 1)
    if need_hard and int(hard_supply) >= 1:
        return HARD_DIFFICULTY
    return DEFAULT_DIFFICULTY


def validate_day_key(day_key: str) -> str:
    """The TV's local day, not the server's. Shape-checked so a bad value cannot become a key that
    silently starts a fresh set of counters."""
    try:
        parsed = datetime.date.fromisoformat(day_key)
    except (TypeError, ValueError) as exc:
        raise ValueError("day_key must be YYYY-MM-DD") from exc
    if parsed.year < 2020 or parsed.year > 2100:
        raise ValueError("day_key is out of range")
    return day_key


def _selfcheck() -> None:
    assert pass_line(5) == 4
    assert pass_line(4) == 4
    assert pass_line(3) == 3
    assert pass_line(1) == 1
    assert AWARD_MS * MAX_SUCCESS_PER_DAY == MAX_AWARD_MS_PER_DAY
    row = {"success_count": 3, "awarded_ms": 90 * 60_000, "attempt_count": 5}
    assert quota_state(row)["award_available"] is False
    row = {"success_count": 2, "awarded_ms": 60 * 60_000, "attempt_count": 2}
    assert quota_state(row)["award_available"] is True
    # The settings decide how much a group is worth and how many the day pays for.
    assert award_policy({})["award_ms"] == AWARD_MS
    assert award_policy({})["max_success"] == 3
    tight = award_policy({"quiz_award_minutes": 45, "quiz_award_daily_minutes": 90})
    assert tight["max_success"] == 2
    off = award_policy({"quiz_award_minutes": 0})
    assert off["max_success"] == 0
    assert quota_state({"success_count": 0}, off)["award_available"] is False
    # 不可看: a day with no budget at all pays for nothing, whatever the settings say.
    assert quota_state({"success_count": 0}, None, 0)["award_available"] is False
    assert quota_state({"success_count": 0}, None, 60 * 60_000)["award_available"] is True
    assert quota_state({"success_count": 0})["award_available"] is True
    assert is_cooldown_active({"cooldown_until": None}, 0) == 0
    assert target_difficulty({"fail_count": 3}) == 1
    assert target_difficulty({"fail_count": 2}) == 2
    # a hard question only where it can unlock 拓展, and only when the bank has one
    assert target_difficulty({"fail_count": 2}, need_hard=True, hard_supply=1) == 3
    assert target_difficulty({"fail_count": 2}, need_hard=True, hard_supply=0) == 2
    assert target_difficulty({"fail_count": 2}, need_hard=False, hard_supply=5) == 2
    # a failing day wins over the hard question: C7 exists so the child does not stall
    assert target_difficulty({"fail_count": 3}, need_hard=True, hard_supply=1) == 1
    print("limits: ok")


if __name__ == "__main__":
    _selfcheck()
