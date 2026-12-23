"""Testy na zmyślonym serwisie o takim układzie HTML jak tygodnikpowszechny.pl."""
import email
import io
import json
import threading
import zipfile
from datetime import datetime
from email import policy
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, quote

import pytest

from app import __main__ as cli, config, confirm, mail, site

CFG = {"TP_LOGIN": "u", "TP_PASSWORD": "p$1", "GMAIL_ADDRESS": "me@example.com",
       "GMAIL_APP_PASSWORD": "x", "KINDLE_EMAIL": "k@example.com"}


def page(body, uid=0):
    return (f"<html><body>{body}<script type='application/json' data-drupal-selector='drupal-settings-json'>"
            f"{json.dumps({'user': {'uid': uid}})}</script></body></html>")


def epub():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
    return out.getvalue()


class Fake(BaseHTTPRequestHandler):
    current, files, body, logins = "", [], b"", 0

    def log_message(self, *a):
        pass

    def reply(self, body, code=200, cookie=None):
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def do_GET(self):
        uid = 7 if "s=1" in (self.headers.get("Cookie") or "") else 0
        if self.path == "/":
            self.reply(page(f"<h2>Aktualne wydanie: Nr {Fake.current}</h2>"))
        elif self.path == "/user/login":
            self.reply(page('<form id="user-login-form"><input name="name"><input name="pass"><input name="form_build_id" value="t"></form>'))
        elif self.path == "/moje-konto" and not uid:
            self.reply(page("<h1>Zaloguj się</h1>"))  # serwis przekierowuje na logowanie, też z kodem 200
        elif self.path == "/moje-konto":
            rows = "".join(f'<h3>Nr {n}</h3><a href="/f/{n}.pdf">pdf</a><a href="/f/{n}.epub">epub</a>' for n in Fake.files)
            self.reply(page(f"<main><h2>Wydania do ściągnięcia</h2>{rows}<h2>Inne</h2><a href='/x.epub'>x</a></main>", uid))
        elif self.path.endswith(".epub") and uid:
            self.reply(Fake.body)
        else:
            self.reply("", 404)

    def do_POST(self):
        Fake.logins += 1
        form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        ok = form.get("pass") == ["p$1"] and form.get("form_build_id") == ["t"]
        self.reply(page("", 7 if ok else 0), cookie="s=1; Path=/" if ok else None)


