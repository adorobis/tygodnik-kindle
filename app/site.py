"""Lista i pobieranie gotowych wydań z zakładki „Moje konto” na tygodnikpowszechny.pl."""
import io
import json
import re
import time
import zipfile
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

BASE = "https://www.tygodnikpowszechny.pl"
RETRY = 5.0  # sekundy przed pierwszą ponowną próbą
NUMBER = re.compile(r"Nr\s+(\d[\d\-]*/\d{4})")


class SiteError(Exception):
    pass


class AuthError(SiteError):
    """Serwis nie przyjął loginu lub hasła."""


@dataclass(frozen=True)
class Issue:
    number: str  # np. 51-52/2026
    url: str

    @property
    def filename(self):
        return f"tygodnik-powszechny-{self.number.replace('/', '-')}.epub"


def soup(text):
    return BeautifulSoup(text, "lxml")


def clean(text):
    return re.sub(r"\s+", " ", text or "").strip()


def is_logged_in(doc):
    tag = doc.select_one('script[data-drupal-selector="drupal-settings-json"]')
    try:
        return int(json.loads(tag.string)["user"]["uid"]) > 0
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def parse_current(doc):
    for h in doc.find_all("h2"):
        text = clean(h.get_text())
        if text.startswith("Aktualne wydanie") and (m := NUMBER.search(text)):
            return m[1]
    raise SiteError("nie znalazłem aktualnego wydania na stronie głównej")


def parse_account(doc):
    """Wydania z linkiem do EPUB, od najnowszego, w kolejności ze strony."""
    main = doc.select_one("main") or doc
    number, issues = None, {}
    for tag in main.find_all(["h2", "h3", "h4", "a"]):
        if tag.name != "a":
            m = NUMBER.fullmatch(clean(tag.get_text()))
            number = m[1] if m else None
        elif number and urlsplit(tag.get("href") or "").path.lower().endswith(".epub"):
            issues.setdefault(number, Issue(number, urljoin(BASE, tag["href"])))
    return list(issues.values())


class Site:
    def __init__(self):
        self.http = requests.Session()
        self.http.headers["User-Agent"] = "tygodnik-kindle/1.0 (prywatny czytnik subskrybenta)"

    def _request(self, method, url, **kw):
        url = urljoin(BASE, url)
        for attempt in range(4):
            try:
                r = self.http.request(method, url, timeout=60, **kw)
                if r.status_code != 429 and r.status_code < 500:
                    return r
                error = f"HTTP {r.status_code}"
            except requests.RequestException as e:
                error = type(e).__name__
            if attempt < 3:
                time.sleep(RETRY * 3 ** attempt)
        raise SiteError(f"{urlsplit(url).path}: {error}")

    def page(self, url):
        r = self._request("GET", url)
        if r.status_code != 200:
            raise SiteError(f"{url}: HTTP {r.status_code}")
        return soup(r.text)

    def current(self):
        """Numer aktualnego wydania ze strony głównej (bez logowania)."""
        return parse_current(self.page("/"))

    def login(self, user, password):
        form = self.page("/user/login").select_one("form#user-login-form")
        if form is None:
            raise SiteError("nie znalazłem formularza logowania")
        data = {i["name"]: i.get("value", "") for i in form.select("input[name]")}
        data.update(name=user, **{"pass": password})
        r = self._request("POST", "/user/login", data=data)
        if r.status_code not in (200, 403):
            raise SiteError(f"logowanie: HTTP {r.status_code}")
        if not is_logged_in(soup(r.text)):
            raise AuthError("logowanie do Tygodnika nie powiodło się (sprawdź TP_LOGIN i TP_PASSWORD)")

    def issues(self, user, password):
        """Wydania z konta. Loguje się tylko wtedy, gdy sesja wygasła."""
        doc = self.page("/moje-konto")
        if not is_logged_in(doc):
            self.login(user, password)
            doc = self.page("/moje-konto")
        issues = parse_account(doc)
        if not issues:
            raise SiteError("brak plików EPUB w „Moje konto” (czy subskrypcja jest aktywna?)")
        return issues

    def download(self, issue):
        r = self._request("GET", issue.url)
        if r.status_code != 200:
            raise SiteError(f"EPUB {issue.number}: HTTP {r.status_code}")
        try:
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                ok = z.read("mimetype").strip() == b"application/epub+zip" and z.testzip() is None
        except (zipfile.BadZipFile, KeyError):
            ok = False
        if not ok:
            raise SiteError(f"pobrany plik numeru {issue.number} nie jest poprawnym EPUB")
        return r.content
