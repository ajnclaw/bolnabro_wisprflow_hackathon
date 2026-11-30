# quantities.py
#
# Turns a spoken quantity into a number without asking the LLM: "do darjan"
# is 24, "dedh sau" is 150, "aadha darjan" is 6, "teen sau pachaas" is 350.
# The model usually gets these right, but "usually" is not good enough for
# a number that changes the stock count, and the shop owner says quantities
# this way all the time. Hindi in Latin script (Hinglish), Devanagari and
# plain English are all accepted, as are digits ("3 darjan").
#
# parse_quantity() is strict on purpose: a word it doesn't know makes the
# whole phrase unparseable (None) rather than half-understood, so the caller
# falls back to the number the model gave instead of recording a wrong one.

import re
import unicodedata

_NUKTA = "़"
_CHANDRABINDU = "ँ"
_ANUSVARA = "ं"
_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def _normalize(word):
    """Lowercase, and fold the Devanagari spelling variants people type
    (nukta or not, chandrabindu or anusvara) into one form."""
    word = unicodedata.normalize("NFC", word.lower())
    return word.replace(_NUKTA, "").replace(_CHANDRABINDU, _ANUSVARA).translate(_DEVANAGARI_DIGITS)


def _table(entries):
    table = {}

    for value, words in entries:
        for word in words.split():
            table[_normalize(word)] = value

    return table


# Plain numbers. Left out on purpose because they are common words too:
# "no" (nau, 9), "bara" (12, but also "big") and "so" (sau, 100).
NUMBERS = _table([
    (1, "ek one एक"),
    (2, "do two दो"),
    (3, "teen tin three तीन"),
    (4, "char chaar four चार"),
    (5, "paanch panch panc five पांच पाँच"),
    (6, "chhe chhah che chah chhah six छह छः छे"),
    (7, "saat sat seven सात"),
    (8, "aath ath eight आठ"),
    (9, "nau nine नौ"),
    (10, "das ten दस"),
    (11, "gyarah gyara eleven ग्यारह"),
    (12, "barah baarah baara twelve बारह"),
    (13, "terah tera thirteen तेरह"),
    (14, "chaudah chauda choudah fourteen चौदह"),
    (15, "pandrah pandra pondrah fifteen पंद्रह पन्द्रह"),
    (16, "solah sola sixteen सोलह"),
    (17, "satrah satra seventeen सत्रह"),
    (18, "atharah athara attharah eighteen अठारह"),
    (19, "unnis unees nineteen उन्नीस"),
    (20, "bees bis twenty बीस"),
    (21, "ikkees ikkis इक्कीस"),
    (22, "baees bais बाईस"),
    (23, "teis तेईस"),
    (24, "chaubees chaubis चौबीस"),
    (25, "pachchees pachees pachis पच्चीस"),
    (30, "tees tis thirty तीस"),
    (40, "chalees chalis forty चालीस"),
    (50, "pachaas pachas fifty पचास"),
    (60, "saath sixty साठ"),
    (70, "sattar seventy सत्तर"),
    (75, "pachattar पचहत्तर"),
    (80, "assi eighty अस्सी"),
    (90, "nabbe ninety नब्बे"),
])

# Numbers that are fractions on their own: "aadha" is half, "dedh" one and a
# half, "dhai" two and a half -- and they scale a multiplier after them
# ("dedh sau" = 150, "aadha darjan" = 6).
FRACTIONS = _table([
    (0.5, "aadha adha aadhe adhe half आधा आधे"),
    (1.5, "dedh derh dedha डेढ़ डेढ"),
    (2.5, "dhai dhaai dhaee ढाई"),
])

# Words that adjust the number after them: "sawa do" = 2.25, "saadhe teen"
# = 3.5, "paune do" = 1.75. With no number after them they apply to one
# ("sawa sau" = 125, "paune sau" = 75).
MODIFIERS = _table([
    (0.25, "sawa sava सवा"),
    (0.5, "saadhe sadhe saade साढ़े साढे"),
    (-0.25, "paune pone पौने"),
])

# Multipliers. "sau" and "darjan" scale the group they end; "hazaar" closes
# the group, so "ek hazaar do sau" is 1000 + 200.
SMALL_MULTIPLIERS = _table([
    (12, "darjan darzan dozen dozens दर्जन"),
    (100, "sau hundred सौ"),
])
LARGE_MULTIPLIERS = _table([
    (1000, "hazaar hazar hajar hajaar thousand हज़ार हजार"),
    (100000, "lakh lac लाख"),
])

