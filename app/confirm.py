"""Potwierdzanie próśb Amazona „Verify Request”, ale tylko dla numerów, które sami właśnie wysłaliśmy."""
import email
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email import policy
from urllib.parse import parse_qs, urlsplit

import requests
from bs4 import BeautifulSoup

from .mail import MailAuthError, retry

SENDER = "do-not-reply@amazon.com"
PATH = "/sendtokindle/verification/confirm/"
WINDOW = 180  # tyle sekund po wysyłce prośba może jeszcze dotyczyć naszego pliku


class ConfirmError(Exception):
    pass


def is_from_amazon(msg):
    """Pierwszy nagłówek Authentication-Results dopisuje Gmail; nadawca nie może go podrobić."""
    auth = " ".join(str((msg.get_all("Authentication-Results") or [""])[0]).split()).lower()
    senders = [a.addr_spec.lower() for a in msg["From"].addresses] if msg["From"] else []
    return (senders == [SENDER] and auth.startswith("mx.google.com;")
            and re.search(r"dkim=pass header\.i=@amazon\.com[ ;]", auth) is not None
            and re.search(r"dmarc=pass [^;]*header\.from=amazon\.com(\W|$)", auth) is not None)


def confirm_link(msg):
    part = msg.get_body(("html",))
    links = set()
    for a in BeautifulSoup(part.get_content() if part else "", "lxml").select("a[href]"):
        url = urlsplit(a["href"])
        # Mail owija adres w przekierowanie /gp/f.html?U=<cel>. Bierzemy cel, a potem sprawdzamy domenę.
        target = (parse_qs(url.query).get("U") or [a["href"]])[0]
        t = urlsplit(target)
        if t.scheme == "https" and t.netloc == "www.amazon.com" and t.path.startswith(PATH):
            links.add(target)
    return links.pop() if len(links) == 1 else None


def fetch(cfg, since):
    """[(uid, czas odebrania, wiadomość)] od Amazona. Skrzynka jest otwierana tylko do odczytu."""
    box = retry(lambda: imaplib.IMAP4_SSL("imap.gmail.com", timeout=60))
    try:
        try:
            box.login(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"])
        except imaplib.IMAP4.error as e:
            raise MailAuthError("Gmail odrzucił logowanie do skrzynki (IMAP)") from e
        box.select("INBOX", readonly=True)
        day = datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)
        months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
        found = box.uid("SEARCH", "FROM", f'"{SENDER}"', "SINCE", f"{day.day}-{months[day.month - 1]}-{day.year}")[1]
        out = []
        for uid in found[0].split():
            data = box.uid("FETCH", uid.decode(), "(INTERNALDATE BODY.PEEK[])")[1]
            head, raw = data[0]
            when = datetime.strptime(re.search(rb'INTERNALDATE "([^"]+)"', head)[1].decode().strip(), "%d-%b-%Y %H:%M:%S %z")
            out.append((uid.decode(), when.timestamp(), email.message_from_bytes(raw, policy=policy.default)))
        return out
    finally:
        try:
            box.logout()
        except Exception:
            pass


def open_link(link):
    r = retry(lambda: requests.get(link, allow_redirects=False, timeout=60,
                                   headers={"User-Agent": "tygodnik-kindle/1.0"}))
    if r.status_code != 200 or "successfully verified" not in r.text:
        raise ConfirmError(f"Amazon nie przyjął potwierdzenia (HTTP {r.status_code})")


def confirm(cfg, start, end, done):
    """Zwraca uid potwierdzonej wiadomości albo None, gdy prośba jeszcze nie przyszła."""
    match = [(uid, link) for uid, when, msg in fetch(cfg, start)
             if uid not in done and start - 1 <= when <= end + WINDOW and is_from_amazon(msg)
             and (link := confirm_link(msg))]
    if not match:
        return None
    if len(match) > 1:
        raise ConfirmError("przyszło kilka próśb naraz i nie wiadomo, która dotyczy Tygodnika")
    open_link(match[0][1])
    return match[0][0]
