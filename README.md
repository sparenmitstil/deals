# Amazon-Deal-Bot für deinen WhatsApp-Kanal

Der Bot prüft von 5 bis 21 Uhr laufend die Top-100-Bestseller aus bis zu 30 Hauptkategorien von amazon.de. Er sammelt echte Preissenkungen und belegt damit 15 feste Uhrzeiten zwischen 10 und 22 Uhr. Zu jeder Uhrzeit bekommst du eine Push-Nachricht. Ein Tipp darauf öffnet den fertigen Post (Bild + Text), und mit „In WhatsApp teilen“ landet er in deinem Kanal.

## Was wann passiert

GitHub startet den Bot jede Stunde. Jeder Lauf:

1. **Prüfen (5–21 Uhr):** Er gibt die Keepa-Tokens aus, die seit dem letzten Lauf nachgewachsen sind (bis zu 1.200), aber nie mehr als **20.000 am Tag**.
   - Die Bestsellerlisten werden einmal täglich erneuert (3 pro Lauf).
   - Die rund 3.000 Bestseller werden reihum geprüft. So kommt jedes Produkt etwa 6-mal am Tag dran, also ungefähr alle 2½ Stunden.
   - Treffer landen in der **Warteschlange**.
2. **Einplanen:** Kurz vor jeder Uhrzeit (bis 80 Minuten vorher) bekommt sie den besten Deal aus der Warteschlange, nachdem der Preis nochmal geprüft wurde. Steigt der Preis eines eingeplanten Deals wieder, wird die Uhrzeit frei und neu belegt.
3. **Erinnern:** Push-Nachricht zur Uhrzeit, mit Link direkt zum Post.

**Wann ist etwas ein Deal?** Der Preis ist in den letzten 26 Stunden gefallen und liegt jetzt
- bei einem Angebotspreis **über 100 €** mehr als **35 %** unter dem niedrigsten Preis der letzten 30 Tage,
- sonst mehr als **25 %** darunter.

Als „Vorher“-Preis steht immer dieser 30-Tage-Tiefstpreis im Post (so verlangt es § 11 Preisangabenverordnung für Streichpreise).

Außerdem gilt:
- Bereits gepostete Produkte kommen 7 Tage lang nicht erneut, außer sie werden nochmal deutlich günstiger.
- Höchstens 4 Deals pro Kategorie und Tag, nie zweimal hintereinander dieselbe Kategorie.
- Gibt es zu einer Uhrzeit keinen passenden Deal, bleibt sie leer.

**Kategorien:** alle Hauptkategorien außer Bücher (Buchpreisbindung), Kindle, Hörbücher, Apps, Musik-Downloads/CDs, Prime Video, Gutscheine und Zeitschriften. Bei mehr als 30 gehen die größten vor.

## Kosten

- **Keepa-API**, Tarif mit 20 Tokens pro Minute: 49 €/Monat. Der Bot verbraucht höchstens 20.000 der täglich möglichen 28.800 Tokens.
- GitHub (Zeitplan + Webseite): kostenlos, solange das Repository öffentlich ist.
- ntfy (Push-Nachrichten): kostenlos.

## Einrichtung (einmalig, ca. 20 Minuten)

### 1. Keepa-API-Schlüssel
1. Auf keepa.com ein Konto anlegen und einloggen.
2. Die Seite keepa.com/#!api öffnen und dort den Tarif mit **20 Tokens/Minute** abonnieren.
3. Den **Access Key** kopieren und bereithalten.

### 2. Push-App ntfy (für die Erinnerungen)
1. Die App **ntfy** installieren (App Store bzw. Google Play).
2. In der App auf **+** und ein Thema abonnieren. Nimm einen Namen, den niemand errät, z. B. `deals-` plus 8 zufällige Zeichen (`deals-k7q2x9mp`). Jeder, der den Namen kennt, könnte mitlesen.
3. Den Namen bereithalten.

### 3. GitHub-Repository anlegen
1. Auf github.com ein Konto anlegen bzw. einloggen.
2. Oben rechts **+ › New repository**. Name: `amazon-deals`, Sichtbarkeit **Public**, „Create repository“.
3. Auf **uploading an existing file** klicken und diese Dateien hineinziehen: `deal_bot.py`, `demo_data.py`, `config.json`, `README.md`. Unten „Commit changes“.
4. **Add file › Create new file**. Als Namen genau `.github/workflows/deals.yml` eintippen (die Schrägstriche legen die Ordner an). Den kompletten Inhalt von `workflow-deals.yml` hineinkopieren. „Commit changes“.

