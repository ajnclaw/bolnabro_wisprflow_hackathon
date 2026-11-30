"""
Bills by voice: the owner says the products, quantities and rates in the
chat, reviews a draft (nothing written), and the "Bill banao" button makes
the bill through /sale/finalize.
"""

import io
import os
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import bill_draft, business, inventory_db
from agent import responder as responder_module
from agent.llm_client import LLMUnavailable

import shutil
import tempfile
import unittest

from _isolation import data_patches
from test_demo_and_offline import OfflineCase
from test_sale_flow_http import OWNER, HttpCase, llm_turn, tool_call


class VoiceBillCase(OfflineCase):
    def setUp(self):
        super().setUp()
        inventory_db.add_item("NO PRICE PART", initial_quantity=5)

    def say(self, message):
        """Like OfflineCase.say, also keeping the bill draft the server keeps."""
        responder = responder_module.Responder()

        with mock.patch.object(responder_module, "chat", side_effect=LLMUnavailable("no key")), \
                mock.patch("sys.stdout", new=io.StringIO()):
            result = responder.respond(message, history=self.history)

        turn = {"user_input": message, "reply": result["reply"]}

        for key in ("confirm_action", "bill_draft"):
            if result.get(key):
                turn[key] = result[key]

        self.history.append(turn)
        return result


class BuildDraftTests(VoiceBillCase):
    def test_prices_quantities_and_totals(self):
        business.update_business(1, {"default_tax_rate": 18}, actor="t")
        draft, problems = bill_draft.build_draft([
            {"item": "OIL FILTER", "quantity": 2, "unit_price": 140},
            {"item": "bolt 12mm", "quantity": None, "quantity_spoken": "do darjan"},
        ])

        self.assertEqual(problems, [])
        self.assertEqual([(l["item"], l["quantity"], l["unit_price"]) for l in draft["lines"]],
                         [("OIL FILTER", 2, 140.0), ("BOLT 12MM", 24, 10.0)])
        self.assertEqual(draft["subtotal"], 520.0)
        self.assertEqual(draft["tax"], 93.6)
        self.assertEqual(draft["total"], 613.6)

    def test_problems_instead_of_guesses(self):
        cases = {
            "unknown": [{"item": "carburettor", "quantity": 1}],
            "ambiguous": [{"item": "bolt", "quantity": 1}],
            "no price": [{"item": "NO PRICE PART", "quantity": 1}],
            "too many": [{"item": "AIR FILTER", "quantity": 4}, {"item": "AIR FILTER", "quantity": 3}],
            "empty": [],
        }

        for label, lines in cases.items():
            with self.subTest(label):
                draft, problems = bill_draft.build_draft(lines)
                self.assertIsNone(draft)
                self.assertTrue(problems)

        _, problems = bill_draft.build_draft(cases["ambiguous"])
        self.assertEqual(len(problems[0].choices), 3)

    def test_drafting_writes_nothing(self):
        bill_draft.build_draft([{"item": "OIL FILTER", "quantity": 2}])
        self.assertEqual(self.stock("OIL FILTER"), 12)


class OfflineBillTests(VoiceBillCase):
    def test_one_sentence_makes_a_draft(self):
        result = self.say("bill banao 2 oil filter 140 ke aur 10 bolt 12mm")
        lines = result["bill_draft"]["lines"]

        self.assertEqual([(l["item"], l["quantity"], l["unit_price"]) for l in lines],
                         [("OIL FILTER", 2, 140.0), ("BOLT 12MM", 10, 10.0)])
        self.assertIn("Bill banao", result["reply"])
        self.assertEqual(self.stock("OIL FILTER"), 12)

    def test_unclear_product_buttons_carry_the_whole_bill(self):
        asked = self.say("bill banao 2 oil filter aur 5 bolt")
        self.assertEqual(len(asked["choices"]), 3)

        pick = next(c for c in asked["choices"] if c["label"] == "BOLT 10MM")
        result = self.say(pick["message"])
        self.assertEqual([(l["item"], l["quantity"]) for l in result["bill_draft"]["lines"]],
                         [("OIL FILTER", 2), ("BOLT 10MM", 5)])

    def test_add_to_the_draft_on_screen(self):
        self.say("bill banao 2 oil filter")
        result = self.say("aur 3 air filter bhi jodo")
        self.assertEqual([l["item"] for l in result["bill_draft"]["lines"]], ["OIL FILTER", "AIR FILTER"])

    def test_a_size_alone_does_not_pick_a_product(self):
        result = self.say("bill banao 5 nut 16mm")
        self.assertIsNone(result["bill_draft"])
        self.assertIn("nahi mila", result["reply"])

    def test_change_edits_the_line_instead_of_adding_one(self):
        inventory_db.add_item("NUT 12MM", initial_quantity=100, sale_price=10)
        self.say("bill banao 2 oil filter 140 ke aur 10 bolt 12mm")
        result = self.say("aur 5 nut 12mm bhi jodo, oil filter 145 ka karo")
        lines = [(l["item"], l["quantity"], l["unit_price"]) for l in result["bill_draft"]["lines"]]

        self.assertEqual(lines, [("OIL FILTER", 2, 145.0), ("BOLT 12MM", 10, 10.0), ("NUT 12MM", 5, 10.0)])

    def test_bill_without_items_asks_what(self):
        result = self.say("bill banao")
        self.assertIn("Bill mein kya kya hai", result["reply"])
        self.assertIsNone(result["bill_draft"])

    def test_stock_shortfall_is_said(self):
        result = self.say("bill banao 9 air filter")
        self.assertIn("sirf 6", result["reply"])
        self.assertIsNone(result["bill_draft"])


