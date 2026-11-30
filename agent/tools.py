# tools.py
#
# The entire tool surface for this agent -- inventory only. No files, no
# shell, no video, no memory-facts: those belong to a different agent
# (~/ai-agent), not this one. Keeping this list small and domain-only is
# deliberate -- see the project README for why.

import math

from . import billing, inventory_db, quantities
from .approval import ApprovalPolicy
from .approval_manager import ApprovalManager
from .config import LARGE_QUANTITY_FACTOR, LARGE_QUANTITY_MIN, LARGE_QUANTITY_NO_HISTORY

# Arguments that are personal data and must never reach the console, the
# run trace (logs/<run_id>.json) or the monitoring database. The tool still
# receives them; only what is written down about the call hides them.
SENSITIVE_ARGUMENTS = {"finalize_sale": ("buyer",)}


def redact_arguments(tool_name, arguments):
    hidden = SENSITIVE_ARGUMENTS.get(tool_name)

    if not hidden or not isinstance(arguments, dict):
        return arguments

    return {
        key: ("[redacted]" if key in hidden and value else value)
        for key, value in arguments.items()
    }


def tool_result(success, output=None, error=None, denied=False):
    return {
        "success": success,
        "output": output,
        "error": error,
        "denied": denied,
    }


def _wrap(fn, **kwargs):
    try:
        output = fn(**kwargs)
        return tool_result(success=True, output=output)
    except Exception as exc:
        return tool_result(success=False, error=str(exc))


def rename_item_tool(item, new_name):
    return _wrap(inventory_db.rename_item, old_name=item, new_name=new_name)


def set_category_tool(item, category):
    return _wrap(inventory_db.set_category, item_name=item, category=category)


def set_price_tool(item, cost_price=None, sale_price=None):
    return _wrap(
        inventory_db.set_price,
        item_name=item,
        cost_price=cost_price,
        sale_price=sale_price,
    )


def set_image_tool(item, image_path):
    return _wrap(inventory_db.set_image, item_name=item, image_path=image_path)


def add_item_tool(
    name,
    category=None,
    unit="each",
    initial_quantity=0,
    cost_price=None,
    sale_price=None,
    reorder_threshold=None,
    image_path=None,
):
    return _wrap(
        inventory_db.add_item,
        name=name,
        category=category,
        unit=unit,
        initial_quantity=initial_quantity,
        cost_price=cost_price,
        sale_price=sale_price,
        reorder_threshold=reorder_threshold,
        image_path=image_path,
    )


def search_items_tool(query):
    return _wrap(inventory_db.search_items, query=query)


def finalize_sale_tool(lines, tax_rate=None, buyer=None, request_id=None):
    return _wrap(
        billing.finalize_sale,
        lines=lines, tax_rate=tax_rate, buyer=buyer, request_id=request_id,
    )


def resolve_quantity(quantity, quantity_spoken=None):
    """
    The number to record, and an error message if there isn't one. The
    owner's own words ("do darjan") are converted here, deterministically,
    and win over the number the model worked out -- the model is right most
    of the time, the parser every time it answers at all. A plain number is
    passed through untouched (the inventory functions validate it).
    """
    from_words = quantities.parse_quantity(quantity_spoken) if quantity_spoken else None

    if from_words is not None:
        return from_words, None

    if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
        return quantity, None

    if isinstance(quantity, str):
        try:
            number = float(quantity.strip())
        except ValueError:
            number = quantities.parse_quantity(quantity)

        if number is not None and math.isfinite(number):
            return number, None

    shown = quantity_spoken or quantity
    return None, (
        f"Couldn't understand the quantity {shown!r}. Ask the owner how many, as a number."
    )


def _large_quantity(item, quantity, txn_type):
    """
    Details for the "300 bolt? Sahi hai?" question when this sale or restock
    is far bigger than usual for the item, else None. A sale bigger than the
    stock is left to record_sale, which refuses it with a clearer reason.
    """
    try:
        context = inventory_db.quantity_context(item, txn_type)
    except inventory_db.ItemNotFound:
        return None

    if txn_type == "sale" and quantity > context["current_quantity"]:
        return None

    if quantity < LARGE_QUANTITY_MIN:
        return None

    typical = context["typical"]

    if typical is None:
        unusual = quantity >= LARGE_QUANTITY_NO_HISTORY
    else:
        unusual = quantity >= LARGE_QUANTITY_FACTOR * typical

    if not unusual:
        return None

    return {
        "item": item,
        "quantity": quantity,
        "type": txn_type,
        "typical": typical,
        "unit": context["unit"],
    }


