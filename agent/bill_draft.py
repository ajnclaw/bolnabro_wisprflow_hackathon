"""
bill_draft.py

A bill built by voice, in the chat: the owner says what was sold ("bill
banao: 2 oil filter 150 ke, 5 bolt 12mm"), the app shows the lines with
prices and totals for review, and only the owner's "Bill banao" button makes
the real bill (POST /sale/finalize -> billing.finalize_sale, which prices and
checks everything again and writes bill, ledger and stock in one step).

Nothing here writes anything. build_draft turns spoken lines into exact
products, quantities and prices of the current business, or says what is
missing (an unknown or ambiguous product, no price, not enough stock).
"""

import json
from decimal import Decimal

from . import billing, business, inventory_db, offline, quantities
from .tools import resolve_quantity

MAX_DRAFT_LINES = 30


class DraftProblem:
    """One thing the owner has to sort out before the draft can be shown."""

    def __init__(self, message, choices=None):
        self.message = message
        self.choices = choices or []

    def as_dict(self):
        return {"message": self.message, "choices": self.choices}


def _find_item(name, catalog):
    """The product a spoken/typed name means: an exact name or other name
    first, then the offline matcher. Returns (item, problem)."""
    wanted = offline._norm(name)

    if not wanted:
        return None, DraftProblem("Ek line mein product ka naam nahi hai.")

    for item in catalog:
        names = [item["name"], *item.get("aliases", [])]

        if any(offline._norm(n) == wanted for n in names):
            return item, None

    items, _ = offline.match_items(name, catalog)

    if len(items) == 1:
        return items[0], None

    if len(items) > 1:
        options = [i["name"] for i in items[: offline.MAX_CHOICES]]
        return None, DraftProblem(f"'{name}' se kaunsa product?", options)

    return None, DraftProblem(f"'{name}' naam ka product nahi mila.")


def _money(paise):
    return float(billing.paise_to_rupees(paise))


def build_draft(lines):
    """
    lines: [{item, quantity?, quantity_spoken?, unit_price?}] as spoken.
    Returns (draft, problems). draft is None unless every line resolved.
    """
    if not isinstance(lines, list) or not lines:
        return None, [DraftProblem("Bill mein kya kya hai? Product, quantity aur rate boliye.")]

    if len(lines) > MAX_DRAFT_LINES:
        return None, [DraftProblem(f"Ek bill mein {MAX_DRAFT_LINES} se zyada lines nahi.")]

    catalog = offline._catalog()
    problems = []
    resolved = []

    for raw in lines:
        if not isinstance(raw, dict):
            problems.append(DraftProblem("Ek line samajh nahi aayi."))
            continue

        item, problem = _find_item(str(raw.get("item") or ""), catalog)

        if problem:
            problems.append(problem)
            continue

        quantity, error = resolve_quantity(raw.get("quantity"), raw.get("quantity_spoken"))

        if error or quantity is None or not 0 < quantity <= billing.MAX_QUANTITY:
            problems.append(DraftProblem(f"{item['name']} kitne? Quantity boliye."))
            continue

        price = raw.get("unit_price")

        if price in (None, ""):
            price = item.get("sale_price")
        else:
            price, error = resolve_quantity(price)

            if error:
                price = None

        if price is None or not 0 <= price <= billing.MAX_UNIT_PRICE:
            problems.append(DraftProblem(f"{item['name']} ka rate kya hai? Sale price set nahi hai."))
            continue

        resolved.append((item, quantity, price))

    if problems:
        return None, problems

    # Several lines of one product share its stock.
    wanted = {}

    for item, quantity, _ in resolved:
        wanted[item["id"]] = wanted.get(item["id"], 0) + quantity

    for item, _, _ in resolved:
        if wanted[item["id"]] > item["current_quantity"]:
            problems.append(DraftProblem(
                f"{item['name']} sirf {quantities.format_quantity(item['current_quantity'])} "
                f"stock mein hai, {quantities.format_quantity(wanted[item['id']])} nahi bik sakte."
            ))
            wanted[item["id"]] = -1  # report once

    if problems:
        return None, problems

    seller = business.get_business(inventory_db.current_business_id()) or {}
    tax_rate = Decimal(str(seller.get("default_tax_rate") or 0))
    out_lines = []
    amounts = []

    for item, quantity, price in resolved:
        unit_paise = billing.to_paise(price)
        parsed = {"quantity": Decimal(str(quantity)), "discount_type": None, "discount_value": None}
        gross, discount, net = billing.price_line(parsed, unit_paise, len(out_lines) + 1)
        amounts.append((gross, discount, net))
        out_lines.append({
            "item_id": item["id"],
            "item": item["name"],
            "unit": item.get("unit") or "each",
            "quantity": quantity,
            "unit_price": float(price),
            "amount": _money(net),
            "in_stock": item["current_quantity"],
        })

    totals = billing.compute_totals(amounts, tax_rate)

    draft = {
        "lines": out_lines,
        "tax_rate": float(tax_rate),
        "subtotal": _money(totals["subtotal_paise"]),
        "tax": _money(totals["tax_paise"]),
        "total": _money(totals["total_paise"]),
    }
    return draft, []


