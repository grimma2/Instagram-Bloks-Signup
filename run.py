"""
CLI entrypoint.

Usage:
  python run.py --email my_mail --bots 1
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bloks.client import MobileBloksCAASignupClient, MobileBloksSignupError
from bloks.proxies import build_proxies, format_proxy_line, load_proxy_lines, parse_proxy_line
from email_plugins import list_providers, load_provider


load_dotenv()


HITS_HEADERS = [
    "Username",
    "Password",
    "Email",
    "Session ID",
    "Proxy Provider",
    "Proxy",
    "Session File",
    "Wizard Session File",
]

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("lab")

_hits_lock = threading.Lock()


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = val


def _read_hits(path: Path) -> List[Dict[str, str]]:
    if not path.is_file() or path.stat().st_size == 0:
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_hits(path: Path, rows: List[Dict[str, str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HITS_HEADERS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in HITS_HEADERS})


def append_hit(path: Path, row: Dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _hits_lock:
        rows = _read_hits(path)
        existing = {(item.get("Username") or "").lower() for item in rows}
        user = (row.get("Username") or "").lower()
        if user and user in existing:
            log.info("skip duplicate @%s", row.get("Username"))
            return
        rows.append(row)
        _write_hits(path, rows)


def _safe_username(username: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", username).strip("._") or "account"


def _session_path(username: str, stamp: str) -> Path:
    return ROOT / "sessions" / f"{_safe_username(username)}_{stamp}.json"


def _wizard_session_path(username: str, stamp: str) -> Path:
    return ROOT / "sessions" / f"{_safe_username(username)}_{stamp}.wizard.json"


def _looks_like_email(value: str) -> bool:
    text = (value or "").strip()
    if " " in text or text.count("@") != 1:
        return False
    local, _, domain = text.partition("@")
    return bool(local and domain and "." in domain)


def create_one(
    *,
    bot_id: int,
    proxy_line: str,
    email_client: Any,
    signup_email: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    cfg = parse_proxy_line(proxy_line)
    if not cfg:
        log.error("[bot-%s] bad proxy: %s", bot_id, proxy_line)
        return None

    sid = f"b{bot_id}{int(time.time()) % 100000:05d}"[:8]
    proxies = build_proxies(cfg, session_id=sid)
    paste = format_proxy_line(cfg)

    log.info("[bot-%s] proxy %s:%s", bot_id, cfg["host"], cfg["port"])
    client = MobileBloksCAASignupClient(
        proxies=proxies,
        email_client=email_client,
    )
    try:
        creds = client.run(email=signup_email, order_attempt=bot_id - 1)
    except MobileBloksSignupError as exc:
        log.error("[bot-%s] fail: %s", bot_id, exc)
        return None
    except Exception as exc:
        log.exception("[bot-%s] error: %s", bot_id, exc)
        return None

    if not creds:
        log.error("[bot-%s] fail: no creds", bot_id)
        return None

    username = creds.get("username") or f"bot{bot_id}"
    stamp = time.strftime("%Y%m%dT%H%M%S")
    session_file = _session_path(username, stamp)
    wizard_file = _wizard_session_path(username, stamp)
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(
        json.dumps(client.instagrapi_settings(proxy=paste), indent=2),
        encoding="utf-8",
    )
    wizard_file.write_text(
        json.dumps(client.safari_web_settings(), indent=2),
        encoding="utf-8",
    )

    hit = {
        "Username": creds.get("username") or "",
        "Password": creds.get("password") or "",
        "Email": creds.get("email") or "",
        "Session ID": creds.get("session_id") or "",
        "Proxy Provider": "",
        "Proxy": paste,
        "Session File": str(session_file.relative_to(ROOT)),
        "Wizard Session File": str(wizard_file.relative_to(ROOT)),
    }
    log.info("[bot-%s] hit @%s %s", bot_id, hit["Username"], hit["Email"])
    return hit


def main(argv: Optional[List[str]] = None) -> int:
    _load_dotenv(ROOT / ".env")

    ap = argparse.ArgumentParser(description="instagram mobile bloks signup")
    ap.add_argument(
        "--email",
        default=os.environ.get("EMAIL_PROVIDER", "my_mail"),
        help="email plugin name",
    )
    ap.add_argument("--proxies", default="proxies.txt", help="proxy list file")
    ap.add_argument("--bots", type=int, default=1, help="worker count")
    ap.add_argument("--hits", default="hits.csv", help="output csv")
    ap.add_argument("--list-emails", action="store_true", help="list plugins")
    ap.add_argument(
        "--manual",
        action="store_true",
        help="one test bot: type your email, then the verification code",
    )
    args = ap.parse_args(argv)

    if args.list_emails:
        print("plugins:")
        for name in list_providers():
            print(f"  {name}")
        return 0

    proxies_path = Path(args.proxies)
    if not proxies_path.is_file():
        log.error("missing %s (copy proxies.txt.example)", proxies_path)
        return 2

    lines = load_proxy_lines(str(proxies_path))
    if not lines:
        log.error("no proxies in %s", proxies_path)
        return 2

    hits_path = Path(args.hits)
    if args.manual:
        signup_email = ""
        while not _looks_like_email(signup_email):
            signup_email = input("Введите свой email: ").strip()
            if not _looks_like_email(signup_email):
                log.error("нужен адрес вида name@domain")
        log.info("manual bot=1 email=%s hits=%s", signup_email, hits_path)
        hit = create_one(
            bot_id=1,
            proxy_line=lines[0],
            email_client=None,
            signup_email=signup_email,
        )
        ok = 0
        if hit and hit.get("Username") and hit.get("Session ID"):
            append_hit(hits_path, hit)
            ok = 1
        log.info("done %s/1 -> %s", ok, hits_path.resolve())
        return 0 if ok else 1

    try:
        email_client = load_provider(args.email)
    except Exception as exc:
        log.error("email plugin: %s", exc)
        return 2

    if hasattr(email_client, "get_balance"):
        try:
            bal = email_client.get_balance()
            log.info("email=%s balance=%s", args.email, bal)
        except Exception as exc:
            log.warning("balance check failed: %s", exc)

    bots = max(1, int(args.bots))
    log.info(
        "start bots=%s proxies=%s email=%s hits=%s",
        bots,
        len(lines),
        args.email,
        hits_path,
    )

    ok = 0
    with ThreadPoolExecutor(max_workers=bots) as pool:
        futs = []
        for i in range(bots):
            proxy_line = lines[i % len(lines)]
            futs.append(
                pool.submit(
                    create_one,
                    bot_id=i + 1,
                    proxy_line=proxy_line,
                    email_client=email_client,
                )
            )
        for fut in as_completed(futs):
            hit = fut.result()
            if hit and hit.get("Username") and hit.get("Session ID"):
                append_hit(hits_path, hit)
                ok += 1

    log.info("done %s/%s -> %s", ok, bots, hits_path.resolve())
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
