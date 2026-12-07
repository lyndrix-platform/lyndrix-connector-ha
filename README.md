# Lyndrix Connector: Home Assistant

Home-Assistant-Konnektor für [Extended Dashboards](https://github.com/lyndrix-platform/lyndrix-plugin-extended-dashboards).
Er liefert Zustände aus Home Assistant an die Dashboards und führt eine feste Liste von Aktionen dort aus. Er hat
keine eigene Oberfläche: Das Formular für die Zugänge baut der Host aus dem `account_schema`, gespeichert wird über
die Routen dieses Plugins.

| | |
|---|---|
| Plugin-ID | `lyndrix.connector.ha` (Konnektor-Name `ha`, Entities in Dashboards: `ha/light.kueche`) |
| Version | 0.1.0 (siehe [Stand und Grenzen](#stand-und-grenzen)) |
| API | `/api/plugins/lyndrix.connector.ha/accounts…` |
| Core | ab 1.13.0 (Plugin-API 1.15), Platzierung `any` |
| Abhängigkeit | Extended Dashboards `>=0.2.0` (der Core lädt das Plugin erst, wenn der Host aktiv ist) |

## Was er kann

- **Zustände** (`state`): je Zugang eine Websocket-Verbindung, abonniert werden nur die Entities, die ein Dashboard
  gerade braucht.
- **Aktionen** (`actions`): eine Positivliste je Domain, jede Aktion ist genau ein Home-Assistant-Dienst auf genau
  einer Entity. Kein „beliebigen Dienst aufrufen“.
- **Abfragen**: `history`, `calendar`, `todo`, `image`, `registries` und `states` (der Zustand jetzt, ohne
  Abonnement; nur für den Host).
- **Gemeinsame Zugänge** mit Adresse, langlebigem Token und Gruppenzuordnung. Persönliche Zugänge gibt es nicht: Das
  Modell dafür ist auf der Plattform noch nicht freigegeben, `/accounts/me` antwortet deshalb mit
  `404 personal_accounts_not_supported`.

Die Details stehen in `docs/`:

- [Einrichtung](docs/einrichtung.md): Plugin installieren, Benutzer und Token in Home Assistant, Zugang anlegen
- [Zugänge](docs/zugaenge.md): Routen, Rechte, Felder, Geheimnisse, Cluster
- [Umfang](docs/umfang.md): Domains, Aktionen mit Parametern, Abfragen, Zustände
- [Grenzen und Fehlerbilder](docs/grenzen-und-fehler.md)
- [Entwicklung](docs/entwicklung.md): Tests, die Prüf-Suite des Hosts

## Sicherheit in Kürze

- Das Token liegt im Secret-Store des Cores (Vault), nie in der Datenbank, nie auf dem Bus, nie in einer Antwort
  oder einem Log.
- Die Adresse trägst du als Administrator ein, und **der Server ruft sie auf** (Websocket und REST, mit dem Token).
  Wer `accounts.manage` hat, kann den Core damit zu jedem Ziel im Netz schicken, das er erreicht. Vergib das Recht
  entsprechend. Weiterleitungen folgt der Konnektor nie.
- Aktionen: nur die Positivliste, Parameter werden im Konnektor noch einmal geprüft.
- Bilder: nur PNG, JPEG, GIF, WebP bis 2 MiB, nie SVG, geprüft an den ersten Bytes.

## Stand und Grenzen

- **Geprüft:** die automatischen Tests gegen eine nachgebaute Home-Assistant-Gegenstelle und die Prüf-Suite des
  Hosts; in einem echten Lyndrix-Core 1.13 mit einer und mit zwei Instanzen hinter einem Verteiler (Zugänge, Rechte,
  Stream, Aktionen, Abfragen, Fehlerbilder, Token in keinem Log und keiner Antwort) – ebenfalls gegen die nachgebaute
  Gegenstelle; ein rein lesender Lauf gegen ein echtes Home Assistant (Anmeldung, Abonnement, Verlauf, Kalender,
  Aufgaben, Register, Bild).
- **Nicht geprüft:** Schalten gegen ein echtes Home Assistant, eine abgelehnte Anmeldung am echten System, TLS mit
  eigener Zertifizierungsstelle. Welche Befehle und Endpunkte auf Annahmen beruhen, steht in
  [Entwicklung](docs/entwicklung.md#was-nicht-geprüft-ist).
- **Noch nicht enthalten:** persönliche Zugänge; Kameras und weitere Domains außerhalb der Liste in
  [Umfang](docs/umfang.md).

## Lizenz

Apache-2.0, siehe `LICENSE`.
