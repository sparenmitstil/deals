"""Erfundene Beispieldaten für `python deal_bot.py --demo` (und für Tests).

Ahmt Keepa nach (Kategorien, Bestsellerlisten, Preisverläufe, Token-Kontingent mit
20 Tokens pro Minute), damit man den Bot ohne API-Schlüssel ausprobieren kann.
Alle Produkte, Preise und Bilder sind ausgedacht.
"""
from __future__ import annotations

import datetime as dt
import html
import random
from pathlib import Path

KEEPA_EPOCH = dt.datetime(2011, 1, 1, tzinfo=dt.timezone.utc)
BERLIN = dt.timezone(dt.timedelta(hours=1))
try:
    from zoneinfo import ZoneInfo

    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    pass

CATEGORIES = {
    101: ("Küche, Haushalt & Wohnen", ["Heißluftfritteuse 6 l mit Sichtfenster", "Vakuumierer mit Folienschneider", "Kaffeevollautomat mit Milchsystem", "Stabmixer-Set 1200 W", "Pfannenset Edelstahl 3-teilig"]),
    102: ("Elektronik & Foto", ["Kabellose Ohrhörer mit Geräuschunterdrückung", "Saugroboter mit Wischfunktion und Absaugstation", "Bluetooth-Lautsprecher wasserdicht 30 W", "Powerbank 20.000 mAh mit USB-C"]),
    103: ("Baumarkt", ["Akku-Bohrschrauber 18 V Set mit 2 Akkus", "LED-Arbeitsleuchte 3000 lm mit Magnetfuß", "Werkzeugkoffer 150-teilig"]),
    104: ("Spielzeug", ["Bausteine-Set Raumstation 820 Teile", "Ferngesteuertes Auto 1:16 Allrad", "Holz-Murmelbahn 120 Teile"]),
    105: ("Drogerie & Körperpflege", ["Elektrische Zahnbürste mit 4 Putzmodi", "Haarschneider mit 8 Aufsätzen", "Munddusche kabellos"]),
    106: ("Sport & Freizeit", ["Edelstahl-Trinkflasche 1 l isoliert", "Yogamatte rutschfest 6 mm", "Fitnesstracker mit Pulsmessung"]),
    107: ("Computer & Zubehör", ["4K-Monitor 27 Zoll mit USB-C", "Mechanische Tastatur mit Beleuchtung", "Kabellose Maus ergonomisch"]),
    108: ("Garten", ["Akku-Rasentrimmer 18 V", "Solar-Gartenleuchten 8er-Set", "Hochdruckreiniger 135 bar"]),
    109: ("Haustier", ["Katzen-Kratzbaum 120 cm", "Hundebett orthopädisch L", "Futterautomat mit App"]),
    110: ("Beauty", ["Haartrockner mit Diffusor 2000 W", "Gesichtsreinigungsbürste wasserdicht"]),
    # werden per config ausgeschlossen
    201: ("Bücher", []),
    202: ("Kindle-Shop", []),
    203: ("Apps & Spiele", []),
}

BULLETS = [
    "Langlebige Verarbeitung aus hochwertigen Materialien",
    "【EINFACHE BEDIENUNG】 Sofort startklar, ohne Werkzeug aufzubauen",
    "Platzsparend und leicht zu reinigen",
    "Mit 2 Jahren Herstellergarantie",
]
COLORS = ["#d9efe4", "#f6e3cf", "#dfe6f5", "#f3dbe2", "#e7e2f4", "#f1ecd2"]


def to_keepa(t: dt.datetime) -> int:
    return int((t - KEEPA_EPOCH).total_seconds() // 60)


def placeholder_svg(title: str, color: str) -> str:
    label = html.escape(" ".join(title.split()[:2]))
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600">'
        f'<rect width="600" height="600" fill="{color}"/>'
        '<rect x="150" y="150" width="300" height="300" rx="40" fill="#fff" opacity=".75"/>'
        f'<text x="300" y="300" text-anchor="middle" dominant-baseline="middle" font-family="sans-serif" font-size="30" fill="#3b4541">{label}</text>'
        '<text x="300" y="520" text-anchor="middle" font-family="sans-serif" font-size="22" fill="#66706b">Beispielbild</text></svg>'
    )


