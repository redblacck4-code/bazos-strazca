"""Heureka – ceny NOVÝCH kusov v obchodoch (raz denne, o polnoci).

BEŽÍ NA TELEFÓNE (Termux, spolu s Bazoš strážcom) – Heureka blokuje servery GitHubu (HTTP 403).
Telefón výsledok nahrá do repozitára bazos-strazca (heureka.json) a štatistický bot na GitHube
si ho odtiaľ prečíta do nedeľného prehľadu a pre stránku Flip ceny.
  ručne:  python heureka.py

Keď obchody zlacnia, bazárové ceny idú o pár dní / týždňov za nimi. Tento modul:
  - každý deň zistí najnižšiu cenu nového kusu na heureka.sk pre sledované modely,
  - uloží ju do data/heureka.json (história po dňoch),
  - pri poklese o HEUREKA_DROP % a viac pošle hneď upozornenie do Telegramu,
  - do nedeľného prehľadu dodá časť „Heureka – nové kusy“.
Ak sa niektorý model nenájde, uloží stránku do data/heureka_debug/ (na opravu parsera).
"""
import json, os, random, re, statistics, sys, time
from pathlib import Path
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

FILE = Path(os.getenv("HEUREKA_FILE") or Path(__file__).with_name("heureka_data.json"))   # lokálne (iné meno ako na GitHube, aby git pull nekolidoval)
DEBUG = FILE.with_name("heureka_debug")
URL = "https://raw.githubusercontent.com/redblacck4-code/bazos-strazca/main/heureka.json"
SOLD_URL = "https://raw.githubusercontent.com/redblacck4-code/bazos-statistiky/main/data/predajne_ceny.json"
MAX_DROP_PCT = 35       # väčší pokles berieme ako chybu parsera
DROP_PCT = 5            # upozornenie, keď cena klesne aspoň o toľko % oproti priemeru posledných 7 dní
KEEP_DAYS = 400
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36",
      "Accept": "text/html,application/xhtml+xml", "Accept-Language": "sk-SK,sk;q=0.9"}

# (názov modelu, hľadaný výraz, regex ktorý MUSÍ byť v názve produktu, sledovať každú kapacitu zvlášť?)
# Pri kapacitách vznikne kľúč „názov + kapacita“ (napr. „iPhone 15 Pro 256 GB“, „Galaxy S26 Ultra 512 GB“).
def _iph(model, rx):
    return (f"iPhone {model}", f"apple iphone {model.lower()}", rx, True)

