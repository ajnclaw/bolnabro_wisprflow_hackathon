"""
offline.py

Understands the everyday shop sentences without any AI model, so the app is
useful with no API key (a fresh clone, `docker compose up`) and keeps working
when the AI provider fails or hits its rate limit:

    "2 bolt bik gaye"              sale     (several bolts -> tap-to-choose buttons)
    "do darjan oil filter aaye"    restock  (24, from agent/quantities.py)
    "300 BOLT 16MM bik gaye"       sale     (unusually large -> "Sahi hai?" buttons)
    "BOLT 12MM kitna hai"          stock check
    "kya khatam ho raha hai"       low stock
    "aaj ki sale"                  today's sales
    "V-BELT A-42 ko patta bolte hain"   teach another name

Every change goes through the same tools as the AI path (tools.py via the
ToolManager), so the large-quantity check, the Undo button and the logging
work exactly the same. Anything else gets a short "say it like this" reply.
"""

import re
import unicodedata
from datetime import datetime, timezone

from . import inventory_db, quantities

MAX_CHOICES = 8

SALE_WORDS = {
    "bik", "bika", "biki", "bike", "bikey", "bikaa", "bech", "becha", "beche", "bechi",
    "bechaa", "becho", "sold", "sell", "sale", "बिक", "बिका", "बिकी", "बिके", "बेचा",
    "बेचे", "बेची",
}
RESTOCK_WORDS = {
    "aaye", "aaya", "aayi", "aai", "aye", "aya", "ayi", "aagaye", "aagaya", "aagayi",
    "mangaye", "mangaya", "mangwaye", "mangwaya", "kharide", "kharida", "kharidi",
    "restock", "restocked", "received", "arrived", "आए", "आये", "आया", "आई", "मंगाए",
    "खरीदे", "खरीदा",
}
STOCK_WORDS = {
    "kitna", "kitne", "kitni", "bacha", "bache", "bachi", "stock", "how", "many",
    "check", "कितना", "कितने", "कितनी", "बचा", "बचे", "स्टॉक",
}
LOW_PHRASES = ("khatam", "kam ho", "kam hai", "low stock", "reorder", "mangana", "खत्म", "कम")
LIST_PHRASES = ("sab dikhao", "sabhi item", "saara stock", "poora stock", "inventory", "list")
TODAY_SALES_PHRASES = (
    "aaj ki sale", "aaj ka sale", "aaj kitna bika", "aaj kya bika", "aaj ki bikri",
    "sales today", "today's sales", "today sales", "आज की सेल", "आज कितना बिका",
)
YES_WORDS = {"haan", "ha", "han", "haa", "ji", "yes", "sahi", "theek", "thik", "ok", "okay", "हाँ", "हां", "जी"}
NO_WORDS = {"nahi", "nahin", "na", "no", "mat", "galat", "cancel", "नहीं", "मत"}
# Words that never name a product, ignored when matching names and numbers.
FILLER_WORDS = {
    "gaye", "gaya", "gayi", "gae", "ho", "hai", "hain", "he", "ka", "ki", "ke", "ko",
    "aur", "and", "the", "of", "piece", "pieces", "pcs", "pc", "nag", "unit", "units",
    "bhai", "ji", "abhi", "aaj", "kar", "do", "diye", "diya", "गए", "गया", "है", "हैं",
}
ALIAS_PATTERN = re.compile(
    r"^(?P<item>.+?)\s+(?:ko|को)\s+(?:hum\s+|log\s+|हम\s+)?(?P<alias>.+?)\s+"
    r"(?:bhi\s+)?(?:bolte|kehte|bulate|बोलते|कहते)(?:\s+(?:hain|hai|हैं|है))?\s*[.!?]*$",
    re.IGNORECASE,
)

HELP_TEXT = (
    "Yeh main samajh nahi paaya. Aise boliye: '2 BOLT 16MM bik gaye', "
    "'do darjan oil filter aaye', 'BOLT 12MM kitna hai', 'kya khatam ho raha hai', "
    "'aaj ki sale'."
)


