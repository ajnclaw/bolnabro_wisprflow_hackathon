"""
The voice safety nets: Hindi quantities in words, the "300 bolt? Sahi hai?"
check, other names for a product, tap-to-choose buttons, one-tap Undo, and
speech-to-text through Wispr Flow.

Everything runs against throwaway databases (see _isolation.py). The LLM is
scripted and Wispr is faked: no network.

Run from a scratch directory with the project on PYTHONPATH:
    PYTHONPATH=/path/to/project python3 -m unittest discover -s tests -v
"""

import base64
import io
import json
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _isolation import data_patches, use_business
from agent import config, inventory_db, quantities, speech, tools
from agent import responder as responder_module

from test_sale_flow_http import OWNER, HttpCase


# ---------------------------------------------------------------------------
# Hindi quantities
# ---------------------------------------------------------------------------

class QuantityParsingTests(unittest.TestCase):
    def test_words_and_digits(self):
        cases = {
            "do darjan": 24,
            "dedh sau": 150,
            "aadha darjan": 6,
            "aadha": 0.5,
            "dhai sau": 250,
            "teen sau pachaas": 350,
            "ek hazaar do sau": 1200,
            "sawa sau": 125,
            "paune do": 1.75,
            "saadhe teen sau": 350,
            "3 darjan": 36,
            "two dozen": 24,
            "a dozen": 12,
            "teen": 3,
            "बारह": 12,
            "दो दर्जन": 24,
            "डेढ़ सौ": 150,
            "३": 3,
            "pachees": 25,
            "7": 7,
            "2.5": 2.5,
        }

        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(quantities.parse_quantity(text), expected)

    def test_numbers_pass_through(self):
        self.assertEqual(quantities.parse_quantity(3), 3)
        self.assertEqual(quantities.parse_quantity(2.0), 2)

    def test_unknown_words_are_not_half_understood(self):
        for text in ("do bolt", "bahut saare", "", "darjan darjan sawa", "sawa", "0", "-3"):
            with self.subTest(text=text):
                self.assertIsNone(quantities.parse_quantity(text))

        self.assertIsNone(quantities.parse_quantity(True))
        self.assertIsNone(quantities.parse_quantity(None))

    def test_finds_tricky_phrases_in_a_message(self):
        self.assertEqual(
            quantities.find_quantity_phrases("12mm ke do darjan bolt aaye"),
            [("do darjan", 24)],
        )
        self.assertEqual(
            quantities.find_quantity_phrases("dedh sau washer aur aadha darjan filter"),
            [("dedh sau", 150), ("aadha darjan", 6)],
        )

    def test_plain_numbers_are_left_to_the_model(self):
        # "do" is also "give"; a plain number needs no conversion note.
        self.assertEqual(quantities.find_quantity_phrases("mujhe do filter do"), [])
        self.assertEqual(quantities.find_quantity_phrases("3 bolt bik gaye"), [])


# ---------------------------------------------------------------------------
# Database: aliases, undo, usual quantity
# ---------------------------------------------------------------------------

class DbCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="shop-test-"))
        cls.patches = data_patches(cls.tmp)
        for patch in cls.patches:
            patch.start()

    @classmethod
    def tearDownClass(cls):
        for patch in reversed(cls.patches):
            patch.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        (self.tmp / "inventory.db").unlink(missing_ok=True)
        use_business(self)
        inventory_db.add_item("V-BELT A-42", category="Belts", initial_quantity=10)
        inventory_db.add_item("BOLT 12MM", category="Bolts", initial_quantity=200)
        inventory_db.add_item("BOLT 10MM", category="Bolts", initial_quantity=200)

    def set_created_at(self, transaction_id, when):
        conn = sqlite3.connect(inventory_db.INVENTORY_DB)
        conn.execute("UPDATE transactions SET created_at = ? WHERE id = ?", (when.isoformat(), transaction_id))
        conn.commit()
        conn.close()