MODELS = [
    _iph("18 Pro Max", r"iphone\s*18\s*pro\s*max"), _iph("18 Pro", r"iphone\s*18\s*pro(?!\s*max)"),
    _iph("17 Pro Max", r"iphone\s*17\s*pro\s*max"), _iph("17 Pro", r"iphone\s*17\s*pro(?!\s*max)"),
    _iph("17", r"iphone\s*17(?!\s*(pro|e\b|air))"), _iph("Air", r"iphone\s*air"),
    _iph("16 Pro Max", r"iphone\s*16\s*pro\s*max"), _iph("16 Pro", r"iphone\s*16\s*pro(?!\s*max)"),
    _iph("16", r"iphone\s*16(?!\s*(pro|plus|e\b))"), _iph("16e", r"iphone\s*16\s*e\b"),
    _iph("15 Pro Max", r"iphone\s*15\s*pro\s*max"), _iph("15 Pro", r"iphone\s*15\s*pro(?!\s*max)"),
    _iph("15", r"iphone\s*15(?!\s*(pro|plus))"), _iph("14", r"iphone\s*14(?!\s*(pro|plus))"),
    _iph("13", r"iphone\s*13(?!\s*(pro|mini))"),
    ("Galaxy S26 Ultra", "samsung galaxy s26 ultra", r"s26\s*ultra", True),
    ("Galaxy S26", "samsung galaxy s26", r"s26(?!\s*(ultra|\+|plus|fe|edge))", True),
    ("Galaxy S26 FE", "samsung galaxy s26 fe", r"s26\s*fe", True),
    ("Galaxy S25 Ultra", "samsung galaxy s25 ultra", r"s25\s*ultra", True),
    ("Galaxy S25", "samsung galaxy s25", r"s25(?!\s*(ultra|\+|plus|fe|edge))", True),
    ("Galaxy S25 FE", "samsung galaxy s25 fe", r"s25\s*fe", True),
    ("Galaxy Z Fold 7", "samsung galaxy z fold7", r"fold\s*7", True),
    ("Galaxy Z Flip 7", "samsung galaxy z flip7", r"flip\s*7(?!\s*fe)", True),
    ("PS5 Slim s mechanikou", "playstation 5 slim", r"^(?!.*digital)(?=.*slim).*(playstation\s*5|ps5)", False),
    ("PS5 Slim Digital", "playstation 5 slim digital", r"(playstation\s*5|ps5).*digital", False),
    ("PS5 Pro", "playstation 5 pro", r"^(?!.*portal)(playstation\s*5|ps5)\s*pro", False),
    ("Xbox Series X", "xbox series x", r"series\s*x", False),
    ("Nintendo Switch 2", "nintendo switch 2", r"switch\s*2", False),
    ("MacBook Air M4", "macbook air m4", r"^(?!.*(cto|24\s?gb|32\s?gb|512\s?gb|1\s?tb|2\s?tb|15\")).*air.*\bm4\b", False),
    ("MacBook Air M5", "macbook air m5", r"^(?!.*(cto|24\s?gb|32\s?gb|512\s?gb|1\s?tb|2\s?tb|15\")).*air.*\bm5\b", False),
    ("MacBook Pro 14 M5", "macbook pro 14 m5", r"pro.*\bm5\b(?!\s*(pro|max))", False),
    ("Apple Watch Series 11", "apple watch series 11", r"series\s*11", False),
    ("Apple Watch Ultra 3", "apple watch ultra 3", r"ultra\s*3", False),
    ("Apple Watch SE", "apple watch se 3", r"watch\s*se", False),
    ("Garmin Fenix 8", "garmin fenix 8", r"fenix\s*8(?!\s*pro)", False),
]
_STO = re.compile(r"(\d+)\s?(gb|tb)\b", re.I)


def storage(name):
    """Kapacita úložiska z názvu („12GB/256GB“ → „256 GB“, „1TB“ → „1 TB“); RAM ignoruje."""
    best = 0
    for n, u in _STO.findall(name):
        v = int(n) * (1024 if u.lower() == "tb" else 1)
        if v in (64, 128, 256, 512, 1024, 2048):
            best = max(best, v)
    return (f"{best // 1024} TB" if best >= 1024 else f"{best} GB") if best else None


# doplnky, repasy a použité kusy nechceme – zaujíma nás cena nového kusu
BAD = re.compile(r"kryt|obal|puzdr|púzdr|sklo|fóli|foli|ochran|nabíj|nabij|kábel|kabel|držiak|"
                 r"joy-?con|portal|case|cover|adapt|stojan|repas|renew|refurb|použit|pouzit|rozbal|bazar|second|"
                 r"ovládač|ovladac|controller|dualsense|hra |game|náhrad|nahrad|display|displej|batéri|bateri", re.I)
BRAND = re.compile(r"\b(apple|samsung|sony|playstation|nintendo|microsoft|xbox|garmin)\b", re.I)
PRICE = re.compile(r"(?:od\s*)?(\d{1,3}(?:[   .]\d{3})*|\d+)(?:,(\d{2}))?\s*(?:€|eur)", re.I)


def _price(txt):
    m = PRICE.search(txt or "")
    if not m:
        return None
    return float(re.sub(r"[   .]", "", m.group(1)) + (("." + m.group(2)) if m.group(2) else ""))


BAD_CAT = re.compile(r"hry|príslušen|prislusen|obal|kryt|gamepad|dokovac|remien|náhradn|nahradn|nabíja|nabija|"
                     r"fóli|foli|sklá|skla|kábl|kabl|držiak|drziak|stojan", re.I)
ECOM = re.compile(r'name="gtm_additional_data:ecommerce"[^>]*content="([^"]*)"')


