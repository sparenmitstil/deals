#!/usr/bin/env python3
"""Amazon-Deal-Bot für deinen WhatsApp-Kanal (halbautomatisch).

GitHub Actions startet das Skript jede Stunde. Jeder Lauf macht drei Dinge:

  1. PRÜFEN (5–21 Uhr): Verbraucht die Keepa-Tokens, die seit dem letzten Lauf
     nachgewachsen sind (max. 1.200 pro Stunde, gedeckelt durch max_tokens_pro_tag).
     Die Bestsellerlisten aller Kategorien werden einmal täglich erneuert, die Produkte
     darin reihum geprüft. So wird jedes Produkt mehrmals am Tag kontrolliert.
     Fällt ein Preis genug unter den niedrigsten Preis der letzten 30 Tage, kommt das
     Produkt in die Warteschlange.

  2. EINPLANEN: Zwischen 10 und 22 Uhr gibt es feste Uhrzeiten. Kurz vor jeder Uhrzeit
     bekommt sie den besten Deal aus der Warteschlange, nachdem der Preis nochmal
     geprüft wurde.

  3. ERINNERN: Für jeden eingeplanten Deal kommt zur Uhrzeit eine Push-Nachricht (ntfy)
     mit Link zum fertigen Post auf der Webseite (Ordner site/).

Aufruf:
  python deal_bot.py          normaler Lauf (braucht KEEPA_API_KEY)
  python deal_bot.py --demo   Vorschau mit erfundenen Beispieldaten, ohne Keepa
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "config.json"
STATE_DIR = ROOT / "state"
SITE_DIR = ROOT / "site"

KEEPA_EPOCH = dt.datetime(2011, 1, 1, tzinfo=dt.timezone.utc)
KEEPA_DOMAIN_DE = 3
PRICE_INDEX = {"AMAZON": 0, "NEW": 1, "BUY_BOX": 18}
IMAGE_BASE = "https://m.media-amazon.com/images/I/"
MINUTES_PER_DAY = 24 * 60
LIST_COST = 50          # Tokens pro Bestsellerliste
SCHEDULE_RESERVE = 25   # Tokens, die jeder Lauf fürs Nachprüfen vor dem Einplanen zurückhält
FRESH_MINUTES = 30      # so lange gilt ein geprüfter Preis als frisch
PLAN_AHEAD_MIN = 80     # Uhrzeiten so weit im Voraus belegen
LATE_TOLERANCE_MIN = 20 # verpasste Uhrzeit darf noch so spät belegt werden

try:
    from zoneinfo import ZoneInfo

    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    BERLIN = dt.timezone(dt.timedelta(hours=1))


def log(msg: str) -> None:
    print(msg, flush=True)


class OutOfTokens(Exception):
    """Keepa hat gerade keine Tokens mehr. Der Lauf macht dann ohne Keepa weiter."""


# =========================================================================== Zeit & Format

def to_keepa_minutes(t: dt.datetime) -> int:
    return int((t - KEEPA_EPOCH).total_seconds() // 60)


def iso(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def parse(t: str) -> dt.datetime:
    return dt.datetime.fromisoformat(t)


def euro(cents: int) -> str:
    whole, rest = divmod(int(cents), 100)
    return f"{whole:,}".replace(",", ".") + f",{rest:02d} €"


def tausend(n: int) -> str:
    return f"{int(n):,}".replace(",", ".")


def clean_text(text: str) -> str:
    """Entfernt Zeichen, die WhatsApp als Formatierung liest, und glättet Leerraum."""
    text = text or ""
    text = re.sub(r"[【\[]\s*([^】\]]{1,60}?)\s*[】\]]\s*[:：\-–]?\s*", r"\1: ", text)
    text = text.replace("*", "").replace("_", " ").replace("~", "").replace("`", "")
    return re.sub(r"\s+", " ", text).strip()


def shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut[limit // 2 :]:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-–") + "…"


def short_title(title: str, limit: int = 90) -> str:
    title = clean_text(title)
    if len(title) > limit:
        m = re.search(r"\s[-–|]\s|,\s", title[35:])
        if m and 35 + m.start() <= limit:
            return title[: 35 + m.start()].strip()
    return shorten(title, limit)


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]", "", (s or "").lower())


# =========================================================================== Konfiguration

def load_config() -> dict:
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    cfg["rabatt_stufen"] = sorted(cfg["rabatt_stufen"], key=lambda s: s["angebotspreis_ueber_euro"], reverse=True)
    if cfg.get("preistyp", "AMAZON") not in PRICE_INDEX:
        raise SystemExit(f"preistyp muss einer von {list(PRICE_INDEX)} sein")
    defaults = {
        "kategorien": "alle", "kategorien_ausschliessen": [], "max_kategorien": 30, "top_n_pro_kategorie": 100,
        "max_tokens_pro_tag": 20000, "pruefen_von_uhr": 5, "pruefen_bis_uhr": 21, "listen_aktualisieren_pro_lauf": 3,
        "posten_von": "10:00", "posten_bis": "22:00", "max_posts_pro_tag": 15, "max_posts_pro_kategorie": 4,
        "nicht_erneut_posten_tage": 7, "neu_seit_stunden": 26, "max_rabatt_prozent": 85,
        "bulletpoints": 3, "bulletpoint_max_zeichen": 120,
        "telegram_kanal": "", "telegram_kanal_link": "", "telegram_freigabe": True,
        "min_preis_euro": 5, "deals_suche": True, "deal_seiten": 4, "deal_max_rang": 20000,
        "deal_max_preis_euro": 1500,
    }
    for k, v in defaults.items():
        cfg.setdefault(k, v)
    return cfg


def required_discount(price_cents: int, cfg: dict) -> float:
    """Mindest-Rabatt (0..1) für einen Angebotspreis laut rabatt_stufen."""
    for stufe in cfg["rabatt_stufen"]:
        if price_cents > stufe["angebotspreis_ueber_euro"] * 100:
            return stufe["min_rabatt_prozent"] / 100
    return cfg["rabatt_stufen"][-1]["min_rabatt_prozent"] / 100


def tokens_per_product(cfg: dict) -> int:
    return 3 if cfg["preistyp"] == "BUY_BOX" else 1


def hhmm(value: str) -> dt.time:
    h, m = value.split(":")
    return dt.time(int(h), int(m))


# =========================================================================== Keepa

class KeepaClient:
    """Schlanker Keepa-Zugriff. Wartet nie auf Tokens, sondern meldet OutOfTokens."""

    BASE = "https://api.keepa.com/"

    def __init__(self, key: str):
        import requests

        self.key = key
        self.session = requests.Session()
        self.tokens_left = 0
        self.tokens_used = 0

    def _get(self, endpoint: str, params: dict, cost: int) -> dict:
        params = dict(params, key=self.key, domain=KEEPA_DOMAIN_DE)
        for attempt in range(3):
            resp = self.session.get(self.BASE + endpoint, params=params, timeout=120)
            try:
                data = resp.json()
            except ValueError:
                data = {}
            if "tokensLeft" in data:
                self.tokens_left = data["tokensLeft"]
            if resp.status_code == 200:
                self.tokens_used += int(data.get("tokensConsumed", cost) or 0)
                return data
            if resp.status_code == 429:
                raise OutOfTokens()
            if resp.status_code in (500, 502, 503, 504) and attempt < 2:
                continue
            raise RuntimeError(f"Keepa-Fehler {resp.status_code} bei {endpoint}: {data.get('error') or resp.text[:300]}")
        raise RuntimeError(f"Keepa antwortet nicht ({endpoint})")

    def status(self) -> int:
        """Freie Tokens (kostet nichts)."""
        resp = self.session.get(self.BASE + "token", params={"key": self.key}, timeout=60)
        data = resp.json()
        if resp.status_code != 200:
            raise RuntimeError(f"Keepa-Fehler {resp.status_code}: {data.get('error') or resp.text[:300]}")
        self.tokens_left = int(data.get("tokensLeft") or 0)
        return self.tokens_left

    def root_categories(self) -> dict[int, dict]:
        data = self._get("category", {"category": 0, "parents": 0}, cost=1)
        return {int(cid): c for cid, c in (data.get("categories") or {}).items()}

    def bestsellers(self, category_id: int) -> list[str]:
        data = self._get("bestsellers", {"category": category_id, "range": 0}, cost=LIST_COST)
        return list((data.get("bestSellersList") or {}).get("asinList") or [])

    def deals(self, selection: dict) -> list[str]:
        """ASINs aus Keepas Deal-Übersicht (bis zu 150 pro Seite, 5 Tokens)."""
        data = self._get("deal", {"selection": json.dumps(selection)}, cost=5)
        return [d.get("asin") for d in ((data.get("deals") or {}).get("dr") or []) if d.get("asin")]

    def products(self, asins: list[str], buybox: bool) -> list[dict]:
        out: list[dict] = []
        for i in range(0, len(asins), 100):
            chunk = asins[i : i + 100]
            data = self._get(
                "product",
                {"asin": ",".join(chunk), "history": 1, "days": 45, "buybox": int(buybox)},
                cost=len(chunk) * (3 if buybox else 1),
            )
            out.extend(data.get("products") or [])
        return out


def choose_categories(cfg: dict, roots: dict[int, dict]) -> tuple[list[tuple[int, str]], list[str]]:
    """Welche Hauptkategorien geprüft werden. 'alle' = alle außer den ausgeschlossenen."""
    excluded = [norm(x) for x in cfg["kategorien_ausschliessen"]]
    if cfg["kategorien"] == "alle":
        chosen = [
            (cid, c.get("name", ""))
            for cid, c in sorted(roots.items(), key=lambda kv: -(kv[1].get("productCount") or 0))
            if c.get("name") and not any(x and x in norm(c["name"]) for x in excluded)
        ]
        return chosen[: cfg["max_kategorien"]], []
    found, missing = [], []
    for name in cfg["kategorien"]:
        n = norm(name)
        hit = next((cid for cid, c in roots.items() if norm(c.get("name")) == n), None)
        if hit is None:
            hit = next((cid for cid, c in roots.items() if n and (n in norm(c.get("name")) or norm(c.get("name")) in n)), None)
        if hit is None:
            missing.append(name)
        elif all(hit != cid for cid, _ in found):
            found.append((hit, roots[hit].get("name", "")))
    return found[: cfg["max_kategorien"]], missing


# =========================================================================== Preislogik

def price_series(product: dict, preistyp: str) -> list[tuple[int, int]]:
    """[(keepa_minute, preis_cent), …]; -1 = nicht verfügbar."""
    idx = PRICE_INDEX[preistyp]
    csv = product.get("csv") or []
    if idx >= len(csv) or not csv[idx]:
        return []
    arr = csv[idx]
    step = 3 if idx == 18 else 2  # Buy Box: Zeit, Preis, Versand
    points = []
    for i in range(0, len(arr) - step + 1, step):
        t, p = arr[i], arr[i + 1]
        if step == 3 and p >= 0 and arr[i + 2] >= 0:
            p += arr[i + 2]
        points.append((int(t), int(p)))
    return points


def analyze(points: list[tuple[int, int]], now_min: int) -> dict | None:
    """Aktueller Preis, Tiefstpreis der 30 Tage vor der letzten Preisänderung und Abstand dazu."""
    if not points or points[-1][1] <= 0:
        return None
    cur_p = points[-1][1]
    i = len(points) - 1
    while i > 0 and points[i - 1][1] == cur_p:
        i -= 1
    if i == 0:
        return None  # Preis im ganzen Verlauf unverändert
    drop_t = points[i][0]
    window_start = drop_t - 30 * MINUTES_PER_DAY
    if points[0][0] > window_start:
        return None  # weniger als 30 Tage Verlauf: kein sicherer Vergleichspreis
    ref_prices = [p for j, (t, p) in enumerate(points[:i]) if points[j + 1][0] > window_start and p > 0]
    if not ref_prices:
        return None
    ref = min(ref_prices)
    return {"preis": cur_p, "referenz": ref, "rabatt": 1 - cur_p / ref, "seit_min": now_min - drop_t}


def evaluate(points: list[tuple[int, int]], now_min: int, cfg: dict) -> dict | None:
    """Ist der aktuelle Preis ein Deal?

    Vergleichspreis ist der niedrigste Preis in den 30 Tagen vor der Preissenkung
    (§ 11 PAngV). Deal nur, wenn die Senkung frisch ist und der Rabatt die Stufe
    aus config.json übertrifft.
    """
    a = analyze(points, now_min)
    if not a or a["seit_min"] > cfg["neu_seit_stunden"] * 60 or a["preis"] >= a["referenz"]:
        return None
    if a["preis"] < cfg.get("min_preis_euro", 0) * 100:
        return None
    discount = a["rabatt"]
    if discount <= required_discount(a["preis"], cfg) or discount * 100 > cfg["max_rabatt_prozent"]:
        return None
    return {"preis": a["preis"], "referenz": a["referenz"], "rabatt": discount}


def near_miss_reason(a: dict, cfg: dict) -> str:
    if a["preis"] < cfg.get("min_preis_euro", 0) * 100:
        return f"unter {cfg['min_preis_euro']} €"
    if a["rabatt"] * 100 > cfg["max_rabatt_prozent"]:
        return "vermutlich Datenfehler"
    if a["rabatt"] <= required_discount(a["preis"], cfg):
        return f"Rabatt zu klein (braucht mehr als {int(required_discount(a['preis'], cfg) * 100)} %)"
    if a["seit_min"] > cfg["neu_seit_stunden"] * 60:
        return f"Senkung schon {a['seit_min'] // 60} h alt"
    return "schon gepostet oder eingeplant"


def still_valid(points: list[tuple[int, int]], ref: int, cfg: dict) -> int | None:
    """Beim Nachprüfen: aktueller Preis, falls der Deal noch die Schwelle schafft."""
    if not points or points[-1][1] <= 0:
        return None
    cur = points[-1][1]
    return cur if cur < ref and 1 - cur / ref > required_discount(cur, cfg) else None


def first_image(product: dict) -> str | None:
    for img in product.get("images") or []:
        if isinstance(img, dict) and (img.get("l") or img.get("m")):
            return IMAGE_BASE + (img.get("l") or img.get("m"))
    names = (product.get("imagesCSV") or "").split(",")
    return IMAGE_BASE + names[0] if names and names[0] else None


# =========================================================================== Posts

def rank_line(d: dict, html_mode: bool = False) -> str:
    cat = html.escape(d["kategorie"], quote=False) if html_mode else d["kategorie"]
    rang = d.get("rang")
    if rang and rang <= 1000:
        return f"🏆 Bestseller Nr. {rang} in {cat}"
    return f"📦 {cat}"


def affiliate_link(asin: str, cfg: dict) -> str:
    return f"https://www.amazon.de/dp/{asin}?tag={cfg['partner_id']}"


def share_link(title: str, pct: int, cfg: dict) -> str:
    """wa.me-Link, der WhatsApp mit fertigem Text für Freunde öffnet."""
    text = f"Schau mal: {title}, gerade −{pct} % 👉 Mehr Deals in diesem WhatsApp-Kanal: {cfg['kanal_link']}"
    return "https://wa.me/?text=" + urllib.parse.quote(text, safe="")


def share_url(deal: dict, cfg: dict) -> str:
    """Kurzer Link im Post. Mit Webseite: kurze Weiterleitung, sonst der lange wa.me-Link."""
    site = (cfg.get("_site_url") or "").rstrip("/")
    return f"{site}/s/{deal['asin']}" if site else deal["teilen"]


def build_caption(deal: dict, cfg: dict) -> str:
    pct = int(deal["rabatt"] * 100)  # abrunden, nie übertreiben
    stand = parse(deal["geprueft"]).astimezone(BERLIN)
    lines = [
        "#Anzeige · Amazon-Deal",
        "",
        f"*{deal['titel']}*",
        rank_line(deal),
        "",
        f"Vorher: ~{euro(deal['referenz'])}~ (Tiefstpreis der letzten 30 Tage)",
        f"Jetzt: *{euro(deal['preis'])}* (−{pct} %)",
    ]
    if deal.get("bullets"):
        lines += [""] + [f"• {b}" for b in deal["bullets"]]
    reaktionen = " · ".join(f"{r['emoji']} {r['text']}" for r in cfg["reaktionen"])
    lines += [
        "",
        f"👉 Zum Angebot: {affiliate_link(deal['asin'], cfg)}",
        "",
        f"📤 An Freunde schicken: {share_url(deal, cfg)}",
        "",
        f"Reagier mit: {reaktionen}",
        "",
        f"_Preis vom {stand:%d.%m.%Y, %H:%M} Uhr, kann sich inzwischen geändert haben._",
    ]
    return "\n".join(lines)


def make_deal(product: dict, result: dict, rank: int, category: str, now: dt.datetime, cfg: dict) -> dict:
    bullets = [shorten(clean_text(b), cfg["bulletpoint_max_zeichen"]) for b in (product.get("features") or []) if b and clean_text(b)]
    return {
        "asin": product["asin"],
        "titel": short_title(product.get("title") or product["asin"]),
        "kategorie": category,
        "rang": rank,
        "bild_url": first_image(product),
        "bullets": bullets[: cfg["bulletpoints"]],
        "gefunden": iso(now),
        "geprueft": iso(now),
        **result,
    }


# =========================================================================== Zustand

STATE_FILES = ("listen", "warteschlange", "plan", "gepostet", "zaehler", "telegram", "dealsuche")


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def load_state() -> dict:
    return {name: load_json(STATE_DIR / f"{name}.json", {}) for name in STATE_FILES}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for name in STATE_FILES:
        (STATE_DIR / f"{name}.json").write_text(
            json.dumps(state[name], indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )


def new_plan(day: dt.date, cfg: dict) -> dict:
    start = dt.datetime.combine(day, hhmm(cfg["posten_von"]), BERLIN)
    end = dt.datetime.combine(day, hhmm(cfg["posten_bis"]), BERLIN)
    n = cfg["max_posts_pro_tag"]
    step = (end - start) / n
    slots = []
    for k in range(n):
        t = start + step * k
        t = t.replace(minute=(t.minute // 5) * 5, second=0, microsecond=0)
        slots.append({"zeit": iso(t), "asin": None})
    return {"datum": day.isoformat(), "slots": slots, "deals": {}}


def blocked(asin: str, price: int, state: dict, today: dt.date, cfg: dict) -> bool:
    """Schon heute eingeplant oder in den letzten Tagen gepostet (und nicht deutlich günstiger)?"""
    if asin in state["plan"].get("deals", {}):
        return True
    prev = state["gepostet"].get(asin)
    if not prev:
        return False
    age = (today - dt.date.fromisoformat(prev["datum"])).days
    return age < cfg["nicht_erneut_posten_tage"] and price >= prev["preis"] * 0.95


# =========================================================================== Schritte

class Budget:
    """Tokens, die dieser Lauf ausgeben darf."""

    def __init__(self, available: int):
        self.left = max(0, available)

    def take(self, n: int) -> bool:
        if n <= self.left:
            self.left -= n
            return True
        return False


def refresh_lists(state: dict, cfg: dict, client, now: dt.datetime, budget: Budget) -> None:
    lists = state["listen"]
    lists.setdefault("listen", {})
    # Neu laden, wenn älter als 7 Tage oder wenn die Kategorie-Einstellungen geändert wurden
    signature = json.dumps(["v2", cfg["kategorien"], cfg["kategorien_ausschliessen"], cfg["max_kategorien"]], ensure_ascii=False, sort_keys=True)
    stale_cats = (
        not lists.get("kategorien_stand")
        or now - parse(lists["kategorien_stand"]) > dt.timedelta(days=7)
        or lists.get("kategorien_signatur") != signature
    )
    if stale_cats and budget.take(1):
        roots = client.root_categories()
        chosen, missing = choose_categories(cfg, roots)
        excluded = [norm(x) for x in cfg["kategorien_ausschliessen"]]
        lists.update(
            namen_nach_id={str(cid): c.get("name", "") for cid, c in roots.items()},
            ausgeschlossen_ids=[cid for cid, c in roots.items() if any(x and x in norm(c.get("name")) for x in excluded)],
            kategorien=[[cid, name] for cid, name in chosen],
            fehlend=missing,
            alle_namen=sorted(c.get("name", "") for c in roots.values() if c.get("name")),
            kategorien_stand=iso(now),
            kategorien_signatur=signature,
        )
        log(f"Kategorien ({len(chosen)}): " + ", ".join(n for _, n in chosen))
        if missing:
            log("Nicht gefunden: " + ", ".join(missing))
    wanted = {str(cid): name for cid, name in lists.get("kategorien", [])}
    for cid in list(lists["listen"]):
        if cid not in wanted:
            del lists["listen"][cid]
    missing_lists = [cid for cid in wanted if cid not in lists["listen"]]
    stale = sorted(
        (cid for cid in wanted if cid in lists["listen"] and now - parse(lists["listen"][cid]["stand"]) > dt.timedelta(hours=22)),
        key=lambda cid: lists["listen"][cid]["stand"],
    )[: cfg["listen_aktualisieren_pro_lauf"]]
    for cid in missing_lists + stale:
        if not budget.take(LIST_COST):
            break
        asins = client.bestsellers(int(cid))[: cfg["top_n_pro_kategorie"]]
        lists["listen"][cid] = {"name": wanted[cid], "stand": iso(now), "asins": asins}
        log(f"  Bestsellerliste {wanted[cid]}: {len(asins)}")


def universe(state: dict) -> tuple[list[str], dict[str, tuple[str, int]]]:
    """Alle Bestseller, abwechselnd nach Rang über die Kategorien verteilt."""
    lists = list(state["listen"].get("listen", {}).values())
    order, where = [], {}
    depth = max((len(l["asins"]) for l in lists), default=0)
    for r in range(depth):
        for l in lists:
            if r < len(l["asins"]):
                a = l["asins"][r]
                if a not in where:
                    where[a] = (l["name"], r + 1)
                    order.append(a)
    return order, where


def product_rank_cat(p: dict, state: dict, where: dict) -> tuple[str, int | None]:
    """Kategorie und Bestseller-Rang eines Produkts (aus den Listen oder aus Keepa)."""
    if p.get("asin") in where:
        return where[p["asin"]]
    names = state["listen"].get("namen_nach_id", {})
    name = names.get(str(p.get("rootCategory")), "") or "Amazon"
    csv = p.get("csv") or []
    ranks = csv[3] if len(csv) > 3 and csv[3] else []
    rank = ranks[-1] if len(ranks) >= 2 and ranks[-1] > 0 else None
    return name, rank


def record_product(p: dict, state: dict, cfg: dict, now: dt.datetime, where: dict) -> bool:
    """Bewertet ein geprüftes Produkt: Treffer in die Warteschlange, sonst ggf. „knapp verpasst“."""
    asin = p.get("asin")
    if not asin:
        return False
    today = now.astimezone(BERLIN).date()
    queue = state["warteschlange"]
    near = state["zaehler"].setdefault("knapp", {})
    points = price_series(p, cfg["preistyp"])
    now_min = to_keepa_minutes(now)
    result = evaluate(points, now_min, cfg)
    info = analyze(points, now_min)
    name, rank = product_rank_cat(p, state, where)
    new = False
    if result and not blocked(asin, result["preis"], state, today, cfg):
        new = asin not in queue
        queue[asin] = make_deal(p, result, rank, name, now, cfg) | {"gefunden": queue.get(asin, {}).get("gefunden", iso(now))}
        near.pop(asin, None)
    else:
        if asin in queue:
            del queue[asin]  # Preis nicht mehr gut genug
        if info and info["rabatt"] > 0 and not result:
            near[asin] = {
                "titel": short_title(p.get("title") or asin, 70), "kategorie": name, "rang": rank,
                "preis": info["preis"], "referenz": info["referenz"], "rabatt": info["rabatt"],
                "grund": near_miss_reason(info, cfg), "geprueft": iso(now),
            }
        else:
            near.pop(asin, None)
    return new


def trim_near(state: dict) -> None:
    near = state["zaehler"].get("knapp") or {}
    state["zaehler"]["knapp"] = dict(sorted(near.items(), key=lambda kv: -kv[1]["rabatt"])[:15])


def scan_deals(state: dict, cfg: dict, client, now: dt.datetime, budget: Budget) -> int:
    """Durchsucht Keepas Deal-Übersicht (ganzer Katalog) und prüft die Treffer genau."""
    if not cfg.get("deals_suche", True) or budget.left < 5 + 20:
        return 0
    ds = state["dealsuche"]
    pages = max(1, int(cfg.get("deal_seiten", 4)))
    page = int(ds.get("seite", 0)) % pages
    min_pct = max(10, int(min(s["min_rabatt_prozent"] for s in cfg["rabatt_stufen"])))
    selection = {
        "page": page,
        "domainId": KEEPA_DOMAIN_DE,
        "priceTypes": [PRICE_INDEX[cfg["preistyp"]]],
        "dateRange": 2,  # Vergleich mit dem Durchschnitt der letzten 31 Tage
        "deltaPercentRange": [min_pct, 95],
        "currentRange": [int(cfg.get("min_preis_euro", 0) * 100), int(cfg.get("deal_max_preis_euro", 1500) * 100)],
        "salesRankRange": [1, int(cfg.get("deal_max_rang", 20000))],
        "isRangeEnabled": True,
        "isFilterEnabled": True,
        "hasReviews": True,
        "filterErotic": True,
        "singleVariation": True,
        "sortType": 4,  # größter Rabatt zuerst
    }
    excluded = state["listen"].get("ausgeschlossen_ids") or []
    if excluded:
        selection["excludeCategories"] = excluded
    budget.take(5)
    asins = client.deals(selection)
    ds["seite"] = (page + 1) % pages if len(asins) >= 150 else 0
    checked = ds.setdefault("geprueft", {})
    cutoff = now - dt.timedelta(hours=24)
    for a in [a for a, t in checked.items() if parse(t) < cutoff]:
        del checked[a]
    recent = now - dt.timedelta(hours=6)
    plan_deals = state["plan"].get("deals", {})
    todo = [a for a in dict.fromkeys(asins)
            if a not in plan_deals and (a not in checked or parse(checked[a]) < recent)]
    per = tokens_per_product(cfg)
    todo = todo[: budget.left // per]
    if not todo:
        log(f"Deal-Suche Seite {page + 1}: {len(asins)} Deals, nichts Neues zu prüfen")
        return 0
    budget.take(len(todo) * per)
    products = client.products(todo, cfg["preistyp"] == "BUY_BOX")
    _, where = universe(state)
    found = 0
    for p in products:
        if p.get("asin"):
            checked[p["asin"]] = iso(now)
        found += record_product(p, state, cfg, now, where)
    trim_near(state)
    log(f"Deal-Suche Seite {page + 1}: {len(asins)} Deals, {len(products)} genau geprüft, {found} neue Kandidaten")
    return len(products)


def scan_products(state: dict, cfg: dict, client, now: dt.datetime, budget: Budget) -> int:
    order, where = universe(state)
    if not order:
        return 0
    per = tokens_per_product(cfg)
    k = min(len(order), budget.left // per)
    if k <= 0:
        return 0
    cursor = int(state["zaehler"].get("cursor", 0)) % len(order)
    batch = [order[(cursor + i) % len(order)] for i in range(k)]
    budget.take(k * per)
    products = client.products(batch, cfg["preistyp"] == "BUY_BOX")
    state["zaehler"]["cursor"] = (cursor + k) % len(order)
    queue = state["warteschlange"]
    found = 0
    for p in products:
        if p.get("asin") in where:
            found += record_product(p, state, cfg, now, where)
    trim_near(state)
    log(f"{len(products)} von {len(order)} Bestsellern geprüft, {found} neue Kandidaten, {len(queue)} in der Warteschlange")
    return len(products)


def recheck(deals: list[dict], state: dict, cfg: dict, client, now: dt.datetime, budget: Budget) -> None:
    """Prüft Preise nach, die älter als FRESH_MINUTES sind. Ungültige bekommen preis=None."""
    stale = [d for d in deals if now - parse(d["geprueft"]) > dt.timedelta(minutes=FRESH_MINUTES)]
    per = tokens_per_product(cfg)
    stale = stale[: budget.left // per]
    if not stale:
        return
    budget.take(len(stale) * per)
    products = {p.get("asin"): p for p in client.products([d["asin"] for d in stale], cfg["preistyp"] == "BUY_BOX")}
    for d in stale:
        p = products.get(d["asin"])
        price = still_valid(price_series(p, cfg["preistyp"]), d["referenz"], cfg) if p else None
        if price is None:
            d["preis"] = None
        else:
            d.update(preis=price, rabatt=1 - price / d["referenz"], geprueft=iso(now))


def schedule(state: dict, cfg: dict, client, now: dt.datetime, budget: Budget) -> bool:
    """Belegt die nächsten Uhrzeiten mit den besten geprüften Deals."""
    plan, queue = state["plan"], state["warteschlange"]
    changed = False

    # 1. schon eingeplante, noch nicht fällige Deals nachprüfen; abgelaufene geben ihre Uhrzeit frei
    upcoming = [plan["deals"][s["asin"]] for s in plan["slots"] if s["asin"] and parse(s["zeit"]) > now]
    upcoming = [d for d in upcoming if d["status"] == "offen"]
    try:
        recheck(upcoming, state, cfg, client, now, budget)
    except OutOfTokens:
        pass
    for d in upcoming:
        if d["preis"] is None:
            d.update(status="abgelaufen", preis=d.get("preis_eingeplant"))
            state["gepostet"].pop(d["asin"], None)  # wurde nie gepostet: darf später wiederkommen
            for s in plan["slots"]:
                if s["asin"] == d["asin"]:
                    s["asin"] = None
            log(f"  abgelaufen vor dem Posten: {d['asin']}")
        else:
            d["text"] = build_caption(d, cfg)
        changed = True

    # 2. freie Uhrzeiten in den nächsten PLAN_AHEAD_MIN Minuten belegen
    free = [
        s for s in plan["slots"]
        if not s["asin"] and now - dt.timedelta(minutes=LATE_TOLERANCE_MIN) <= parse(s["zeit"]) <= now + dt.timedelta(minutes=PLAN_AHEAD_MIN)
    ]
    if not free or not queue:
        return changed
    today = now.astimezone(BERLIN).date()
    per_cat: dict[str, int] = {}
    for d in plan["deals"].values():
        if d["status"] == "offen":
            per_cat[d["kategorie"]] = per_cat.get(d["kategorie"], 0) + 1
    ranked = sorted(queue.values(), key=lambda d: (-d["rabatt"], d.get("rang") or 10**9))
    ranked = [d for d in ranked if not blocked(d["asin"], d["preis"], state, today, cfg)
              and per_cat.get(d["kategorie"], 0) < cfg["max_posts_pro_kategorie"]]
    shortlist = ranked[: len(free) * 3]
    try:
        recheck(shortlist, state, cfg, client, now, budget)
    except OutOfTokens:
        pass
    for d in shortlist:
        if d["preis"] is None:
            queue.pop(d["asin"], None)
    usable = [d for d in shortlist if d["preis"] is not None and now - parse(d["geprueft"]) <= dt.timedelta(minutes=FRESH_MINUTES + 60)]
    usable.sort(key=lambda d: (-d["rabatt"], d.get("rang") or 10**9))
    for s in free:
        pick = next((d for d in usable if per_cat.get(d["kategorie"], 0) < cfg["max_posts_pro_kategorie"]
                     and (not plan["deals"] or d["kategorie"] != last_category(plan, s))), None)
        pick = pick or next((d for d in usable if per_cat.get(d["kategorie"], 0) < cfg["max_posts_pro_kategorie"]), None)
        if not pick:
            break
        usable.remove(pick)
        queue.pop(pick["asin"], None)
        pick.update(slot=s["zeit"], status="offen", push=False, preis_eingeplant=pick["preis"])
        pick["teilen"] = share_link(pick["titel"], int(pick["rabatt"] * 100), cfg)
        pick["text"] = build_caption(pick, cfg)
        plan["deals"][pick["asin"]] = pick
        s["asin"] = pick["asin"]
        per_cat[pick["kategorie"]] = per_cat.get(pick["kategorie"], 0) + 1
        state["gepostet"][pick["asin"]] = {"datum": today.isoformat(), "preis": pick["preis"], "teilen": pick["teilen"]}
        log(f"  eingeplant {parse(s['zeit']).astimezone(BERLIN):%H:%M}: {pick['titel'][:50]} (−{int(pick['rabatt'] * 100)} %)")
        changed = True
    return changed


def last_category(plan: dict, slot: dict) -> str | None:
    """Kategorie des Deals direkt vor dieser Uhrzeit (damit nicht zweimal dieselbe kommt)."""
    prev = None
    for s in plan["slots"]:
        if s is slot:
            break
        if s["asin"]:
            prev = plan["deals"][s["asin"]]["kategorie"]
    return prev


# =========================================================================== Push (ntfy)

def send_pushes(state: dict, now: dt.datetime, site_url: str, topic: str) -> bool:
    if not topic:
        return False
    import requests

    changed = False
    for s in state["plan"]["slots"]:
        d = state["plan"]["deals"].get(s["asin"]) if s["asin"] else None
        if not d or d["status"] != "offen" or d.get("push"):
            continue
        slot = parse(s["zeit"])
        if slot < now - dt.timedelta(minutes=LATE_TOLERANCE_MIN):
            continue
        msg = {
            "topic": topic,
            "title": f"Deal für {slot.astimezone(BERLIN):%H:%M} Uhr jetzt posten",
            "message": f"{d['titel']} für {euro(d['preis'])} (−{int(d['rabatt'] * 100)} %)",
            "tags": ["shopping_cart"],
        }
        if site_url:
            msg["click"] = f"{site_url.rstrip('/')}/#d-{d['asin']}"
        if (slot - now).total_seconds() > 30:
            msg["delay"] = str(int(slot.timestamp()))
        try:
            requests.post("https://ntfy.sh/", json=msg, timeout=20).raise_for_status()
            d["push"] = True
            changed = True
        except Exception as exc:
            log(f"  Push für {d['asin']} fehlgeschlagen: {exc}")
    return changed


# =========================================================================== Telegram

TG_LEAD_MIN = 20   # so viele Minuten vor der Uhrzeit kommt die Erinnerung
TG_LATE_MIN = 90   # verpasste Uhrzeiten werden bis so lange danach noch gemeldet


def telegram_api(token: str, method: str, payload: dict):
    import requests

    resp = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=30)
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method}: {data.get('description') or resp.status_code}")
    return data.get("result")


def reminder_buttons(d: dict, cfg: dict, site_url: str, status: str = "") -> dict:
    rows = []
    if cfg.get("telegram_kanal") and cfg.get("telegram_freigabe", True):
        if status:
            rows.append([{"text": status, "callback_data": "noop"}])
        else:
            rows.append([
                {"text": "✅ In Telegram posten", "callback_data": f"post:{d['asin']}"},
                {"text": "❌ Nicht posten", "callback_data": f"skip:{d['asin']}"},
            ])
    rows.append([{"text": "📢 WhatsApp-Kanal öffnen", "url": cfg["kanal_link"]}])
    if site_url:
        rows.append([{"text": "🔗 Deal-Seite", "url": f"{site_url.rstrip('/')}/#d-{d['asin']}"}])
    return {"inline_keyboard": rows}


def telegram_updates(state: dict, token: str, cfg: dict, site_url: str) -> bool:
    """Liest neue Nachrichten an den Bot: erste Nachricht = Verbindung, Knöpfe = Freigaben."""
    tg = state["telegram"]
    payload = {"timeout": 0, "limit": 100, "allowed_updates": ["message", "callback_query"]}
    if tg.get("offset"):
        payload["offset"] = tg["offset"]
    updates = telegram_api(token, "getUpdates", payload) or []
    changed = False
    for upd in updates:
        if isinstance(upd.get("update_id"), int):
            tg["offset"] = upd["update_id"] + 1
        changed = True
        chat = ((upd.get("message") or {}).get("chat")) or {}
        if not tg.get("chat_id") and chat.get("type") == "private" and chat.get("id"):
            tg["chat_id"] = chat["id"]
            telegram_api(token, "sendMessage", {
                "chat_id": chat["id"],
                "text": "✅ Verbunden. Ab jetzt bekommst du hier jeden Deal kurz vor seiner Uhrzeit.",
            })
            log("Telegram verbunden")
        cq = upd.get("callback_query")
        if not cq or not tg.get("chat_id") or (cq.get("from") or {}).get("id") != tg["chat_id"]:
            continue
        action, _, asin = (cq.get("data") or "").partition(":")
        d = state["plan"].get("deals", {}).get(asin)
        note, status = "Dieser Deal ist nicht mehr aktuell", ""
        if d and action == "post" and d["status"] == "offen":
            d["tg_kanal"] = "freigegeben"
            note, status = "Freigegeben, wird in wenigen Minuten gepostet", "✅ Freigegeben"
        elif d and action == "skip":
            d["tg_kanal"] = "abgelehnt"
            note, status = "Wird nicht gepostet", "❌ Nicht gepostet"
        elif action == "noop":
            note = ""
        try:
            telegram_api(token, "answerCallbackQuery", {"callback_query_id": cq["id"], "text": note})
        except Exception:
            pass  # Knopf ist zu alt: egal, die Freigabe zählt trotzdem
        if d and status and cq.get("message"):
            try:
                telegram_api(token, "editMessageReplyMarkup", {
                    "chat_id": tg["chat_id"],
                    "message_id": cq["message"]["message_id"],
                    "reply_markup": reminder_buttons(d, cfg, site_url, status),
                })
            except Exception:
                pass
    return changed


def tg_caption(d: dict, cfg: dict) -> str:
    """Post für den Telegram-Kanal (HTML, höchstens 1.024 Zeichen als Bildunterschrift)."""
    esc = lambda t: html.escape(str(t), quote=False)
    pct = int(d["rabatt"] * 100)
    stand = parse(d["geprueft"]).astimezone(BERLIN)
    reaktionen = " · ".join(f"{r['emoji']} {r['text']}" for r in cfg["reaktionen"])
    bullets = list(d.get("bullets") or [])
    title = d["titel"]
    while True:
        lines = [
            "#Anzeige · Amazon-Deal",
            "",
            f"<b>{esc(title)}</b>",
            rank_line(d, html_mode=True),
            "",
            f"Vorher: <s>{euro(d['referenz'])}</s> (Tiefstpreis der letzten 30 Tage)",
            f"Jetzt: <b>{euro(d['preis'])}</b> (−{pct} %)",
        ]
        if bullets:
            lines += [""] + [f"• {esc(b)}" for b in bullets]
        lines += [
            "",
            f'👉 <a href="{esc(affiliate_link(d["asin"], cfg))}">Zum Angebot bei Amazon</a>',
            "",
            reaktionen,
            f"<i>Preis vom {stand:%d.%m.%Y, %H:%M} Uhr, kann sich inzwischen geändert haben.</i>",
        ]
        text = "\n".join(lines)
        if len(text) <= 1024 or (not bullets and len(title) <= 40):
            return text[:1024]
        if bullets:
            bullets.pop()
        else:
            title = shorten(title, max(40, len(title) - 20))


def post_telegram_channel(state: dict, now: dt.datetime, cfg: dict, token: str) -> bool:
    """Postet freigegebene (oder bei telegram_freigabe=false fällige) Deals in den Telegram-Kanal."""
    kanal = (cfg.get("telegram_kanal") or "").strip()
    if not kanal:
        return False
    tg = state["telegram"]
    changed = False
    for d in state["plan"].get("deals", {}).values():
        if d.get("tg_kanal_gepostet") or d.get("tg_kanal") == "abgelehnt":
            continue
        if cfg.get("telegram_freigabe", True):
            due = d.get("tg_kanal") == "freigegeben"
        else:
            slot = parse(d["slot"])
            due = d["status"] == "offen" and now - dt.timedelta(minutes=TG_LATE_MIN) <= slot <= now + dt.timedelta(minutes=5)
        if not due:
            continue
        if d["status"] != "offen":
            d["tg_kanal_gepostet"] = "abgelaufen"
            changed = True
            continue
        caption = tg_caption(d, cfg)
        try:
            if d.get("bild_url", "").startswith("http"):
                try:
                    telegram_api(token, "sendPhoto", {"chat_id": kanal, "photo": d["bild_url"], "caption": caption, "parse_mode": "HTML"})
                except Exception:
                    telegram_api(token, "sendMessage", {"chat_id": kanal, "text": caption, "parse_mode": "HTML"})
            else:
                telegram_api(token, "sendMessage", {"chat_id": kanal, "text": caption, "parse_mode": "HTML"})
            d["tg_kanal_gepostet"] = iso(now)
            changed = True
            log(f"  Telegram-Kanal: {d['titel'][:50]} gepostet")
            if tg.get("chat_id"):
                try:
                    telegram_api(token, "sendMessage", {"chat_id": tg["chat_id"], "text": f"📣 Im Telegram-Kanal gepostet: {d['titel']}"})
                except Exception:
                    pass
        except Exception as exc:
            log(f"  Telegram-Kanal fehlgeschlagen ({d['asin']}): {exc}")
            if "chat not found" in str(exc).lower() or "not enough rights" in str(exc).lower():
                log("  → Ist der Bot Administrator im Kanal und stimmt telegram_kanal in config.json?")
    return changed


def send_telegram(state: dict, now: dt.datetime, cfg: dict, token: str, site_url: str) -> bool:
    """Schickt fällige Deals an dich: Bild mit Preis, darunter der Post zum Kopieren."""
    if not token:
        return False
    try:
        changed = telegram_updates(state, token, cfg, site_url)
    except Exception as exc:
        log(f"Telegram: {exc}")
        return False
    chat = state["telegram"].get("chat_id")
    if not chat:
        log("Telegram: Bitte deinem Bot einmal eine Nachricht schreiben, dann verbinde ich mich.")
        return changed
    esc = lambda t: html.escape(str(t), quote=False)
    plan = state["plan"]

    # Warnung, falls ein schon geschickter Deal vor seiner Uhrzeit abgelaufen ist
    for d in plan.get("deals", {}).values():
        if d["status"] == "abgelaufen" and d.get("tg") and not d.get("tg_warn"):
            try:
                telegram_api(token, "sendMessage", {
                    "chat_id": chat,
                    "text": f"⚠️ Preis wieder gestiegen, bitte <b>nicht</b> posten:\n{esc(d['titel'])}",
                    "parse_mode": "HTML",
                })
                d["tg_warn"] = True
                changed = True
            except Exception as exc:
                log(f"Telegram-Warnung fehlgeschlagen: {exc}")

    for s in plan.get("slots", []):
        d = plan["deals"].get(s["asin"]) if s["asin"] else None
        if not d or d["status"] != "offen" or d.get("tg"):
            continue
        slot = parse(s["zeit"])
        if slot - dt.timedelta(minutes=TG_LEAD_MIN) > now or slot < now - dt.timedelta(minutes=TG_LATE_MIN):
            continue
        local = slot.astimezone(BERLIN)
        pct = int(d["rabatt"] * 100)
        caption = (
            f"<b>Deal für {local:%H:%M} Uhr</b>\n{esc(d['titel'])}\n"
            f"<b>{euro(d['preis'])}</b> statt {euro(d['referenz'])} (−{pct} %)"
        )
        try:
            if d.get("bild_url", "").startswith("http"):
                try:
                    telegram_api(token, "sendPhoto", {"chat_id": chat, "photo": d["bild_url"], "caption": caption, "parse_mode": "HTML"})
                except Exception:
                    telegram_api(token, "sendMessage", {"chat_id": chat, "text": caption, "parse_mode": "HTML"})
            else:
                telegram_api(token, "sendMessage", {"chat_id": chat, "text": caption, "parse_mode": "HTML"})
            telegram_api(token, "sendMessage", {
                "chat_id": chat,
                "text": "Tippe auf den Kasten, dann ist der Post kopiert:\n<pre>" + esc(d["text"]) + "</pre>",
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True},
                "reply_markup": reminder_buttons(d, cfg, site_url),
            })
            d["tg"] = True
            changed = True
            log(f"  Telegram: Deal für {local:%H:%M} verschickt")
        except Exception as exc:
            log(f"  Telegram für {d['asin']} fehlgeschlagen: {exc}")
    changed = post_telegram_channel(state, now, cfg, token) or changed
    return changed


# =========================================================================== Ablauf

def run(cfg: dict, client, now: dt.datetime, site_url: str = "", topic: str = "", download: bool = True,
        tg_token: str = "") -> bool:
    """Ein stündlicher Lauf. Gibt True zurück, wenn sich etwas geändert hat."""
    state = load_state()
    local = now.astimezone(BERLIN)
    today = local.date()
    changed = False

    if state["plan"].get("datum") != today.isoformat():
        state["plan"] = new_plan(today, cfg)
        cutoff = today - dt.timedelta(days=30)
        state["gepostet"] = {k: v for k, v in state["gepostet"].items() if dt.date.fromisoformat(v["datum"]) >= cutoff}
        changed = True
    if state["zaehler"].get("datum") != today.isoformat():
        state["zaehler"].update(datum=today.isoformat(), tokens=0, produkte=0, knapp={})
    old = now - dt.timedelta(hours=24)
    for asin in [a for a, d in state["warteschlange"].items() if parse(d["gefunden"]) < old]:
        del state["warteschlange"][asin]

    day_left = cfg["max_tokens_pro_tag"] - state["zaehler"]["tokens"]
    slots_soon = any(
        not s["asin"] and parse(s["zeit"]) <= now + dt.timedelta(minutes=PLAN_AHEAD_MIN)
        and parse(s["zeit"]) >= now - dt.timedelta(minutes=LATE_TOLERANCE_MIN)
        for s in state["plan"]["slots"]
    ) or any(
        s["asin"] and parse(s["zeit"]) > now for s in state["plan"]["slots"]
    )
    scanning = cfg["pruefen_von_uhr"] <= local.hour <= cfg["pruefen_bis_uhr"]
    if (scanning or slots_soon) and day_left > 0:
        budget = Budget(min(client.status(), day_left))
        log(f"Tokens für diesen Lauf: {budget.left} (heute noch {day_left} von {cfg['max_tokens_pro_tag']})")
        scan_budget = Budget(max(0, budget.left - SCHEDULE_RESERVE))
        try:
            if scanning:
                refresh_lists(state, cfg, client, now, scan_budget)
                deal_share = scan_budget.left * 2 // 3
                deal_budget = Budget(deal_share)
                state["zaehler"]["produkte"] += scan_deals(state, cfg, client, now, deal_budget)
                scan_budget.left -= deal_share - deal_budget.left
                state["zaehler"]["produkte"] += scan_products(state, cfg, client, now, scan_budget)
                changed = True
        except OutOfTokens:
            log("Keepa-Tokens früher aufgebraucht als erwartet")
        rest = Budget(min(SCHEDULE_RESERVE + scan_budget.left, max(0, day_left - client.tokens_used)))
        changed = schedule(state, cfg, client, now, rest) or changed
        state["zaehler"]["tokens"] += client.tokens_used
        log(f"Keepa-Tokens verbraucht: {client.tokens_used}, heute insgesamt {state['zaehler']['tokens']}")
    else:
        changed = schedule(state, cfg, client, now, Budget(0)) or changed

    changed = send_pushes(state, now, site_url, topic) or changed
    changed = send_telegram(state, now, cfg, tg_token, site_url) or changed
    if changed:
        save_state(state)
        render_site(state, cfg, now, download=download)
    return changed


# =========================================================================== Webseite

def download_images(deals: list[dict]) -> None:
    import requests

    img_dir = SITE_DIR / "img"
    img_dir.mkdir(parents=True, exist_ok=True)
    for d in deals:
        d["bild"] = d.get("bild_url")
        url = d.get("bild_url")
        if not url or not url.startswith("http"):
            continue
        target = img_dir / f"{d['asin']}.jpg"
        try:
            if not target.exists():
                r = requests.get(url, timeout=30)
                r.raise_for_status()
                target.write_bytes(r.content)
            d["bild"] = f"img/{d['asin']}.jpg"
        except Exception as exc:
            log(f"  Bild für {d['asin']} nicht geladen: {exc}")


def write_share_pages(history: dict) -> None:
    """Kurze Weiterleitungen site/s/<ASIN> für die Teilen-Links der letzten 30 Tage."""
    for asin, entry in history.items():
        url = entry.get("teilen")
        if not url:
            continue
        safe = html.escape(url)
        page = (
            '<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
            f'<meta http-equiv="refresh" content="0;url={safe}"><title>An Freunde schicken</title></head>'
            f'<body style="font-family:sans-serif;padding:24px"><p><a href="{safe}">In WhatsApp öffnen</a></p>'
            '<p style="font-size:.8rem"><a href="../../impressum/">Impressum &amp; Datenschutz</a></p>'
            f"<script>location.replace({json.dumps(url)})</script></body></html>"
        )
        folder = SITE_DIR / "s" / asin
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "index.html").write_text(page, encoding="utf-8")


def whatsapp_preview(text: str) -> str:
    """Zeigt den Post so formatiert, wie WhatsApp ihn darstellt."""
    out = html.escape(text, quote=False)
    out = re.sub(r"(https?://\S+)", lambda m: f'<span class="lnk">{m.group(1)[:58]}{"…" if len(m.group(1)) > 58 else ""}</span>', out)
    out = re.sub(r"(?<![\w*])\*(\S(?:[^*\n]*\S)?)\*(?![\w*])", r"<b>\1</b>", out)
    out = re.sub(r"(?<![\w~])~(\S(?:[^~\n]*\S)?)~(?![\w~])", r"<s>\1</s>", out)
    out = re.sub(r"(?<![\w_])_(\S(?:[^_\n]*\S)?)_(?![\w_])", r"<i>\1</i>", out)
    return out.replace("\n", "<br>")


def deal_card(d: dict, slot_iso: str, expired: bool) -> str:
    img = html.escape(d.get("bild") or "")
    stand = parse(d["geprueft"]).astimezone(BERLIN)
    return f"""
