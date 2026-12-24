# FilaMan Label Printer

Mit diesem FilaMan-Plugin druckst du ein Musteretikett oder das Etikett einer vorhandenen Spule auf einem **DYMO LabelWriter 550 Turbo** im LAN. Die Oberfläche unterstützt Deutsch und Englisch. Der Druck läuft auf dem FilaMan-Server über RAW TCP. Du brauchst weder eine Browser-Druckfreigabe noch einen zusätzlichen Druckdienst.

**Hardwaretest ausstehend.** Version 0.1.0 sendet pro Bestätigung ein Etikett. Es gibt keinen automatischen Druck bei der Spulenanlage, keine Hintergrundwarteschlange und keine automatische Wiederholung. Eine Übertragungsbestätigung belegt keinen erfolgreichen Papierauswurf.

## Installation

1. Lade das Plugin-ZIP aus einem Release oder dem GitHub-Actions-Artefakt `label-printer-build`. Entpacke bei Actions nur das äußere Archiv. Das innere `label-printer-0.1.0.zip` bleibt geschlossen.
2. Lade das Plugin-ZIP in der FilaMan-Pluginverwaltung hoch und aktiviere es. Öffne **Label Printer** im Menü oder unter `/plugin-page/label-printer`.
3. Du benötigst `admin:plugins_manage` und für Spulenetiketten zusätzlich `spools:read`. Die Konfiguration wird für alle berechtigten Nutzer gemeinsam in `plugin_state/label_printer.json` im FilaMan-Datenverzeichnis gespeichert.

Der lokale Integrationstest nutzt FilaMan 3.14.2 mit installiertem SVG-Renderer unter macOS. Für den Betrieb sind ein POSIX-System wie der Linux-Container von FilaMan und der FilaMan-Spulenrenderer erforderlich. Das Plugin nutzt dessen Python-Funktion direkt. Nach größeren FilaMan-Updates sollte die Vorschau erneut geprüft werden. Der Musterdruck benötigt keinen SVG-Renderer.

## Erster Druck

1. Wähle **DYMO LabelWriter 550 Turbo**, gib die private IPv4-Adresse des Druckers und seinen RAW-Port ein. Üblich ist 9100. Vergleiche den Port mit der vorhandenen Druckerwarteschlange. Der FilaMan-Server muss den Drucker direkt erreichen können. RAW TCP nur im vertrauenswürdigen LAN verwenden.
2. Vergleiche die eingelegte Rolle mit der Tabelle. Wähle das passende Profil und speichere die Einstellungen. Die Rollengröße wird manuell gewählt. Der Status prüft den Medienzustand, die Artikelnummer wird nicht abgeglichen.

| Rolle | Breite × Länge |
| --- | --- |
| 99010 | 28 × 89 mm |
| 99012 | 36 × 89 mm |
| 99014 | 54 × 101 mm |

3. Rufe den Status ab. Dabei wird kein Etikett vorgeschoben. Bei Zeitüberschreitung IP, Port, Netzfreigabe und bidirektionale Kommunikation prüfen. Ein offener Port allein reicht für diesen Treiber nicht aus.
4. Prüfe die Mustervorschau und bestätige den Druck einmal. Prüfe Rahmen, Ausrichtung, Vorschub und den QR-Inhalt `FilaMan TEST`. Falls der Status nach dem Senden unklar ist, prüfe zuerst das Gerät auf einen bereits erfolgten Druck.
5. Wechsle zur Spule, gib eine vorhandene Spulen-ID ein und wähle eine FilaMan-Vorlage. Prüfe die Vorschau. Die Vorlage wird proportional in den Druckbereich eingepasst. Für große, gut lesbare QR-Codes eignet sich eine Vorlage im Seitenverhältnis der Rolle. Scanne den Ausdruck und vergleiche die Spulen-ID.

Bei veränderter Vorschau lehnt der Server den Spulendruck ab. Lade die Vorschau neu. Beim Drucken gelten die gerade im Formular angezeigten Einstellungen. Bei Problemen helfen Rollenkennung, Firmwareversion, Statuscode, Druckkopfstatus und ein Foto des Ausdrucks ohne private QR-Daten.

## Entwicklung

Mit Python 3.11 in einer virtuellen Umgebung ausführen.

```sh
python -m pip install '.[test]'
python -m unittest discover -s tests -v
python scripts/build_release.py
```

Der optionale Integrationstest benötigt ein benachbartes FilaMan-Checkout mit Backend-Abhängigkeiten, Node und gebautem Label-Renderer. Er nutzt eine SQLite-Datenbank im Arbeitsspeicher und sendet keine Druckaufträge.

```sh
PYTHONPATH=../filaman-system/backend python scripts/check_filaman.py dist/label-printer-0.1.0.zip
```

GitHub Actions testet Pull Requests und Änderungen auf main, baut zweimal und vergleicht ZIP und SHA-256. Für ein Release müssen Versionen in plugin.json und pyproject.toml übereinstimmen. Ein neuer Tag wie `label-printer-v0.1.0` veröffentlicht das geprüfte ZIP und die Prüfsumme im Repository.

## Schnittstellen

- [FilaMan Label API](https://github.com/Fire-Devils/filaman-system/blob/main/docs/label-api.md)
- [DYMO LabelWriter 550 Series Technical Reference](https://download.dymo.com/dymo/user-guides/LabelWriter/LW550Series/LW%20550%20Technical%20Reference.pdf)
- [DYMO Linux-Treiber als Protokollreferenz](https://github.com/dymosoftware/Drivers/tree/main/LW5xx_Linux/src/lw)

MIT-Lizenz. Unabhängiges Projekt.
