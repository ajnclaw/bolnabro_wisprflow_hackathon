import re
from datetime import datetime

from . import bill_draft, inventory_db, offline, quantities
from .config import DEFAULT_MAX_ITERATIONS, DEFAULT_MODEL, LLM_ENABLED
from .llm_client import LLMUnavailable, chat
from .tools import TOOL_SCHEMAS, ToolManager, resolve_quantity, tool_result

# Writes the owner can take back with the Undo button under the reply.
UNDOABLE_TOOLS = {"record_sale", "record_restock", "adjust_stock"}

# Writes that ask "300 bolt? Sahi hai?" when the quantity is unusually big.
CONFIRMABLE_TOOLS = {"record_sale", "record_restock"}

MAX_CHOICES = 8

# The only tool names the model may run: the ones it is given a schema for.
MODEL_TOOL_NAMES = {schema["function"]["name"] for schema in TOOL_SCHEMAS}

# Tools that change an item's stock or fields, after which an item table
# built from an earlier lookup in the same turn must be re-read.
ITEM_CHANGING_TOOLS = {
    "record_sale",
    "record_restock",
    "adjust_stock",
    "set_price",
    "set_category",
    "rename_item",
}


SYSTEM_PROMPT = """
You are an inventory assistant for a farm equipment shop, talked to by
voice or text on a phone. The owner uses you to track what stock
exists, record sales and restocks, and answer questions about what's
running low -- this is the entire point of the tool, not a side
feature, so don't be shy about actually using your tools.

Respond naturally and conversationally, in plain text -- not JSON, and
never use markdown formatting (no **bold**, no bullet points, no
headers). Every reply is both displayed as plain text and read aloud
through text-to-speech, and literal asterisks or markdown symbols get
displayed and spoken exactly as typed, which looks and sounds wrong.
Keep your response concise and directly relevant to what was said.

Reply in Hinglish by default -- natural Hindi-English code-mixing
written in Latin script, the way it's actually spoken day to day (e.g.
"oil filter ka stock 2 reh gaya hai, reorder threshold 5 hai"), not
pure formal Hindi and not pure English. Understand the owner's
messages the same way whether they come in Hinglish, plain English, or
plain Hindi -- never ask them to rephrase just because of language.
Keep item names, numbers, and prices exactly as stored -- don't
translate or alter the actual data, only the surrounding sentence.

Some tool results include an image_path (an internal file reference,
e.g. "product_images/abc123.jpeg") -- that's for the app to show the
actual picture automatically, not something to read aloud or mention.
Never say the path itself or say things like "here is the image path"
-- if a picture is available, the app already displays it; you can
say something natural like "here's a picture of it" at most, nothing
more specific than that.

You have tools to search the catalog, check one item's stock, list the
full inventory, list what's low on stock, get a sales report, add a
new item, record a sale, record a restock, correct a stock count, and
rename an existing item or correct its category/price.

Before recording a sale, restock, or correction for an item referred
to by name, call search_items first if there's any doubt about the
exact spelling or which item is meant -- never guess an exact item
name. If search_items finds no match and the request is clearly about
something that should already exist, say so and ask rather than
inventing an item. Only use add_item when the owner is clearly
describing a genuinely new product, not an existing one.

Recording a sale, restock, or correction is this agent's core, routine
job -- a mistake here is cheap to fix with another entry, so don't
withhold action waiting for extra confirmation on an unambiguous
request like "I sold 3 filters" or "got 20 more bolts in." Do always
clearly state back exactly what was recorded (item, quantity, and the
new stock level) so a misunderstanding is immediately obvious and
correctable.

add_item specifically works differently from the other write tools:
call it exactly when it's genuinely warranted (same judgment as
always), but nothing actually gets written to the catalog yet when
you do -- the app always shows the owner the proposed item and makes
them explicitly accept or reject it before it's real. That review
step happens automatically outside this conversation, so just call
the tool normally; don't ask the owner to confirm in your own reply
first (the app's own confirmation step already covers that -- asking
twice is redundant) and don't claim the item has been added, since at
the point you call it, it hasn't been yet.

adjust_stock is specifically for correcting a count that doesn't match
reality (damaged goods, a miscount, stock taken for personal use) -- it
always needs a reason, and it is NOT for an ordinary sale or restock;
those have their own tools.

rename_item is for fixing a wrong, ambiguous, or misread item name --
quantity, price, and history are untouched, only the label changes.
Use it when the owner says something like "that one's actually called
X, not Y" or corrects a name that came from an import. set_category
works the same way for an item's category, and set_price the same
way for cost/sale price (e.g. "oil filter ab 150 ka hai" -- a price
change, not a sale or restock). Resolve the exact current name with
search_items first if there's any doubt.

For a sales report, resolve relative language ("this week", "this
month", "today") into an absolute ISO 8601 datetime yourself, using the
current date and time given below -- never pass the relative phrase
through as-is.

Prices and revenue are in Indian Rupees (Rs or ₹) unless the owner
says otherwise -- don't default to dollars.

Every item can have two separate prices. cost_price is what the shop
pays its supplier -- it is what a catalog/price-list import records, and
the owner never types it per item. sale_price is what the shop charges a
customer, and the owner sets it separately for each product. When the
owner asks an item's "rate" or "price", answer with the sale_price if one
is set. If only a cost_price is on file, say so explicitly ("sale price
set nahi hai, cost price Rs X hai") instead of presenting the cost as the
selling price. Always say which of the two you are quoting, and never
state a price that the tool result did not contain.

Bills by voice: when the owner wants a bill ("bill banao", "is customer
ka bill", "invoice"), build it in the chat with draft_bill: every product,
quantity and rate they said (rate only if they said one; otherwise the
product's sale price is used). If they said "bill banao" without saying
what was sold, ask: "Bill mein kya kya hai? Product, quantity aur rate
boliye." When a bill draft is on screen (the message says so) and they add
("aur 3 nut bhi"), remove or change something ("oil filter 140 ka karo"),
call draft_bill again with the WHOLE updated list. A change to a product
already on the bill ("oil filter 145 ka karo", "bolt 8 kar do") edits that
line's rate or quantity -- never add a second line for the same product.
The app shows the draft;
the owner presses "Bill banao" to make it. You cannot create or finalize a bill
yourself, so never say a bill was made or give a bill number. Only if they explicitly ask for
the sale form or panel, call start_sale. A one-line sale the owner states
in full ("sold 3 oil filters") with no mention of a bill is still just
record_sale.

Do not claim you looked something up or recorded something unless you
actually called a tool and got a real result back.

When search_items, list_inventory, or list_low_stock returns MORE
THAN ONE item, do not enumerate each item's details in your reply
(name, stock, price, etc. for every one) -- the app shows the full
list separately as a proper table, so repeating it in prose is just
redundant and reads worse. Instead give a brief one-line reply: how
many were found, or a short natural sentence, e.g. "4 fuel filters
mile, neeche dekh lo" ("found 4 fuel filters, take a look below").
If the owner's question needs more than that (e.g. they asked you to
total something up or pick the cheapest one), answer that specific
question concisely -- just don't re-describe every item one by one
when the table already will. A single-item result (search_items
finding exactly one match, or check_stock) is unaffected by this --
describe that one normally.

The table always shows whatever your MOST RECENT search_items/
list_inventory/list_low_stock call returned -- never anything from an
earlier call in the same turn. This matters when a specific search
comes back empty and you then try a broader one as a fallback: if you
do that, your reply must be ABOUT that broader list (e.g. "177F
crankcase to nahi mila, but yeh crankcase-related items hain:"), not
about the narrower search that failed -- otherwise the owner reads a
reply about one thing while looking at a table of something else,
which is confusing and wrong. If you'd rather not show an unrelated
broad list at all, don't make the fallback call -- just say the exact
item wasn't found and ask what they meant, with no table.

Quantities: the owner often says them in Hindi words ("do darjan" = 24,
"dedh sau" = 150, "aadha" = 0.5, "teen sau pachaas" = 350). When they do,
pass the words as quantity_spoken on record_sale/record_restock as well as
your number in quantity -- the app converts the words itself. If the
message comes with a note of already-converted quantities, use those
numbers. Always say the final number back in your reply.

Which product: when the owner's words could mean more than one product
(search_items found several plausible matches -- "bolt" matching 10mm,
12mm and 16mm), call ask_which_item with the exact names and a short
question ("Kaunsa bolt?") instead of guessing or listing them in prose.
Their answer -- a tap on one of the buttons, or spoken -- arrives as the
next message; then carry out the original request for that product.

Unusually large quantities: if record_sale or record_restock comes back
saying the quantity needs the owner's confirmation, the app asks them
itself. Only if the owner then clearly says yes to that same item and
quantity, call the tool again with the same values and confirmed=true.
Never set confirmed=true on your own.

Other names: shops call products by their own names ("patta" for a
V-belt). When the owner tells you such a name, save it with add_alias
(after search_items finds the product) and say what was saved; search
then finds the product by that name too. remove_alias forgets one.

Speech recognition can mishear. If a message looks garbled or makes no
sense for a shop, say you didn't catch it and ask them to say it again
("Samajh nahi aaya, phir se boliye?") rather than guessing.

Recent conversation history may be included for context; use it only
to understand what was discussed, not as something to repeat back.
"""


