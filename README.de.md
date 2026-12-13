# uhppote-webadmin

Kleine, selbst gehostete Web-App zur Verwaltung von Benutzern und RFID-Karten auf
**UHPPOTE-kompatiblen Zutrittskontrollern**. Gemeint sind die günstigen Wiegand-zu-TCP/IP-Platinen
von Shenzhen Weigeng / WGACCESS, die unter vielen Markennamen verkauft werden, z. B. UHPPOTE
UT0311-L0x. Die App ersetzt die alte Windows-Software und läuft in Docker, z. B. auf einer NAS.

[English: README.md](README.md)

> Inoffizielles Projekt ohne Verbindung zu UHPPOTE, Weigeng oder einem anderen Hersteller.
> Nutzung auf eigene Gefahr: Diese Software öffnet Türen.

## Funktionen

- **Benutzer**: Liste mit Suche. Anlegen, bearbeiten, sperren/freischalten und löschen. Pro Benutzer:
  Name, Department, ein User-ID-Schema (z. B. `WE_3_1` = Wohneinheit 3, Token 1), bis zu
  3 Kartennummern je Person, Türen 1–4, Gültigkeit, Medium und Ausgabedatum.
  Jede Änderung geht **sofort** per UDP ins Gerät. Lehnt das Gerät ab, wird nichts gespeichert.
- **Kartennummern** dezimal, als Wiegand-26 `Anlage,Nummer` oder hex. Zuletzt gelesene unbekannte
  Karten lassen sich beim Anlegen auswählen.
- **Badge weitergeben** (z. B. beim Mieterwechsel): Die Ereignis-Historie bleibt beim bisherigen
  Besitzer.
- **Ereignis-Log**: Die App holt die Ereignisse laufend vom Gerät und speichert sie dauerhaft, mit
  Name, Tür und Ergebnis. Filter nach Name, Karte, Tür und Datum, CSV-Export.
- **Abgleich** zwischen Datenbank und Gerät, mit „alles ins Gerät schreiben“.
- **Gerät**: Seriennummer, IP, Firmware, Uhr, Türmodus. Uhr stellen, Türen per Knopf öffnen
  (Relais-Test), Protokoll, wer wann was geändert hat.
- **Nur-Lesen-Modus** (`READ_ONLY=1` oder feste Sperre per Seriennummer/IP), um ein produktives Gerät
  ohne jedes Risiko nur anzuzeigen.
- **Emulator** (`tools/emulator.py`) zum Ausprobieren ohne Hardware.

## Schnellstart

Siehe [README.md](README.md#quick-start-without-hardware). Alle Einstellungen stehen in
[.env.example](.env.example), ein eigenes Department-Schema in
[examples/groups.example.json](examples/groups.example.json).

## Sicherheit

- Die App **nie ohne Anmeldung** ins Netz stellen. Sie hat keinen eigenen Login und gehört hinter
  einen Reverse Proxy mit Anmeldung (Authentik, Authelia, oauth2-proxy, Cloudflare Access …). Der
  Proxy übergibt den Benutzernamen im Header `AUTH_USER_HEADER`.
- Das UDP-Protokoll des Controllers kennt **keine Anmeldung**. Den Controller deshalb in ein eigenes
  VLAN bzw. eine eigene Firewall-Zone setzen.
- Wiegand ist unverschlüsselt, und einfache 125-kHz-Karten lassen sich kopieren.
- Die Werks-Anmeldung der eingebauten Weboberfläche ändern ([docs/webui.md](docs/webui.md)).

## Lizenz

[MIT](LICENSE)
