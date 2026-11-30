"""
demo_data.py

The made-up shop a demo-mode server starts with (see DEMO_MODE in
config.py): farm and auto spare parts, two weeks of small sales and restocks
so "300 bolt? Sahi hai?" has a usual quantity to compare against, and a few
items already running low. Only ever written into an EMPTY business 1, so it
can never mix with real stock.
"""

import random
from datetime import datetime, timedelta, timezone

from . import business, config, inventory_db

# Made-up seller details printed on the sample shop's bills.
SELLER = {
    "name": "Demo Auto Spares", "street": "Shop 4, Main Bazaar Road", "city": "Nashik",
    "state": "Maharashtra", "postal_code": "422001", "phone": "+91 90000 00000",
    "default_tax_rate": 18, "terms": "Sample bill from a demo shop. Not a real invoice.",
}

# name, category, starting stock, cost price, sale price, reorder level
ITEMS = [
    ("OIL FILTER", "Filters", 30, 110, 150, 8),
    ("AIR FILTER", "Filters", 18, 160, 220, 5),
    ("FUEL FILTER", "Filters", 4, 90, 130, 6),
    ("BOLT 10MM", "Bolts & Nuts", 400, 3, 5, 50),
    ("BOLT 12MM", "Bolts & Nuts", 300, 4, 6, 50),
    ("BOLT 16MM", "Bolts & Nuts", 150, 6, 9, 30),
    ("NUT 12MM", "Bolts & Nuts", 350, 1.5, 3, 50),
    ("V-BELT A-42", "Belts", 12, 160, 220, 4),
    ("V-BELT B-50", "Belts", 3, 240, 320, 4),
    ("BEARING 6204", "Bearings", 25, 85, 120, 6),
    ("BEARING 6205", "Bearings", 20, 95, 135, 6),
    ("GREASE 1KG", "Lubricants", 15, 180, 240, 5),
    ("ENGINE OIL 1L", "Lubricants", 40, 260, 330, 10),
    ("SPARK PLUG", "Engine", 2, 70, 110, 5),
    ("CLUTCH PLATE", "Engine", 6, 650, 850, 2),
    ("HYDRAULIC HOSE 1M", "Hydraulics", 10, 300, 420, 3),
]

# Usual sale sizes, so the large-quantity check has history to go on.
TYPICAL_SALE = {
    "BOLT 10MM": (4, 12), "BOLT 12MM": (2, 10), "BOLT 16MM": (2, 6), "NUT 12MM": (4, 12),
    "OIL FILTER": (1, 3), "AIR FILTER": (1, 2), "ENGINE OIL 1L": (1, 4),
    "BEARING 6204": (1, 2), "BEARING 6205": (1, 2), "GREASE 1KG": (1, 2),
    "V-BELT A-42": (1, 2),
}


def seed_demo_shop(days=14, seed=7):
    """Fills business 1 with the sample shop if it has no products yet.
    Returns how many products were added (0 if it already had some)."""
    with inventory_db.business_scope(config.LEGACY_BUSINESS_ID, actor="demo-seed"):
        if inventory_db.list_inventory():
            return 0

        # A made-up seller, so the sample shop can make real bills.
        business.update_business(config.LEGACY_BUSINESS_ID, SELLER, actor="demo-seed")

        for name, category, qty, cost, price, reorder in ITEMS:
            inventory_db.add_item(
                name, category=category, initial_quantity=qty,
                cost_price=cost, sale_price=price, reorder_threshold=reorder,
            )

        rng = random.Random(seed)
        # Local midnight today, in UTC: every sample entry lands before it.
        midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        start_of_today = midnight.astimezone(timezone.utc)
        backdate = []

        for day in range(days, 0, -1):
            for name in rng.sample(sorted(TYPICAL_SALE), 4):
                low, high = TYPICAL_SALE[name]
                stock = inventory_db.check_stock(name)["current_quantity"]
                qty = min(rng.randint(low, high), int(stock) - 1)

                if qty < 1:
                    continue

                price = next(item[4] for item in ITEMS if item[0] == name)
                result = inventory_db.record_sale(name, qty, unit_price=price)
                when = start_of_today - timedelta(days=day - 1, hours=rng.randint(2, 10))
                backdate.append((result["transaction_id"], when))

            if day % 5 == 0:
                result = inventory_db.record_restock("BOLT 10MM", 50, note="Supplier delivery")
                backdate.append((result["transaction_id"], start_of_today - timedelta(days=day - 1, hours=11)))

        # The ledger stamps entries with the current time; move the sample
        # history back into the past two weeks so "aaj ki sale" starts empty.
        with inventory_db._connect() as conn:
            conn.executemany(
                "UPDATE transactions SET created_at = ? WHERE id = ?",
                [(when.isoformat(), txn_id) for txn_id, when in backdate],
            )
            conn.commit()

        return len(ITEMS)
