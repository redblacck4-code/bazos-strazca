"""Prieskum cien na Bazoši: python ceny.py
Pre každý model zistí REÁLNU trhovú cenu (15. percentil inzerovaných cien funkčných kusov – drahšie
inzeráty sa predávajú dlho alebo vôbec) a uloží ju do ceny.json. Bot ju odtiaľ automaticky používa.
Bot spúšťa prieskum sám každý pondelok o 20:00; ručne: python ceny.py
Výsledok pošle do Telegramu a uloží do ceny_report.txt. Beží pomaly (~15 min), aby nás Bazoš nebrzdil."""
import json, os, re, sys, time, random, statistics, requests
import bazos_strazca as b


def _load_env():
    """Pri ručnom spustení (python ceny.py) si načíta tokeny zo štartovacieho skriptu bota."""
    f = os.path.expanduser("~/.termux/boot/strazca.sh")
    try:
        for ln in open(f, encoding="utf-8"):
            m = re.match(r"\s*export\s+([A-Z_]+)=(.*)$", ln.strip())
            if m and not os.getenv(m.group(1)):
                os.environ[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass


_load_env()

# (sekcia Bazoša, hľadaný text, počet strán po 20)
Q = []
for n in range(12, 19):
    Q.append(("mobil", f"iphone {n}", 3))               # 3 strany – aby mali dosť kusov aj 12, 13 Pro, 14 Pro, 15, 17
Q += [("mobil", "iphone 16e", 1), ("mobil", "iphone air", 1)]
Q += [("pc", f"macbook air m{n}", 2) for n in range(1, 6)]
Q += [("pc", f"macbook pro m{n}", 2) for n in range(1, 6)]
Q += [("pc", "mac mini", 2), ("pc", "imac m", 1)]
Q += [("mobil", q, 2) for q in ("galaxy s23", "galaxy s24", "galaxy s25", "galaxy s26", "galaxy z fold", "galaxy z flip")]
Q += [("pc", "macbook neo", 1)]
Q += [("mobil", q, 2) for q in ("apple watch ultra", "apple watch series", "apple watch se", "airpods pro",
                                  "garmin fenix", "garmin epix", "garmin forerunner", "garmin venu", "garmin instinct")]
Q += [("pc", q, 1) for q in ("ipad pro m", "ipad air m")]
Q += [("pc", q, 2) for q in ("ps5", "playstation 5", "xbox series x", "steam deck", "nintendo switch oled",
                               "nintendo switch 2", "dualsense")]


# Vadné / nekompletné kusy – do trhovej ceny sa nerátajú (SK/CZ)
FAULTY = b.re.compile(
    r"nefunk|nefung|nejde|nezap|nenab|nenač|pokazen|poškoden|poskoden|rozbit|prask|pukn|ohnut|zlomen|"
    r"vadn|chyb[auy]\b|porucha|závad|zavad|na\s*opravu|na\s*diely|na\s*náhradné|do\s*servis|"
    r"zablok|blokovan|icloud|bez\s*face\s*id|face\s*id\s*(nie|ne)|true\s*tone\s*(nie|ne)|"
    r"neorigin|vymenen\w*\s*(displej|obrazovk)|menen\w*\s*(displej|obrazovk)|servisn\w*\s*(batéri|bateri|displej)|"
    r"mikrof[oó]n\w*\s*(nefunk|nejde|ne)|reproduktor\w*\s*(nefunk|nejde|ne)|tlačidl\w*\s*(nefunk|nejde)|"
    r"\bbez\s*(nabíjač|nabijac|ovládač|ovladac|zdroj|nabíjačky)|iba\s*(telo|konzol)|len\s*(telo|konzol)|"
    r"čiar[ay]?\s*(na|v)\s*displej|vypálen|burn|mŕtv\w*\s*pixel|batéri\w*\s*(servis|vymeniť|odchádza)|"
    r"\b[4-7]\d\s?%\s*(batéri|bateri|kapacit|zdrav)", b.re.I)
DETAIL_CHECKS = int(os.getenv("CENY_DETAIL", "5"))   # koľko najlacnejších kusov na model overiť v celom popise


def bad(it, name, value):
    full = f"{it['title']} {it['snippet']}"
    if b.neg_search(FAULTY, full):
        return True
    if b.HARD_EXCLUDE.search(full) or b.PHOTO_SCAM.search(full) or b.TITLE_PHOTO.search(it["title"]):
        return True
    if any(rx.search(full) for rx, _, _ in b.DAMAGE):
        return True
    if b.too_cheap_console(name, value, it["price"], it["snippet"]) or \
            b.is_accessory_or_bundle(name, it["title"], it["price"], value):
        return True
    return not (0.55 * value <= it["price"] <= 1.7 * value)    # odľahlé ceny (diely, preklepy, "nové 2x")


prices, values, seen = {}, {}, set()
for i, (sec, q, npages) in enumerate(Q, 1):
    print(f"\r[{i}/{len(Q)}] {q:28}", end="", flush=True)
    for p in range(npages):
        off = f"{p * 20}/" if p else ""
        base = f"https://{sec}.bazos.sk"
        url = f"{base}/{off}?hledat={requests.utils.quote(q)}&{b.LOC}cenaod=40&cenado="
        time.sleep(random.uniform(4, 7))                 # pomaly, nech nás Bazoš nebrzdí
        html = b.fetch(url)
        if not html and time.time() < b._blocked_until:
            wait = int(b._blocked_until - time.time()) + 5
            print(f"\n[!] Bazoš brzdí – čakám {wait // 60} min a pokračujem…")
            time.sleep(wait)
            html = b.fetch(url)
        if not html:
            break
        items = b.parse_list(html, base)
        for it in items:
            if it["id"] in seen or it["price"] <= 0:
                continue
            seen.add(it["id"])
            est = b.estimate(it["title"], it["title"], raw=True)   # model len z nadpisu; predvolená cena z kódu
            if not est or any("GB neuvedené" in n for n in est[2]):
                continue
            name, value, _ = est
            if bad(it, name, value):
                continue
            prices.setdefault(name, []).append((it["price"], it["url"]))
            values[name] = value
        if len(items) < 20:
            break

# Najlacnejšie kusy určujú cenu – over ich celý popis, či nie sú vadné (v úryvku to často nie je)
print("\nOverujem najlacnejšie kusy v celom popise…")
dropped = 0
for name in prices:
    lst = sorted(prices[name])
    if len(lst) < 6:                                      # málo kusov – model sa aj tak nepoužije
        prices[name] = [p for p, _ in lst]
        continue
    limit = min(DETAIL_CHECKS, round(len(lst) * 0.15) + 2)   # stačí overiť kusy okolo 15. percentilu
    keep, checked = [], 0
    for price, url in lst:
        if checked < limit:
            checked += 1
            time.sleep(random.uniform(1, 2))
            txt = b.detail_text(url)
            if txt and (b.neg_search(FAULTY, txt) or any(b.neg_search(rx, txt) for rx, _, _ in b.DAMAGE)
                        or b.neg_search(b.HARD_EXCLUDE, txt) or b.PHOTO_SCAM.search(txt)):
                dropped += 1
                continue
        keep.append(price)
    prices[name] = keep
print(f"Vyradených vadných / nekompletných kusov: {dropped}")

PCT = int(os.getenv("CENY_PERCENTIL", "15"))      # 15 = cena, za ktorú sa reálne predá (drahšie inzeráty visia)
MIN_N = 6                                          # menej inzerátov = nespoľahlivé, ponechá sa stará cena
here = os.path.dirname(os.path.abspath(__file__))
jpath = os.path.join(here, "ceny.json")
try:
    _d = json.load(open(jpath, encoding="utf-8"))
    old = _d.get("ceny", {})
    if _d.get("v") != 2:
        old = {k: round(v / b.SELL_FACTOR / 5) * 5 for k, v in old.items()}
except Exception:
    old = {}
new = dict(old)
lines, upd = [], []

# Skutočné predajné ceny zo štatistického bota (cena inzerátu tesne pred predajom)
SOLD_URL = os.getenv("SOLD_URL", "https://raw.githubusercontent.com/redblacck4-code/bazos-statistiky/main/data/predajne_ceny.json")
sold, sold_note = {}, ""
try:
    _r = requests.get(SOLD_URL, timeout=20)
    _s = _r.json() if _r.status_code == 200 else {}
    if time.time() - _s.get("updated", 0) < 8 * 86400:
        sold = _s.get("ceny", {})
        sold_note = f"🏷 Skutočné predaje zo štatistík: {len(sold)} modelov"
    else:
        sold_note = "🏷 Skutočné predaje: dáta zo štatistík sú staré, použité len inzeráty"
except Exception as e:
    sold_note = f"🏷 Skutočné predaje: nedostupné ({e.__class__.__name__}), použité len inzeráty"
print(sold_note)
SOLD_MAIN = 8          # aspoň toľko reálnych predajov = hlavná cena je predajná cena, nie percentil inzerátov
SMALL_N = 10           # menej inzerátov (a málo predajov) = cena sa za týždeň zmení najviac o ±MAX_STEP
MAX_STEP = 0.07


def _base(name):
    if name in values:
        return values[name]
    e = b.estimate(name, name, raw=True)
    return e[1] if e and e[0] == name else None


names = set(n for n in prices if len(prices[n]) >= MIN_N)
names |= {n for n, sp in sold.items() if sp.get("n", 0) >= SOLD_MAIN and "cena" in sp and _base(n)}   # aj modely bez dosť inzerátov
for name in sorted(names, key=lambda n: (n.split()[0], n)):
    ps = sorted(prices.get(name, []))
    base = _base(name)                                     # predvolená cena v kóde
    sp, stxt, src = sold.get(name), "", ""
    sold_val = sp["cena"] * 0.97 / b.SELL_FACTOR if sp and "cena" in sp else None   # ~3 % sa ešte zjedná; na "bežnú" cenu
    if sp and sp.get("n", 0) >= SOLD_MAIN:
        market, src = sold_val, " · podľa predajov"        # dosť reálnych predajov = tie rozhodujú
        stxt = f", predané za ~{sp['cena']} € ({sp['n']} ks)"
    elif len(ps) >= MIN_N:
        k = max(0, min(len(ps) - 1, round((len(ps) - 1) * PCT / 100)))
        market = round(ps[k] / b.SELL_FACTOR / 5) * 5      # bot predáva ~7 % pod touto cenou -> predaj ≈ percentil
        market = max(market, round(0.8 * statistics.median(ps) / 5) * 5)   # jeden lacný (vadný) kus neťahá cenu dole
        if sp and sp.get("n", 0) >= 5:
            w = min(0.7, sp["n"] / 20)                     # čím viac predaných kusov, tým väčšia váha
            market = (1 - w) * market + w * sold_val
            stxt = f", predané za ~{sp['cena']} € ({sp['n']} ks)"
    else:
        continue
    lo, hi = (0.5, 2.0) if src else (0.6, 1.4)             # pri 8+ predajoch veríme trhu viac než starej cene v kóde
    val = int(max(lo * base, min(hi * base, market)))      # poistka proti nezmyslom
    prev = int(old.get(name, base))
    if len(ps) < SMALL_N and not (sp and sp.get("n", 0) >= SOLD_MAIN):   # málo dát = malý krok za týždeň
        val = int(max(prev * (1 - MAX_STEP), min(prev * (1 + MAX_STEP), val)))
        src = " · obmedzené na ±7 % (málo dát)" if abs(val - market) > 5 else src
    val = round(val / 5) * 5
    new[name] = val
    diff = (val - prev) / prev * 100
    mark = "🔺" if diff >= 5 else ("🔻" if diff <= -5 else "✅")
    med = f"medián inzerátov {round(statistics.median(ps) / 5) * 5} €, {len(ps)} ks" if ps else "bez dosť inzerátov"
    lines.append(f"{mark} {name}: {prev} → {val} €, bezpečná cena ~{round(val * b.SELL_FACTOR / 5) * 5} € ({med}{stxt}){src}")
    if abs(diff) >= 5:
        upd.append(f"{name}: {prev} → {val} €")
json.dump({"v": 2, "updated": time.time(), "percentil": PCT, "ceny": new}, open(jpath, "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)


def push_github(data):
    """Nahrá ceny_web.json do GitHub repozitára (pre stránku Flip ceny). Potrebuje GH_TOKEN."""
    token = (os.getenv("GH_TOKEN") or "").strip("'\" ")
    repo = os.getenv("GH_REPO", "redblacck4-code/bazos-strazca")
    if not token:
        return "GH_TOKEN nie je nastavený – stránka Flip ceny sa neaktualizuje"
    import base64
    url = f"https://api.github.com/repos/{repo}/contents/ceny_web.json"
    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        r = requests.get(url, headers=h, timeout=20)
        sha = r.json().get("sha") if r.status_code == 200 else None
        body = {"message": f"ceny {time.strftime('%d.%m.%Y')}",
                "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=1).encode()).decode()}
        if sha:
            body["sha"] = sha
        r = requests.put(url, headers=h, json=body, timeout=30)
        return "ceny nahrané na GitHub ✅" if r.status_code in (200, 201) else f"GitHub chyba {r.status_code}: {r.text[:120]}"
    except requests.RequestException as e:
        return f"GitHub chyba: {e.__class__.__name__}"


gh_status = push_github({"updated": time.time(), "ceny": new})
print("\n" + gh_status)

head = (f"📊 Prieskum cien Bazoš {time.strftime('%d.%m.%Y')} – {len(seen)} inzerátov, {len(lines)} modelov\n"
        f"Bot odteraz počíta s týmito cenami. Pri 8+ predajoch rozhodujú reálne predaje, inak {PCT}. percentil inzerátov.\n"
        f"„Bezpečná cena“ = za koľko predáš (bežná × 0,93), nie skutočný predaj – ten je v „predané za“.")
out = "\n".join([head, ""] + lines + ["", "Zmeny o 5 % a viac:"] + (upd or ["žiadne"]))
out += "\n\n" + sold_note + "\n🌐 Stránka Flip ceny: " + gh_status
print("\n\n" + out)
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ceny_report.txt"), "w", encoding="utf-8") as f:
    f.write(out + "\n")
tok = (os.getenv("TELEGRAM_TOKEN") or "").strip("'\" ")
chat = (os.getenv("TELEGRAM_CHAT_ID") or "").strip("'\" ")
# 12/2026: týždenný zoznam cien sa do Telegramu (Bazoš strážca) neposiela – prehľady chodia len zo Štatistík.
# Ceny sa ďalej prepočítavajú pre bota aj stránku Flip ceny; výsledok je v ceny_report.txt.
# Ak by si ho chcel zase dostávať: export CENY_TELEGRAM=1 v strazca.sh
if tok and chat and os.getenv("CENY_TELEGRAM", "0") == "1":
    chunks, chunk = [], ""
    for line in out.split("\n"):
        if len(chunk) + len(line) > 3000:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    chunks.append(chunk)
    ok = True
    for c in chunks:
        if not c.strip():
            continue
        try:
            r = requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                              data={"chat_id": chat, "text": c}, timeout=20)
            ok = ok and r.ok
            if not r.ok:
                print(f"\n[!] Telegram: {r.status_code} {r.text[:150]}")
        except requests.RequestException as e:
            ok = False
            print(f"\n[!] Telegram: {e.__class__.__name__}")
    print("\nPoslané aj do Telegramu." if ok else "\nDo Telegramu sa to neposlalo – výsledok je v ceny_report.txt.")
else:
    print("\nDo Telegramu sa neposiela (CENY_TELEGRAM nie je 1) – výsledok je v ceny_report.txt.")