def _norm(text):
    text = unicodedata.normalize("NFC", text or "").lower()
    return " ".join(re.findall(r"[\wऀ-ॿ]+", text))


def _tokens(text):
    return _norm(text).split()


def _plain(token):
    """'bolts' -> 'bolt', for matching a spoken plural to a product word."""
    if len(token) > 3 and token.endswith("es") and not token.endswith("ses"):
        return token[:-2]
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def _intent(tokens, text_norm):
    if any(phrase in text_norm for phrase in TODAY_SALES_PHRASES):
        return "today_sales"

    words = set(tokens)

    if words & SALE_WORDS or any(t.startswith(("bik", "bech")) for t in tokens):
        return "sale"
    if words & RESTOCK_WORDS or re.search(r"\baa (gaye|gaya|gayi|gae)\b", text_norm):
        return "restock"
    if any(phrase in text_norm for phrase in LOW_PHRASES):
        return "low_stock"
    if words & STOCK_WORDS:
        return "stock"
    if any(phrase in text_norm for phrase in LIST_PHRASES):
        return "list"
    return None


def _catalog():
    """Every product of the current business with its other names."""
    return inventory_db.search_items("")


def match_items(text, catalog=None):
    """
    Products the sentence names, best first, and the words used to name
    them: (items, used_tokens). A whole name or other name said in full wins
    outright; otherwise products are ranked by how many of their words were
    said ("16mm bolt" -> BOLT 16MM, "bolt" -> every bolt).
    """
    catalog = _catalog() if catalog is None else catalog
    tokens = [_plain(t) for t in _tokens(text)]
    joined = " " + " ".join(tokens) + " "
    collapsed = "".join(tokens)
    scored = []

    for item in catalog:
        best, used = 0, set()

        for name in [item["name"], *item.get("aliases", [])]:
            name_tokens = [_plain(t) for t in _tokens(name)]

            if not name_tokens:
                continue

            phrase = " ".join(name_tokens)

            if f" {phrase} " in joined or (len(phrase) > 4 and phrase.replace(" ", "") in collapsed):
                score, hit = 100 + len(phrase), set(name_tokens)
            else:
                hit = {
                    t for t in name_tokens
                    if len(t) >= 2 and t in tokens and t not in FILLER_WORDS
                }
                # A size or number alone ("42", "12mm") is not a product
                # word: "nut 12mm" must not find "BOLT 12MM".
                score = 10 * len(hit) if any(t.isalpha() for t in hit) else 0

            if score > best:
                best, used = score, hit

        if best:
            scored.append((best, item, used))

    if not scored:
        return [], set()

    top = max(score for score, _, _ in scored)
    winners = [(item, used) for score, item, used in scored if score == top]
    used_tokens = set().union(*(used for _, used in winners))

    return [item for item, _ in winners], used_tokens


def find_quantity(text, ignore=()):
    """The amount said in the sentence, leaving out the words that named the
    product ("V-BELT A-42" must not read as 42). None if there isn't one."""
    tokens = [t for t in _tokens(text) if _plain(t) not in ignore]

    for token in tokens:
        if re.fullmatch(r"\d+(?:\.\d+)?", token):
            return float(token) if "." in token else int(token)

    # Longest run of number words: "dedh sau", "teen sau pachaas", "do darjan".
    best = None

    for start in range(len(tokens)):
        for end in range(len(tokens), start, -1):
            # "bech do" / "de do" at the end means "do it", not "two".
            if tokens[start:end] == ["do"] and end == len(tokens):
                continue

            value = quantities.parse_quantity(" ".join(tokens[start:end]))

            if value is not None and value > 0:
                if best is None or end - start > best[0]:
                    best = (end - start, value)
                break

    return best[1] if best else None


def _today_start_iso():
    """Local midnight, written in UTC like the ledger's own timestamps, so the
    string comparison in sales_report is a real time comparison."""
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).isoformat()


