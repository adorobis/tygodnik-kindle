import argparse
import imaplib
import json
import sys
import time
from datetime import datetime, time as clock, timedelta
from itertools import takewhile
from pathlib import Path

from . import config, confirm, mail
from .site import AuthError, Site, SiteError

CONFIG = Path("/config/config.env")
DATA = Path("/data")
MAX_EPUB = 18_000_000  # Gmail: 25 MB na wiadomość po zakodowaniu base64
KEEP = 8  # ile ostatnich plików EPUB zostawić
FIRST_RUN = 4  # ile ostatnich numerów wysłać przy pierwszym uruchomieniu
LATE = 24 * 3600  # po tylu sekundach bez pliku EPUB wysyłamy powiadomienie
ALERT_EVERY = 24 * 3600
CONFIRM_WAIT = 120  # tyle sekund po wysyłce czekamy na prośbę Amazona o potwierdzenie
CONFIRM_POLL = 10
CONFIRM_KEEP = 3600  # potem uznajemy, że Amazon nie prosił o potwierdzenie
# nazwa: (pole w config.env, klucz listy wysłanych numerów w state.json)
READERS = {"kindle": ("KINDLE_EMAIL", "sent"), "pocketbook": ("POCKETBOOK_EMAIL", "sent_pocketbook")}
RELEASE_DAYS = (1, 2, 3)  # wtorek, środa, czwartek: numery wychodzą we wtorki po południu
RELEASE_HOURS = range(0, 24, 2)
OTHER_HOURS = (6, 12, 18)
RETRY_MINUTES = 30  # po przejściowym błędzie nie czekamy do następnej godziny z planu
CONFIRM_MINUTES = 15  # jak często zaglądać do skrzynki, gdy prośba Amazona się spóźnia


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def load_state():
    path = DATA / "state.json"
    return json.loads(path.read_text()) if path.exists() else {"sent": {}}


def save_state(state):
    tmp = DATA / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=1, ensure_ascii=False))
    tmp.replace(DATA / "state.json")


def active_readers(cfg):
    return [name for name, (field, _) in READERS.items() if cfg.get(field)]


def fetch(site, issue):
    """Pobiera EPUB, zapisuje kopię w data/epub i zwraca jego treść."""
    data = site.download(issue)
    folder = DATA / "epub"
    folder.mkdir(exist_ok=True)
    (folder / issue.filename).write_bytes(data)
    for old in sorted(folder.glob("*.epub"), key=lambda p: p.stat().st_mtime)[:-KEEP]:
        old.unlink()
    if len(data) > MAX_EPUB:
        raise SiteError(f"EPUB numeru {issue.number} jest za duży na e-mail ({len(data) / 1e6:.0f} MB)")
    return data


def deliver(cfg, reader, issue, data, state):
    field, key = READERS[reader]
    start = time.time()
    mail.send_epub(cfg, cfg[field], f"Tygodnik Powszechny {issue.number}", issue.filename, data)
    state.setdefault(key, {})[issue.number] = f"{datetime.now():%Y-%m-%d %H:%M}"
    if reader == "kindle":
        state.setdefault("confirm", []).append({"number": issue.number, "start": start, "end": time.time()})
    save_state(state)
    log(f"Wysłano numer {issue.number} na {reader} ({len(data) / 1e6:.1f} MB)")
    if reader != "kindle":
        return
    # Czekamy przed kolejną wysyłką, żeby każda prośba pasowała do jednego numeru.
    deadline = time.time() + CONFIRM_WAIT
    while state["confirm"] and time.time() < deadline:
        time.sleep(CONFIRM_POLL)
        confirm_pending(cfg, state)


def confirm_pending(cfg, state):
    done = state.setdefault("confirmed", [])
    for item in list(state.get("confirm", [])):
        try:
            uid = confirm.confirm(cfg, item["start"], item["end"], done)
        except (confirm.ConfirmError, mail.MailAuthError, OSError, imaplib.IMAP4.error) as e:
            log(f"Potwierdzenie numeru {item['number']}: {e}")
            if isinstance(e, OSError):
                continue  # kłopot z siecią, spróbujemy przy następnym sprawdzeniu
            state["confirm"].remove(item)
            save_state(state)
            alert(cfg, state, f"Nie udało się potwierdzić wysyłki numeru {item['number']}: {e}. "
                              "Kliknij „Verify Request” w mailu od Amazona, masz na to 48 godzin.")
            continue
        if uid:
            done.append(uid)
            del done[:-50]
            state["confirm"].remove(item)
            log(f"Potwierdzono w Amazonie numer {item['number']}")
        elif time.time() - item["end"] > CONFIRM_KEEP:
            state["confirm"].remove(item)
        save_state(state)


def check_new(cfg, state, site=None, now=None):
    """Wysyła wydania, których jeszcze nie było."""
    now = now or time.time()
    site = site or Site()
    confirm_pending(cfg, state)
    issues = site.issues(cfg["TP_LOGIN"], cfg["TP_PASSWORD"])
    files, errors = {}, []
    for reader in active_readers(cfg):
        sent = state.get(READERS[reader][1]) or {}
        if sent:
            # Tylko numery nowsze od ostatnio wysłanego. Starsze, nawet jeśli widoczne na koncie, pomijamy.
            new = list(takewhile(lambda i: i.number not in sent, issues))
        else:
            new = issues[:FIRST_RUN]
        try:
            for issue in reversed(new):
                if issue.number not in files:
                    files[issue.number] = fetch(site, issue)
                deliver(cfg, reader, issue, files[issue.number], state)
        except Exception as e:  # kłopot z jednym czytnikiem nie może zatrzymać drugiego
            log(f"Wysyłka na {reader}: {type(e).__name__}: {e}")
            errors.append(e)
    if errors:
        raise errors[0]
    current = site.current()
    if current in {i.number for i in issues}:
        if state.pop("waiting", None):
            save_state(state)
        return
    waiting = state.get("waiting") or {}
    if waiting.get("number") != current:
        state["waiting"] = {"number": current, "since": now}
        save_state(state)
        log(f"Numer {current} jest już na stronie, ale bez pliku EPUB. Będę sprawdzać dalej.")
    elif now - waiting["since"] > LATE:
        alert(cfg, state, f"Numer {current} nadal nie ma pliku EPUB w „Moje konto”.")