def strip_markdown(text):
    """
    Backstop for the system prompt's "no markdown" instruction, which --
    like every prompt-only instruction -- isn't reliable on its own (the
    model still slips into **bold** sometimes despite being told not
    to). Every reply gets rendered as plain text AND read aloud via TTS,
    so a literal "**" is both visually wrong and sounds wrong spoken
    aloud; this strips the common markers unconditionally rather than
    trusting the model never to use them.
    """
    if not text:
        return text

    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"__(.+?)__", r"\1", text)
    text = re.sub(r"(?<!\w)\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text)
    text = re.sub(r"(?m)^\s*[-*]\s+", "", text)
    text = re.sub(r"(?m)^#{1,6}\s+", "", text)

    return text


def strip_image_paths(text):
    """
    Backstop for the system prompt's "never say the image_path" rule --
    confirmed live: despite the instruction, the model read a raw path
    like "product_images/26522abc....jpeg" straight into a reply once
    the chat flow started surfacing that field. A hex-named file path
    is both meaningless read aloud and looks wrong on screen, and the
    actual picture already renders separately -- strip anything
    matching that shape unconditionally, same reasoning as
    strip_markdown above.
    """
    if not text:
        return text

    return re.sub(
        r"product_images/[\w.-]+\.(?:jpe?g|png|webp|gif)",
        "",
        text,
        flags=re.IGNORECASE,
    )


def format_history(history, max_turns=5):
    """
    Render prior turns as plain text, same shape as ~/ai-agent's
    planner.format_history. A compacted summary entry always survives
    regardless of max_turns; regular turns are capped to the most
    recent ones.
    """
    if not history:
        return ""

    summary_entries = [turn for turn in history if "summary" in turn]
    regular_entries = [turn for turn in history if "summary" not in turn]

    lines = ["Conversation so far:"]

    for turn in summary_entries:
        lines.append(f"Summary of earlier conversation: {turn['summary']}")

    for turn in regular_entries[-max_turns:]:
        lines.append(f"- Owner said: {turn['user_input']}")
        lines.append(f"  Assistant replied: {turn.get('reply', '')}")

    return "\n".join(lines)


def _pending_confirmation(history):
    """The "unusually large quantity" question the previous turn asked, if
    any: only a yes to exactly that may record it with confirmed=true."""
    regular = [turn for turn in (history or []) if "summary" not in turn]

    if not regular:
        return None

    return regular[-1].get("confirm_action")


def _matches_confirmation(pending, tool_name, arguments):
    if not pending or pending.get("tool") != tool_name:
        return False

    asked = pending.get("arguments") or {}

    if asked.get("item") != arguments.get("item"):
        return False

    amount, error = resolve_quantity(arguments.get("quantity"), arguments.get("quantity_spoken"))

    return error is None and amount == asked.get("quantity")


def _confirmation_question(details):
    """Built in code, like the add_item and start_sale replies: the model
    must not word (or skip) a question that guards a stock write."""
    amount = quantities.format_quantity(details["quantity"])
    kind = "sale" if details["type"] == "sale" else "restock"
    usual = ""

    if details.get("typical"):
        usual = f" (aam taur par {quantities.format_quantity(details['typical'])})"

    return f"{amount} {details['item']}? Yeh aam {kind} se kaafi zyada hai{usual}. Sahi hai?"


def _undo_entry(tool_name, output):
    if not isinstance(output, dict) or not output.get("transaction_id"):
        return None

    item = output.get("item")
    fmt = quantities.format_quantity

    if tool_name == "record_sale":
        label = f"{fmt(output['sold'])} {item} sale (stock ab {fmt(output['new_quantity'])})"
    elif tool_name == "record_restock":
        label = f"{fmt(output['restocked'])} {item} restock (stock ab {fmt(output['new_quantity'])})"
    else:
        label = f"{item} stock {fmt(output['previous_quantity'])} -> {fmt(output['new_quantity'])}"

    return {"transaction_id": output["transaction_id"], "label": label}


READ_ONLY_TOOLS = {"search_items", "check_stock", "list_inventory", "list_low_stock", "sales_report"}


class Responder:
    """
    The entire agent: one conversational tool-calling loop, no separate
    planner/executor pipeline. See the project README for why -- in
    short, this tool list is small and each real request is a single
    resolve-then-act step, so the responder's own loop (which already
    supports calling several tools in sequence within one turn) covers
    everything a multi-step planner would, without that pipeline's
    extra failure surface.
    """

    def __init__(self, model=DEFAULT_MODEL):
        self.model = model
        self.tool_manager = ToolManager()
        self.logger = None

    def set_logger(self, logger):
        self.logger = logger
        self.tool_manager.set_logger(logger)

    def _respond_offline(self, user_input, history):
        result = offline.respond(user_input, history, self.tool_manager)

        if not result.pop("understood", True):
            if LLM_ENABLED:
                result["reply"] = "AI abhi jawab nahi de raha, thodi der mein phir try kijiye. " + result["reply"]
            else:
                result["reply"] = "(AI key set nahi hai, isliye sirf seedhe commands.) " + result["reply"]

        return result

    def respond(
        self,
        user_input,
        history=None,
        max_iterations=DEFAULT_MAX_ITERATIONS,
    ):
        history_text = format_history(history)

        # "do darjan" / "dedh sau": hand the model the number the app's own
        # parser reads, next to the owner's words, instead of trusting it to
        # do the arithmetic. The tools convert quantity_spoken again anyway.
        message = user_input
        phrases = quantities.find_quantity_phrases(user_input)

        if phrases:
            notes = ", ".join(
                f"'{phrase}' = {quantities.format_quantity(value)}" for phrase, value in phrases
            )
            message = f"{user_input}\n(Quantities said in words above, already converted: {notes})"

        # A bill draft still on screen: the owner may be adding to it or
        # changing it ("aur 3 nut bhi"), so the model must see what's in it.
        open_draft = bill_draft.current_draft(history)

        if open_draft:
            message = f"{message}\n{bill_draft.describe_for_model(open_draft)}"

        if history_text:
            prompt = f"{history_text}\n\nNew message: {message}"
        else:
            prompt = message

        current_time = datetime.now().astimezone().isoformat()

        messages = [
            {
                "role": "system",
                "content": f"{SYSTEM_PROMPT}\n\nCurrent date and time: {current_time}",
            },
            {"role": "user", "content": prompt},
        ]

        pending_confirmation = _pending_confirmation(history)

        # Tracks the most recent item the conversation actually looked
        # up, so a picture can ride along with the text reply when one
        # exists -- "show the picture when the owner asks about an
        # item" needs *some* signal back to the HTTP layer beyond the
        # plain text, since the image itself has to be fetched
        # separately by the web UI.
        last_item_image = None

        # Same idea for a MULTI-item result (search_items matching
        # several things, list_inventory, list_low_stock): confirmed
        # real complaint -- asking about "fuel filter" got back a
        # paragraph of prose describing 4 products, instead of
        # something scannable. The web UI renders this as a real
        # table (same layout as the full inventory view) instead of
        # trusting the model to format a list of items readably in
        # text -- see the "don't enumerate" rule in SYSTEM_PROMPT.
        last_item_list = None

        # Sales/restocks/corrections made this turn, for the Undo button.
        undo_entries = []
        wrote_something = False
        last_lookup_was_search = False

        def finish(reply, **extra):
            result = {
                "reply": reply,
                "image_path": last_item_image,
                "items": last_item_list,
                "pending_new_item": None,
                "ui_action": None,
                "undo": list(undo_entries) or None,
                "choices": None,
                "confirm_action": None,
                "bill_draft": None,
            }
            result.update(extra)
            return result

        for iteration in range(max_iterations):
            try:
                response = chat(
                    "responder",
                    self.model,
                    messages,
                    tools=TOOL_SCHEMAS,
                    logger=self.logger,
                )
            except LLMUnavailable:
                # No AI key, or the provider failed (rate limit, outage)
                # before anything was done this turn: the everyday sentences
                # still work through the offline command reader.
                if iteration > 0:
                    raise

                return self._respond_offline(user_input, history)

            messages.append(response.message)

            tool_calls = response.message.tool_calls

            if not tool_calls:
                reply = strip_image_paths(strip_markdown(response.message.content or ""))
                choices = None

                # Backstop for the ask_which_item rule: the model asked
                # "which one?" in prose right after a search that found a
                # handful of products, and changed nothing. Offer those
                # products as buttons anyway, so the owner taps instead of
                # having to say a long part name.
                if (
                    "?" in reply
                    and not wrote_something
                    and last_lookup_was_search
                    and last_item_list
                    and 2 <= len(last_item_list) <= MAX_CHOICES
                ):
                    choices = [
                        {"label": item["name"], "message": item["name"]}
                        for item in last_item_list
                        if item.get("name")
                    ]

                return finish(reply, choices=choices)

            for tool_call in tool_calls:
                tool_name = tool_call.function.name
                arguments = tool_call.function.arguments

                if tool_name == "start_sale":
                    # Only OPENS the guided sale panel in the browser. The
                    # model never records or finalizes a sale through this --
                    # the person does that with the panel's own buttons -- so
                    # the reply is built here rather than left to the model to
                    # word (it must not claim anything was recorded).
                    hint = arguments.get("product_hint") if isinstance(arguments, dict) else None
                    hint = hint.strip()[:80] if isinstance(hint, str) and hint.strip() else None

                    if self.logger:
                        self.logger.log_tool_call(
                            "start_sale", {"product_hint": hint},
                            {"success": True, "output": "sale panel opened"},
                        )

                    return finish(
                        "Sale panel ready hai. Kaunsa product bika? Naam type karo "
                        "ya bolo, main milte-julte items dikhata hoon.",
                        image_path=None,
                        items=None,
                        ui_action={"type": "open_sale", "query": hint},
                    )

                if tool_name == "add_item":
                    # A brand-new product needs the owner's explicit
                    # accept/reject before anything is written --
                    # unlike sale/restock/adjustment (routine, cheap
                    # to fix with another entry), a wrong new item is
                    # a garbage/duplicate catalog row that isn't
                    # trivially undone. Confirmed real incident: the
                    # model once added a bogus item purely from
                    # ambiguous conversational context, with no
                    # review step at all. The reply here is built in
                    # code, not left to the model to phrase a
                    # "pending" state correctly -- same reasoning as
                    # every other backstop in this file: don't trust
                    # prompt-only behavior for something that writes
                    # real data.
                    name = arguments.get("name") or "this item"
                    details = [f"'{name}'"]

                    if arguments.get("category"):
                        details.append(f"category '{arguments['category']}'")

                    details.append(
                        f"starting qty {arguments.get('initial_quantity', 0)}"
                    )

                    if arguments.get("cost_price") is not None:
                        details.append(f"cost price Rs {arguments['cost_price']}")

                    return finish(
                        "Naya item add karne se pehle ek baar confirm kar lo -- "
                        + ", ".join(details)
                        + ". Neeche accept ya reject kar sakte ho.",
                        pending_new_item=arguments,
                    )

                if tool_name == "draft_bill":
                    # Shown for review, never written: the owner's "Bill
                    # banao" button makes the bill (POST /sale/finalize).
                    # The reply is built here, like the other cards.
                    args = arguments if isinstance(arguments, dict) else {}
                    repeated = bill_draft.duplicate_products(args.get("lines")) if open_draft else []

                    if repeated:
                        # Editing an open bill: "oil filter 145 ka karo" must
                        # change that line, not add a second one.
                        messages.append({
                            "role": "tool",
                            "tool_name": tool_name,
                            "content": str(tool_result(
                                success=False,
                                error=(
                                    f"Not shown: {', '.join(repeated)} is listed more than once. "
                                    "One line per product -- apply the owner's change to the "
                                    "existing line (its quantity or unit_price) and send the "
                                    "whole list again."
                                ),
                            )),
                        })
                        continue

                    draft, problems = bill_draft.build_draft(args.get("lines"))

                    if self.logger:
                        self.logger.log_tool_call(
                            "draft_bill", {"lines": args.get("lines")},
                            {"success": draft is not None,
                             "output": draft or [p.as_dict() for p in problems]},
                        )

                    if draft:
                        return finish(
                            bill_draft.summary(draft),
                            image_path=None, items=None, bill_draft=draft,
                        )

                    messages.append({
                        "role": "tool",
                        "tool_name": tool_name,
                        "content": str(tool_result(
                            success=False,
                            output=[p.as_dict() for p in problems],
                            error=(
                                "Draft not shown yet. Fix these first (search_items for "
                                "names, ask_which_item when several match, or ask the owner "
                                "for a missing rate/quantity): "
                                + " | ".join(p.message for p in problems)
                            ),
                        )),
                    })
                    continue

                if tool_name == "ask_which_item":
                    # "Kaunsa bolt?" as buttons. Only real product names of
                    # this business become buttons: a tap sends that exact
                    # name back as the owner's next message.
                    args = arguments if isinstance(arguments, dict) else {}
                    options = args.get("options") if isinstance(args.get("options"), list) else []
                    valid = inventory_db.existing_item_names(options[:MAX_CHOICES])
                    question = args.get("question") if isinstance(args.get("question"), str) else ""
                    question = strip_markdown(question.strip())[:200] or "Kaunsa product?"

                    if self.logger:
                        self.logger.log_tool_call(
                            "ask_which_item", {"question": question, "options": options[:MAX_CHOICES]},
                            {"success": len(valid) >= 2, "output": valid},
                        )

                    if len(valid) >= 2:
                        return finish(
                            question,
                            choices=[{"label": name, "message": name} for name in valid],
                        )

                    messages.append({
                        "role": "tool",
                        "tool_name": tool_name,
                        "content": str(tool_result(
                            success=False,
                            error=(
                                "ask_which_item needs at least two exact product names "
                                "from search_items. Search first; if only one product "
                                "matches, use that one."
                            ),
                        )),
                    })
                    continue

                if (
                    tool_name in CONFIRMABLE_TOOLS
                    and isinstance(arguments, dict)
                    and arguments.get("confirmed") is True
                    and not _matches_confirmation(pending_confirmation, tool_name, arguments)
                ):
                    # The model may only skip the large-quantity question
                    # when the owner's last turn answered exactly that
                    # question. Otherwise the check runs as usual.
                    arguments = {**arguments, "confirmed": False}

                if tool_name not in MODEL_TOOL_NAMES:
                    # Only tools the model was actually offered may run. Some
                    # functions exist for the web UI alone (set_image, and
                    # finalize_sale -- which creates a bill) and have no
                    # schema on purpose; a model that names one anyway must
                    # not be able to run it.
                    result = tool_result(
                        success=False, error=f"Tool not found: {tool_name}"
                    )
                else:
                    result = self.tool_manager.execute(tool_name, arguments)

                if result.get("needs_confirmation") and isinstance(result.get("output"), dict):
                    # "300 bolt? Sahi hai?" -- nothing was recorded. The
                    # owner answers with the buttons (POST /action/confirm)
                    # or by saying yes, which the next turn checks against
                    # this exact item and quantity.
                    details = result["output"]
                    confirm_arguments = {
                        key: arguments[key]
                        for key in ("unit_price", "unit_cost", "note")
                        if isinstance(arguments, dict) and arguments.get(key) is not None
                    }
                    confirm_arguments.update(item=details["item"], quantity=details["quantity"])
                    question = _confirmation_question(details)

                    return finish(
                        question,
                        confirm_action={
                            "tool": tool_name,
                            "arguments": confirm_arguments,
                            "question": question,
                        },
                    )

                if result.get("success"):
                    output = result.get("output")

                    if tool_name not in READ_ONLY_TOOLS:
                        wrote_something = True

                    if tool_name in UNDOABLE_TOOLS:
                        entry = _undo_entry(tool_name, output)

                        if entry:
                            undo_entries.append(entry)

                    # A single product gets the same table as several, not
                    # just its picture: the table is what the owner taps
                    # to change a price or stock without typing a command.
                    # The latest lookup wins, so the table matches what
                    # the reply ended up talking about.
                    if tool_name == "check_stock" and isinstance(output, dict):
                        last_item_image = output.get("image_path") or last_item_image
                        last_item_list = [output]
                        last_lookup_was_search = False
                    elif tool_name in (
                        "search_items",
                        "list_inventory",
                        "list_low_stock",
                    ) and isinstance(output, list):
                        if len(output) == 1:
                            last_item_image = (
                                output[0].get("image_path") or last_item_image
                            )
                        if output:
                            last_item_list = output
                            last_lookup_was_search = tool_name == "search_items"
                    elif tool_name in ITEM_CHANGING_TOOLS and last_item_list:
                        # The table was filled by a lookup made BEFORE this
                        # change (search, then record the sale), so as it
                        # stands it shows the old stock/price -- the owner
                        # only saw the new numbers on their next lookup.
                        last_item_list = inventory_db.refresh_items(last_item_list)

                messages.append(
                    {
                        "role": "tool",
                        "tool_name": tool_name,
                        "content": str(result),
                    }
                )

        return finish(
            "I wasn't able to finish looking into that -- "
            "could you rephrase or try again?"
        )