def parse(html, rx):
    """Najnižšia cena produktu, ktorého názov sedí s rx.
    1) dáta, ktoré Heureka dáva do stránky (gtm ecommerce: názov, kategória, cena od–do),
    2) záloha: JSON-LD a karty produktov."""
    title_rx = re.compile(rx, re.I)
    found = []
    m = ECOM.search(html)
    if m:
        import html as _h
        try:
            items = json.loads(_h.unescape(m.group(1))).get("items", [])
        except Exception:
            items = []
        for it in items:
            name, p = it.get("item_name") or "", it.get("item_price_min")
            if it.get("item_class") != "product" or not p or not title_rx.search(name) or BAD.search(name) \
                    or BAD_CAT.search(it.get("item_category") or ""):
                continue
            found.append((float(p), name))
        if found:
            return found                              # inak skús zálohu (niektoré modely Heureka ukazuje len ako ponuky obchodov)
    soup = BeautifulSoup(html, "html.parser")
    # 1) štruktúrované dáta (ak ich stránka má)
    for s in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        items = data if isinstance(data, list) else data.get("itemListElement") or [data]
        for it in items:
            it = it.get("item", it) if isinstance(it, dict) else {}
            name = it.get("name", "") if isinstance(it, dict) else ""
            off = it.get("offers", {}) if isinstance(it, dict) else {}
            p = off.get("lowPrice") or off.get("price") if isinstance(off, dict) else None
            if name and p and title_rx.search(name) and not BAD.search(name):
                found.append((float(p), name))
    # 2) karty produktov: odkaz s názvom + najbližšia cena v jeho bloku
    if not found:
        for a in soup.find_all("a"):
            name = " ".join(a.get_text(" ").split())
            if len(name) < 8 or len(name) > 160 or not title_rx.search(name) or BAD.search(name) \
                    or not BRAND.search(name):                # „macbook air m4“ = odkaz na hľadanie, nie produkt
                continue
            box = a
            for _ in range(6):                       # stúpaj vyššie, kým blok neobsahuje cenu
                box = box.parent
                if box is None:
                    break
                p = _price(box.get_text(" "))
                if p:
                    found.append((p, name))
                    break
    return found


def fetch(session, q):
    url = f"https://www.heureka.sk/?h%5Bfraze%5D={quote_plus(q)}"
    for attempt in range(3):
        r = session.get(url, headers=UA, timeout=30, allow_redirects=True)
        if r.status_code < 500:
            break
        time.sleep(10 * (attempt + 1))                # 5xx = chvíľková chyba Heureky, skús znova
    return r.status_code, r.text, r.url


def _load():
    """Lokálny súbor (telefón), inak z GitHubu (štatistický bot)."""
    if FILE.exists():
        return json.loads(FILE.read_text(encoding="utf-8"))
    try:
        r = requests.get(URL, timeout=20)
        return r.json() if r.status_code == 200 else {}
    except Exception:
        return {}


def survey(sold_prices=None, telegram=None, esc=lambda s: s):
    """Denný prieskum. sold_prices = {kľúč: bazárová predajná cena} na kontrolu nezmyslov."""
    if os.getenv("GITHUB_ACTIONS"):
        print("Heureka blokuje servery GitHubu – prieskum robí telefón (python heureka.py).")
        return []
    sold_prices = sold_prices or {}
    db = json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else {}
    if db.get("v") != 3:                              # staré dáta (iný formát kľúčov) zahodiť
        db = {"v": 3, "dni": {}, "alert": {}}
    today = time.strftime("%Y-%m-%d")
    res, log, s = {}, [], requests.Session()
    for base, q, rx, bycap in MODELS:
        key = base
        time.sleep(3 + 3 * random.random())
        try:
            code, html, final = fetch(s, q)
        except requests.RequestException as e:
            log.append(f"{key}: chyba {e.__class__.__name__}")
            continue
        if code != 200:
            log.append(f"{key}: HTTP {code}")
            if code in (403, 429):
                break                                 # Heureka nás blokuje – skúsime zajtra
            continue
        found = parse(html, rx)
        if not found and bycap:                       # niektoré modely Heureka nájde len s kapacitou v hľadaní
            time.sleep(3)
            code2, html2, _ = fetch(s, q + " 256gb")
            if code2 == 200:
                found = parse(html2, rx)
        groups = {}
        for p, n in found:
            k = f"{base} {storage(n)}" if bycap and storage(n) else (None if bycap else base)
            if k and p >= max(50, 0.5 * sold_prices.get(k, 0)):   # nový nebýva lacnejší ako pol bazárovej ceny
                groups.setdefault(k, []).append((p, n))
        if not groups:
            DEBUG.mkdir(parents=True, exist_ok=True)
            (DEBUG / (re.sub(r"\W+", "_", key) + ".html")).write_text(html[:400000], encoding="utf-8")
            log.append(f"{key}: nenašlo sa ({final[:80]})")
            continue
        for k in sorted(groups, key=lambda k: (len(k), k)):
            p, name = min(groups[k])
            res[k] = round(p)
            log.append(f"{k}: {round(p)} € – {name[:60]}")
    print("\n".join(log))
    if not res:
        return log
    db["dni"][today] = res
    db["dni"] = dict(sorted(db["dni"].items())[-KEEP_DAYS:])
    FILE.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return log


