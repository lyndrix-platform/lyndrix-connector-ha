# Grenzen und Fehlerbilder

## Verbindungen

| Was | Wert |
|---|---|
| Verbindungen je Zugang und Core-Instanz | 1 |
| Gleichzeitige Verbindungen je Instanz | 20 (Einstellung „Connections per instance“, 1 bis 200) |
| Nachlauf nach dem letzten Bedarf | 60 s (Einstellung „Keep a connection…“, 5 bis 3600 s) |
| Verbindungsaufbau für einen Aufruf oder eine Abfrage | 15 s, danach `not_connected` |
| Wiederverbindung | 1 s, verdoppelt bis 60 s, mit Zufallsanteil |
| Pause nach abgelehntem Token | 60 s, oder sofort nach neuen Zugangsdaten |
| Entities je Zugang | 2000 |
| Zustandsnachrichten | höchstens alle 100 ms |

Verbunden wird nur bei Bedarf: wenn ein Dashboard Entities braucht (`dash:want`) oder ein Aufruf bzw. eine
Abfrage ankommt. Mehrere Aufrufe gleichzeitig teilen sich die eine Verbindung.

## Der Status eines Zugangs

Der Konnektor meldet je Zugang eine Phase und, bei Fehlern, einen kurzen Text. Der Text geht bis in den Browser und
enthält deshalb nie eine Adresse, ein Token oder eine Meldung von Home Assistant.

| Phase | Text | Bedeutung | Was tun |
|---|---|---|---|
| `idle` | – | keine Verbindung (kein Bedarf, oder neue Zugangsdaten) | nichts |
| `connecting` | – | Verbindung wird aufgebaut | – |
| `connected` | – | verbunden | – |
| `auth_failed` | „Token abgelehnt“ | Home Assistant hat das Token abgelehnt | neues Token erstellen und beim Zugang eintragen (oder Benutzer in Home Assistant prüfen) |
| `auth_failed` | „Kein Token hinterlegt“ | beim Zugang ist kein Token gespeichert | Token eintragen |
| `error` | „Home Assistant nicht erreichbar“ | Verbindungsaufbau gescheitert | Adresse, Netz, Firewall, Zertifikat prüfen (**vom Core aus**) |
| `error` | „Adresse antwortet nicht wie Home Assistant“ | die Adresse antwortet, aber nicht mit dem Home-Assistant-Protokoll | Adresse prüfen (Port, Pfad, Proxy) |
| `error` | „Verbindung getrennt“ | die Verbindung riss ab; der Konnektor verbindet neu, solange ein Dashboard sie braucht | nichts, wenn es sich legt |
| `error` | „Zugangsdaten nicht lesbar“ | das Token ist gespeichert, aber der Secret-Store (Vault) antwortet nicht | Vault prüfen; wird erneut versucht |
| `error` | „Zu viele Verbindungen“ | die Obergrenze je Instanz ist erreicht | Obergrenze erhöhen oder Zugänge zusammenlegen |

Ein abgelehntes Token versucht der Konnektor **nicht** von sich aus erneut: Home Assistant sperrt nach mehreren
Fehlanmeldungen die Adresse des Cores. Frühestens nach 60 s und nur, wenn wieder Bedarf entsteht, folgt ein neuer
Versuch.

## Fehlercodes bei Aufrufen und Abfragen

| `code` | Bedeutung |
|---|---|
| `unknown_account` | der Zugang existiert nicht |
| `bad_entity`, `bad_parameter`, `bad_query` | Anfrage ungültig; der Konnektor hat **vor** dem Verbinden abgelehnt |
| `action_not_declared` | die Aktion steht nicht in der Positivliste |
| `not_connected` | der Zugang ließ sich nicht verbinden (nicht erreichbar, Token abgelehnt, Obergrenze) |
| `forbidden` | Home Assistant lehnt es für diesen Benutzer ab (z. B. `registries` ohne Administrator) |
| `action_unavailable` | Home Assistant kennt den Dienst nicht (Integration fehlt) |
| `call_failed`, `query_failed` | Home Assistant konnte die Anfrage nicht ausführen |
| `timeout` | Home Assistant antwortete nicht in 10 s |
| `not_found` | Entity oder Bild gibt es nicht |
| `image_type_not_allowed`, `image_too_large`, `image_unavailable` | Bildregeln (Typ, 2 MiB, nicht ladbar) |
| `internal_error` | unerwarteter Fehler im Konnektor; steht im Log (ohne Zugangsdaten) |

## Was der Konnektor bewusst nicht tut

- **Kein** freier Dienstaufruf, kein freier REST-Pfad, keine Weiterleitung beliebiger Anfragen.
- **Keine** Weiterleitungen (HTTP 3xx) bei REST-Lesezugriffen.
- **Keine** persönlichen Zugänge.
- **Kein** Zustand ohne Bedarf: Für einen Zugang ohne `dash:want` kommt nichts auf den Bus.
- Wünsche für einen Zugang, den es (noch) nicht gibt, werden verworfen; der Host schickt den aktuellen Bedarf nach
  jeder neuen `dash:accounts`-Liste erneut.