class AliasTests(DbCase):
    def test_alias_finds_the_product(self):
        self.assertEqual(inventory_db.search_items("patta"), [])

        inventory_db.add_alias("V-BELT A-42", "patta")

        found = inventory_db.search_items("patta")
        self.assertEqual([i["name"] for i in found], ["V-BELT A-42"])
        self.assertEqual(found[0]["aliases"], ["patta"])
        # Also inside a longer phrase, and in the sale panel's suggestions.
        self.assertEqual([i["name"] for i in inventory_db.search_items("2 patta")], ["V-BELT A-42"])
        self.assertEqual([i["name"] for i in inventory_db.suggest_items("patta")], ["V-BELT A-42"])

    def test_alias_is_saved_once_and_means_one_product(self):
        inventory_db.add_alias("V-BELT A-42", "patta")
        self.assertTrue(inventory_db.add_alias("V-BELT A-42", "Patta")["already_saved"])

        with self.assertRaises(inventory_db.DuplicateItem):
            inventory_db.add_alias("BOLT 12MM", "patta")

        with self.assertRaises(inventory_db.DuplicateItem):
            inventory_db.add_alias("V-BELT A-42", "bolt 12mm")

        with self.assertRaises(ValueError):
            inventory_db.add_alias("V-BELT A-42", "   ")

        with self.assertRaises(inventory_db.ItemNotFound):
            inventory_db.add_alias("No Such Thing", "x")

    def test_remove_alias(self):
        inventory_db.add_alias("V-BELT A-42", "patta")
        inventory_db.remove_alias("PATTA")
        self.assertEqual(inventory_db.search_items("patta"), [])

        with self.assertRaises(ValueError):
            inventory_db.remove_alias("patta")

    def test_aliases_belong_to_one_business(self):
        inventory_db.add_alias("V-BELT A-42", "patta")

        with inventory_db.business_scope(2):
            inventory_db.add_item("Belt", initial_quantity=1)
            self.assertEqual(inventory_db.search_items("patta"), [])
            inventory_db.add_alias("Belt", "patta")  # its own "patta"

        self.assertEqual([i["name"] for i in inventory_db.search_items("patta")], ["V-BELT A-42"])

    def test_vocabulary_lists_aliases_and_names(self):
        inventory_db.add_alias("V-BELT A-42", "patta")
        self.assertEqual(
            inventory_db.vocabulary(),
            ["patta", "BOLT 10MM", "BOLT 12MM", "V-BELT A-42"],
        )