def alert(cfg, state, error):
    """E-mail o problemie, najwyżej raz na dobę dla tego samego błędu."""
    last = state.get("alert") or {}
    if last.get("text") == error and time.time() - last["at"] < ALERT_EVERY:
        return
    try:
        mail.notify(cfg, "Tygodnik na Kindle: problem", f"{error}\n\nLogi: docker logs tygodnik-kindle\n")
    except Exception as e:
        log(f"Nie udało się wysłać powiadomienia: {e}")
        return
    state["alert"] = {"text": error, "at": time.time()}
    save_state(state)


def next_check(now):
    """Najbliższa godzina z planu, późniejsza niż now (czas lokalny)."""
    for days in range(2):
        day = now.date() + timedelta(days=days)
        for hour in RELEASE_HOURS if day.weekday() in RELEASE_DAYS else OTHER_HOURS:
            when = datetime.combine(day, clock(hour))
            if when > now:
                return when


def rest(until, stamp):
    """Czeka, ale budzi się wcześniej, gdy ktoś poprawi config.env. Zwraca True, jeśli plik się zmienił."""
    while (left := (until - datetime.now()).total_seconds()) > 0:
        time.sleep(min(30, max(1, left)))
        if CONFIG.exists() and CONFIG.stat().st_mtime != stamp:
            return True
    return False


def loop():
    log("Start")
    site, site_stamp = None, None
    waiting = None
    failures = 0
    while True:
        try:
            stamp = CONFIG.stat().st_mtime if CONFIG.exists() else 0
            cfg = config.load(CONFIG)
            waiting = None
        except config.ConfigError as e:
            if str(e) != waiting:
                waiting = str(e)
                log(f"Czekam na konfigurację: {e}")
            time.sleep(60)
            continue
        if stamp != site_stamp:  # nowy config.env, więc nowa sesja
            site, site_stamp = Site(), stamp
        until = None
        state = load_state()
        try:
            check_new(cfg, state, site)
            failures = 0
        except (AuthError, mail.MailAuthError) as e:
            log(f"Błąd logowania: {e}")
            until = datetime.now() + timedelta(hours=24)  # nie próbujemy w kółko z błędnym hasłem
            alert(cfg, state, str(e))
        except Exception as e:
            failures += 1
            until = min(datetime.now() + timedelta(minutes=RETRY_MINUTES), next_check(datetime.now()))
            log(f"Błąd: {type(e).__name__}: {e}")
            if failures >= 3:  # pojedyncza awaria sieci nie jest warta maila
                alert(cfg, state, f"{type(e).__name__}: {e}")
        if until is None:
            until = next_check(datetime.now())
            log(f"Następne sprawdzenie: {until:%d.%m %H:%M}")
        while state.get("confirm") and datetime.now() < until:
            if rest(min(until, datetime.now() + timedelta(minutes=CONFIRM_MINUTES)), stamp):
                break
            confirm_pending(cfg, state)
        rest(until, stamp)


def verify(cfg):
    ok = True
    site = Site()
    try:
        log(f"Aktualny numer: {site.current()}")
        numbers = [i.number for i in site.issues(cfg["TP_LOGIN"], cfg["TP_PASSWORD"])]
        log("Tygodnik: logowanie OK, EPUB dla numerów " + ", ".join(numbers))
    except SiteError as e:
        ok = False
        log(f"Tygodnik: {e}")
    try:
        mail.check(cfg)
        confirm.fetch(cfg, time.time())
        log("Gmail: wysyłka i odczyt OK, czytniki: " + ", ".join(active_readers(cfg)))
    except Exception as e:
        ok = False
        log(f"Gmail: {e}")
    return ok


def main():
    p = argparse.ArgumentParser(prog="tygodnik-kindle")
    p.add_argument("command", choices=["run", "check", "send"], nargs="?", default="run",
                   help="run: praca ciągła; check: test haseł, nic nie wysyła; send: wyślij numer teraz")
    p.add_argument("--issue", help="np. 50/2026 (domyślnie najnowszy)")
    p.add_argument("--to", choices=list(READERS), help="tylko na ten czytnik (domyślnie na wszystkie skonfigurowane)")
    args = p.parse_args()
    if args.command == "run":
        return loop()
    try:
        cfg = config.load(CONFIG)
        if args.command == "check":
            sys.exit(0 if verify(cfg) else 1)
        site = Site()
        issues = {i.number: i for i in site.issues(cfg["TP_LOGIN"], cfg["TP_PASSWORD"])}
        number = args.issue or next(iter(issues))
        if number not in issues:
            raise SiteError(f"nie ma numeru {number}, dostępne: {', '.join(issues)}")
        readers = [args.to] if args.to else active_readers(cfg)
        if args.to and args.to not in active_readers(cfg):
            raise config.ConfigError(f"brakuje w config.env: {READERS[args.to][0]}")
        data, state = fetch(site, issues[number]), load_state()
        for reader in readers:
            deliver(cfg, reader, issues[number], data, state)
    except (config.ConfigError, SiteError, mail.MailAuthError, OSError) as e:
        log(f"Błąd: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