class _Turn:
    """Collects what one offline reply returns, in the responder's shape."""

    def __init__(self, tool_manager):
        self.tool_manager = tool_manager
        self.undo = []
        self.items = None

    def run(self, tool_name, **arguments):
        return self.tool_manager.execute(tool_name, arguments)

    def result(self, reply, understood=True, **extra):
        out = {
            "reply": reply,
            "image_path": None,
            "items": self.items,
            "pending_new_item": None,
            "ui_action": None,
            "undo": self.undo or None,
            "choices": None,
            "confirm_action": None,
            "bill_draft": None,
            "understood": understood,
        }
        out.update(extra)
        return out


def _record(turn, tool_name, item, quantity, confirmed=False):
    from .responder import _confirmation_question, _undo_entry

    arguments = {"item": item["name"], "quantity": quantity}

    if tool_name == "record_sale" and item.get("sale_price") is not None:
        arguments["unit_price"] = item["sale_price"]

    result = turn.run(tool_name, **arguments, confirmed=confirmed)

    if result.get("needs_confirmation") and isinstance(result.get("output"), dict):
        details = result["output"]
        question = _confirmation_question(details)
        confirm_arguments = {**arguments, "item": details["item"], "quantity": details["quantity"]}
        return turn.result(question, confirm_action={
            "tool": tool_name, "arguments": confirm_arguments, "question": question,
        })

    if not result.get("success"):
        return turn.result(f"Record nahi hua: {result.get('error')}")

    output = result["output"]
    entry = _undo_entry(tool_name, output)

    if entry:
        turn.undo.append(entry)

    turn.items = inventory_db.refresh_items([item])
    amount = quantities.format_quantity(quantity)
    stock = quantities.format_quantity(output["new_quantity"])

    if tool_name == "record_sale":
        return turn.result(f"{amount} {item['name']} ki sale record ho gayi. Stock ab {stock}.")

    return turn.result(f"{amount} {item['name']} stock mein jud gaye. Stock ab {stock}.")


def _act(turn, intent, text, items, used):
    if not items:
        return turn.result(
            "Yeh product list mein nahi mila. Inventory button se naam dekh lijiye, "
            "ya naam thoda alag boliye."
        )

    if len(items) > 1:
        names = [item["name"] for item in items[:MAX_CHOICES]]
        return turn.result(
            "Kaunsa product?", choices=[{"label": n, "message": n} for n in names],
        )

    item = items[0]

    if intent == "stock":
        result = turn.run("check_stock", item=item["name"])

        if not result.get("success"):
            return turn.result(f"Stock nahi mila: {result.get('error')}")

        output = result["output"]
        turn.items = [output]
        unit = "" if output.get("unit") in (None, "each") else f" {output['unit']}"
        return turn.result(
            f"{output['name']}: {quantities.format_quantity(output['current_quantity'])}{unit} stock mein hai."
        )

    quantity = find_quantity(text, ignore=used)

    if quantity is None:
        verb = "bike" if intent == "sale" else "aaye"
        return turn.result(f"Kitne {item['name']} {verb}? Jaise: '5 {item['name']} {verb}'.")

    tool_name = "record_sale" if intent == "sale" else "record_restock"
    return _record(turn, tool_name, item, quantity)


BILL_WORDS = {"bill", "invoice", "बिल"}
# "aur 3 nut bhi jodo" / "oil filter 145 ka karo" while a draft is on
# screen changes that draft.
_ADD_TO_BILL = re.compile(r"\b(jodo|jod do|jod dijiye|add|bhi|karo|kar do|kardo|badlo|change)\b")
_BILL_FILLER = re.compile(
    r"\b(ka|ki|ke|is|iska|customer|grahak)?\s*(bill|invoice|बिल)\b"
    r"|\b(banao|bana do|banado|banana hai|bana dijiye|mein|me|jodo|jod do|jod dijiye|add karo|add|bhi|daalo"
    r"|karo|kar do|kardo|badlo|change)\b",
    re.IGNORECASE,
)
_SPLIT = re.compile(r",|;|\+|\baur\b|\band\b|\bplus\b|\bऔर\b", re.IGNORECASE)
_PRICE = re.compile(
    r"(?:rs\.?|₹|@|rate)\s*(\d+(?:\.\d+)?)"
    r"|(\d+(?:\.\d+)?)\s*(?:rs|rupaye|rupay|rupees?|रुपये|ke|ka|ki|wala|wale|waala|waale)\b",
    re.IGNORECASE,
)


