# Einrichtung

## 1. Plugin installieren

Das Plugin braucht Extended Dashboards (`lyndrix.plugin.extended_dashboards`, ab 0.1.0) und Core 1.13.0 oder neuer.
Installiere es wie jedes Lyndrix-Plugin über die Plugin-Verwaltung (Repository
`https://github.com/lyndrix-platform/lyndrix-connector-ha`, Release-Tag `v0.1.0`) und aktiviere es. Nach der
Installation ist es **nicht** automatisch aktiv (`auto_enable_on_install=False`): Es braucht erst einen Zugang.

Ohne den Host lädt der Core das Plugin nicht (die Abhängigkeit ist im Manifest eingetragen). Läuft es, aber der Host
nicht, bleibt es still: Der Konnektor antwortet nur auf `dash:*`-Nachrichten und baut von sich aus nie eine
Verbindung auf.

Das Recht `accounts.manage` (Anzeige: „Manage Home Assistant accounts“) gibt die Rolle „Home Assistant Connector
Administrator“, die der Gruppe `INT_ADMIN` automatisch zugeordnet wird. Ohne dieses Recht kann niemand Zugänge
ändern.

## 2. Einen eigenen Benutzer in Home Assistant anlegen

Lege in Home Assistant unter **Einstellungen → Personen → Benutzer** einen eigenen Benutzer für diesen Konnektor an,
zum Beispiel `lyndrix-dashboards`:

- **Kein Administrator** (Schalter „Administrator“ aus). Ein Token mit Administratorrechten kann in Home Assistant
  alles, auch Benutzer und Integrationen ändern. Der Konnektor braucht das nicht.
- **Nur lokal** (Schalter „Nur lokal“ an), wenn Home Assistant über ein Netz mit dem Core spricht, das du als
  „lokal“ eingerichtet hast.
- Kein Anmeldename, den jemand sonst benutzt.

Was der Benutzer können muss:

| Funktion | Home-Assistant-Zugriff | Nicht-Administrator reicht? |
|---|---|---|
| Zustände (`subscribe_entities`, `/api/states/…`) | Lesen der Entities | ja |
| Aktionen (`call_service`) | Dienste der Positivliste aufrufen | ja |
| `history`, `calendar`, `todo`, `image` | Verlauf, `calendar.get_events`, `todo.get_items`, `/api/image_proxy/…` | ja |
| `registries` (Bereiche, Geräte, Entities für den Editor) | `config/area_registry/list` und Verwandte | **nicht geprüft** (siehe unten) |

Hat der Benutzer in deiner Installation eingeschränkte Berechtigungen (Home Assistant kann Entities je Benutzer
freigeben), dann sieht und schaltet der Konnektor nur diese. Das ist gewollt: So begrenzt du, was Dashboards
überhaupt erreichen können.

`registries` füllt den Entity-Wähler im Dashboard-Editor. Die Registry-Befehle sind in Home Assistant für
Administratoren gedacht. Ein Testlauf gegen eine echte Instanz hat gezeigt, dass sie mit einem Token funktionieren; ob
dieser Benutzer Administrator war, ließ sich schreibgeschützt nicht feststellen. Lehnt Home Assistant sie für deinen
Benutzer ab, antwortet der Konnektor mit dem Fehler `forbidden`; die Dashboards selbst laufen trotzdem. Brauchst du den Wähler, lege dafür einen **zweiten Zugang** mit
einem Administrator-Benutzer an und gib ihn nur der Gruppe, die Dashboards bearbeitet (siehe [Zugänge](zugaenge.md)).

## 3. Langlebiges Zugriffstoken erstellen

1. Melde dich in Home Assistant als der neue Benutzer an.
2. Öffne das Profil (links unten) und dort den Reiter **Sicherheit**.
3. Unter **Langlebige Zugriffstoken** wähle **Token erstellen**, vergib einen Namen (`lyndrix`) und kopiere das
   Token. Home Assistant zeigt es nur dieses eine Mal.

Das Token trägst du im nächsten Schritt ein. Lege es nirgends sonst ab.

## 4. Zugang anlegen

Öffne in Lyndrix die Zugangsseite von Extended Dashboards, wähle den Konnektor „Home Assistant“ und lege einen
gemeinsamen Zugang an:

| Feld | Bedeutung |
|---|---|
| ID | Kleinbuchstaben, Ziffern, `_`, `-` (höchstens 40 Zeichen), nicht `me` und nicht `default` |
| Bezeichnung | Anzeigename |
| Home-Assistant-Adresse | Basisadresse, z. B. `https://homeassistant.example:8123`; nur `http`/`https`, keine Zugangsdaten, kein `?` und kein `#` darin |
| Langlebiges Zugriffstoken | das Token aus Schritt 3 |
| TLS-Zertifikat prüfen | Standard an. Nur bei einem selbst signierten Zertifikat in einem vertrauenswürdigen Netz ausschalten |
| Gruppen, Standard | welche Gruppen den Zugang nutzen, und ob er der Standard ist (siehe [Zugänge](zugaenge.md)) |

Mit **Testen** meldet sich der Core einmal an und zeigt `ok`, `auth_failed` (Token abgelehnt), `unreachable`
(Adresse nicht erreichbar) oder `not_home_assistant` (die Adresse antwortet, aber nicht wie Home Assistant). Der
Test speichert nichts.

Die Adresse muss **vom Core aus** erreichbar sein, nicht vom Browser. Läuft Lyndrix in einem Cluster, muss jede
Instanz die Adresse erreichen.

## 5. Dashboard verbinden

Im Dashboard-YAML heißen die Entities `ha/<domain>.<objekt>`, zum Beispiel `ha/light.kueche`. Welcher Zugang für
einen Benutzer gilt, entscheidet der Host (Gruppe, dann Standard).
