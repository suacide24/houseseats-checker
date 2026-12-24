"""Tests for the Telegram Hide buttons (no network)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import houseseats_checker as hc  # noqa: E402
import telegram_hides as th  # noqa: E402

GROUP, SHOW = hc.TELEGRAM_CHAT_ID, "Steve Falcon's Comedy Hypnosis Hour"
ID = hc.hide_id(SHOW)


class HideTapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        self.deny, self.site = d / "denylist.txt", d / "houseseats_shows.json"
        self.deny.write_text("# my list\n\nMotown\n")
        (d / "history.json").write_text(json.dumps(
            {"shows": {"HouseSeats|x": {"name": SHOW}, "HouseSeats|m": {"name": "Motown Extreme"}}}))
        self.site.write_text(json.dumps({"status": "ok", "count": 2, "shows": [{"name": SHOW}, {"name": "Other"}]}))
        self.updates, self.calls, self.member = [], [], {"status": "member"}
        for p in (mock.patch.multiple(hc, DENYLIST_FILE=self.deny, HISTORY_FILE=d / "history.json",
                                      HOUSESEATS_OUTPUT_FILE=self.site, LOG_FILE=d / "log", TELEGRAM_BOT_TOKEN="t"),
                  mock.patch.object(hc, "_tg_call", side_effect=self.telegram), mock.patch("builtins.print"),
                  mock.patch.object(th.time, "sleep")):
            p.start()
            self.addCleanup(p.stop)

    def telegram(self, method, payload):
        """A fake Telegram that forgets updates once a later offset is asked for."""
        self.calls.append((method, payload))
        if method == "getUpdates":
            if self.updates is None:
                return None
            self.updates = [u for u in self.updates if u["update_id"] >= payload.get("offset", 0)]
            return list(self.updates)
        return self.member if method == "getChatMember" else True

    def tap(self, action="h", chat=GROUP, hide=ID, n=1):
        name = SHOW if hide == ID else "?"
        return {"update_id": n, "callback_query": {
            "id": "q", "from": {"id": 5}, "data": f"hs:{action}:{hide}",
            "message": {"message_id": 9, "chat": {"id": chat}, "reply_markup": {"inline_keyboard": [
                [{"text": "Open", "url": "https://x"}], [hc.hide_button(name, undo=action == "u")],
                [hc.hide_button("Other")]]}}}}

    def start(self, text):
        return {"update_id": 1, "message": {"text": text, "from": {"id": 5}, "chat": {"id": 5}}}

    def called(self, method):
        return [p for m, p in self.calls if m == method]

    def test_tap_hides_everywhere_and_button_becomes_undo(self):
        self.updates = [self.tap()]
        self.assertEqual(th.process(), 1)
        self.assertEqual(self.deny.read_text(), f"# my list\n\nMotown\n{SHOW}\n")
        self.assertIn(SHOW.lower(), hc.load_denylist())
        site = json.loads(self.site.read_text())
        self.assertEqual((site["count"], [s["name"] for s in site["shows"]]), (1, ["Other"]))
        self.assertIn("Hidden", self.called("answerCallbackQuery")[0]["text"])
        rows = self.called("editMessageReplyMarkup")[0]["reply_markup"]["inline_keyboard"]
        self.assertEqual(rows[0][0]["url"], "https://x")
        self.assertEqual(rows[1][0]["callback_data"], f"hs:u:{ID}")
        self.assertEqual(rows[2][0], hc.hide_button("Other"))
        self.assertEqual(self.updates, [])  # confirmed, so not handled again

    def test_undo_restores_the_file_exactly(self):
        before = self.deny.read_text()
        self.updates = [self.tap(), self.tap("h", n=2), self.tap("u", n=3)]  # double tap is harmless
        th.process()
        self.assertEqual(self.deny.read_text(), before)
        self.assertEqual(self.called("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"][1][0],
                         hc.hide_button(SHOW))

    def test_undo_says_when_another_entry_still_hides_it(self):
        self.updates = [self.tap("u", hide=hc.hide_id("Motown Extreme"))]
        th.process()
        self.assertIn("motown", self.called("answerCallbackQuery")[0]["text"])

    def test_link_works_for_group_members_only(self):
        self.updates = [self.start(f"/start hs-h-{ID}")]
        self.member = {"status": "left"}
        self.assertEqual(th.process(), 0)
        self.assertNotIn(SHOW, self.deny.read_text())
        self.updates, self.member = [self.start(f"/start hs-h-{ID}")], None  # lookup failed: also refused
        self.assertEqual(th.process(), 0)
        self.updates, self.member = [self.start(f"/start hs-h-{ID}")], {"status": "creator"}
        self.assertEqual(th.process(), 1)
        self.assertIn(SHOW, self.deny.read_text())
        self.assertEqual(self.called("sendMessage")[-1]["chat_id"], 5)

    def test_tap_from_another_chat_needs_membership(self):
        self.updates, self.member = [self.tap(chat=123)], {"status": "left"}
        self.assertEqual(th.process(), 0)
        self.assertNotIn(SHOW, self.deny.read_text())

    def test_other_traffic_and_unknown_shows_change_nothing(self):
        before = self.deny.read_text()
        self.updates = [self.start("hello"), self.start("/start"), self.tap(hide="0" * 12),
                        {"update_id": 2, "callback_query": {"id": "q", "data": "cbva:1", "from": {"id": 5}}},
                        {"update_id": 3, "edited_message": {}}]
        self.assertEqual(th.process(), 0)
        self.assertEqual(self.deny.read_text(), before)

    def test_one_bad_update_does_not_block_the_next(self):
        self.updates = [{"update_id": 1, "callback_query": {"data": f"hs:h:{ID}", "message": "junk"}}, self.tap(n=2)]
        self.assertEqual(th.process(), 1)

    def test_telegram_being_down_never_fails_the_run(self):
        self.updates = None
        self.assertEqual(th.main([]), 0)
        self.assertEqual(th.main(["--listen", "60"]), 0)

    def test_link_matches_what_the_bot_accepts(self):
        payload = hc.get_hide_link(SHOW).split("?start=")[1]
        self.assertLessEqual(len(payload), 64)
        self.assertTrue(th.ACTION_RE.match(th.START_RE.match("/start " + payload).group(1)))


if __name__ == "__main__":
    unittest.main()