def bill_draft_module():
    from . import bill_draft
    return bill_draft


def _bill_segments(text):
    """'bill banao 2 oil filter 150 ke aur 5 bolt 12mm' ->
    [(2, 'oil filter', 150), (None, '5 bolt 12mm'... )] as (words, price)."""
    cleaned = _BILL_FILLER.sub(" ", text)
    segments = []

    for part in _SPLIT.split(cleaned):
        part = part.strip(" .")

        if not _norm(part):
            continue

        price = None
        match = _PRICE.search(part)

        if match:
            price = float(match.group(1) or match.group(2))
            part = (part[: match.start()] + " " + part[match.end():]).strip()

        segments.append((part, price))

    return segments


def _line_text(quantity, name, price):
    text = f"{quantities.format_quantity(quantity)} {name}"
    return f"{text} {quantities.format_quantity(price)} ke" if price is not None else text


def _bill(turn, text, history):
    """A bill draft from the owner's words, shown for review (nothing written)."""
    bill_draft = bill_draft_module()
    catalog = _catalog()
    lines, spoken = [], []
    adding = bill_draft.current_draft(history) if _ADD_TO_BILL.search(_norm(text)) else None

    if adding:
        for line in adding["lines"]:
            lines.append({"item": line["item"], "quantity": line["quantity"], "unit_price": line["unit_price"]})
            spoken.append(_line_text(line["quantity"], line["item"], line["unit_price"]))

    segments = _bill_segments(text)

    if not segments and not adding:
        return turn.result("Bill mein kya kya hai? Product, quantity aur rate boliye, jaise: "
                           "'bill banao 2 oil filter 150 ke aur 5 bolt 12mm'.")

    resolved = []

    for words, price in segments:
        items, used = match_items(words, catalog)
        quantity = find_quantity(words, ignore=used)

        # "oil filter 145 ka karo" with that product already on the bill:
        # change its line instead of adding a second one.
        if adding and len(items) == 1:
            existing = next((l for l in lines if l["item"] == items[0]["name"]), None)

            if existing:
                if quantity is not None:
                    existing["quantity"] = quantity
                if price is not None:
                    existing["unit_price"] = price
                continue

        resolved.append((words, items, quantity or 1, price))

    for index, (words, items, quantity, price) in enumerate(resolved):
        if len(items) == 1:
            continue

        if not items:
            return turn.result(f"'{words}' naam ka product nahi mila. Naam phir se boliye.")

        # Several products match one line: each button sends the whole bill
        # again with that line spelled out.
        def sentence_with(choice):
            parts = [_line_text(l["quantity"], l["item"], l.get("unit_price")) for l in lines]

            for j, (w, its, q, p) in enumerate(resolved):
                if j == index:
                    parts.append(_line_text(q, choice, p))
                elif len(its) == 1:
                    parts.append(_line_text(q, its[0]["name"], p))
                else:
                    # Another unclear line stays as said, asked about next.
                    parts.append(w if p is None else f"{w} {quantities.format_quantity(p)} ke")

            return "bill banao " + ", ".join(parts)

        options = [item["name"] for item in items[:MAX_CHOICES]]
        return turn.result(
            f"'{words}' se kaunsa product?",
            choices=[{"label": name, "message": sentence_with(name)} for name in options],
        )

    for words, items, quantity, price in resolved:
        line = {"item": items[0]["name"], "quantity": quantity}

        if price is not None:
            line["unit_price"] = price

        lines.append(line)

    draft, problems = bill_draft.build_draft(lines)

    if not draft:
        first = problems[0]
        choices = [{"label": c, "message": c} for c in first.choices] or None
        return turn.result(" ".join(p.message for p in problems), choices=choices)

    return turn.result(bill_draft.summary(draft), bill_draft=draft)