def _record_with_checks(fn, txn_type, item, quantity, quantity_spoken, confirmed, **kwargs):
    amount, error = resolve_quantity(quantity, quantity_spoken)

    if error:
        return tool_result(success=False, error=error)

    if confirmed is not True:
        large = _large_quantity(item, amount, txn_type)

        if large:
            result = tool_result(
                success=False,
                output=large,
                error=(
                    f"Not recorded yet: {amount} is much more than a usual {txn_type} of "
                    f"'{item}'. The owner must confirm it first."
                ),
            )
            result["needs_confirmation"] = True
            return result

    result = _wrap(fn, item_name=item, quantity=amount, **kwargs)

    if result["success"] and quantity_spoken and isinstance(result["output"], dict):
        result["output"]["quantity_from_words"] = quantity_spoken

    return result


def record_sale_tool(item, quantity=None, unit_price=None, note=None, quantity_spoken=None, confirmed=False):
    return _record_with_checks(
        inventory_db.record_sale, "sale", item, quantity, quantity_spoken, confirmed,
        unit_price=unit_price, note=note,
    )


def record_restock_tool(item, quantity=None, unit_cost=None, note=None, quantity_spoken=None, confirmed=False):
    return _record_with_checks(
        inventory_db.record_restock, "restock", item, quantity, quantity_spoken, confirmed,
        unit_cost=unit_cost, note=note,
    )


def adjust_stock_tool(item, new_quantity, reason):
    if isinstance(new_quantity, str):
        amount, error = resolve_quantity(new_quantity)

        if error:
            return tool_result(success=False, error=error)

        new_quantity = amount

    return _wrap(
        inventory_db.adjust_stock,
        item_name=item,
        new_quantity=new_quantity,
        reason=reason,
    )


def add_alias_tool(item, alias):
    return _wrap(inventory_db.add_alias, item_name=item, alias=alias)


def remove_alias_tool(alias):
    return _wrap(inventory_db.remove_alias, alias=alias)


def check_stock_tool(item):
    return _wrap(inventory_db.check_stock, item_name=item)


def list_inventory_tool():
    return _wrap(inventory_db.list_inventory)


def list_low_stock_tool():
    return _wrap(inventory_db.list_low_stock)


def sales_report_tool(since):
    return _wrap(inventory_db.sales_report, since_iso=since)


TOOL_FUNCTIONS = {
    "add_item": add_item_tool,
    "rename_item": rename_item_tool,
    "set_category": set_category_tool,
    "set_price": set_price_tool,
    # Deliberately has no entry in TOOL_SCHEMAS: only the web UI's photo
    # upload (POST /item/photo) calls this, never the LLM.
    "set_image": set_image_tool,
    # Same: no schema, so the model can never create a bill. Only the guided
    # sale panel's Finalize (POST /sale/finalize) calls it.
    "finalize_sale": finalize_sale_tool,
    "search_items": search_items_tool,
    "record_sale": record_sale_tool,
    "record_restock": record_restock_tool,
    "adjust_stock": adjust_stock_tool,
    "check_stock": check_stock_tool,
    "list_inventory": list_inventory_tool,
    "list_low_stock": list_low_stock_tool,
    "sales_report": sales_report_tool,
    "add_alias": add_alias_tool,
    "remove_alias": remove_alias_tool,
}

# Shared by record_sale and record_restock.
_QUANTITY_SPOKEN_SCHEMA = {
    "type": "string",
    "description": (
        "The quantity exactly as the owner said it, when they said it in "
        "words rather than digits, e.g. 'do darjan', 'dedh sau', 'aadha', "
        "'teen sau pachaas'. Only the quantity words, not the product. The "
        "app converts it to a number itself."
    ),
}
_CONFIRMED_SCHEMA = {
    "type": "boolean",
    "description": (
        "Leave this out. Set true ONLY when the app said a quantity was "
        "unusually large and the owner has since clearly said yes to that "
        "exact item and quantity."
    ),
}


TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "add_item",
            "description": (
                "Register a new catalog item. Use this only when the item "
                "genuinely doesn't exist yet -- check with search_items "
                "first. Price fields are optional; leave them out if the "
                "user doesn't want to track cost/margin for this item."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The item's name, used as its unique identifier.",
                    },
                    "category": {
                        "type": "string",
                        "description": "Optional free-text category, e.g. 'tractor part'.",
                    },
                    "unit": {
                        "type": "string",
                        "description": "Unit of measure, e.g. 'each', 'kg', 'litre'. Defaults to 'each'.",
                    },
                    "initial_quantity": {
                        "type": "number",
                        "description": "Starting stock count, if known. Defaults to 0.",
                    },
                    "cost_price": {
                        "type": "number",
                        "description": "What this item costs to acquire, if the user wants margin tracking.",
                    },
                    "sale_price": {
                        "type": "number",
                        "description": "What this item sells for, if the user wants margin tracking.",
                    },
                    "reorder_threshold": {
                        "type": "number",
                        "description": "Stock level at or below which this item shows up as low-stock.",
                    },
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rename_item",
            "description": (
                "Corrects an existing item's name -- quantity, price, "
                "and its transaction history are untouched, only the "
                "label changes. Use this when an item's stored name "
                "turns out to be wrong, ambiguous, or was misread "
                "during an import (e.g. the owner says 'that part is "
                "actually called X, not Y'). Resolve the exact current "
                "name with search_items first if there's any doubt."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact current stored name.",
                    },
                    "new_name": {
                        "type": "string",
                        "description": "The corrected name to rename it to.",
                    },
                },
                "required": ["item", "new_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_category",
            "description": (
                "Corrects an existing item's category -- quantity, "
                "price, name, and transaction history are untouched. "
                "Use this when the owner says an item's category is "
                "wrong or missing (e.g. a bulk import that missed the "
                "product-family heading a part belongs to)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact current stored name.",
                    },
                    "category": {
                        "type": "string",
                        "description": "The corrected category.",
                    },
                },
                "required": ["item", "category"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_price",
            "description": (
                "Corrects an existing item's cost and/or sale price -- "
                "quantity, name, category, and transaction history are "
                "untouched. Use this when the owner says a price is "
                "wrong or has changed (e.g. 'oil filter ab 150 ka hai'). "
                "Give only the field(s) actually changing; the other is "
                "left as-is."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact stored name (resolve with search_items first).",
                    },
                    "cost_price": {
                        "type": "number",
                        "description": "The corrected cost price, if that's what changed.",
                    },
                    "sale_price": {
                        "type": "number",
                        "description": "The corrected sale price, if that's what changed.",
                    },
                },
                "required": ["item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_items",
            "description": (
                "Fuzzy-search the catalog by name or category. ALWAYS call "
                "this to resolve a spoken/typed item description to its "
                "exact stored name before calling record_sale, "
                "record_restock, adjust_stock, or check_stock -- never "
                "guess the exact name."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Part of the item's name or category to search for.",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_sale",
            "description": "Record that some quantity of an item was sold, decreasing its stock.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact stored name (resolve with search_items first).",
                    },
                    "quantity": {
                        "type": "number",
                        "description": "How many units were sold, as a number.",
                    },
                    "quantity_spoken": _QUANTITY_SPOKEN_SCHEMA,
                    "confirmed": _CONFIRMED_SCHEMA,
                    "unit_price": {
                        "type": "number",
                        "description": "Price per unit for this sale, if known.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional free-text note about this sale.",
                    },
                },
                "required": ["item", "quantity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "start_sale",
            "description": (
                "Open the guided sale / billing FORM on the owner's screen. "
                "Only when the owner explicitly asks for the form or panel "
                "('sale form kholo', 'open the sale panel'). For a bill said "
                "by voice ('bill banao', 'is customer ka bill') use draft_bill "
                "instead. It only opens the form; you cannot create or "
                "finalize a bill, so never say a bill was made."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "product_hint": {
                        "type": "string",
                        "description": "A product the owner already mentioned, to pre-fill the panel's search box. Optional.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_restock",
            "description": "Record new stock coming in for an item, increasing its stock.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact stored name (resolve with search_items first).",
                    },
                    "quantity": {
                        "type": "number",
                        "description": "How many units came in, as a number.",
                    },
                    "quantity_spoken": _QUANTITY_SPOKEN_SCHEMA,
                    "confirmed": _CONFIRMED_SCHEMA,
                    "unit_cost": {
                        "type": "number",
                        "description": "Cost per unit for this restock, if known.",
                    },
                    "note": {
                        "type": "string",
                        "description": "Optional free-text note, e.g. supplier name.",
                    },
                },
                "required": ["item", "quantity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "adjust_stock",
            "description": (
                "Correct an item's stock count directly, e.g. after a "
                "miscount or finding damaged goods -- NOT for a normal "
                "sale or restock, those have their own tools. A reason is "
                "required every time, since this is the audit-trail tool "
                "for 'something doesn't match reality.'"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact stored name (resolve with search_items first).",
                    },
                    "new_quantity": {
                        "type": "number",
                        "description": "The corrected, actual stock count.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why the count is being corrected -- required.",
                    },
                },
                "required": ["item", "new_quantity", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_stock",
            "description": "Look up one item's current quantity and its recent transaction history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The item's exact stored name (resolve with search_items first).",
                    },
                },
                "required": ["item"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_inventory",
            "description": "List every item in the catalog with its current quantity.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_low_stock",
            "description": "List items at or below their reorder threshold.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sales_report",
            "description": (
                "Summarize sales (quantity and, where prices are known, "
                "revenue) since a given point in time. Resolve relative "
                "language like 'this week' or 'this month' into an "
                "absolute ISO 8601 datetime yourself first, using the "
                "current time you've been given -- never pass the "
                "relative phrase through as-is."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "since": {
                        "type": "string",
                        "description": "Absolute ISO 8601 datetime to report sales from.",
                    },
                },
                "required": ["since"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_bill",
            "description": (
                "Show a bill DRAFT in the chat for the owner to review: the "
                "products, quantities and sale prices they said for a bill "
                "('bill banao: 2 oil filter 150 ke, 5 bolt 12mm'). It writes "
                "nothing -- the owner checks it and presses 'Bill banao' "
                "themselves, which makes the bill. Pass EVERY line of the "
                "bill: when a draft is already on screen (the message says "
                "so) and the owner adds, removes or changes something, send "
                "the whole updated list; a change to a product already on the "
                "bill edits that line (one line per product), it does not add "
                "another. Use exact product names from "
                "search_items. Leave unit_price out to use the product's "
                "sale price; set it when the owner says a rate. Never say "
                "a bill was made."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item": {"type": "string", "description": "Exact product name."},
                                "quantity": {"type": "number"},
                                "quantity_spoken": {
                                    "type": "string",
                                    "description": "The owner's own words for the quantity if said in words ('do darjan').",
                                },
                                "unit_price": {
                                    "type": "number",
                                    "description": "Rate per unit in rupees, only if the owner said one.",
                                },
                            },
                            "required": ["item", "quantity"],
                        },
                    },
                },
                "required": ["lines"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_which_item",
            "description": (
                "Ask the owner which product they mean, as tappable buttons. "
                "Use it whenever their words could mean more than one product "
                "(search_items found several plausible matches, e.g. 'bolt' "
                "matching three sizes) before recording anything or answering "
                "about one of them. Never pick one yourself and never list the "
                "options in your reply text -- the app shows them as buttons, "
                "and the owner's tap (or spoken answer) comes back as their "
                "next message."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "A short question in the owner's language, e.g. 'Kaunsa bolt?'.",
                    },
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The exact stored names of the candidate products (2 to 8), from search_items.",
                    },
                },
                "required": ["question", "options"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_alias",
            "description": (
                "Save another name the owner uses for an existing product, so "
                "saying or typing that name finds it next time. Use it when "
                "the owner says what they call a product, e.g. 'isko patta "
                "bolte hain', 'we call the A-42 belt patta', 'jab main X "
                "bolun to Y samajhna'. Resolve the product's exact stored "
                "name with search_items first. Say back what was saved."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item": {
                        "type": "string",
                        "description": "The product's exact stored name.",
                    },
                    "alias": {
                        "type": "string",
                        "description": "The other name, as the owner says it, e.g. 'patta'.",
                    },
                },
                "required": ["item", "alias"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_alias",
            "description": "Forget another name that was saved for a product, when the owner says it was wrong.",
            "parameters": {
                "type": "object",
                "properties": {
                    "alias": {
                        "type": "string",
                        "description": "The other name to forget.",
                    },
                },
                "required": ["alias"],
            },
        },
    },
]


