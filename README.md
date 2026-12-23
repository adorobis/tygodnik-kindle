# Tygodnik Powszechny na Kindle

Kontener, który automatycznie wysyła nowe numery „Tygodnika Powszechnego” z Twojej subskrypcji na Twój Kindle, a opcjonalnie także na czytnik PocketBook.

Nieoficjalne narzędzie, niezwiązane z wydawcą. Wymaga własnej, aktywnej subskrypcji cyfrowej
na [tygodnikpowszechny.pl](https://www.tygodnikpowszechny.pl). Pobrane pliki są przeznaczone wyłącznie na własny użytek,
zgodnie z [regulaminem](https://www.tygodnikpowszechny.pl/regulamin-tresci-cyfrowych).

## Jak działa

- Loguje się na konto i sprawdza, czy w „Moje konto” jest nowy numer: od wtorku do czwartku co 2 godziny,
  w pozostałe dni o 6:00, 12:00 i 18:00.
- Pobiera gotowy EPUB wydawcy i wysyła go z Gmaila na adres Kindle. Każdy numer idzie raz,
  a przy pierwszym uruchomieniu idą 4 ostatnie.
- Jeśli podasz `POCKETBOOK_EMAIL`, wysyła te same pliki także na PocketBook. Każdy czytnik ma osobną listę
  wysłanych numerów, więc problem z jednym nie blokuje drugiego.
- Sam potwierdza prośby Amazona „Verify Request”, ale tylko te, które przyszły tuż po wysyłce numeru
  i przeszły weryfikację nadawcy (DKIM i DMARC). Skrzynkę czyta przez IMAP w trybie tylko do odczytu.
- O problemach (złe hasło, brak pliku przez dobę) wysyła e-mail na `GMAIL_ADDRESS`.

## Instalacja

Potrzebne będą:

- login i hasło do konta Tygodnika (przy logowaniu przez Google, Facebooka lub Apple najpierw
  [ustaw hasło](https://www.tygodnikpowszechny.pl/user/password)),
- [hasło aplikacji Gmail](https://myaccount.google.com/apppasswords) (wymaga weryfikacji dwuetapowej),
- adres Kindle z końcówką `@kindle.com`, a Twój Gmail na liście zatwierdzonych nadawców w ustawieniach
  dokumentów osobistych na Amazonie,
- opcjonalnie adres `@pbsync.com` z usługi Send-to-PocketBook (włączysz ją w ustawieniach czytnika). Jeśli usługa
  jest zarejestrowana na inny adres niż Twój Gmail, PocketBook raz poprosi o potwierdzenie nadawcy.

```sh
git clone https://github.com/adorobis/tygodnik-kindle.git
cd tygodnik-kindle
mkdir -p data
cp config/config.env.example config/config.env
nano config/config.env
sudo chown -R 1000:1000 config data   # kontener działa jako użytkownik 1000
sudo chmod 600 config/config.env
docker compose up -d
```

Hasła są tylko w `config/config.env`, który jest wykluczony z repozytorium. Zmiany w nim działają bez restartu.

## Użycie

```sh
docker logs tygodnik-kindle                                   # co się działo
docker compose run --rm tygodnik-kindle check                 # test haseł, nic nie wysyła
docker compose run --rm tygodnik-kindle send --issue 50/2026  # wyślij wybrany numer ponownie
docker compose run --rm tygodnik-kindle send --to pocketbook  # najnowszy numer tylko na PocketBook
docker compose pull && docker compose up -d                   # aktualizacja
```

`data/state.json` pamięta wysłane numery, a `data/epub/` trzyma 8 ostatnich plików.

## Testy

```sh
pip install -r requirements.txt pytest
python -m pytest
```