def _previous_request(history):
    regular = [t for t in (history or []) if "summary" not in t]
    return regular[-1] if regular else None


def respond(user_input, history, tool_manager):
    """One offline reply, in the same shape as Responder.respond's, plus
    "understood": False when the sentence wasn't one of the known kinds."""
    turn = _Turn(tool_manager)
    text = (user_input or "").strip()
    text_norm = _norm(text)
    tokens = text_norm.split()
    previous = _previous_request(history)

    # "Haan" / "Nahi" to "300 BOLT 16MM? ... Sahi hai?"
    pending = (previous or {}).get("confirm_action")

    if pending and tokens and len(tokens) <= 4:
        if set(tokens) & NO_WORDS:
            return turn.result("Theek hai, kuch record nahi kiya.")

        if set(tokens) & YES_WORDS:
            args = pending.get("arguments") or {}
            catalog = {i["name"]: i for i in _catalog()}
            item = catalog.get(args.get("item"))

            if item and pending.get("tool") in ("record_sale", "record_restock"):
                return _record(turn, pending["tool"], item, args.get("quantity"), confirmed=True)

    alias = ALIAS_PATTERN.match(text)

    if alias:
        items, _ = match_items(alias.group("item"))

        if len(items) == 1:
            result = turn.run("add_alias", item=items[0]["name"], alias=alias.group("alias").strip())

            if result.get("success"):
                return turn.result(
                    f"Theek hai, ab '{alias.group('alias').strip()}' bolne par {items[0]['name']} samjhunga."
                )

            return turn.result(f"Naam save nahi hua: {result.get('error')}")

    if set(tokens) & BILL_WORDS or (
        bill_draft_module().current_draft(history) and _ADD_TO_BILL.search(text_norm)
    ):
        return _bill(turn, text, history)

    intent = _intent(tokens, text_norm)

    if intent == "today_sales":
        result = turn.run("sales_report", since=_today_start_iso())
        report = result.get("output") or {}

        if not report.get("by_item"):
            return turn.result("Aaj abhi tak koi sale record nahi hui.")

        parts = [
            f"{quantities.format_quantity(v['quantity'])} {name}"
            for name, v in sorted(report["by_item"].items(), key=lambda kv: -kv[1]["quantity"])
        ]
        money = report.get("total_revenue")
        total = f" Kul Rs {money:,.0f}." if money else ""
        return turn.result("Aaj ki sale: " + ", ".join(parts[:8]) + "." + total)

    if intent == "low_stock":
        result = turn.run("list_low_stock")
        low = result.get("output") or []

        if not low:
            return turn.result("Koi item khatam nahi ho raha. Sab theek hai.")

        turn.items = low
        return turn.result(f"{len(low)} item kam hain, neeche dekh lijiye.")

    if intent == "list":
        result = turn.run("list_inventory")
        turn.items = result.get("output") or []
        return turn.result(f"Dukaan mein {len(turn.items)} item hain.")

    catalog = _catalog()
    items, used = match_items(text, catalog)

    if intent in ("sale", "restock", "stock"):
        return _act(turn, intent, text, items, used)

    # Just a product name -- a tap on a "Kaunsa product?" button, or the
    # owner answering that question. Finish what the previous message asked.
    if len(items) == 1 and previous:
        before = previous.get("user_input") or ""
        before_norm = _norm(before)
        earlier = _intent(before_norm.split(), before_norm)

        if earlier in ("sale", "restock", "stock"):
            _, before_used = match_items(before, catalog)
            return _act(turn, earlier, before, items, before_used)

    if len(items) == 1:
        return _act(turn, "stock", text, items, used)

    return turn.result(HELP_TEXT, understood=False)