class UndoTests(DbCase):
    def test_undo_a_sale_puts_the_stock_back_and_keeps_both_entries(self):
        sale = inventory_db.record_sale("BOLT 12MM", 3)
        self.assertEqual(sale["new_quantity"], 197)

        results = inventory_db.undo_transactions([sale["transaction_id"]], 900)

        self.assertEqual(results[0]["new_quantity"], 200)
        self.assertEqual(inventory_db.check_stock("BOLT 12MM")["current_quantity"], 200)

        types = [t["type"] for t in inventory_db.check_stock("BOLT 12MM")["recent_transactions"]]
        self.assertIn("sale", types)
        self.assertIn("adjustment", types)

        # An undone sale isn't a sale in the report.
        report = inventory_db.sales_report("2000-01-01T00:00:00+00:00")
        self.assertEqual(report["total_quantity_sold"], 0)

    def test_undo_restock_and_correction(self):
        restock = inventory_db.record_restock("V-BELT A-42", 5)
        fix = inventory_db.adjust_stock("BOLT 10MM", 150, "miscount")

        inventory_db.undo_transactions([restock["transaction_id"], fix["transaction_id"]], 900)

        self.assertEqual(inventory_db.check_stock("V-BELT A-42")["current_quantity"], 10)
        self.assertEqual(inventory_db.check_stock("BOLT 10MM")["current_quantity"], 200)

    def test_only_once(self):
        sale = inventory_db.record_sale("BOLT 12MM", 3)
        inventory_db.undo_transactions([sale["transaction_id"]], 900)

        with self.assertRaisesRegex(ValueError, "Already undone"):
            inventory_db.undo_transactions([sale["transaction_id"]], 900)

    def test_all_or_nothing(self):
        good = inventory_db.record_sale("BOLT 12MM", 3)
        old = inventory_db.record_sale("BOLT 10MM", 2)
        self.set_created_at(old["transaction_id"], datetime.now(timezone.utc) - timedelta(hours=1))

        with self.assertRaisesRegex(ValueError, "Too late"):
            inventory_db.undo_transactions([good["transaction_id"], old["transaction_id"]], 900)

        self.assertEqual(inventory_db.check_stock("BOLT 12MM")["current_quantity"], 197)

    def test_refuses_bill_entries_other_businesses_and_negative_stock(self):
        sale = inventory_db.record_sale("BOLT 12MM", 3)

        conn = sqlite3.connect(inventory_db.INVENTORY_DB)
        conn.execute("UPDATE transactions SET bill_id = 7 WHERE id = ?", (sale["transaction_id"],))
        conn.commit()
        conn.close()

        with self.assertRaisesRegex(ValueError, "bill"):
            inventory_db.undo_transactions([sale["transaction_id"]], 900)

        restock = inventory_db.record_restock("V-BELT A-42", 5)

        with inventory_db.business_scope(2):
            with self.assertRaisesRegex(ValueError, "not found"):
                inventory_db.undo_transactions([restock["transaction_id"]], 900)

        inventory_db.record_sale("V-BELT A-42", 12)  # 15 -> 3

        with self.assertRaisesRegex(ValueError, "below zero"):
            inventory_db.undo_transactions([restock["transaction_id"]], 900)

    def test_bad_input(self):
        for ids in ([], None, ["1"], [True], [0]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                inventory_db.undo_transactions(ids, 900)


class UsualQuantityTests(DbCase):
    def test_median_of_recent_sales_ignoring_undone(self):
        self.assertIsNone(inventory_db.quantity_context("BOLT 12MM", "sale")["typical"])

        for qty in (2, 4, 6):
            inventory_db.record_sale("BOLT 12MM", qty)

        big = inventory_db.record_sale("BOLT 12MM", 100)
        inventory_db.undo_transactions([big["transaction_id"]], 900)

        context = inventory_db.quantity_context("BOLT 12MM", "sale")
        self.assertEqual(context["typical"], 4)
        self.assertEqual(context["current_quantity"], 188)


# ---------------------------------------------------------------------------
# Tools: quantities in words and the large-quantity check
# ---------------------------------------------------------------------------

class ToolCheckTests(DbCase):
    def test_spoken_quantity_wins_over_the_models_number(self):
        result = tools.record_sale_tool("BOLT 12MM", quantity=12, quantity_spoken="do darjan")

        self.assertTrue(result["success"])
        self.assertEqual(result["output"]["sold"], 24)
        self.assertEqual(result["output"]["quantity_from_words"], "do darjan")

    def test_quantity_as_words_or_text(self):
        self.assertEqual(tools.record_restock_tool("BOLT 12MM", quantity="dedh sau", confirmed=True)["output"]["restocked"], 150)
        self.assertEqual(tools.record_sale_tool("BOLT 12MM", quantity="3")["output"]["sold"], 3)

        result = tools.record_sale_tool("BOLT 12MM", quantity="bahut")
        self.assertFalse(result["success"])
        self.assertIn("Couldn't understand", result["error"])

        self.assertFalse(tools.record_sale_tool("BOLT 12MM", quantity="inf")["success"])

    def test_large_quantity_needs_confirmation(self):
        for qty in (2, 3, 2):
            inventory_db.record_sale("BOLT 12MM", qty)

        result = tools.record_sale_tool("BOLT 12MM", quantity=30)

        self.assertFalse(result["success"])
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["output"]["typical"], 2)
        self.assertEqual(inventory_db.check_stock("BOLT 12MM")["current_quantity"], 193)

        confirmed = tools.record_sale_tool("BOLT 12MM", quantity=30, confirmed=True)
        self.assertTrue(confirmed["success"])

    def test_small_or_usual_quantities_go_straight_through(self):
        self.assertTrue(tools.record_sale_tool("BOLT 12MM", quantity=19)["success"])   # under the minimum
        # Its only restock so far is the starting stock of 200.
        self.assertTrue(tools.record_restock_tool("BOLT 12MM", quantity=99)["success"])

        # Started with 10, so 100 is ten times the usual restock.
        result = tools.record_restock_tool("V-BELT A-42", quantity=100)
        self.assertTrue(result.get("needs_confirmation"))

    def test_no_history_uses_the_absolute_limit(self):
        inventory_db.add_item("WASHER", initial_quantity=0)

        self.assertTrue(tools.record_restock_tool("WASHER", quantity=99)["success"])
        self.assertTrue(tools.record_sale_tool("WASHER", quantity=50)["success"])  # no sale history, under 100

        inventory_db.add_item("NUT", initial_quantity=0)
        self.assertTrue(tools.record_restock_tool("NUT", quantity=100).get("needs_confirmation"))

    def test_more_than_stock_is_refused_not_questioned(self):
        result = tools.record_sale_tool("V-BELT A-42", quantity=500)

        self.assertFalse(result["success"])
        self.assertNotIn("needs_confirmation", result)
        self.assertIn("in stock", result["error"])

    def test_only_a_real_true_confirms(self):
        self.assertTrue(tools.record_restock_tool("V-BELT A-42", quantity=100, confirmed="true").get("needs_confirmation"))

    def test_adjust_stock_accepts_words_and_zero(self):
        self.assertEqual(tools.adjust_stock_tool("BOLT 12MM", "do darjan", "count")["output"]["new_quantity"], 24)
        self.assertEqual(tools.adjust_stock_tool("BOLT 12MM", "0", "count")["output"]["new_quantity"], 0)