def check_alerts(telegram, state_path, sold_prices=None, esc=lambda s: s):
    """Volá štatistický bot (GitHub) pri každom behu: ak telefón nahral nový deň a niektorý model
    v obchodoch zlacnel o DROP_PCT % a viac oproti priemeru predošlých 7 dní, pošle správu (raz za deň)."""
    db = _load()
    days = sorted(db.get("dni", {}))
    if len(days) < 4:
        return
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
    if state.get("day") == days[-1]:
        return                                        # tento deň už skontrolovaný
    today, yday, past = db["dni"][days[-1]], db["dni"][days[-2]], days[-9:-2]
    alerts = []
    for key, p in today.items():
        if key not in yday:
            continue
        p = max(p, yday[key])             # zlacnenie musí platiť 2 dni po sebe (jeden chybný deň = žiadny poplach)
        prev = [db["dni"][d][key] for d in past if key in db["dni"][d]]
        if len(prev) < 2:
            continue
        ref = statistics.median(prev)
        ch = (p - ref) / ref * 100
        if -MAX_DROP_PCT < ch <= -DROP_PCT:   # viac ako −35 % = skoro isto iný produkt (repas, bazár), nie zlacnenie
            bz = f" · bazár ~{sold_prices[key]} €" if sold_prices and key in sold_prices else ""
            alerts.append(f"• <b>{esc(key)}</b> nový: {round(ref)} → <b>{p} €</b> ({ch:+.0f} %){bz}")
    if alerts:
        telegram("📉 <b>Heureka – zlacnenie v obchodoch</b>\n" + "\n".join(alerts)
                 + "\n<i>Bazárové ceny týchto modelov pravdepodobne pôjdu dole – pri nákupe rátaj s rezervou.</i>")
    state_path.write_text(json.dumps({"day": days[-1]}), encoding="utf-8")