class AiBillTests(VoiceBillCase):
    def respond(self, turns, message="bill banao", history=None):
        prompts = []

        def fake_chat(_name, _model, messages, **_kwargs):
            prompts.append(messages[1]["content"])
            return next(scripted)

        scripted = iter(turns)
        with mock.patch.object(responder_module, "chat", side_effect=fake_chat), \
                mock.patch("sys.stdout", new=io.StringIO()):
            result = responder_module.Responder().respond(message, history=history or [])

        return result, prompts

    def test_draft_bill_shows_the_draft(self):
        result, _ = self.respond([
            llm_turn(tool_call("draft_bill", lines=[{"item": "OIL FILTER", "quantity": 2, "unit_price": 140}])),
        ])

        self.assertEqual(result["bill_draft"]["total"], 280.0)
        self.assertIn("Bill ka draft", result["reply"])
        self.assertEqual(self.stock("OIL FILTER"), 12)

    def test_problems_go_back_to_the_model(self):
        result, _ = self.respond([
            llm_turn(tool_call("draft_bill", lines=[{"item": "bolt", "quantity": 2}])),
            llm_turn(content="Kaunsa bolt?"),
        ])

        self.assertIsNone(result["bill_draft"])
        self.assertEqual(result["reply"], "Kaunsa bolt?")

    def test_open_draft_is_in_the_prompt(self):
        draft, _ = bill_draft.build_draft([{"item": "OIL FILTER", "quantity": 2}])
        history = [{"user_input": "bill banao 2 oil filter", "reply": "draft", "bill_draft": draft}]
        _, prompts = self.respond([llm_turn(content="ok")], message="aur 3 nut bhi", history=history)

        self.assertIn("Bill draft currently on screen", prompts[0])
        self.assertIn("OIL FILTER qty 2", prompts[0])

    def test_same_product_twice_goes_back_to_the_model(self):
        draft, _ = bill_draft.build_draft([{"item": "OIL FILTER", "quantity": 2, "unit_price": 140}])
        history = [{"user_input": "bill banao 2 oil filter", "reply": "draft", "bill_draft": draft}]
        result, _ = self.respond([
            llm_turn(tool_call("draft_bill", lines=[
                {"item": "OIL FILTER", "quantity": 2, "unit_price": 140},
                {"item": "OIL FILTER", "quantity": 1, "unit_price": 145},
            ])),
            llm_turn(tool_call("draft_bill", lines=[{"item": "OIL FILTER", "quantity": 2, "unit_price": 145}])),
        ], message="oil filter 145 ka karo", history=history)

        self.assertEqual([(l["quantity"], l["unit_price"]) for l in result["bill_draft"]["lines"]], [(2, 145.0)])

    def test_finished_draft_is_not_in_the_prompt(self):
        draft, _ = bill_draft.build_draft([{"item": "OIL FILTER", "quantity": 2}])
        history = [
            {"user_input": "bill banao 2 oil filter", "reply": "draft", "bill_draft": draft},
            {"user_input": "[Bill banao button]", "reply": "done", "bill_done": True},
        ]
        _, prompts = self.respond([llm_turn(content="ok")], message="kitna stock", history=history)
        self.assertNotIn("Bill draft currently on screen", prompts[0])


class BillByVoiceHttpTests(HttpCase):
    def setUp(self):
        super().setUp()
        patch = mock.patch("sys.stdout", new=io.StringIO())
        patch.start()
        self.addCleanup(patch.stop)

    def chat(self, *turns, message="bill banao 2 oil filter"):
        with mock.patch.object(responder_module, "chat", side_effect=list(turns)):
            return self.post("/chat", OWNER, {"message": message})

    def test_draft_then_bill_banao(self):
        response, data = self.chat(
            llm_turn(tool_call("draft_bill", lines=[{"item": "Oil Filter", "quantity": 2, "unit_price": 140}])),
        )

        self.assertEqual(response.status, 200)
        draft = data["bill_draft"]
        self.assertEqual(draft["lines"][0]["item"], "Oil Filter")
        self.assertIn("bill_draft", self.agent_server.histories[OWNER][-1])

        with inventory_db.business_scope(1):
            self.assertEqual(inventory_db.check_stock("Oil Filter")["current_quantity"], 10)

        response, made = self.post("/sale/finalize", OWNER, {
            "lines": [{"item_id": l["item_id"], "quantity": l["quantity"], "unit_price": l["unit_price"]}
                      for l in draft["lines"]],
            "tax_rate": draft["tax_rate"],
            "request_id": "voicebill0001",
        })

        self.assertEqual(response.status, 201)
        self.assertTrue(made["bill"]["bill_number"].startswith("INV-"))
        self.assertTrue(self.agent_server.histories[OWNER][-1]["bill_done"])

        with inventory_db.business_scope(1):
            self.assertEqual(inventory_db.check_stock("Oil Filter")["current_quantity"], 8)

    def test_cancel_closes_the_draft(self):
        self.chat(llm_turn(tool_call("draft_bill", lines=[{"item": "Oil Filter", "quantity": 1}])))
        response, data = self.post("/bill/draft/cancel", OWNER, {})

        self.assertEqual(response.status, 200)
        self.assertIsNone(bill_draft.current_draft(self.agent_server.histories[OWNER]))


class DemoSellerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="shop-test-"))
        for patch in data_patches(self.tmp):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_sample_shop_can_make_bills(self):
        from agent import demo_data

        demo_data.seed_demo_shop()
        self.assertTrue(business.profile_complete(business.get_business(1)))


if __name__ == "__main__":
    unittest.main()