# Joining words that carry no number ("teen sau aur pachaas", "a dozen").
FILLERS = {_normalize(w) for w in "aur and a an ke ka ki piece pieces pcs pc nag और".split()}

_SPLIT = re.compile(r"[\s,;:!?()\"'/]+")


def _tokens(text):
    tokens = []

    for raw in _SPLIT.split(text or ""):
        # Only full stops are trimmed: a "-" stays, so "-3" is not read as 3.
        word = _normalize(raw).strip(".")

        if word:
            tokens.append(word)

    return tokens


def _as_number(value):
    return int(value) if float(value).is_integer() else round(value, 4)


def _parse_tokens(tokens):
    """The number the tokens spell, or None if any token isn't part of a
    quantity (or they are empty, or they don't form one)."""
    total = 0.0
    group = None          # the number being built, before a multiplier
    modifier = None       # a pending sawa / saadhe / paune
    seen_number = False

    for token in tokens:
        if token in FILLERS:
            continue

        if re.fullmatch(r"\d+(\.\d+)?", token):
            value = float(token)
        elif token in NUMBERS:
            value = float(NUMBERS[token])
        elif token in FRACTIONS:
            value = FRACTIONS[token]
        else:
            value = None

        if value is not None:
            if modifier is not None:
                value += modifier
                modifier = None

            # "do sau pachaas": a number after a completed "do sau" adds on.
            group = value if group is None else group + value
            seen_number = True
            continue

        if token in MODIFIERS:
            if modifier is not None:
                return None

            modifier = MODIFIERS[token]
            continue

        multiplier = SMALL_MULTIPLIERS.get(token) or LARGE_MULTIPLIERS.get(token)

        if multiplier is None:
            return None

        base = group if group is not None else 1.0

        if modifier is not None:
            base += modifier
            modifier = None

        if token in LARGE_MULTIPLIERS:
            total += base * multiplier
            group = None
        else:
            group = base * multiplier

        seen_number = True

    if modifier is not None or not seen_number:
        return None

    value = total + (group or 0.0)

    return _as_number(value) if value > 0 else None


def parse_quantity(value):
    """
    A quantity as a number. Accepts an int/float, a numeric string ("3",
    "2.5", "३"), or words ("do darjan", "dedh sau", "teen sau pachaas",
    "aadha", "two dozen"). Returns None when it can't be read with certainty.
    """
    if isinstance(value, bool) or value is None:
        return None

    if isinstance(value, (int, float)):
        return _as_number(value) if value > 0 else None

    if not isinstance(value, str):
        return None

    return _parse_tokens(_tokens(value))


# Words that make a spoken quantity easy for the model to get wrong. A plain
# "teen" or "do" is left alone: "do" is also "give" in Hindi, and the model
# reads plain numbers fine.
_TRICKY = set(FRACTIONS) | set(MODIFIERS) | set(SMALL_MULTIPLIERS) | set(LARGE_MULTIPLIERS)
_QUANTITY_WORDS = set(NUMBERS) | _TRICKY | FILLERS


def find_quantity_phrases(text, max_phrases=5):
    """
    The quantities in a message that contain a fraction or multiplier word
    ("do darjan", "dedh sau"), as [(phrase as written, number)]. Used to
    hand the model the already-converted number next to the owner's words.
    """
    tokens = _tokens(text)
    found = []
    i = 0

    while i < len(tokens) and len(found) < max_phrases:
        if tokens[i] not in _QUANTITY_WORDS and not re.fullmatch(r"\d+(\.\d+)?", tokens[i]):
            i += 1
            continue

        j = i

        while j < len(tokens) and (
            tokens[j] in _QUANTITY_WORDS or re.fullmatch(r"\d+(\.\d+)?", tokens[j])
        ):
            j += 1

        run = tokens[i:j]

        # Drop fillers at the edges ("ke", "aur") so "do darjan ke" reads as
        # "do darjan".
        while run and run[-1] in FILLERS:
            run = run[:-1]

        while run and run[0] in FILLERS:
            run = run[1:]

        if any(token in _TRICKY for token in run):
            value = _parse_tokens(run)

            if value is not None:
                found.append((" ".join(run), value))

        i = j

    return found


def format_quantity(value):
    """3 -> "3", 2.5 -> "2.5"."""
    value = _as_number(value)
    return str(value)