def weekly_lines(sold_prices=None, esc=lambda s: s):
    """Riadky do nedeľného prehľadu: cena nového kusu, zmena za 7 dní, koľko stojí bazár."""
    db = _load()
    days = sorted(db.get("dni", {}))
    if not days:
        return []
    def med3(ds):                                     # medián 3 dní – jednodňový výkyv (vypredaná akcia, iný produkt) neskreslí
        keys = {k for d in ds for k in db["dni"][d]}
        out = {}
        for k in keys:
            v = sorted(db["dni"][d][k] for d in ds if k in db["dni"][d])
            out[k] = v[len(v) // 2]
        return out
    i = max(0, len(days) - 8)
    now, old = med3(days[-3:]), (med3(days[max(0, i - 1):i + 2]) if len(days) >= 8 else {})
    out = ["", "🛒 <b>Heureka – nové kusy</b> (cena v obchodoch, medián 3 dní · zmena za týždeň · bazár)"]
    order = {m[0]: i for i, m in enumerate(MODELS)}
    keys = sorted(now, key=lambda k: (min((i for b, i in order.items() if k.startswith(b)), default=99),
                                      int(re.sub(r"\D", "", storage(k) or "0") or 0) * (1024 if "TB" in k else 1)))
    for key in keys:
        p, o = now[key], old.get(key)
        bz0 = sold_prices.get(key) if sold_prices else None
        if not bz0 and not (o and abs(p - o) / o >= 0.03):
            continue                                  # skrátene: len modely s bazárovou cenou alebo zmenou ceny
        ch = f" {'🔻' if (p - o) / o <= -0.03 else '🔺' if (p - o) / o >= 0.03 else '='}{(p - o) / o * 100:+.0f} %" if o else ""
        bz = sold_prices.get(key) if sold_prices else None
        bzt = f" · bazár ~{bz} € ({bz / p * 100:.0f} % novej)" if bz else ""
        out.append(f"• {esc(key)}: {p} €{ch}{bzt}")
    return out if len(out) > 2 else []


def web(days=120):
    """História pre stránku Flip ceny: {kľúč: [[dátum, cena], ...]}."""
    d = _load().get("dni", {})
    out = {}
    for day in sorted(d)[-days:]:
        for k, p in d[day].items():
            out.setdefault(k, []).append([day, p])
    return out


# ---------------------------------------------------------------- spustenie na telefóne
def _load_env():
    """Tokeny zo štartovacieho skriptu Bazoš strážcu (TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, GH_TOKEN)."""
    try:
        for ln in open(os.path.expanduser("~/.termux/boot/strazca.sh"), encoding="utf-8"):
            m = re.match(r"\s*export\s+([A-Z_]+)=(.*)$", ln.strip())
            if m and not os.getenv(m.group(1)):
                os.environ[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass


def _telegram(text):
    tok = (os.getenv("TELEGRAM_TOKEN") or "").strip("'\" ")
    chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip("'\" ")
    if tok and chat:
        requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                      data={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=20)
    else:
        print(text)


def _push():
    """Nahrá heureka.json do repozitára bazos-strazca (rovnaký GH_TOKEN ako prieskum cien)."""
    import base64
    token = (os.getenv("GH_TOKEN") or "").strip("'\" ")
    if not token or not FILE.exists():
        return "GH_TOKEN nie je nastavený – neuložené na GitHub"
    url = "https://api.github.com/repos/redblacck4-code/bazos-strazca/contents/heureka.json"
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        r = requests.get(url, headers=h, timeout=20)
        body = {"message": f"heureka {time.strftime('%d.%m.%Y')}",
                "content": base64.b64encode(FILE.read_bytes()).decode()}
        if r.status_code == 200:
            body["sha"] = r.json().get("sha")
        r = requests.put(url, headers=h, json=body, timeout=30)
        return "nahrané na GitHub ✅" if r.status_code in (200, 201) else f"GitHub chyba {r.status_code}"
    except requests.RequestException as e:
        return f"GitHub chyba: {e.__class__.__name__}"


def _dump():
    """Na opravu parsera: stiahne pár stránok Heureky a nahrá ich na GitHub do debug/."""
    import base64
    token = (os.getenv("GH_TOKEN") or "").strip("'\" ")
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    s = requests.Session()
    for q in ("apple iphone 15 pro 128gb", "playstation 5 pro", "apple watch series 11", "samsung galaxy s26 ultra"):
        code, html, final = fetch(s, q)
        name = re.sub(r"\W+", "_", q) + ".html"
        url = f"https://api.github.com/repos/redblacck4-code/bazos-strazca/contents/debug/{name}"
        r = requests.get(url, headers=h, timeout=20)
        body = {"message": "heureka debug", "content": base64.b64encode(html.encode()[:900000]).decode()}
        if r.status_code == 200:
            body["sha"] = r.json().get("sha")
        r = requests.put(url, headers=h, json=body, timeout=60)
        print(q, code, len(html), "→ GitHub", r.status_code)
        time.sleep(4)


if __name__ == "__main__":
    _load_env()
    if "--dump" in sys.argv:
        _dump()
        sys.exit()
    try:
        sold = {k: x["cena"] for k, x in requests.get(SOLD_URL, timeout=20).json().get("ceny", {}).items() if "cena" in x}
    except Exception:
        sold = {}
    survey(sold)
    print("\n" + _push())
