"""
Demo mode (no sign-in, sample shop) and the offline command reader that
keeps chat working with no AI key or when the AI provider fails.

Run from a scratch folder, never the project folder:
    cd ~/hack_test_cwd && PYTHONPATH=~/bolnabro_hackathon \
        python3 -m unittest discover -s ~/bolnabro_hackathon/tests
"""

import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _isolation import data_patches, use_business
from agent import config, demo_data, inventory_db, offline
from agent import responder as responder_module
from agent.llm_client import LLMUnavailable

from test_sale_flow_http import HttpCase


class OfflineCase(unittest.TestCase):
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
        patch = mock.patch.dict(os.environ, {"AGENT_AUTO_APPROVE": "1"})
        patch.start()
        self.addCleanup(patch.stop)

        for name, qty in [("BOLT 10MM", 200), ("BOLT 12MM", 200), ("BOLT 16MM", 90),
                          ("OIL FILTER", 12), ("AIR FILTER", 6), ("V-BELT A-42", 10)]:
            inventory_db.add_item(name, initial_quantity=qty, sale_price=10)

        for _ in range(3):
            inventory_db.record_sale("BOLT 16MM", 2)

        self.history = []

    def say(self, message):
        """One chat turn with the AI unavailable, kept in history like the server does."""
        responder = responder_module.Responder()

        with mock.patch.object(responder_module, "chat", side_effect=LLMUnavailable("no key")), \
                mock.patch("sys.stdout", new=io.StringIO()):
            result = responder.respond(message, history=self.history)

        turn = {"user_input": message, "reply": result["reply"]}

        if result.get("confirm_action"):
            turn["confirm_action"] = result["confirm_action"]

        self.history.append(turn)
        return result

    def stock(self, name):
        return inventory_db.check_stock(name)["current_quantity"]


class QuantityAndMatchingTests(OfflineCase):
    def test_quantity_skips_the_words_that_name_the_product(self):
        self.assertEqual(offline.find_quantity("do darjan oil filter aaye", ignore={"oil", "filter"}), 24)
        self.assertEqual(offline.find_quantity("V-BELT A-42 3 aaye", ignore={"v", "belt", "a", "42"}), 3)
        self.assertEqual(offline.find_quantity("dedh sau bolt aaye", ignore={"bolt"}), 150)

    def test_do_at_the_end_is_not_two(self):
        self.assertIsNone(offline.find_quantity("bolt bech do", ignore={"bolt"}))

    def test_a_word_shared_by_several_products_matches_them_all(self):
        items, _ = offline.match_items("2 bolt bik gaye")
        self.assertEqual({i["name"] for i in items}, {"BOLT 10MM", "BOLT 12MM", "BOLT 16MM"})

    def test_more_words_said_picks_one_product(self):
        items, _ = offline.match_items("16mm bolt bik gaye")
        self.assertEqual([i["name"] for i in items], ["BOLT 16MM"])

    def test_plural_and_full_name(self):
        items, _ = offline.match_items("3 oil filters aaye")
        self.assertEqual([i["name"] for i in items], ["OIL FILTER"])

    def test_single_letters_do_not_match(self):
        items, _ = offline.match_items("sold a bolt")
        self.assertNotIn("V-BELT A-42", [i["name"] for i in items])


