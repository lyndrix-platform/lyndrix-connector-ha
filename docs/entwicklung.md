# Entwicklung

## Aufbau

```
entrypoint.py            Manifest und Verdrahtung (kein Fachcode)
app/model/               Grenzen, Parameter, Positivliste, Zustände, Adressprüfung, Tabelle
app/logic/               Zugänge, Home-Assistant-Transport, Verbindung je Zugang, Abfragen, Bus
app/api/router.py        die /accounts-Routen
locales/                 connector_ha.en.json, connector_ha.de.json (Formularbeschriftungen)
tests/                   Tests mit nachgebautem Home Assistant (tests/support/fake_ha.py)
```

## Tests

```bash
pip install -r requirements-dev.txt
EDASH_HOST_PATH=/pfad/zu/lyndrix-plugin-extended-dashboards pytest
ruff check . && black --check .
```

Die Tests brauchen kein Netz außer `127.0.0.1`: Home Assistant ist eine Gegenstelle im Testprozess
(Websocket und HTTP auf einem zufälligen Port).

### Die Prüf-Suite des Hosts

Jeder Konnektor muss die Prüf-Suite des Hosts bestehen (`app/testing/connector_conformance.py` im Repository von
Extended Dashboards). Sie liegt dort, weil sie den Host spielt. Dieses Repository lädt sie aus einem Checkout:

- Setze `EDASH_HOST_PATH` auf das Verzeichnis des Host-Checkouts (dort liegt `app/testing/`).
- Ohne die Variable überspringen `tests/test_conformance.py` und `tests/test_host_contract.py` sich mit dem Hinweis
  „EDASH_HOST_PATH is not set …“. Alle anderen Tests laufen trotzdem.
- Der Host heißt als Paket auch `app`. Damit es keine Kollision gibt, lädt `tests/support/host_suite.py` ihn unter
  dem Namen `edash_host_app`. Dabei schreibt es keine `.pyc`-Dateien in den Checkout.

Läuft die Suite mit einem Core-Checkout im Pfad (`PYTHONPATH=<core>/app`, dazu `STORAGE_DIR`, `SECURITY_DIR` und
`GIT_STORAGE_DIR` auf ein beschreibbares Verzeichnis), nutzen die Tests das echte `core.api` statt des Platzhalters
in `tests/core_stub.py`.

## Was nicht geprüft ist

Die Tests laufen gegen die Gegenstelle. Zusätzlich gab es einen einmaligen, rein lesenden Lauf gegen eine echte
Instanz (Skript nicht im Repository). Er hat die als „live bestätigt“ markierten Zeilen belegt und zwei Fehler
aufgedeckt. **Nicht** geprüft sind die schreibenden Pfade gegen ein echtes Home Assistant. In einem laufenden Core 1.13
(eine Instanz und zwei Instanzen hinter einem Verteiler) lief der Konnektor gegen die nachgebaute Gegenstelle.

| Was | Woher die Form bekannt ist |
|---|---|
| Websocket-Anmeldung (`auth_required`, `auth`, `auth_ok`, `auth_invalid`) | alter Client des Wand-Dashboards (`ha_client.py`), läuft dort im Betrieb; `auth_ok` live bestätigt (`auth_invalid` nicht) |
| `subscribe_entities` mit `entity_ids`, Ereignisse `a`, `c` (`+`/`-`), `r` | alter Client und Zustandsspeicher (`ha_client.py`, `state.py`), läuft dort im Betrieb |
| `unsubscribe_events` | alter Client |
| `call_service` mit `target.entity_id` | alter Client |
| `call_service` mit `return_response` für `calendar.get_events` und `todo.get_items` | alter Dienst (`service.py`), läuft dort im Betrieb |
| `GET /api/image_proxy/<entity_id>` mit Bearer-Token | alter Dienst, läuft dort im Betrieb |
| `history/history_during_period` (minimale Zeilen `s`, `lu`) | live bestätigt |
| `config/area_registry/list`, `config/device_registry/list`, `config/entity_registry/list` | live bestätigt (Felder gelesen: `area_id`, `name`, `id`, `name_by_user`, `entity_id`, `original_name`, `device_id`, `platform`, `disabled_by`); Administratorpflicht **nicht** geprüft |
| `GET /api/states/<entity_id>` und `GET /api/states` | live bestätigt (`state`, `last_changed`) |
| Ganztägige Kalendertermine als reines Datum, andere als ISO-Zeit mit Offset | live bestätigt |
| `call_service` mit `return_response` für `calendar.get_events` und `todo.get_items` | live bestätigt (`result.response.<entity>.events` / `.items`) |
| `subscribe_entities`-Diffs (`c` mit `+`) | live bestätigt; `-` und `r` nur aus dem alten Client |
| Schreibende Pfade (`call_service` für Aktionen) | **nicht geprüft, bewusst**: Home Assistant wird beim Testen nicht verändert |
| `ModuleContext`: `aget_secret`, `aset_secret` (Löschen = leerer Text), `aget_all_settings`, `emit(cluster=True)` | in einem laufenden Core 1.13 bestätigt (Zugang überlebt einen Neustart, Änderung erreicht die zweite Instanz) |

Vor dem ersten Einsatz also: einen Zugang mit **Testen** prüfen, ein Dashboard mit einer Lampe, einem Sensor und
einem Kalender, und `registries` mit einem Administrator-Benutzer.
