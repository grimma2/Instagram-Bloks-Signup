"""Load saved Safari sessions from hits.csv and read Instagram.

Session restore follows the insta-wizard docs: construct the client, then
load_state(). Password login is not called. Proxy is not stored in the
session file, so it is taken from the hits row and passed to the constructor.
"""

from __future__ import annotations

import asyncio
import csv
import json
import random
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
WIZARD_SRC = ROOT.parent / "insta-wizard" / "src"
if str(WIZARD_SRC) not in sys.path:
    sys.path.insert(0, str(WIZARD_SRC))

from insta_wizard import ProxyInfo, SafariWebClient

PUBLIC_USERNAMES = ("instagram", "nasa", "natgeo", "bbcnews")
READ_DELAY_SECONDS = 3.0
_CARD_KEYS = ("id", "pk", "username", "full_name", "name")


def _load_hits(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _profile_user(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    user = payload.get("user")
    if isinstance(user, dict):
        return user
    return payload


def _pick_fields(payload: Any, keys: tuple[str, ...]) -> dict[str, Any]:
    found: dict[str, Any] = {}

    def walk(node: Any, depth: int) -> None:
        if depth > 6 or not isinstance(node, dict):
            return
        for key, value in node.items():
            if key in keys and key not in found and isinstance(value, (str, int)):
                found[key] = value
            elif isinstance(value, dict):
                walk(value, depth + 1)

    walk(payload, 0)
    return found


def _print_profile(username: str, user: dict[str, Any]) -> None:
    media = user.get("edge_owner_to_timeline_media") or {}
    count = media.get("count") if isinstance(media, dict) else None
    print(
        "public profile "
        f"@{user.get('username') or username} "
        f"id={user.get('id') or user.get('pk') or '?'} "
        f"name={user.get('full_name') or ''} "
        f"posts={count if count is not None else '?'}"
    )


def _print_card(card: Any) -> None:
    fields = _pick_fields(card, _CARD_KEYS)
    if not fields:
        print("user card: empty")
        return
    parts = " ".join(f"{key}={value}" for key, value in fields.items())
    print(f"user card {parts}")


def _print_own_account(response: Any) -> None:
    form = response.get("form_data") if isinstance(response, dict) else None
    if not isinstance(form, dict):
        status = response.get("status") if isinstance(response, dict) else type(response).__name__
        print(f"own account: unexpected response status={status}")
        return
    print("own account")
    print(f"  username : {form.get('username') or ''}")
    print(f"  name     : {form.get('first_name') or ''} {form.get('last_name') or ''}".rstrip())
    print(f"  email    : {form.get('email') or ''}")
    print(f"  phone    : {form.get('phone_number') or ''}")
    print(f"  bio      : {form.get('biography') or ''}")
    print(f"  url      : {form.get('external_url') or ''}")
    print(f"  confirmed: email={form.get('is_email_confirmed')} phone={form.get('is_phone_confirmed')}")


async def _read_account(row: dict[str, str]) -> None:
    username = (row.get("Username") or "").strip() or "?"
    wizard = (row.get("Wizard Session File") or "").strip()
    if not wizard:
        print(f"skip @{username}: no wizard session")
        return

    session_path = Path(wizard)
    if not session_path.is_absolute():
        session_path = ROOT / session_path
    if not session_path.is_file():
        print(f"skip @{username}: missing {session_path}")
        return

    proxy_line = (row.get("Proxy") or "").strip()
    proxy = ProxyInfo.from_string(proxy_line) if proxy_line else None
    target = random.choice(PUBLIC_USERNAMES)
    print(f"load @{username} session={session_path.name}")

    async with SafariWebClient(proxy=proxy) as client:
        with session_path.open(encoding="utf-8") as handle:
            client.load_state(json.load(handle))
        print(f"session loaded, wait {READ_DELAY_SECONDS:.0f}s")
        await asyncio.sleep(READ_DELAY_SECONDS)

        try:
            profile = await client.user.web_profile_info(target)
            user = _profile_user(profile)
            _print_profile(target, user)
            user_id = str(user.get("id") or user.get("pk") or "").strip()
            if user_id:
                card = await client.user.user_short_gql(user_id)
                _print_card(card)
            else:
                print("user card: profile had no id")
        except Exception as exc:
            print(f"public read failed: {exc}")

        try:
            own = await client.account.get_edit_form_data()
            _print_own_account(own)
        except Exception as exc:
            print(f"own account failed: {exc}")


async def main() -> None:
    hits_path = ROOT / "hits.csv"
    if not hits_path.is_file():
        print(f"missing {hits_path}")
        return
    rows = _load_hits(hits_path)
    if not rows:
        print("hits.csv is empty")
        return
    for row in rows:
        try:
            await _read_account(row)
        except Exception as exc:
            name = (row.get("Username") or "").strip() or "?"
            print(f"fail @{name}: {exc}")
        print("-" * 40)


if __name__ == "__main__":
    asyncio.run(main())