@pytest.fixture
def sent(monkeypatch, tmp_path):
    server = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(site, "BASE", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(site, "RETRY", 0)
    monkeypatch.setattr(cli, "DATA", tmp_path)
    Fake.current, Fake.files, Fake.body, Fake.logins = "50/2026", ["50/2026", "49/2026"], epub(), 0
    out = []
    monkeypatch.setattr(mail, "send_epub", lambda cfg, to, title, name, data: out.append(name if to == CFG["KINDLE_EMAIL"] else (to, name)))
    monkeypatch.setattr(mail, "notify", lambda cfg, subject, text: out.append("ALERT"))
    monkeypatch.setattr(cli, "CONFIRM_WAIT", 0)
    monkeypatch.setattr(confirm, "fetch", lambda cfg, since: [])
    yield out
    server.shutdown()


def run(now=None):
    cli.check_new(CFG, cli.load_state(), now=now)


def test_first_run_sends_last_four_and_never_older(sent):
    Fake.files = [f"{n}/2026" for n in range(50, 43, -1)]
    web = site.Site()
    cli.check_new(CFG, cli.load_state(), web)
    cli.check_new(CFG, cli.load_state(), web)
    assert Fake.logins == 1  # sesja jest używana ponownie
    first = [f"tygodnik-powszechny-{n}-2026.epub" for n in (47, 48, 49, 50)]
    assert sent == first
    Fake.current = "51-52/2026"
    Fake.files = ["51-52/2026", *Fake.files]
    run()
    assert sent == [*first, "tygodnik-powszechny-51-52-2026.epub"]


def test_waits_for_file_then_sends_and_catches_up(sent):
    run()
    sent.clear()
    Fake.current = "51-52/2026"
    run(1000)
    run(2000)
    assert sent == []
    run(1000 + cli.LATE + 1)
    run(1000 + cli.LATE + 2)
    assert sent == ["ALERT"]
    Fake.current, Fake.files = "1/2027", ["1/2027", "51-52/2026", "50/2026"]
    run()
    assert sent[1:] == ["tygodnik-powszechny-51-52-2026.epub", "tygodnik-powszechny-1-2027.epub"]


def test_bad_file_is_not_sent(sent):
    Fake.body = b"<html>zaloguj</html>"
    with pytest.raises(site.SiteError):
        run()
    assert sent == [] and "50/2026" not in cli.load_state()["sent"]


def test_no_files_and_wrong_password(sent):
    Fake.files = []
    with pytest.raises(site.SiteError, match="subskrypcja"):
        run()
    with pytest.raises(site.AuthError):
        site.Site().login("u", "zle")


def test_smtp_failure_retries_next_time(sent, monkeypatch):
    ok = mail.send_epub

    def boom(*a):
        raise OSError("smtp")
    monkeypatch.setattr(mail, "send_epub", boom)
    with pytest.raises(OSError):
        run()
    assert cli.load_state()["sent"] == {}
    monkeypatch.setattr(mail, "send_epub", ok)
    run()
    assert sent == ["tygodnik-powszechny-49-2026.epub", "tygodnik-powszechny-50-2026.epub"]


def test_config(tmp_path):
    f = tmp_path / "c"
    f.write_text("TP_LOGIN=a\nTP_PASSWORD=x$y#=z\nGMAIL_ADDRESS=b\nGMAIL_APP_PASSWORD=ab cd ef\n")
    with pytest.raises(config.ConfigError, match="KINDLE_EMAIL"):
        config.load(f)
    f.write_text(f.read_text() + "KINDLE_EMAIL=k\n")
    c = config.load(f)
    assert c["TP_PASSWORD"] == "x$y#=z" and c["GMAIL_APP_PASSWORD"] == "abcdef"


def test_smtp_connection_is_retried(monkeypatch):
    calls = []

    class Smtp:
        def __init__(self, *a, **kw):
            calls.append(1)
            if len(calls) < 3:
                raise OSError("dns")

        def login(self, *a):
            pass

        def quit(self):
            pass
    monkeypatch.setattr(mail, "RETRY", 0)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Smtp)
    mail.check(CFG)
    assert len(calls) == 3


GOOD_AUTH = ("mx.google.com; dkim=pass header.i=@amazon.com header.s=x header.b=y; spf=pass (google.com: x) "
             "smtp.mailfrom=x@bounces.amazon.com; dmarc=pass (p=QUARANTINE sp=QUARANTINE dis=NONE) header.from=amazon.com")
TARGET = "https://www.amazon.com/sendtokindle/verification/confirm/M/TOKEN?ref_=x"


def amazon(link=TARGET, auth=GOOD_AUTH, sender="Amazon Kindle Support <do-not-reply@amazon.com>"):
    m = EmailMessage()
    m["Authentication-Results"] = auth
    m["From"] = sender
    m.set_content("x")
    m.add_alternative(f'<a href="https://www.amazon.com/gp/f.html?C=1&amp;U={quote(link, safe="")}">Verify Request</a>'
                      '<a href="https://www.amazon.com/gp/r.html?U=https%3A%2F%2Fwww.amazon.com%2Fhelp">help</a>', subtype="html")
    return email.message_from_bytes(m.as_bytes(), policy=policy.default)


@pytest.fixture
def opened(monkeypatch):
    links = []
    monkeypatch.setattr(confirm, "open_link", links.append)
    return links


def inbox(monkeypatch, *items):
    monkeypatch.setattr(confirm, "fetch", lambda cfg, since: list(items))


def test_confirms_only_matching_request(monkeypatch, opened):
    inbox(monkeypatch, ("1", 50, amazon()), ("2", 105, amazon()), ("3", 900, amazon()))
    assert confirm.confirm(CFG, 100, 104, []) == "2" and opened == [TARGET]
    assert confirm.confirm(CFG, 100, 104, ["2"]) is None and len(opened) == 1