### 4. Deine Daten in config.json
Im Repository auf `config.json` klicken, dann auf das **Stift-Symbol**:
- `"partner_id"`: deine Amazon-Partner-ID inklusive `-21`
- `"kanal_link"`: der Link deines WhatsApp-Kanals (`https://whatsapp.com/channel/…`)

„Commit changes“.

### 5. Geheime Schlüssel hinterlegen
**Settings › Secrets and variables › Actions › New repository secret**, zweimal:
- Name `KEEPA_API_KEY`, Wert: dein Keepa Access Key
- Name `NTFY_TOPIC`, Wert: dein ntfy-Themenname

### 6. Webseite einschalten
**Settings › Pages**: bei „Source“ **GitHub Actions** auswählen.

### 7. Erster Lauf
Zwischen 5 und 21 Uhr: **Actions › Amazon-Deals › Run workflow › Run workflow**. Danach läuft der Bot jede Stunde von selbst.
Am ersten Tag braucht er zwei Läufe, bis alle Bestsellerlisten geladen sind. Die Seite steht danach unter
`https://DEIN-GITHUB-NAME.github.io/amazon-deals/`
Leg sie dir als Lesezeichen auf den Startbildschirm.

### 8. WhatsApp-Kanal
- In die Kanalbeschreibung: „Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.“
- In den Kanal-Einstellungen Reaktionen erlauben, damit Follower mit ❤️ 👍 😢 reagieren können.

## So postest du einen Deal
1. Push-Nachricht antippen: der Deal öffnet sich.
2. **In WhatsApp teilen** › WhatsApp › deinen Kanal wählen › senden.
   Der Text liegt zusätzlich in der Zwischenablage. Fehlt er unter dem Bild, einfach einfügen.
3. Taucht dein Kanal beim Teilen nicht auf: **Bild speichern** und **Text kopieren**, dann im Kanal 📎 › Foto, Bild wählen, Text einfügen, senden.
4. Haken bei **gepostet** setzen.

## Einstellungen in config.json

| Feld | Bedeutung |
|---|---|
| `kategorien` | `"alle"` oder eine Liste von Namen, z. B. `["Küche, Haushalt & Wohnen", "Baumarkt"]`. Die genauen Namen stehen unten auf deiner Deal-Seite |
| `kategorien_ausschliessen` | Wird bei `"alle"` übersprungen (Teil des Namens reicht) |
| `max_kategorien` | Höchstens so viele Kategorien (30) |
| `top_n_pro_kategorie` | Wie viele Bestseller je Kategorie (100). Weniger = jedes Produkt wird öfter geprüft |
| `max_tokens_pro_tag` | Tagesobergrenze für Keepa (20.000) |
| `pruefen_von_uhr`, `pruefen_bis_uhr` | In diesen Stunden wird geprüft (5–21) |
| `rabatt_stufen` | Mindest-Rabatt je Preisstufe (über 100 €: 35 %, sonst 25 %) |
| `max_posts_pro_tag` | So viele Uhrzeiten gibt es am Tag (15) |
| `posten_von`, `posten_bis` | Zeitfenster für die Uhrzeiten (10:00–22:00) |
| `max_posts_pro_kategorie` | Höchstens so viele aus derselben Kategorie (4) |
| `nicht_erneut_posten_tage` | Sperre, bevor ein Produkt wieder kommen darf (7) |
| `preistyp` | `AMAZON` = Preis, wenn Amazon selbst verkauft. `BUY_BOX` = Preis im Warenkorb-Feld inkl. Versand (kostet 3 statt 1 Token pro Produkt, also nur ein Drittel der Prüfungen) |
| `reaktionen` | Die Legende unter jedem Post. 😢 liegt in der Schnellauswahl, 🥲 müssten Follower erst suchen |
| `max_rabatt_prozent` | Rabatte darüber gelten als Datenfehler und werden ignoriert (85) |

## Vorschau ohne Keepa
`python deal_bot.py --demo` simuliert den heutigen Tag mit erfundenen Produkten und legt die Seite in `demo_site/` ab.

## Wenn etwas nicht klappt
- **Actions zeigt einen roten Lauf:** draufklicken, dann auf „bot“. Die Meldung im Schritt „Prüfen, einplanen, erinnern“ sagt, was fehlt (z. B. `KEEPA_API_KEY fehlt`).
- **„Kategorien gibt es so nicht“** auf der Seite: die Namen in `config.json` an die Liste unten auf der Seite anpassen.
- **git push schlägt fehl:** Settings › Actions › General › Workflow permissions › „Read and write permissions“.
- **Seite 404:** Schritt 6 prüfen und einen Lauf zwischen 5 und 21 Uhr starten.
- **Wenig Deals:** in `rabatt_stufen` die Prozente senken, oder mehr Kategorien bzw. Bestseller prüfen lassen.