# ---------------------------------------------------------------------------
# Responder: buttons, confirmations, undo entries, quantity notes
# ---------------------------------------------------------------------------

def tool_call(name, **arguments):
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))


def llm_turn(*calls, content=None):
    message = SimpleNamespace(content=content, tool_calls=list(calls) or None)
    return SimpleNamespace(message=message)


class ResponderTests(DbCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"AGENT_AUTO_APPROVE": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.prompts = []

    def respond(self, turns, message="msg", history=None):
        responder = responder_module.Responder()
        scripted = iter(turns)

        def fake_chat(_name, _model, messages, **_kwargs):
            self.prompts.append(messages[1]["content"])
            return next(scripted)

        with mock.patch.object(responder_module, "chat", side_effect=fake_chat), \
                mock.patch("sys.stdout", new=io.StringIO()):
            return responder.respond(message, history=history)

    def test_ask_which_item_gives_buttons_of_real_products(self):
        result = self.respond([
            llm_turn(tool_call("search_items", query="bolt")),
            llm_turn(tool_call("ask_which_item", question="Kaunsa bolt?", options=["BOLT 12MM", "BOLT 10MM", "MADE UP"])),
        ])

        self.assertEqual(result["reply"], "Kaunsa bolt?")
        self.assertEqual([c["label"] for c in result["choices"]], ["BOLT 12MM", "BOLT 10MM"])
        self.assertEqual(result["choices"][0]["message"], "BOLT 12MM")

    def test_ask_which_item_without_two_real_products_goes_back_to_the_model(self):
        result = self.respond([
            llm_turn(tool_call("ask_which_item", question="Kaunsa?", options=["BOLT 12MM", "NOPE"])),
            llm_turn(content="12mm bolt hi hai."),
        ])

        self.assertEqual(result["reply"], "12mm bolt hi hai.")
        self.assertIsNone(result["choices"])

    def test_prose_question_after_a_search_still_gets_buttons(self):
        result = self.respond([
            llm_turn(tool_call("search_items", query="bolt")),
            llm_turn(content="Kaunsa bolt chahiye, 10mm ya 12mm?"),
        ])

        self.assertEqual({c["label"] for c in result["choices"]}, {"BOLT 10MM", "BOLT 12MM"})

    def test_no_buttons_when_not_asking(self):
        result = self.respond([
            llm_turn(tool_call("search_items", query="bolt")),
            llm_turn(content="2 bolt mile, neeche dekh lo."),
        ])

        self.assertIsNone(result["choices"])

    def test_a_recorded_sale_offers_undo(self):
        result = self.respond([
            llm_turn(tool_call("record_sale", item="BOLT 12MM", quantity=3)),
            llm_turn(content="3 bolt sold, 197 left."),
        ])

        self.assertEqual(len(result["undo"]), 1)
        self.assertIn("BOLT 12MM", result["undo"][0]["label"])
        self.assertIsInstance(result["undo"][0]["transaction_id"], int)

    def test_large_quantity_asks_first_and_records_nothing(self):
        result = self.respond([llm_turn(tool_call("record_restock", item="V-BELT A-42", quantity=300))])

        self.assertIn("300 V-BELT A-42?", result["reply"])
        self.assertIn("Sahi hai?", result["reply"])
        self.assertEqual(result["confirm_action"]["tool"], "record_restock")
        self.assertEqual(result["confirm_action"]["arguments"], {"item": "V-BELT A-42", "quantity": 300})
        self.assertIsNone(result["undo"])
        self.assertEqual(inventory_db.check_stock("V-BELT A-42")["current_quantity"], 10)

    def test_model_cannot_confirm_on_its_own(self):
        result = self.respond([
            llm_turn(tool_call("record_restock", item="V-BELT A-42", quantity=300, confirmed=True)),
        ])

        self.assertIsNotNone(result["confirm_action"])
        self.assertEqual(inventory_db.check_stock("V-BELT A-42")["current_quantity"], 10)

    def test_a_spoken_yes_confirms_only_what_was_asked(self):
        asked = {"tool": "record_restock", "arguments": {"item": "V-BELT A-42", "quantity": 300}}
        history = [{"user_input": "300 patte aaye", "reply": "300 V-BELT A-42? ... Sahi hai?", "confirm_action": asked}]

        wrong = self.respond(
            [llm_turn(tool_call("record_restock", item="V-BELT A-42", quantity=500, confirmed=True))],
            message="haan", history=history,
        )
        self.assertIsNotNone(wrong["confirm_action"])

        right = self.respond(
            [
                llm_turn(tool_call("record_restock", item="V-BELT A-42", quantity=300, confirmed=True)),
                llm_turn(content="300 aa gaye, stock 310."),
            ],
            message="haan", history=history,
        )
        self.assertIsNone(right["confirm_action"])
        self.assertEqual(inventory_db.check_stock("V-BELT A-42")["current_quantity"], 310)

    def test_quantity_words_are_converted_in_the_prompt(self):
        self.respond([llm_turn(content="ok")], message="do darjan bolt aaye")

        self.assertIn("'do darjan' = 24", self.prompts[0])

    def test_add_alias_through_chat(self):
        result = self.respond([
            llm_turn(tool_call("add_alias", item="V-BELT A-42", alias="patta")),
            llm_turn(content="Theek hai, patta = V-BELT A-42."),
        ])

        self.assertEqual(result["reply"], "Theek hai, patta = V-BELT A-42.")
        self.assertEqual([i["name"] for i in inventory_db.search_items("patta")], ["V-BELT A-42"])


# ---------------------------------------------------------------------------
# Wispr Flow speech-to-text
# ---------------------------------------------------------------------------

def wav_bytes(seconds=0.5, rate=16000):
    frames = int(seconds * rate)
    data = b"\x00\x00" * frames
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    return header + fmt + b"data" + struct.pack("<I", len(data)) + data


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SpeechTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("WISPR_API_KEY", "fl-test-key"), ("WISPR_LANGUAGES", ["hi", "en"])):
            patch = mock.patch.object(config, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_sends_audio_languages_and_dictionary(self):
        sent = {}

        def fake_urlopen(request, timeout):
            sent["url"] = request.full_url
            sent["auth"] = request.get_header("Authorization")
            sent["body"] = json.loads(request.data)
            return FakeResponse({"text": " 3 patta bik gaye ", "detected_language": "hi"})

        result = speech.transcribe(wav_bytes(), dictionary=["patta", "V-BELT A-42"], urlopen=fake_urlopen)

        self.assertEqual(result, {"text": "3 patta bik gaye", "detected_language": "hi"})
        self.assertEqual(sent["url"], config.WISPR_API_URL)
        self.assertEqual(sent["auth"], "Bearer fl-test-key")
        self.assertEqual(sent["body"]["language"], ["hi", "en"])
        self.assertEqual(sent["body"]["context"]["dictionary_context"], ["patta", "V-BELT A-42"])
        self.assertEqual(base64.b64decode(sent["body"]["audio"]), wav_bytes())

    def test_refuses_what_is_not_a_wav(self):
        for data in (b"", b"not audio at all, clearly not audio at all, no", b"\x00" * (speech.MAX_AUDIO_BYTES + 1)):
            with self.assertRaises(speech.SpeechError):
                speech.transcribe(data, urlopen=lambda *a, **k: self.fail("must not call Wispr"))

    def test_errors_never_leak_the_key_or_wisprs_body(self):
        def rejected(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, "no", {}, io.BytesIO(b"bad key fl-test-key"))

        with self.assertRaises(speech.SpeechError) as caught:
            speech.transcribe(wav_bytes(), urlopen=rejected)

        self.assertNotIn("fl-test-key", str(caught.exception))

        def offline(request, timeout):
            raise urllib.error.URLError("down")

        with self.assertRaisesRegex(speech.SpeechError, "reach Wispr"):
            speech.transcribe(wav_bytes(), urlopen=offline)

        with self.assertRaisesRegex(speech.SpeechError, "no text"):
            speech.transcribe(wav_bytes(), urlopen=lambda r, timeout: FakeResponse({"id": "x"}))

    def test_off_without_a_key(self):
        with mock.patch.object(config, "WISPR_API_KEY", ""):
            self.assertEqual(speech.provider(), "browser")

            with self.assertRaises(speech.SpeechError):
                speech.transcribe(wav_bytes())


# ---------------------------------------------------------------------------
# Over HTTP
# ---------------------------------------------------------------------------

class VoiceHttpTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.out = mock.patch("sys.stdout", new=io.StringIO())
        self.out.start()
        self.addCleanup(self.out.stop)

    def test_voice_config_and_stt_without_wispr(self):
        with mock.patch.object(config, "WISPR_API_KEY", ""):
            response, data = self.get("/voice/config", OWNER)
            self.assertEqual(data, {"stt": "browser", "tts": "browser"})

            response, data = self.post("/stt", OWNER, {"audio_base64": base64.b64encode(wav_bytes()).decode()})
            self.assertEqual(response.status, 503)

    def test_stt_through_wispr_with_the_shop_vocabulary(self):
        with inventory_db.business_scope(1):
            inventory_db.add_alias("Oil Filter", "tel wala filter")

        sent = {}

        def fake_urlopen(request, timeout):
            sent["body"] = json.loads(request.data)
            return FakeResponse({"text": "oil filter kitne hain"})

        with mock.patch.object(config, "WISPR_API_KEY", "fl-test-key"), \
                mock.patch("agent.speech.urllib.request.urlopen", side_effect=fake_urlopen):
            response, data = self.get("/voice/config", OWNER)
            self.assertEqual(data["stt"], "wispr")

            response, data = self.post("/stt", OWNER, {"audio_base64": base64.b64encode(wav_bytes()).decode()})

        self.assertEqual(response.status, 200)
        self.assertEqual(data["text"], "oil filter kitne hain")
        self.assertIn("tel wala filter", sent["body"]["context"]["dictionary_context"])
        self.assertIn("Oil Filter", sent["body"]["context"]["dictionary_context"])
        self.assertNotIn("fl-test-key", json.dumps(data))

    def test_stt_rejects_bad_audio_and_needs_csrf(self):
        with mock.patch.object(config, "WISPR_API_KEY", "fl-test-key"):
            response, _ = self.post("/stt", OWNER, {"audio_base64": "!!!"})
            self.assertEqual(response.status, 400)

            response, data = self.post("/stt", OWNER, {"audio_base64": base64.b64encode(b"hello").decode()})
            self.assertEqual(response.status, 502)
            self.assertIn("WAV", data["error"])

            # A cookie write without the page's anti-forgery header is refused.
            response, _ = self.post("/stt", OWNER, {"audio_base64": base64.b64encode(wav_bytes()).decode()}, csrf=False)
            self.assertEqual(response.status, 401)

    def chat(self, turns, message="msg"):
        with mock.patch.object(responder_module, "chat", side_effect=turns):
            return self.post("/chat", OWNER, {"message": message})

    def test_chat_sale_then_undo(self):
        response, data = self.chat([
            llm_turn(tool_call("record_sale", item="Oil Filter", quantity=2)),
            llm_turn(content="2 oil filter sold, 8 left."),
        ])

        self.assertEqual(len(data["undo"]), 1)

        ids = [entry["transaction_id"] for entry in data["undo"]]
        response, result = self.post("/transactions/undo", OWNER, {"transaction_ids": ids})

        self.assertEqual(response.status, 200)
        self.assertIn("Undo ho gaya", result["reply"])

        with inventory_db.business_scope(1):
            self.assertEqual(inventory_db.check_stock("Oil Filter")["current_quantity"], 10)

        response, result = self.post("/transactions/undo", OWNER, {"transaction_ids": ids})
        self.assertEqual(response.status, 400)
        self.assertIn("Already undone", result["error"])

        # The undo is noted in the conversation for the next message.
        self.assertEqual(self.agent_server.histories[OWNER][-1]["user_input"], "[tapped Undo]")

    def test_large_quantity_then_confirm_button(self):
        with inventory_db.business_scope(1):
            for _ in range(3):
                inventory_db.record_restock("Oil Filter", 2)

        response, data = self.chat([llm_turn(tool_call("record_restock", item="Oil Filter", quantity=50))])

        self.assertIn("Sahi hai?", data["reply"])
        confirm = data["confirm_action"]
        self.assertEqual(self.agent_server.histories[OWNER][-1]["confirm_action"], confirm)

        with inventory_db.business_scope(1):
            self.assertEqual(inventory_db.check_stock("Oil Filter")["current_quantity"], 16)

        response, result = self.post("/action/confirm", OWNER, {"tool": confirm["tool"], "arguments": confirm["arguments"]})

        self.assertEqual(response.status, 200)
        self.assertIn("record ho gaya", result["reply"])
        self.assertEqual(len(result["output"]["undo"]), 1)

        with inventory_db.business_scope(1):
            self.assertEqual(inventory_db.check_stock("Oil Filter")["current_quantity"], 66)

    def test_confirm_button_only_records_sales_and_restocks(self):
        for body in (
            {"tool": "adjust_stock", "arguments": {"item": "Oil Filter", "new_quantity": 0, "reason": "x"}},
            {"tool": "finalize_sale", "arguments": {"lines": []}},
            {"tool": "record_sale", "arguments": "nope"},
            {"tool": "record_sale", "arguments": {"quantity": 1}},
        ):
            with self.subTest(body=body):
                response, _ = self.post("/action/confirm", OWNER, body)
                self.assertEqual(response.status, 400)

        # Extra arguments are dropped, and a sale beyond stock is still refused.
        response, result = self.post(
            "/action/confirm", OWNER,
            {"tool": "record_sale", "arguments": {"item": "Oil Filter", "quantity": 500, "confirmed": False}},
        )
        self.assertEqual(response.status, 400)
        self.assertIn("in stock", result["error"])

    def test_chat_choices_reach_the_page(self):
        with inventory_db.business_scope(1):
            inventory_db.add_item("Oil Filter Big", initial_quantity=1)

        response, data = self.chat([
            llm_turn(tool_call("ask_which_item", question="Kaunsa filter?", options=["Oil Filter", "Oil Filter Big"])),
        ])

        self.assertEqual(data["reply"], "Kaunsa filter?")
        self.assertEqual([c["label"] for c in data["choices"]], ["Oil Filter", "Oil Filter Big"])


if __name__ == "__main__":
    unittest.main()