<article class="card{' expired' if expired else ''}" id="d-{d['asin']}" data-slot="{slot_iso}" data-asin="{d['asin']}">
  <div class="head"><span class="time">{parse(slot_iso).astimezone(BERLIN):%H:%M}</span><span class="state"></span>
    <span class="badge">−{int(d['rabatt'] * 100)} %</span>
    <label class="done"><input type="checkbox"> gepostet</label></div>
  {'<p class="exp">Preis ist wieder gestiegen, diesen Deal nicht posten.</p>' if expired else ''}
  <div class="bubble">
    {f'<img src="{img}" alt="" loading="lazy">' if img else ''}
    <div class="cap">{whatsapp_preview(d['text'])}</div>
  </div>
  <p class="meta">{html.escape(d['kategorie'])} · Preis geprüft {stand:%H:%M} Uhr</p>
  <div class="btns">
    <button class="primary" data-act="share">Bild sichern + Text kopieren</button>
    <button data-act="copy">Text kopieren</button>
    {f'<a class="btn" href="{img}" download="{d["asin"]}.jpg">Bild speichern</a>' if img else ''}
  </div>
</article>"""


def copy_legal_page() -> None:
    """impressum.html aus dem Repository wird unter /impressum/ veröffentlicht."""
    src = ROOT / "impressum.html"
    if src.exists():
        (SITE_DIR / "impressum").mkdir(parents=True, exist_ok=True)
        (SITE_DIR / "impressum" / "index.html").write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def render_site(state: dict, cfg: dict, now: dt.datetime, download: bool = True) -> None:
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    copy_legal_page()
    plan, lists, counter = state["plan"], state["listen"], state["zaehler"]
    deals = plan.get("deals", {})
    write_share_pages(state["gepostet"])
    if download:
        download_images(list(deals.values()))
    else:
        for d in deals.values():
            d["bild"] = d.get("bild_url")

    blocks, payload = [], {}
    assigned = set()
    for s in plan.get("slots", []):
        t = parse(s["zeit"]).astimezone(BERLIN)
        if s["asin"]:
            d = deals[s["asin"]]
            assigned.add(d["asin"])
            blocks.append(deal_card(d, s["zeit"], False))
            payload[d["asin"]] = {"text": d["text"], "img": d.get("bild")}
        elif t > now:
            blocks.append(f'<div class="slot" data-slot="{s["zeit"]}"><b>{t:%H:%M}</b> wird kurz vorher belegt</div>')
        else:
            blocks.append(f'<div class="slot past"><b>{t:%H:%M}</b> kein passender Deal</div>')
    expired = [d for d in deals.values() if d["status"] == "abgelaufen" and d["asin"] not in assigned]
    if expired:
        blocks.append("<h2>Abgelaufen</h2>")
        for d in expired:
            blocks.append(deal_card(d, d["slot"], True))
            payload[d["asin"]] = {"text": d["text"], "img": d.get("bild")}

    near = sorted((counter.get("knapp") or {}).items(), key=lambda kv: -kv[1]["rabatt"])[:10]
    if near:
        rows = []
        for asin, n in near:
            rows.append(
                f'<li><a href="{html.escape(affiliate_link(asin, cfg))}">{html.escape(n["titel"])}</a><br>'
                f'<span>−{int(n["rabatt"] * 100)} % · {euro(n["preis"])} statt {euro(n["referenz"])} (30-Tage-Tiefstpreis) · '
                f'{html.escape(n["kategorie"])}{(" Nr. " + str(n["rang"])) if n.get("rang") else ""} · {html.escape(n["grund"])}</span></li>'
            )
        blocks.append("<h2>Knapp verpasst heute</h2><p class='hint'>Die stärksten Preise unter dem 30-Tage-Tiefstpreis, "
                      "die eine Regel nicht geschafft haben. Hilft beim Einstellen der Rabatt-Schwellen.</p>"
                      f"<ul class='near'>{''.join(rows)}</ul>")

    warn = ""
    if lists.get("fehlend"):
        warn += "<p class='warn'>Diese Kategorien aus config.json gibt es so nicht: " + html.escape(", ".join(lists["fehlend"])) + ". Die richtigen Namen stehen ganz unten.</p>"
    if "DEINE" in cfg["partner_id"].upper() or "DEIN-KANAL" in cfg["kanal_link"].upper():
        warn += "<p class='warn'>Partner-ID oder Kanal-Link in config.json sind noch Platzhalter.</p>"
    if state.get("demo"):
        warn += "<p class='warn'>DEMO mit erfundenen Beispieldaten, keine echten Angebote.</p>"

    order, _ = universe(state)
    planned = sum(1 for d in deals.values() if d["status"] == "offen")
    stufen = " · ".join(
        f"über {s['angebotspreis_ueber_euro']} €: mehr als {s['min_rabatt_prozent']} %" if s["angebotspreis_ueber_euro"] else f"sonst mehr als {s['min_rabatt_prozent']} %"
        for s in cfg["rabatt_stufen"]
    )
    stats = (
        f"{tausend(counter.get('produkte', 0))} Produktprüfungen heute · {tausend(len(order))} Bestseller aus "
        f"{len(lists.get('kategorien', []))} Kategorien · {len(state['warteschlange'])} in der Warteschlange · "
        f"Keepa {tausend(counter.get('tokens', 0))} von {tausend(cfg['max_tokens_pro_tag'])} Tokens"
    )
    cats_used = ", ".join(n for _, n in lists.get("kategorien", []))
    all_names = ", ".join(lists.get("alle_namen", []))
    day = dt.date.fromisoformat(plan["datum"]) if plan.get("datum") else now.astimezone(BERLIN).date()

    page = PAGE_TEMPLATE.format(
        title=f"Deals vom {day:%d.%m.%Y}",
        h1=f"{planned} Deal{'' if planned == 1 else 's'} eingeplant",
        sub=html.escape(f"{day:%d.%m.%Y} · Stand {now.astimezone(BERLIN):%H:%M} Uhr · Rabatt zum 30-Tage-Tiefstpreis: {stufen}"),
        stats=html.escape(stats),
        warn=warn,
        blocks="".join(blocks),
        cats=(f"<p>Geprüfte Kategorien: {html.escape(cats_used)}</p>" if cats_used else "")
        + (f"<p>Alle Kategorienamen für config.json: {html.escape(all_names)}</p>" if all_names else ""),
        deals_json=json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"),
        day=plan.get("datum") or "",
    )
    (SITE_DIR / "index.html").write_text(page, encoding="utf-8")
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{title}</title>
<style>
:root {{ --g:#1f8a5b; --ink:#1d2320; --mut:#66706b; --bg:#f3f1ec; --line:#e2ded6; --wa:#efeae2; }}
* {{ box-sizing:border-box }}
body {{ margin:0; font:16px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color:var(--ink); background:var(--bg); }}
header, main, footer {{ max-width:560px; margin:0 auto; }}
header {{ padding:22px 16px 6px; }}
h1 {{ font-size:1.5rem; margin:0 0 4px; letter-spacing:-.01em }}
h2 {{ font-size:1rem; margin:26px 4px 4px; color:var(--mut) }}
.sub {{ color:var(--mut); font-size:.86rem; margin:0 }}
.stats {{ color:var(--mut); font-size:.8rem; margin:6px 0 0 }}
details {{ margin:12px 0 0; background:#fff; border:1px solid var(--line); border-radius:12px; padding:10px 14px; font-size:.92rem }}
summary {{ cursor:pointer; font-weight:600 }}
main {{ padding:4px 12px 40px }}
.card {{ background:var(--wa); border-radius:16px; padding:12px; margin:14px 0; scroll-margin-top:12px; border:2px solid transparent }}
.card.now {{ border-color:var(--g); box-shadow:0 4px 18px rgba(31,138,91,.18) }}
.card.posted, .card.expired {{ opacity:.45 }}
.slot {{ margin:10px 4px; padding:10px 12px; border:1px dashed #cfc9bd; border-radius:12px; color:var(--mut); font-size:.88rem }}
.slot b {{ color:var(--ink); margin-right:6px; font-variant-numeric:tabular-nums }}
.slot.past {{ opacity:.6 }}
.head {{ display:flex; align-items:center; gap:8px; margin-bottom:8px; font-size:.88rem; color:var(--mut) }}
.time {{ font-weight:700; color:var(--ink); font-variant-numeric:tabular-nums; font-size:1rem }}
.state {{ flex:1 }}
.card.now .state {{ color:var(--g); font-weight:700 }}
.badge {{ background:var(--g); color:#fff; font-weight:700; border-radius:999px; padding:2px 9px; font-size:.85rem }}
.done {{ display:flex; gap:5px; align-items:center; white-space:nowrap; cursor:pointer }}
.exp {{ margin:0 0 8px; color:#9a3b2d; font-weight:600; font-size:.9rem }}
.bubble {{ background:#fff; border-radius:10px; padding:5px; box-shadow:0 1px .5px rgba(0,0,0,.13); max-width:420px }}
.bubble img {{ width:100%; aspect-ratio:1; object-fit:contain; background:#fff; border-radius:7px; display:block }}
.cap {{ padding:7px 6px 4px; font-size:.93rem; overflow-wrap:anywhere }}
.lnk {{ color:#027eb5 }}
.meta {{ margin:8px 2px 0; color:var(--mut); font-size:.8rem }}
.btns {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:10px }}
button, .btn {{ font:inherit; font-size:.92rem; border:1px solid var(--line); background:#fff; color:var(--ink); padding:10px 14px; border-radius:10px; cursor:pointer; text-decoration:none; min-height:44px; display:inline-flex; align-items:center }}
button.primary {{ background:var(--g); border-color:var(--g); color:#fff; font-weight:600; flex:1 1 100%; justify-content:center }}
.warn {{ background:#fff4d6; border:1px solid #f0d58a; border-radius:10px; padding:8px 12px; font-size:.9rem }}
footer {{ padding:0 16px 40px; color:var(--mut); font-size:.8rem }}
.hint {{ margin:0 4px 8px; color:var(--mut); font-size:.85rem }}
.near {{ list-style:none; margin:0; padding:0 }}
.near li {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:10px 12px; margin:8px 0; font-size:.9rem }}
.near li span {{ color:var(--mut); font-size:.82rem }}
.near a {{ color:var(--ink); font-weight:600; text-decoration:none }}
#toast {{ position:fixed; left:50%; bottom:22px; transform:translateX(-50%); background:#1d2320; color:#fff; padding:10px 16px; border-radius:10px; font-size:.9rem; opacity:0; transition:opacity .2s; pointer-events:none; max-width:90vw; text-align:center }}
#toast.on {{ opacity:1 }}
</style></head>
<body>
<header>
  <h1>{h1}</h1>
  <p class="sub">{sub}</p>
  <p class="stats">{stats}</p>
  {warn}
  <details><summary>So postest du</summary>
    <p>Zu jeder Uhrzeit kommt eine Push-Nachricht. Antippen öffnet genau diesen Deal.</p>
    <p><b>1.</b> „Bild sichern + Text kopieren“ antippen und im Menü „Bild sichern“ wählen.</p>
    <p><b>2.</b> WhatsApp Business öffnen › Aktuelles › deinen Kanal.</p>
    <p><b>3.</b> Unten auf „+“ › Fotos &amp; Videos › das Bild wählen.</p>
    <p><b>4.</b> Ins Textfeld lange tippen › „Einsetzen“ › senden.</p>
    <p>Spätere Uhrzeiten werden erst kurz vorher belegt, damit immer der beste und aktuell geprüfte Deal kommt. Mit „gepostet“ hakst du Erledigtes ab.</p>
  </details>
</header>
<main>
{blocks}
</main>
<footer>
  <p><a href="impressum/">Impressum &amp; Datenschutz</a></p>
  <p>In die Kanalbeschreibung gehört: „Als Amazon-Partner verdiene ich an qualifizierten Verkäufen.“</p>
  {cats}
</footer>
<div id="toast"></div>
<script>
const DEALS = {deals_json};
const DAY = "{day}";
const files = {{}};
const toastEl = document.getElementById('toast');
function toast(msg) {{ toastEl.textContent = msg; toastEl.classList.add('on'); clearTimeout(toast.t); toast.t = setTimeout(() => toastEl.classList.remove('on'), 2600); }}
function store(k, v) {{ try {{ if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); }} catch (e) {{ return null; }} }}
Object.entries(DEALS).forEach(([asin, d]) => {{
  if (!d.img) return;
  fetch(d.img).then(r => r.ok ? r.blob() : null).then(b => {{
    if (b) files[asin] = new File([b], asin + '.jpg', {{ type: b.type || 'image/jpeg' }});
  }}).catch(() => {{}});
}});
function fallbackCopy(t, done) {{
  const ta = document.createElement('textarea'); ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  try {{ document.execCommand('copy'); done(); }} catch (e) {{ toast('Kopieren nicht möglich'); }}
  ta.remove();
}}
function copyText(asin, quiet) {{
  const t = DEALS[asin].text, done = () => quiet || toast('Text kopiert');
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(t).then(done, () => fallbackCopy(t, done));
  fallbackCopy(t, done);
}}
function shareDeal(asin) {{
  const d = DEALS[asin], f = files[asin];
  copyText(asin, true);  // zuerst kopieren, solange der Tipp noch „frisch“ ist
  if (f && navigator.canShare && navigator.canShare({{ files: [f] }})) {{
    toast('Text kopiert. Jetzt „Bild sichern“ antippen');
    navigator.share({{ files: [f] }}).catch(e => {{ if (e.name !== 'AbortError') toast('Abgebrochen. Nutze „Bild speichern“'); }});
    return;
  }}
  toast('Text kopiert. Bild über „Bild speichern“ sichern');
  if (d.img) window.open(d.img, '_blank');
}}
document.addEventListener('click', e => {{
  const b = e.target.closest('button[data-act]'); if (!b) return;
  const asin = b.closest('.card').dataset.asin;
  if (b.dataset.act === 'share') shareDeal(asin); else copyText(asin);
}});
const cards = [...document.querySelectorAll('.card')];
function mark() {{
  const now = Date.now();
  let current = null;
  cards.forEach(c => {{
    const t = Date.parse(c.dataset.slot), st = c.querySelector('.state');
    c.classList.remove('now');
    if (c.classList.contains('expired')) st.textContent = 'abgelaufen';
    else if (c.classList.contains('posted')) st.textContent = 'erledigt';
    else if (t <= now) {{ st.textContent = current === null ? 'jetzt posten' : 'fällig'; if (current === null) current = c; }}
    else st.textContent = 'später';
  }});
  if (current) current.classList.add('now');
  return current;
}}
cards.forEach(c => {{
  const cb = c.querySelector('.done input'), key = 'posted-' + DAY + '-' + c.dataset.asin;
  cb.checked = store(key) === '1';
  c.classList.toggle('posted', cb.checked);
  cb.addEventListener('change', () => {{ store(key, cb.checked ? '1' : '0'); c.classList.toggle('posted', cb.checked); mark(); }});
}});
const first = mark();
setInterval(mark, 60000);
if (!location.hash && first) first.scrollIntoView({{ block: 'start' }});
</script>
</body></html>"""