@pytest.mark.parametrize("msg", [
    amazon("https://www.amazon.com.evil.example/sendtokindle/verification/confirm/x"),
    amazon("https://www.amazon.com@evil.example/sendtokindle/verification/confirm/x"),
    amazon("http://www.amazon.com/sendtokindle/verification/confirm/x"),
    amazon("https://www.amazon.com/other"),
    amazon(auth=GOOD_AUTH.replace("dkim=pass", "dkim=fail")),
    amazon(auth=GOOD_AUTH.replace("dmarc=pass", "dmarc=fail")),
    amazon(auth=GOOD_AUTH.replace("mx.google.com;", "evil.example;")),
    amazon(auth=GOOD_AUTH.replace("header.i=@amazon.com ", "header.i=@amazon.com.evil.example ")),
    amazon(auth=GOOD_AUTH.replace("header.from=amazon.com", "header.from=amazon.com.evil.example")
           .replace("dmarc=pass", "dmarc=none")),
    amazon(sender="do-not-reply@amazon.com.evil.example"),
])
def test_ignores_forged_requests(monkeypatch, opened, msg):
    inbox(monkeypatch, ("1", 105, msg))
    assert confirm.confirm(CFG, 100, 104, []) is None and opened == []


def test_ambiguous_requests_are_left_for_the_person(monkeypatch, opened):
    inbox(monkeypatch, ("1", 105, amazon()), ("2", 106, amazon()))
    with pytest.raises(confirm.ConfirmError):
        confirm.confirm(CFG, 100, 104, [])
    assert opened == []


def test_pending_confirmation_is_remembered(sent, monkeypatch, opened):
    run()
    state = cli.load_state()
    assert [i["number"] for i in state["confirm"]] == ["49/2026", "50/2026"]
    late = state["confirm"][1]["end"] + 100
    inbox(monkeypatch, ("9", late, amazon()))
    state["confirm"][0]["start"] -= 3000
    state["confirm"][0]["end"] -= 3000
    cli.save_state(state)
    run()
    state = cli.load_state()
    assert state["confirmed"] == ["9"] and [i["number"] for i in state["confirm"]] == ["49/2026"] and len(opened) == 1


def test_schedule():
    def after(day, hour, minute=0):  # grudzień 2026: 21 to poniedziałek
        return cli.next_check(datetime(2026, 12, day, hour, minute)).strftime("%d %H:%M")
    assert [after(21, 5), after(21, 6), after(21, 12, 1)] == ["21 06:00", "21 12:00", "21 18:00"]
    assert after(21, 18) == "22 00:00"  # wtorek
    assert [after(22, 12, 30), after(24, 21), after(24, 22)] == ["22 14:00", "24 22:00", "25 06:00"]
    assert after(27, 19) == "28 06:00"


BOTH = {**CFG, "POCKETBOOK_EMAIL": "p@example.com"}


def name(n):
    return f"tygodnik-powszechny-{n}-2026.epub"


def test_pocketbook_added_later_gets_last_four_and_kindle_nothing(sent):
    Fake.files = [f"{n}/2026" for n in range(50, 44, -1)]
    run()
    sent.clear()
    cli.check_new(BOTH, cli.load_state())
    cli.check_new(BOTH, cli.load_state())
    assert sent == [("p@example.com", name(n)) for n in (47, 48, 49, 50)]
    # potwierdzenia w Amazonie dotyczą tylko Kindle
    assert len(cli.load_state()["confirm"]) == 4


@pytest.mark.parametrize("broken, other", [("k@example.com", "p@example.com"), ("p@example.com", "k@example.com")])
def test_one_reader_failing_does_not_block_or_repeat_the_other(sent, monkeypatch, broken, other):
    out, down = [], [True]

    def send(cfg, to, title, filename, data):
        if to == broken and down[0]:
            raise OSError("smtp")
        out.append((to, filename))
    monkeypatch.setattr(mail, "send_epub", send)
    with pytest.raises(OSError):
        cli.check_new(BOTH, cli.load_state())
    assert out == [(other, name(49)), (other, name(50))]
    down[0] = False
    cli.check_new(BOTH, cli.load_state())
    assert out[2:] == [(broken, name(49)), (broken, name(50))]
