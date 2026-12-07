# Umfang: Domains, Aktionen, Abfragen

## Domains

`alarm_control_panel`, `binary_sensor`, `calendar`, `climate`, `cover`, `device_tracker`, `fan`, `image`,
`input_boolean`, `input_select`, `light`, `lock`, `media_player`, `person`, `scene`, `script`, `select`, `sensor`,
`sun`, `switch`, `todo`, `vacuum`, `weather`.

Geschaltet werden darf nur, was in der folgenden Tabelle steht. Alle anderen Domains (auch `lock`, `alarm_control_panel`,
`calendar`, `todo`) sind **nur zur Anzeige**.

## Aktionen

Jede Aktion ist genau ein Home-Assistant-Dienst derselben Domain auf genau einer Entity
(`target.entity_id`). Der Konnektor baut den Aufruf aus den geprüften Werten; nichts aus der Anfrage wird
durchgereicht. Ein Parameter, der nicht in der Liste steht, ist ein Fehler (`bad_parameter`), eine Aktion, die nicht
in der Liste steht, ebenso (`action_not_declared`).

| Domain | Aktion | Parameter |
|---|---|---|
| `light` | `turn_on` | `brightness_pct` (Ganzzahl 1 bis 100), `color_temp_kelvin` (Ganzzahl 1500 bis 9000), `rgb_color` (drei Ganzzahlen 0 bis 255), `transition` (Zahl 0 bis 10) |
| `light` | `turn_off` | `transition` (Zahl 0 bis 10) |
| `light` | `toggle` | – |
| `switch`, `input_boolean`, `fan` | `turn_on`, `turn_off`, `toggle` | – |
| `cover` | `open_cover`, `close_cover`, `stop_cover` | – |
| `cover` | `set_cover_position` | `position` (Ganzzahl 0 bis 100, **Pflicht**) |
| `input_select`, `select` | `select_option` | `option` (Text, 1 bis 64 Zeichen, **Pflicht**) |
| `climate` | `set_temperature` | `temperature` (Zahl 5 bis 30, **Pflicht**) |
| `scene`, `script` | `turn_on` | – |
| `media_player` | `media_play`, `media_pause`, `media_play_pause`, `media_next_track`, `media_previous_track`, `media_stop`, `turn_on`, `turn_off` | – |
| `media_player` | `volume_set` | `volume_level` (Zahl 0 bis 1, **Pflicht**) |
| `vacuum` | `start`, `pause`, `stop`, `return_to_base` | – |

Das ist die Liste, die das alte Wand-Dashboard heute erlaubt. Eine Option für `select_option` muss außerdem eine
sein, die die Entity anbietet; das prüft Home Assistant.

## Abfragen

| `kind` | Parameter | Antwort |
|---|---|---|
| `history` | `entity_id`, `from`, `to` (Epoch-Sekunden, höchstens 7 Tage) | `[{s, lc}]`, höchstens 5000 Punkte |
| `calendar` | `entity_id` (`calendar.*`), `from`, `to` (höchstens 62 Tage) | `[{summary, start, end, all_day, location?, start_date?, end_date?}]`, `start`/`end` in Epoch-Sekunden; ganztägige Termine zählen ab 00:00 UTC und tragen das Datum zusätzlich in `start_date`/`end_date`; höchstens 500 Termine |
| `todo` | `entity_id` (`todo.*`) | `[{summary, uid, status, due?, description?}]`, offene und erledigte, **offene zuerst**, höchstens 200 |
| `image` | `entity_id` (`image.*`) | `{content_type, data}`: PNG, JPEG, GIF oder WebP, base64, höchstens 2 MiB. Der Typ kommt aus den ersten Bytes, nicht aus Home Assistant. SVG und alles andere wird abgelehnt |
| `registries` | – | `{areas, devices, entities, truncated}` (nur Kennungen und Namen). Entities nur aus den oben genannten Domains und ohne deaktivierte; höchstens 3000, und was über das Größenbudget des Hosts hinausgeht, wird anteilig am Ende abgeschnitten (`truncated: true`) |
| `states` | `entity_ids` (1 bis 50) | `{states: {<entity_id>: {s, lc}}}`, **keine** Attribute; unbekannte Entities fehlen |

`states` sendet nur der Host (Fensterprüfung vor der Abwesenheitsfolge). Jede Abfrage verbindet den Zugang bei
Bedarf; `states` und die anderen Abfragen erzeugen keinen `dash:state`.

## Zustände

Je Entity `{s, a, lc, lu}`:

- `s` ist der Zustand als Text (höchstens 255 Zeichen). `unavailable` und `unknown` gehen unverändert durch.
- `a` sind die Attribute, so wie Home Assistant sie liefert, **im Budget des Bus-Vertrags** (höchstens 64 Schlüssel,
  4 Ebenen tief, 512 Werte, 16 384 Zeichen). Was nicht passt, wird weggelassen, nie abgeschnitten.
  Attribute, die einen Token tragen können, gehen nie hinaus: `entity_picture`, `entity_picture_local`,
  `access_token`, `token`, `stream_source`, `frontend_stream_type`. Welche Attribute eine Karte zeigt, entscheidet
  der Host.
- `lc` (zuletzt geändert) und `lu` (zuletzt aktualisiert) in Epoch-Sekunden.

Nach dem Verbinden kommt zuerst ein voller Stand (`full: true`) mit allen gewünschten Entities, die Home Assistant
kennt, danach nur Änderungen, höchstens alle 100 ms, und `null`, wenn eine Entity in Home Assistant verschwindet.
Für einen Zugang ohne Bedarf (leere Menge) gibt es keine Zustände.