# =========================================================================== Start

def main() -> None:
    global STATE_DIR, SITE_DIR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--demo", action="store_true", help="Vorschau mit Beispieldaten erzeugen")
    args = ap.parse_args()
    cfg = load_config()
    now = dt.datetime.now(dt.timezone.utc)

    if args.demo:
        import shutil
        import tempfile

        from demo_data import FakeKeepa, write_placeholder_images

        STATE_DIR = Path(tempfile.mkdtemp())
        SITE_DIR = ROOT / "demo_site"
        shutil.rmtree(SITE_DIR, ignore_errors=True)
        cfg["_site_url"] = "https://dein-name.github.io/amazon-deals"
        day = now.astimezone(BERLIN).date()
        client = FakeKeepa(day)
        hour = 5
        t = dt.datetime.combine(day, dt.time(hour, 7), BERLIN)
        while t <= now:  # simuliert alle stündlichen Läufe seit 5 Uhr
            client.set_time(t)
            run(cfg, client, t, download=False)
            t += dt.timedelta(hours=1)
        state = load_state()
        state["demo"] = True
        write_placeholder_images(state, client, SITE_DIR)
        render_site(state, cfg, now, download=False)
        log(f"Demo-Seite: {SITE_DIR / 'index.html'}")
        return

    key = os.environ.get("KEEPA_API_KEY", "").strip()
    if not key:
        raise SystemExit("KEEPA_API_KEY fehlt (GitHub: Settings › Secrets and variables › Actions).")
    if "DEINE" in cfg["partner_id"].upper():
        raise SystemExit('Bitte trag deine Partner-ID in config.json bei "partner_id" ein.')
    cfg["_site_url"] = os.environ.get("SITE_URL", "").strip()
    changed = run(
        cfg, KeepaClient(key), now,
        site_url=cfg["_site_url"],
        topic=os.environ.get("NTFY_TOPIC", "").strip(),
        tg_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
    )
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")


if __name__ == "__main__":
    main()