class OfflineConversationTests(OfflineCase):
    def test_sale_records_with_undo(self):
        result = self.say("2 BOLT 16MM bik gaye")

        self.assertIn("sale record ho gayi", result["reply"])
        self.assertEqual(self.stock("BOLT 16MM"), 82)
        self.assertEqual(len(result["undo"]), 1)
        self.assertEqual(result["items"][0]["name"], "BOLT 16MM")

    def test_restock_in_hindi_words(self):
        self.say("do darjan oil filter aaye")
        self.assertEqual(self.stock("OIL FILTER"), 36)

    def test_ambiguous_gives_buttons_and_a_tap_finishes_the_sale(self):
        first = self.say("2 bolt bik gaye")
        self.assertEqual(len(first["choices"]), 3)
        self.assertEqual(self.stock("BOLT 12MM"), 200)

        second = self.say("BOLT 12MM")
        self.assertIn("sale record ho gayi", second["reply"])
        self.assertEqual(self.stock("BOLT 12MM"), 198)

    def test_large_quantity_asks_then_haan_records(self):
        asked = self.say("80 BOLT 16MM bik gaye")

        self.assertIn("Sahi hai?", asked["reply"])
        self.assertEqual(asked["confirm_action"]["arguments"]["quantity"], 80)
        self.assertEqual(self.stock("BOLT 16MM"), 84)

        done = self.say("haan")
        self.assertIn("sale record ho gayi", done["reply"])
        self.assertEqual(self.stock("BOLT 16MM"), 4)

    def test_large_quantity_nahi_records_nothing(self):
        self.say("80 BOLT 16MM bik gaye")
        result = self.say("nahi")

        self.assertIn("kuch record nahi", result["reply"])
        self.assertEqual(self.stock("BOLT 16MM"), 84)

    def test_stock_question(self):
        result = self.say("air filter kitna hai")
        self.assertIn("AIR FILTER: 6", result["reply"])

    def test_teach_another_name_then_use_it(self):
        self.say("V-BELT A-42 ko hum patta bolte hain")
        self.say("3 patta aaye")
        self.assertEqual(self.stock("V-BELT A-42"), 13)

    def test_sale_bigger_than_stock_is_refused(self):
        result = self.say("8 AIR FILTER bik gaye")
        self.assertIn("Record nahi hua", result["reply"])
        self.assertEqual(self.stock("AIR FILTER"), 6)

    def test_missing_quantity_asks_how_many(self):
        result = self.say("oil filter aaye")
        self.assertIn("Kitne OIL FILTER", result["reply"])

    def test_not_understood_says_how_to_say_it(self):
        with mock.patch.object(responder_module, "LLM_ENABLED", False):
            result = self.say("mausam kaisa hai")

        self.assertIn("AI key set nahi", result["reply"])
        self.assertNotIn("understood", result)

    def test_ai_error_after_a_tool_ran_is_not_hidden(self):
        responder = responder_module.Responder()
        first = {"message": {"content": None, "tool_calls": [
            {"function": {"name": "search_items", "arguments": {"query": "bolt"}}}]}}
        from agent.llm_client import AttrDict

        def to_attr(value):
            if isinstance(value, dict):
                return AttrDict({k: to_attr(v) for k, v in value.items()})
            if isinstance(value, list):
                return [to_attr(v) for v in value]
            return value

        with mock.patch.object(responder_module, "chat",
                               side_effect=[to_attr(first), LLMUnavailable("429")]), \
                mock.patch("sys.stdout", new=io.StringIO()):
            with self.assertRaises(LLMUnavailable):
                responder.respond("2 bolt bik gaye", history=[])


class DemoDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shop-test-"))
        patches = data_patches(self.tmp)
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_seeds_once_with_past_history(self):
        self.assertEqual(demo_data.seed_demo_shop(), len(demo_data.ITEMS))
        self.assertEqual(demo_data.seed_demo_shop(), 0)

        use_business(self)
        self.assertEqual(len(inventory_db.list_inventory()), len(demo_data.ITEMS))
        self.assertTrue(inventory_db.list_low_stock())
        context = inventory_db.quantity_context("BOLT 16MM", "sale")
        self.assertIsNotNone(context["typical"])
        # The sample sales are in the past: today starts empty.
        self.assertEqual(inventory_db.sales_report(offline._today_start_iso())["by_item"], {})


class DemoModeHttpTests(HttpCase):
    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch.object(config, "DEMO_MODE", True),
            mock.patch.object(self.agent_server, "GOOGLE_AUTH_ENABLED", False),
            mock.patch.object(responder_module, "chat", side_effect=LLMUnavailable("no key")),
            mock.patch("sys.stdout", new=io.StringIO()),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def test_page_gives_each_browser_its_own_id(self):
        response, _ = self.request("GET", "/", raw=True)
        self.assertIn("demo_visitor=", response.getheader("Set-Cookie") or "")

    def test_config_says_demo(self):
        _, data = self.request("GET", "/auth/config")
        self.assertTrue(data["demo"])

    def test_no_sign_in_needed(self):
        response, data = self.request("GET", "/inventory")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(data["items"]), 2)

    def test_chat_works_without_an_ai_key(self):
        response, data = self.request(
            "POST", "/chat", {"message": "2 oil filter bik gaye"},
            {"Content-Type": "application/json", "Cookie": "demo_visitor=0123456789abcdef"},
        )

        self.assertEqual(response.status, 200)
        self.assertIn("sale record ho gayi", data["reply"])
        self.assertTrue(data["undo"])
        self.assertIn("demo-0123456789abcdef", self.agent_server.histories)

    def test_other_visitors_conversations_stay_private(self):
        response, _ = self.request("GET", "/transcript")
        self.assertEqual(response.status, 403)


if __name__ == "__main__":
    unittest.main()