def summary(draft):
    """The draft read back in one sentence (shown and spoken)."""
    parts = [
        f"{quantities.format_quantity(line['quantity'])} {line['item']} x Rs {quantities.format_quantity(line['unit_price'])}"
        for line in draft["lines"]
    ]
    total = f"Rs {draft['total']:,.2f}".replace(".00", "")
    tax = f" ({quantities.format_quantity(draft['tax_rate'])}% tax ke saath)" if draft["tax_rate"] else ""
    return (
        "Bill ka draft: " + ", ".join(parts) + f". Total {total}{tax}. "
        "Check karke 'Bill banao' dabaiye, ya boliye kya badalna hai."
    )


def describe_for_model(draft):
    """The draft as plain text for the AI's prompt, so "aur 3 nut bhi" or
    "oil filter 140 ka karo" can edit it."""
    lines = "; ".join(
        f"{line['item']} qty {quantities.format_quantity(line['quantity'])} "
        f"@ Rs {quantities.format_quantity(line['unit_price'])}"
        for line in draft["lines"]
    )
    as_json = json.dumps([
        {"item": line["item"], "quantity": line["quantity"], "unit_price": line["unit_price"]}
        for line in draft["lines"]
    ])
    first = draft["lines"][0]
    example = json.dumps({"item": first["item"], "quantity": first["quantity"], "unit_price": first["unit_price"] + 5})
    return (
        f"(Bill draft currently on screen, not yet made: {lines}. If the owner is "
        f"changing this bill, call draft_bill with these lines, changes applied: "
        f"{as_json}. One line per product: a new rate or quantity for a product "
        f"already listed edits its line in place, e.g. \"{first['item']} "
        f"{quantities.format_quantity(first['unit_price'] + 5)} ka karo\" -> {example}. "
        f"Add a line only for a product not yet on the bill.)"
    )


def duplicate_products(lines):
    """Product names listed more than once (spelling/case ignored)."""
    seen, repeated = set(), []

    for raw in lines if isinstance(lines, list) else []:
        key = offline._norm(str(raw.get("item") or "")) if isinstance(raw, dict) else ""

        if key and key in seen and raw["item"] not in repeated:
            repeated.append(raw["item"])

        seen.add(key)

    return repeated


def current_draft(history, look_back=6):
    """The latest bill draft in the conversation that wasn't made or
    cancelled since, else None."""
    regular = [turn for turn in (history or []) if "summary" not in turn]

    for turn in reversed(regular[-look_back:]):
        if turn.get("bill_done"):
            return None
        if turn.get("bill_draft"):
            return turn["bill_draft"]

    return None
