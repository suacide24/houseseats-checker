#!/usr/bin/env python3
"""Act on "Hide" taps in Telegram, by editing denylist.txt.

Every alert has a Hide button per show; the website and the fallback email use
a link that opens the bot with the same instruction. Telegram holds those taps
for 24 hours until a program asks for them, so:

    python telegram_hides.py               # handle waiting taps (before each check)
    python telegram_hides.py --listen 600  # keep answering for 10 minutes
                                           # (after an alert: instant response)

A tap carries a short id of the show name (houseseats_checker.hide_id), which
is looked up in show_history.json, so it works for as long as that remembers
the show (90 days). Only group members can change the list.

The bot is shared with other projects, and reading its updates uses them up:
if another project ever needs button taps too, one program must read them all.
"""

from __future__ import annotations

import argparse
import re
import sys
import time

import houseseats_checker as hc

START_RE = re.compile(r"^/start(?:@\w+)?\s+(hs-[hu]-[0-9a-f]+)\s*$")
ACTION_RE = re.compile(r"^hs[:-]([hu])[:-]([0-9a-f]{12})$")


def show_names() -> dict:
    """{hide id: show name} for every show the checker remembers."""
    names = [entry.get("name") for entry in hc.load_show_history()["shows"].values()]
    names += hc.denylist_lines()  # so Undo still works after the history expires
    return {hc.hide_id(name): name for name in names if name}


def set_hidden(name: str, hidden: bool) -> str:
    """Add or remove one show in denylist.txt. Returns what to tell the user."""
    text = hc.DENYLIST_FILE.read_text()
    lines = text.splitlines()
    present = any(line.strip().lower() == name.lower() for line in lines)
    if hidden and not present:
        lines.append(name)
    elif not hidden and present:
        lines = [line for line in lines if line.strip().lower() != name.lower()]
    if hidden != present:
        hc.write_text_atomic(hc.DENYLIST_FILE, "\n".join(lines) + "\n")

    if hidden:
        drop_from_site(name)
        return f"🙈 Hidden: {name}"
    others = [k for k in hc.load_denylist() if k in name.lower()]
    if others:
        return f"Still hidden, because your list also has: {', '.join(sorted(others))}"
    return f"👀 Back on: {name} (listed again after the next check)"


def drop_from_site(name: str) -> None:
    """Take the show off the published list now rather than at the next check."""
    data = hc.load_source_output("HouseSeats")
    shows = data.get("shows") or []
    kept = [show for show in shows if show.get("name", "").lower() != name.lower()]
    if len(kept) != len(shows):
        hc.write_json_atomic(hc.get_output_file("HouseSeats"), {**data, "shows": kept, "count": len(kept)})


def is_group_member(user_id) -> bool:
    member = hc._tg_call("getChatMember", {"chat_id": hc.TELEGRAM_CHAT_ID, "user_id": user_id})
    status = (member or {}).get("status")
    return status in ("creator", "administrator", "member") or (
        status == "restricted" and bool(member.get("is_member"))
    )


def flip_button(markup: dict, hide_id: str, name: str, now_hidden: bool) -> dict:
    """The message's buttons, with this show's one switched to the other action."""
    return {
        "inline_keyboard": [
            [
                hc.hide_button(name, undo=now_hidden)
                if str(b.get("callback_data", "")).endswith(hide_id) else b
                for b in row
            ]
            for row in (markup or {}).get("inline_keyboard", [])
        ]
    }


def handle_update(update: dict) -> bool:
    """Handle one update. Returns True if it was a hide/undo that was applied."""
    query, message = update.get("callback_query"), update.get("message")
    if query:
        action, message = query.get("data", ""), query.get("message") or {}
        user = query.get("from", {}).get("id")
    elif message:
        start = START_RE.match(message.get("text", ""))
        action, user = (start.group(1) if start else ""), message.get("from", {}).get("id")
    else:
        return False
    match = ACTION_RE.match(action or "")
    if not match:
        return False  # not ours: another project, or ordinary chat

    chat = message.get("chat", {}).get("id")
    hidden, hide_id = match.group(1) == "h", match.group(2)
    name = show_names().get(hide_id)
    # A button in the group can only be pressed by its members.
    in_group = bool(query) and chat == hc.TELEGRAM_CHAT_ID
    if not in_group and not is_group_member(user):
        reply, name = "Only members of the alerts group can change this list.", None
    elif not name:
        reply = "I don't remember that show any more, so nothing was changed."
    else:
        reply = set_hidden(name, hidden)
        hc.log_message(f"[telegram] {'Hid' if hidden else 'Un-hid'}: {name}")

    if query:
        # Shown as a pop-up. Telegram refuses it for taps that waited a while;
        # the changed button is the confirmation then.
        hc._tg_call("answerCallbackQuery", {"callback_query_id": query.get("id"), "text": reply[:190]})
        if name and message.get("reply_markup"):
            hc._tg_call("editMessageReplyMarkup", {
                "chat_id": chat, "message_id": message.get("message_id"),
                "reply_markup": flip_button(message["reply_markup"], hide_id, name, hidden),
            })
    elif chat:
        payload = {"chat_id": chat, "text": reply}
        if name:
            payload["reply_markup"] = {"inline_keyboard": [[hc.hide_button(name, undo=hidden)]]}
        hc._tg_call("sendMessage", payload)
    return bool(name)


def process(listen_seconds: float = 0) -> int:
    """Handle waiting taps, then keep listening if asked. Returns how many
    changes were made."""
    deadline = time.monotonic() + listen_seconds
    changes, offset, errors = 0, None, 0
    while True:
        remaining = deadline - time.monotonic()
        payload = {"timeout": max(0, min(15, int(remaining))),
                   "allowed_updates": ["callback_query", "message"]}
        if offset is not None:
            payload["offset"] = offset  # also marks earlier updates as done
        updates = hc._tg_call("getUpdates", payload)
        if updates is None:
            errors += 1
            if errors >= 3 or remaining <= 0:
                break
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            try:
                changes += handle_update(update)
            except Exception as e:  # noqa: BLE001 - one bad update can't block the rest
                hc.log_message(f"[telegram] could not handle a tap: {type(e).__name__}")
        if not updates and remaining <= 0:
            break
    hc.log_message(
        f"[telegram] {changes} hide/undo change(s)" + (" - could not read taps" if errors else "")
    )
    return changes


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", type=float, default=0, metavar="SECONDS")
    options = parser.parse_args(argv)
    if hc.uses_telegram():
        process(options.listen)
    return 0  # never a reason to skip the show check


if __name__ == "__main__":
    sys.exit(main())
