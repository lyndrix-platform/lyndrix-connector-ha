# Changelog

Alle nennenswerten Änderungen an diesem Plugin. Das Format folgt
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/); die Version entspricht der `version` im Manifest.

## [Unreleased]

## [0.1.1] - 2026-12-07

### Behoben
- Antwortet unter der Adresse etwas, das kein HTTP spricht (oder bricht die Antwort ab), endet ein Abruf von Bild oder
  Zustand jetzt als „nicht erreichbar“ statt als interner Fehler.

## [0.1.0] - 2026-12-07

Erste veröffentlichte Version. Braucht Extended Dashboards ab 0.2.0 und Lyndrix-Core ab 1.13.0.

### Hinzugefügt
- Konnektor `ha` für Extended Dashboards: `hello` mit Domains, Fähigkeiten (`state`, `actions`, `history`,
  `calendar`, `todo`, `image`, `registries`), Aktionen mit Parametern und `account_schema`; `accounts`, `status`,
  `state`, `call_result`, `query_result`, `bye` nach dem Bus-Vertrag des Hosts.
- Verbindung nur bei Bedarf (`dash:want`, Aufruf oder Abfrage), Nachlauf (Standard 60 s), höchstens 20 Verbindungen je
  Instanz (beides einstellbar), Wiederverbindung mit Backoff und Jitter und `full`-Zustand danach. Ein abgelehntes
  Token wird nicht erneut versucht (`auth_failed`, frühestens nach 60 s oder mit neuen Zugangsdaten).
- Zustände: Abonnement mit Entity-Filter (`subscribe_entities`), Bündelung höchstens alle 100 ms, Attribute im Budget
  des Vertrags; Attribute, die ein Token tragen können (`entity_picture`, `access_token` …), werden nie weitergegeben.
- Aktionen als Positivliste: `light`, `switch`, `input_boolean`, `fan`, `cover`, `input_select`, `select`, `climate`,
  `scene`, `script`, `media_player`, `vacuum`.
- Abfragen: `history` (bis 7 Tage), `calendar` (bis 62 Tage), `todo`, `image` (PNG, JPEG, GIF, WebP bis 2 MiB, nie
  SVG), `registries` (braucht einen Administrator-Benutzer in Home Assistant), `states` (REST, ohne Abonnement).
- Gemeinsame Zugänge: `GET /accounts`, `PUT/DELETE /accounts/{id}`, `POST /accounts/test`; Recht
  `accounts.manage`; Token im Secret-Store; `dash:accounts` lokal und `dash:accounts_changed` an die anderen
  Instanzen. `/accounts/me` antwortet `404 personal_accounts_not_supported`.
- Sprachdateien `en` und `de` für das Zugangsformular.

### Sicherheit
- Die Websocket-Bibliothek protokolliert auf DEBUG jedes gesendete Frame, auch die Anmeldung mit dem Token. Der
  Konnektor gibt der Verbindung deshalb einen eigenen Logger, der auf WARNING festgelegt ist.
- REST-Lesezugriffe folgen keinen Weiterleitungen: Der `Authorization`-Header ginge sonst an das Ziel der
  Weiterleitung.