class FakeKeepa:
    """Gleiche Methoden wie KeepaClient, aber mit Beispieldaten für einen Tag."""

    def __init__(self, day: dt.date, seed: int = 7, filler_categories: int = 0):
        rng = random.Random(seed)
        self.now = dt.datetime.combine(day, dt.time(0, 0), BERLIN)
        self.tokens_left, self.tokens_used, self.overspent = 1200, 0, 0
        self.calls = {"product": 0, "bestsellers": 0, "category": 0}
        cats = dict(CATEGORIES)
        for j in range(filler_categories):  # für Tests: mehr Kategorien ohne Deals
            cats[300 + j] = (f"Weitere Kategorie {j + 1}", [])
        self.checked: dict[str, int] = {}
        self.cats = {cid: {"name": name, "productCount": 1_000_000 - cid * 1000} for cid, (name, _) in cats.items()}
        self.lists: dict[int, list[str]] = {}
        self.items: dict[str, dict] = {}
        self.deal_asins: list[str] = []
        start = self.now - dt.timedelta(days=45)
        day_start = self.now
        n = 0
        for cid, (name, titles) in cats.items():
            asins = []
            for k in range(100 if titles or cid >= 300 else 0):
                n += 1
                asin = f"B0D{cid}{k:04d}"
                normal = rng.choice([1999, 2999, 4999, 6999, 8999, 12999, 19999, 34999, 54999])
                pts = []
                t = start
                while t < day_start + dt.timedelta(hours=23):
                    price = int(normal * rng.uniform(0.97, 1.05) / 100) * 100 + 99
                    pts += [to_keepa(t), price]
                    t += dt.timedelta(hours=rng.randint(30, 90))
                item = {"asin": asin, "title": f"Bestseller {name} {k}", "csv": [pts]}
                if k < len(titles):  # das sind die Deal-Kandidaten
                    drop_at = day_start + dt.timedelta(hours=rng.uniform(-8, 19))
                    pct = rng.choice([22, 28, 31, 38, 42, 47])
                    hist = [(pts[i], pts[i + 1]) for i in range(0, len(pts), 2) if pts[i] < to_keepa(drop_at)]
                    low = min(price for _, price in hist) if hist else normal
                    new = int(low * (1 - pct / 100) / 100) * 100 + 99
                    pts = [v for pair in hist for v in pair] + [to_keepa(drop_at), min(new, low - 100)]
                    if rng.random() < 0.25:  # manche Angebote enden wieder
                        pts += [to_keepa(drop_at + dt.timedelta(hours=rng.uniform(2, 6))), low]
                    item.update(
                        title=f"{titles[k]}, {rng.choice(['Schwarz', 'Weiß', 'Grau', 'Silber'])}",
                        features=rng.sample(BULLETS, 3),
                        images=[{"l": f"{asin}.jpg"}],
                        csv=[pts],
                        _color=COLORS[n % len(COLORS)],
                    )
                    self.deal_asins.append(asin)
                self.items[asin] = item
                asins.append(asin)
            rng.shuffle(asins)
            self.lists[cid] = asins

    # --- Zeit & Tokens -----------------------------------------------------
    def set_time(self, t: dt.datetime) -> None:
        minutes = max(0, int((t - self.now).total_seconds() // 60))
        self.tokens_left = min(1200, self.tokens_left + minutes * 20)
        self.now = t
        self.tokens_used = 0

    def _spend(self, n: int) -> None:
        if n > self.tokens_left:
            self.overspent += n - self.tokens_left
        self.tokens_left -= n
        self.tokens_used += n

    # --- gleiche Schnittstelle wie KeepaClient --------------------------------
    def status(self) -> int:
        return self.tokens_left

    def root_categories(self):
        self.calls["category"] += 1
        self._spend(1)
        return {cid: dict(c) for cid, c in self.cats.items()}

    def bestsellers(self, cid):
        self.calls["bestsellers"] += 1
        self._spend(50)
        return list(self.lists.get(int(cid), []))

    def products(self, asins, buybox=False):
        self.calls["product"] += 1
        self._spend(len(asins) * (3 if buybox else 1))
        limit = to_keepa(self.now)
        out = []
        for a in asins:
            item = self.items.get(a)
            if not item:
                continue
            self.checked[a] = self.checked.get(a, 0) + 1
            pts = item["csv"][0]
            cut = [v for i in range(0, len(pts), 2) if pts[i] <= limit for v in (pts[i], pts[i + 1])]
            out.append(dict(item, csv=[cut]))
        return out


def write_placeholder_images(state: dict, client: FakeKeepa, site_dir: Path) -> None:
    (site_dir / "img").mkdir(parents=True, exist_ok=True)
    for d in state["plan"].get("deals", {}).values():
        item = client.items[d["asin"]]
        (site_dir / "img" / f"{d['asin']}.svg").write_text(placeholder_svg(item["title"], item.get("_color", "#e7e2f4")), encoding="utf-8")
        d["bild_url"] = f"img/{d['asin']}.svg"