class ToolManager:
    def __init__(self):
        self.approval_policy = ApprovalPolicy()
        self.approval_manager = ApprovalManager()
        self.functions = TOOL_FUNCTIONS
        self.logger = None

    def set_logger(self, logger):
        self.logger = logger

    def execute(self, tool_name, arguments):
        result = self._execute(tool_name, arguments)

        if self.logger:
            self.logger.log_tool_call(
                tool_name, redact_arguments(tool_name, arguments), result
            )

        return result

    def _execute(self, tool_name, arguments):
        policy = self.approval_policy.check(tool_name)

        if not policy["allowed"] and not policy["requires_approval"]:
            return tool_result(success=False, error=policy["reason"])

        if policy["requires_approval"]:
            approved = self.approval_manager.request_approval(
                tool_name, redact_arguments(tool_name, arguments)
            )

            if not approved:
                return tool_result(
                    success=False,
                    error=f"Tool '{tool_name}' was denied by the user.",
                    denied=True,
                )

        function = self.functions.get(tool_name)

        if function is None:
            return tool_result(success=False, error=f"Tool not found: {tool_name}")

        try:
            result = function(**arguments)
            return (
                result
                if isinstance(result, dict)
                else tool_result(success=True, output=result)
            )
        except Exception as exc:
            return tool_result(success=False, error=str(exc))
