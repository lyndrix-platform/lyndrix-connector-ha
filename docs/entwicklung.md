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

Alles gegen die Gegenstelle, **nicht** gegen ein echtes Home Assistant und nicht in einem laufenden Core.

| Was | Woher die Form bekannt ist |
|---|---|
| Websocket-Anmeldung (`auth_required`, `auth`, `auth_ok`, `auth_invalid`) | alter Client des Wand-Dashboards (`ha_client.py`), läuft dort im Betrieb |
| `subscribe_entities` mit `entity_ids`, Ereignisse `a`, `c` (`+`/`-`), `r` | alter Client und Zustandsspeicher (`ha_client.py`, `state.py`), läuft dort im Betrieb |
| `unsubscribe_events` | alter Client |
| `call_service` mit `target.entity_id` | alter Client |
| `call_service` mit `return_response` für `calendar.get_events` und `todo.get_items` | alter Dienst (`service.py`), läuft dort im Betrieb |
| `GET /api/image_proxy/<entity_id>` mit Bearer-Token | alter Dienst, läuft dort im Betrieb |
| `history/history_during_period` (Felder, komprimierte Zeilen mit `s`, `lc`, `lu`) | **eigene Annahme** aus der Home-Assistant-Dokumentation, im alten Code nicht vorhanden |
| `config/area_registry/list`, `config/device_registry/list`, `config/entity_registry/list` (Felder, nur Administrator) | **eigene Annahme**, im alten Code nicht vorhanden |
| `GET /api/states/<entity_id>` (Felder `state`, `last_changed`) | **eigene Annahme** (dokumentierte REST-API), im alten Code nicht vorhanden |
| Ganztägige Kalendertermine als reines Datum, andere als ISO-Zeit | **eigene Annahme** |
| `ModuleContext`: `aget_secret`, `aset_secret` (Löschen = leerer Text), `aget_all_settings`, `emit(cluster=True)` | Host-Plugin (`sources.py`) und Core-Quelltext 1.13 gelesen, nicht in einem laufenden Core ausprobiert |

Vor dem ersten Einsatz also: einen Zugang mit **Testen** prüfen, ein Dashboard mit einer Lampe, einem Sensor und
einem Kalender, und `registries` mit einem Administrator-Benutzer.
