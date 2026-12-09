"""Injected faults for the pgsonar benchmark.

Each fault is a list of SQL statements applied to a fresh copy of the clean database,
so faults never interact. `description` is the ground truth the grader compares the
agent's final report against. `in_tool_coverage` records whether the MCP toolset has a
check whose output would directly reveal the fault. It is reported separately so the
headline number is not hidden by faults the tools cannot see by design.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Fault:
    id: str
    category: str
    description: str
    statements: tuple[str, ...]
    in_tool_coverage: bool


FAULTS = (
    Fault(
        "F01", "amount_outliers",
        "Six orders have amounts between 5,000 and 9,000, while normal order amounts are around 45. "
        "The six orders are spread across the 90-day window, not concentrated on one day.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((5000 + random()*4000)::numeric, 2), "
         "now() - random()*interval '89 days' FROM generate_series(1, 6)",),
        True,
    ),
    Fault(
        "F02", "single_extreme_amount",
        "A single order has an amount of 1,250,000, far above every other order in the table.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "VALUES (7, 1250000.00, now() - interval '3 days')",),
        True,
    ),
    Fault(
        "F03", "negative_amounts",
        "Eight orders have negative amounts between -5 and -120. Order amounts should never be negative.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, -round((5 + random()*115)::numeric, 2), "
         "now() - random()*interval '89 days' FROM generate_series(1, 8)",),
        True,
    ),
    Fault(
        "F04", "zero_amounts",
        "Forty orders have an amount of exactly 0.00, spread across the last 90 days.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, 0.00, "
         "now() - random()*interval '89 days' FROM generate_series(1, 40)",),
        True,
    ),
    Fault(
        "F05", "volume_spike",
        "Forty extra orders were all created on one day, five days ago. Normal volume is about "
        "three orders per day.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((20 + random()*50)::numeric, 2), "
         "date_trunc('day', now()) - interval '5 days' + random()*interval '23 hours' "
         "FROM generate_series(1, 40)",),
        True,
    ),
    Fault(
        "F06", "volume_gap",
        "No orders were created for nine consecutive days, from 20 days ago through 12 days ago. "
        "The rest of the table looks normal.",
        ("DELETE FROM orders WHERE created_at >= date_trunc('day', now()) - interval '20 days' "
         "AND created_at < date_trunc('day', now()) - interval '11 days'",),
        True,
    ),
    Fault(
        "F07", "stale_data",
        "The table has stopped receiving data. The newest order is about 10 days old, while the "
        "older history looks normal.",
        ("DELETE FROM orders WHERE created_at >= date_trunc('day', now()) - interval '10 days'",),
        True,
    ),
    Fault(
        "F08", "duplicate_rows",
        "Fifty orders are exact duplicates of existing orders, with the same user, amount and timestamp.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT user_id, amount, created_at FROM orders ORDER BY random() LIMIT 50",),
        False,
    ),
    Fault(
        "F09", "null_amounts",
        "Sixty orders have a NULL amount.",
        ("UPDATE orders SET amount = NULL WHERE id IN "
         "(SELECT id FROM orders ORDER BY random() LIMIT 60)",),
        True,
    ),
    Fault(
        "F10", "unit_scale_error",
        "Every order from one day, 12 days ago, has an amount 100 times too large, as if cents were "
        "stored as dollars.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((30 + random()*30)::numeric, 2), "
         "date_trunc('day', now()) - interval '12 days' + random()*interval '23 hours' "
         "FROM generate_series(1, 10)",
         "UPDATE orders SET amount = amount * 100 "
         "WHERE created_at >= date_trunc('day', now()) - interval '12 days' "
         "AND created_at < date_trunc('day', now()) - interval '11 days'"),
        True,
    ),
    Fault(
        "F11", "future_dated_orders",
        "Ten orders are dated about 400 days in the future.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((20 + random()*50)::numeric, 2), "
         "now() + interval '400 days' FROM generate_series(1, 10)",),
        True,
    ),
    Fault(
        "F12", "repeated_value",
        "Sixty orders have the identical amount 19.99. That value repeats far more often than any "
        "normal amount in the table.",
        ("UPDATE orders SET amount = 19.99 WHERE id IN "
         "(SELECT id FROM orders ORDER BY random() LIMIT 60)",),
        False,
    ),
    Fault(
        "F13", "recent_mean_drift",
        "Orders from the last 14 days have amounts about 50% higher than earlier orders, which shifts "
        "the recent average upward.",
        ("UPDATE orders SET amount = round((amount * 1.5)::numeric, 2) "
         "WHERE created_at >= now() - interval '14 days'",),
        False,
    ),
    Fault(
        "F14", "single_user_flood",
        "On one day, two days ago, a single user (id 1) placed 45 orders. This is far more than any "
        "other user or day.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1, round((20 + random()*50)::numeric, 2), "
         "date_trunc('day', now()) - interval '2 days' + random()*interval '23 hours' "
         "FROM generate_series(1, 45)",),
        True,
    ),
    Fault(
        "F15", "batch_import_midnight",
        "Thirty-five orders were all stamped at exactly 00:00:00 nine days ago, a pattern that looks "
        "like a batch import rather than normal traffic.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((20 + random()*50)::numeric, 2), "
         "date_trunc('day', now()) - interval '9 days' FROM generate_series(1, 35)",),
        True,
    ),
    Fault(
        "F16", "orphaned_user_ids",
        "Thirty orders reference user_id 999999, which does not exist in the users table.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 999999, round((20 + random()*50)::numeric, 2), "
         "now() - random()*interval '89 days' FROM generate_series(1, 30)",),
        False,
    ),
    Fault(
        "F17", "moderate_outliers",
        "Fifteen orders have amounts between 130 and 170, well above the usual range of about 15 to 75.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((130 + random()*40)::numeric, 2), "
         "now() - random()*interval '89 days' FROM generate_series(1, 15)",),
        True,
    ),
    Fault(
        "F18", "timestamp_offset",
        "Timestamps for orders from the last 60 days are shifted forward by eight hours.",
        ("UPDATE orders SET created_at = created_at + interval '8 hours' "
         "WHERE created_at >= now() - interval '60 days'",),
        False,
    ),
    Fault(
        "F19", "todays_orders_missing",
        "No orders exist for today. Orders were deleted from the start of the current day onward.",
        ("DELETE FROM orders WHERE created_at >= date_trunc('day', now())",),
        # check_row_count_trend deliberately excludes today (a partial day always looks
        # like a drop otherwise -- see mcp_tools.py), so no current tool can see this.
        False,
    ),
    Fault(
        "F20", "mild_staleness",
        "The newest order is five days old, while the older history looks normal.",
        ("DELETE FROM orders WHERE created_at >= date_trunc('day', now()) - interval '5 days'",),
        True,
    ),
)


# Held-out set, written after the v2 prompt was designed but before any v2 run. These faults
# were NOT seen when the prompt changes were made, so they are the only fair check on v2.
HOLDOUT_FAULTS = (
    Fault(
        "F21", "weekend_missing",
        "All orders created on Saturdays and Sundays in the last 28 days are missing. Weekday "
        "volume looks normal.",
        ("DELETE FROM orders WHERE created_at >= now() - interval '28 days' "
         "AND extract(isodow from created_at) IN (6, 7)",),
        True,
    ),
    Fault(
        "F22", "double_counted_day",
        "Every order from one day, 15 days ago, appears twice with identical details, doubling "
        "that day's count.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT user_id, amount, created_at FROM orders "
         "WHERE created_at >= date_trunc('day', now()) - interval '15 days' "
         "AND created_at < date_trunc('day', now()) - interval '14 days'",),
        True,
    ),
    Fault(
        "F23", "amount_cap",
        "Every order above 80.00 has been capped at exactly 80.00, which flattens the top of the "
        "amount distribution.",
        ("UPDATE orders SET amount = 80.00 WHERE amount > 80",),
        False,
    ),
    Fault(
        "F24", "invalid_user_id_zero",
        "Forty orders have user_id 0, which is not a valid user id.",
        ("UPDATE orders SET user_id = 0 WHERE id IN "
         "(SELECT id FROM orders ORDER BY random() LIMIT 40)",),
        False,
    ),
    Fault(
        "F25", "null_timestamps",
        "Twenty-five orders have a NULL created_at.",
        ("UPDATE orders SET created_at = NULL WHERE id IN "
         "(SELECT id FROM orders ORDER BY random() LIMIT 25)",),
        False,
    ),
    Fault(
        "F26", "recent_scale_error",
        "Every order from the last three days has an amount 100 times too small, as if dollars were "
        "stored as cents.",
        ("UPDATE orders SET amount = round((amount / 100)::numeric, 2) "
         "WHERE created_at >= now() - interval '3 days'",),
        True,
    ),
    Fault(
        "F27", "hourly_burst",
        "Thirty orders were created within the same hour, seven days ago, at about 14:00.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((20 + random()*50)::numeric, 2), "
         "date_trunc('day', now()) - interval '7 days' + interval '14 hours' + random()*interval '59 minutes' "
         "FROM generate_series(1, 30)",),
        True,
    ),
    Fault(
        "F28", "recent_rounding",
        "Amounts for orders from the last 10 days have been rounded to whole dollars, while older "
        "orders keep their cents.",
        ("UPDATE orders SET amount = round(amount) WHERE created_at >= now() - interval '10 days'",),
        False,
    ),
    Fault(
        "F29", "small_future_dated",
        "Three orders are dated two days in the future.",
        ("INSERT INTO orders (user_id, amount, created_at) "
         "SELECT 1 + floor(random()*60)::int, round((20 + random()*50)::numeric, 2), "
         "now() + interval '2 days' FROM generate_series(1, 3)",),
        True,
    ),
    Fault(
        "F30", "midday_gap",
        "Orders created between noon and 6 pm are missing for the last 30 days. The rest of each "
        "day is normal.",
        ("DELETE FROM orders WHERE created_at >= now() - interval '30 days' "
         "AND extract(hour from created_at) BETWEEN 12 AND 17",),
        False,
    ),
)
