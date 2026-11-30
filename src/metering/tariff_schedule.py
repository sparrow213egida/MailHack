from bisect import bisect_right
from collections import defaultdict
from operator import itemgetter


def tariff_changes(conn, offices):
    changes = defaultdict(list)
    for row in conn.execute(
        "SELECT office, resource, month, rate FROM office_tariffs ORDER BY office, resource, month"
    ):
        if row["office"] in offices:
            changes[row["office"], row["resource"]].append((row["month"], row["rate"]))
    return changes


def effective_tariff(changes, month):
    """Return the latest change through month. A NULL rate restores the monthly CSV."""
    index = bisect_right(changes, month, key=itemgetter(0))
    return changes[index - 1] if index else (None, None)
