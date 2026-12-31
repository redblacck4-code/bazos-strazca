#!/usr/bin/env python3
"""
Bazoš strážca – každých pár minút prejde nové inzeráty na Bazoši v okolí Prievidze,
odhadne zisk pri preflipovaní a pošle dobré kúsky do Telegramu.

Spúšťa sa raz (jeden prechod) – opakovanie rieši cron / GitHub Actions.
Premenné prostredia:
  TELEGRAM_TOKEN    – token bota od @BotFather
  TELEGRAM_CHAT_ID  – tvoje chat ID (napr. cez @userinfobot)
  TELEGRAM_TOKEN_ZJEDNAJ / TELEGRAM_CHAT_ID_ZJEDNAJ – samostatný bot na Vinted „🤝 zjednaj“ tipy
  MIN_PROFIT        – minimálny odhadovaný zisk na upozornenie (default 100 €)
"""
import html as _html, json, os, random, re, subprocess, sys, time
from pathlib import Path

for _st in (sys.stdout, sys.stderr):         # log sa zapisuje hneď (inak sa drží v pamäti a pri reštarte stratí)
    try:
        _st.reconfigure(line_buffering=True)
    except Exception:
        pass

import requests
from bs4 import BeautifulSoup

# ---------------------------------------------------------------- nastavenia
PSC = "97101"          # domov (Prievidza)
RADIUS_KM = 90         # (nepoužíva sa – hľadá sa po celom SK a filtruje podľa PSČ)
LOC = "hlokalita=&humkreis=&"   # celé Slovensko; výber oblastí robí funkcia region()
# Mimo domácej zóny (REGIONS):
BA_COST = int(os.getenv("BA_COST", "0"))          # elektronika z BA kraja – kúpia známi a pošlú (€)
KE_COST = int(os.getenv("KE_COST", "0"))          # elektronika len z mesta Košice – kúpi kamarát a pošle (€)
POST_COST = int(os.getenv("POST_COST", "10"))    # elektronika zo zvyšku západu/stredu – poštou/Packetou (€)
CAR_BA_COST = 40       # auto z BA kraja – cesta vlakom tam, autom späť (€)
CAR_FAR_COST = 45      # auto zo zvyšku západu/stredu (€)
# Povolené PSČ (prvé 3 číslice) -> (oblasť, odhad nákladov na cestu tam a späť v €).
# Náklady na cestu sa odpočítajú zo zisku. Východ Slovenska tu zámerne nie je.
REGIONS = {
    # do ~30 min – bez nákladov
    "971": ("Prievidza a okolie", 0), "972": ("Prievidza a okolie", 0),
    "958": ("Partizánske", 0), "957": ("Bánovce n. B.", 0),
    # ~40–50 min
    "965": ("Žiar n. Hronom", 10), "966": ("Žarnovica", 10), "967": ("Kremnica", 15),
    "955": ("Topoľčany", 0), "956": ("Topoľčany – okolie", 0),   # odvoz cez známych – zadarmo
    "038": ("Turčianske Teplice", 15), "039": ("Turčianske Teplice", 15),
    # ~1 h
    "949": ("Nitra", 0), "950": ("Nitra – okolie", 0), "951": ("Nitra – okolie", 0),   # sestra – zadarmo
    "953": ("Zlaté Moravce", 0),   # známi – zadarmo
    "911": ("Trenčín", 0), "912": ("Trenčín – okolie", 0), "913": ("Trenčín – okolie", 0),   # kamarát – zadarmo
    "914": ("Trenč. Teplice / Nemšová", 25),
    "018": ("Dubnica / Nová Dubnica", 25), "019": ("Ilava", 25),
    "974": ("Banská Bystrica", 25), "975": ("Banská Bystrica – okolie", 25), "976": ("BB – okolie", 25),
    "960": ("Zvolen", 25), "961": ("Zvolen – okolie", 25), "962": ("Zvolen – okolie", 25),
    "036": ("Martin", 20),
    # ~1 h 10 – hraničné, kľudne zmaž
    "010": ("Žilina", 30), "011": ("Žilina", 30), "017": ("Považská Bystrica", 30), "020": ("Púchov", 30),
}
SECTIONS = ["mobil", "pc"]   # mobil.bazos.sk, pc.bazos.sk
PAGES = 3                    # koľko strán (po 20) prejsť v každej sekcii (celé SK, každé 2–3 min stačí)
MIN_PROFIT = int(os.getenv("MIN_PROFIT", "90"))
MIN_PROFIT_PCT = float(os.getenv("MIN_PROFIT_PCT", "0.10"))   # drahé veci: aspoň 10 % z ceny (viazané peniaze, riziko)
MIN_PROFIT_ABS = int(os.getenv("MIN_PROFIT_ABS", "90"))      # absolútne minimum – pod 90 € sa neoplatí ísť
SLOW_EXTRA = int(os.getenv("SLOW_EXTRA", "40"))               # pomaly predajné modely: +40 € k zisku
SLOW_RE = re.compile(r"z flip|z fold|imac|mac mini|epix|venu|instinct", re.I)   # Fold/Flip 8 tiež
SELL_FACTOR = 0.93           # reálne predáš ~7 % pod bežnou inzerovanou cenou
STATE_FILE = Path(__file__).with_name("seen.json")
DROP_ALERTS = os.getenv("DROP_ALERTS", "0") == "1"   # 0 = zlacnené inzeráty neposielaj (nikto o ne nemal záujem)


def load_state(path=None):
    """Načíta videné inzeráty. Poškodený súbor (napr. vypnutý mobil počas zápisu) nezastaví bota."""
    path = path or STATE_FILE
    for f in (path, path.with_suffix(".bak")):
        try:
            return json.loads(f.read_text())
        except FileNotFoundError:
            continue
        except Exception:
            print(f"[!] {f.name} je poškodený – skúšam zálohu", file=sys.stderr)
    return {}


def save_state(state, path=None):
    """Bezpečný zápis: najprv do dočasného súboru, potom výmena (súbor nikdy neostane rozbitý)."""
    path = path or STATE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    if path.exists():
        try:
            os.replace(path, path.with_suffix(".bak"))
        except OSError:
            pass
    os.replace(tmp, path)


VINTED_STATE = Path(__file__).with_name("vinted_seen.json")   # Vinted má vlastný súbor (beží vo vlastnom vlákne)
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36",
      "Accept-Language": "sk-SK,sk;q=0.9"}

# ---------------------------------------------------- bežné ceny (Bazoš, €)
# Odhad ceny funkčného kusu v dobrom stave. Uprav podľa seba. (overené prieskumom ceny.py 2.11.2026)
# iPhone: model -> {GB: cena}
IPHONE = {
    "12": {128: 160, 256: 190}, "12 mini": {128: 150, 256: 170},
    "12 pro": {128: 210, 256: 230, 512: 250}, "12 pro max": {128: 260, 256: 290, 512: 310},
    "13": {128: 230, 256: 240, 512: 280}, "13 mini": {128: 240, 256: 255, 512: 280},
    "13 pro": {128: 320, 256: 330, 512: 360, 1024: 400}, "13 pro max": {128: 380, 256: 400, 512: 430, 1024: 460},
    "14": {128: 300, 256: 330, 512: 360}, "14 plus": {128: 300, 256: 325, 512: 350},
    "14 pro": {128: 390, 256: 400, 512: 430, 1024: 460}, "14 pro max": {128: 440, 256: 460, 512: 500, 1024: 530},
    "15": {128: 390, 256: 420, 512: 450}, "15 plus": {128: 440, 256: 480, 512: 510},
    "15 pro": {128: 505, 256: 540, 512: 580, 1024: 620}, "15 pro max": {256: 580, 512: 630, 1024: 680},
    "16e": {128: 420, 256: 470}, "16": {128: 550, 256: 600, 512: 650}, "16 plus": {128: 590, 256: 640, 512: 690},
    "16 pro": {128: 650, 256: 700, 512: 760, 1024: 820}, "16 pro max": {256: 770, 512: 830, 1024: 900},
    "17e": {128: 450, 256: 500},                       # marec 2026 (nové ~699 €)
    "17": {256: 760, 512: 860}, "air": {256: 700, 512: 800},
    "17 pro": {256: 950, 512: 1080}, "17 pro max": {256: 1080, 512: 1200},
    # iPhone 18 (jeseň 2026 – zatiaľ len Pro/Pro Max; nové v obchode 1489/1639 €)
    "18 pro": {256: 1270, 512: 1470, 1024: 1820}, "18 pro max": {256: 1460, 512: 1660, 1024: 2020},
}
# Ostatné: (regex na nadpis+popis, názov, cena). Prvá zhoda vyhráva – špecifickejšie hore.
OTHER = [
    # --- Mac mini / iMac (iba Apple Silicon M1–M4) ---
    (r"mac\s*mini.*\bm4\s*pro", "Mac mini M4 Pro", 950),
    (r"mac\s*mini.*\bm4\b", "Mac mini M4", 600),
    (r"mac\s*mini.*\bm2\s*pro", "Mac mini M2 Pro", 650),
    (r"mac\s*mini.*\bm2\b", "Mac mini M2", 400),
    (r"mac\s*mini.*\bm1\b", "Mac mini M1", 300),
    (r"\bimac\b.*\bm4\b", "iMac 24 M4", 1000),
    (r"\bimac\b.*\bm3\b", "iMac 24 M3", 850),
    (r"\bimac\b.*\bm1\b", "iMac 24 M1", 550),
    # --- drony DJI ---
    (r"(?=.*\bdji\b).*avata\s*2", "DJI Avata 2", 650),
    (r"(?=.*\bdji\b).*avata", "DJI Avata", 450),
    (r"(?=.*\bdji\b).*mavic\s*3\s*pro", "DJI Mavic 3 Pro", 1300),
    (r"(?=.*\bdji\b).*mavic\s*3", "DJI Mavic 3 / Classic", 900),
    (r"(?=.*\bdji\b).*air\s*2s", "DJI Air 2S", 450),
    (r"(?=.*\bdji\b).*mini\s*5\s*pro", "DJI Mini 5 Pro", 750),
    (r"(?=.*\bdji\b).*mini\s*(2|se)\b", "DJI Mini 2 / SE", 170),
    (r"(?=.*\bdji\b).*\bneo\b", "DJI Neo", 140),
    (r"(?=.*\bdji\b).*air\s*3s", "DJI Air 3S", 850),
    (r"(?=.*\bdji\b).*air\s*3\b", "DJI Air 3", 700),
    (r"(?=.*\bdji\b).*mini\s*4\s*pro", "DJI Mini 4 Pro", 600),
    (r"(?=.*\bdji\b).*mini\s*4\s*k", "DJI Mini 4K", 200),
    (r"(?=.*\bdji\b).*mini\s*3\s*pro", "DJI Mini 3 Pro", 400),
    (r"(?=.*\bdji\b).*mini\s*3\b", "DJI Mini 3", 280),
    (r"macbook\s*neo", "MacBook Neo", 450),                       # marec 2026, lacný MacBook (nové 599 $)
    (r"macbook\s*air.*\bm5\b", "MacBook Air M5", 1125),          # nový v obchode od ~1288 €
    (r"macbook\s*air.*\bm4\b", "MacBook Air M4", 940),
    (r"macbook\s*air.*\bm3\b", "MacBook Air M3", 780),
    (r"macbook\s*air.*\bm2\b", "MacBook Air M2", 670),
    (r"macbook\s*air.*\bm1\b", "MacBook Air M1", 450),
    (r"macbook\s*pro.*\bm5\s*(pro|max)\b", "MacBook Pro M5 Pro/Max", 1900),
    (r"macbook\s*pro.*\bm5\b(?!\s*(pro|max))", "MacBook Pro 14 M5", 1700),
    (r"macbook\s*pro.*\bm1\s*(pro|max)\b", "MacBook Pro M1 Pro/Max", 950),
    (r"macbook\s*pro.*\bm4\s*(pro|max)\b", "MacBook Pro M4 Pro/Max", 1700),
    (r"macbook\s*pro.*\bm3\s*(pro|max)\b", "MacBook Pro M3 Pro/Max", 1250),
    (r"macbook\s*pro.*\bm2\s*(pro|max)\b", "MacBook Pro M2 Pro/Max", 1050),
    (r"macbook\s*pro.*\bm4\b(?!\s*(pro|max))", "MacBook Pro 14 M4", 1100),
    (r"macbook\s*pro.*\bm3\b(?!\s*(pro|max))", "MacBook Pro 14 M3", 900),
    (r"macbook\s*pro.*\bm2\b", "MacBook Pro 13 M2", 700),
    (r"macbook\s*pro.*\bm1\b", "MacBook Pro 13 M1", 580),
    # Galaxy S26 (február 2026; nové 1000 / 1250 / 1450 €)
    (r"galaxy\s*s26\s*ultra|\bs26\s*ultra", "Galaxy S26 Ultra", 850),
    (r"\bs26\s*(\+|plus)", "Galaxy S26+", 650), (r"\bs26\s*fe\b", "Galaxy S26 FE", 520), (r"(galaxy\s*)?\bs26\b", "Galaxy S26", 560),
    (r"galaxy\s*s25\s*ultra|\bs25\s*ultra", "Galaxy S25 Ultra", 680),
    (r"galaxy\s*s24\s*ultra|\bs24\s*ultra", "Galaxy S24 Ultra", 600),
    (r"galaxy\s*s23\s*ultra|\bs23\s*ultra", "Galaxy S23 Ultra", 400),
    (r"\bs25\s*(\+|plus)", "Galaxy S25+", 600), (r"\bs25\s*fe\b", "Galaxy S25 FE", 420), (r"(galaxy\s*)?\bs25\b", "Galaxy S25", 520),
    (r"\bs24\s*(\+|plus)", "Galaxy S24+", 450), (r"\bs24\s*fe\b", "Galaxy S24 FE", 330), (r"(galaxy\s*)?\bs24\b", "Galaxy S24", 330),
    (r"\bs23\s*(\+|plus)", "Galaxy S23+", 330), (r"\bs23\s*fe\b", "Galaxy S23 FE", 230), (r"(galaxy\s*)?\bs23\b", "Galaxy S23", 260),
    # Fold8 / Flip8 (august 2026)
    (r"fold\s*8\s*ultra", "Galaxy Z Fold 8 Ultra", 1400),
    (r"z\s*fold\s*8|fold\s*8", "Galaxy Z Fold 8", 1200),
    (r"z\s*flip\s*8|flip\s*8", "Galaxy Z Flip 8", 650),
    (r"z\s*fold\s*7|fold\s*7", "Galaxy Z Fold 7", 900),
    (r"z\s*fold\s*6|fold\s*6", "Galaxy Z Fold 6", 600),
    (r"z\s*fold\s*5|fold\s*5", "Galaxy Z Fold 5", 450),
    (r"flip\s*7\s*fe\b", "Galaxy Z Flip 7 FE", 340),          # lacnejší model (Exynos) – predaje ~320 €
    (r"z\s*flip\s*7|flip\s*7", "Galaxy Z Flip 7", 560),
    (r"z\s*flip\s*6|flip\s*6", "Galaxy Z Flip 6", 370),
    (r"z\s*flip\s*5|flip\s*5", "Galaxy Z Flip 5", 250),
    # klony („dt watch ultra 11 pro“, „smart watch ultra“…) nie sú Apple – vyradí ich začiatok vzoru
    (r"(?s)^(?!.*\b(dt\s*(no\.?\s*)?\d|dt\s*watch|hw\s*\d|z\s*\d{2}\s*ultra|smart\s*watch|smartwatch|klon|replik|k[oó]pi[ae])).*watch\s*ultra\s*4(?!\d)", "Apple Watch Ultra 4", 650),            # september 2026
    (r"(?s)^(?!.*\b(dt\s*(no\.?\s*)?\d|dt\s*watch|hw\s*\d|z\s*\d{2}\s*ultra|smart\s*watch|smartwatch|klon|replik|k[oó]pi[ae])).*watch\s*ultra\s*3(?!\d)", "Apple Watch Ultra 3", 445),
    (r"(?s)^(?!.*\b(dt\s*(no\.?\s*)?\d|dt\s*watch|hw\s*\d|z\s*\d{2}\s*ultra|smart\s*watch|smartwatch|klon|replik|k[oó]pi[ae])).*watch\s*ultra\s*2(?!\d)", "Apple Watch Ultra 2", 390),
    (r"(?s)^(?!.*\b(dt\s*(no\.?\s*)?\d|dt\s*watch|hw\s*\d|z\s*\d{2}\s*ultra|smart\s*watch|smartwatch|klon|replik|k[oó]pi[ae])).*(apple\s*watch\s*ultra|watch\s*ultra\s*1(?!\d))", "Apple Watch Ultra", 265),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*(series\s*)?12\b", "Apple Watch Series 12", 330),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*(series\s*)?11\b", "Apple Watch Series 11", 300),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*(series\s*)?10\b", "Apple Watch Series 10", 250),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*(series\s*)?9\b", "Apple Watch Series 9", 190),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*(series\s*)?8\b", "Apple Watch Series 8", 135),
    (r"(?s)^(?!.*(galaxy|samsung|huawei|xiaomi|amazfit|garmin)).*watch\s*se\b", "Apple Watch SE", 110),
    # --- Garmin ---
    (r"f[eē]nix\s*9\s*pro", "Garmin Fenix 9 Pro", 900),           # august 2026
    (r"f[eē]nix\s*9", "Garmin Fenix 9", 750),
    (r"f[eē]nix\s*8", "Garmin Fenix 8", 650),
    (r"f[eē]nix\s*7\s*(x\s*)?pro", "Garmin Fenix 7 Pro", 450),
    (r"f[eē]nix\s*7\s*x", "Garmin Fenix 7X", 400),
    (r"f[eē]nix\s*7", "Garmin Fenix 7", 350),
    (r"epix\s*pro", "Garmin Epix Pro", 370), (r"\bepix\b", "Garmin Epix 2", 325),
    (r"forerunner\s*970", "Garmin Forerunner 970", 550), (r"forerunner\s*965", "Garmin Forerunner 965", 380),
    (r"forerunner\s*955", "Garmin Forerunner 955", 280), (r"forerunner\s*(265|570)", "Garmin Forerunner 265/570", 275),
    (r"forerunner\s*255", "Garmin Forerunner 255", 180),
    (r"venu\s*(3|x1)", "Garmin Venu 3/X1", 220), (r"instinct\s*(2x|3)", "Garmin Instinct 2X/3", 230),
    (r"airpods\s*pro\s*(2|3|ii)", "AirPods Pro 2/3", 120),
    (r"ipad\s*pro.*\bm[124]\b", "iPad Pro (M)", 550),
    (r"ipad\s*air.*\bm[123]\b", "iPad Air (M)", 380),
    (r"ps5\s*pro|playstation\s*5\s*pro", "PS5 Pro", 600),
]

# Kúsky, ktoré vôbec neposielať
HARD_EXCLUDE = re.compile(
    r"(všetko|vsetko|vsetky|všetky)\s+(funguje\s+|funkčné\s+|ide\s+)?okrem|funguje\s+(všetko|vsetko)\s+okrem|"
    r"na\s*opravu|nefunk[čc]n[ýy]\s+(telef|mobil|kus)|"
    r"kúpim|kupim|vykúpim|výkup|icloud\s*(lock|zamk|blok)|zablokovan|na\s*diely|na\s*náhradné|na\s*s[uú][cč]iastk|"
    r"face\s*id\s*(nefung|nejde|nefunk)|nefunguje\s*face|nezapne|nezapína|(základn\w*\s*)?dosk\w*\s*(nefunk|odišl|zl[aá]|vadn|chyb)|"
    r"pod\s*vodou|vo\s*vode|vytopen|navlhn|ohnut|zabanovan|\bban\b|prevodom\s*vopred|krabica\s*od|iba\s*krabic", re.I)
# Pre kanál na opravy: vady, ktoré sa dajú opraviť (inak sa takýto inzerát zahodí cez HARD_EXCLUDE)
ALWAYS_EXCLUDE = re.compile(
    r"kúpim|kupim|vykúpim|výkup|icloud\s*(lock|zamk|blok)|zablokovan|na\s*diely|na\s*náhradné|na\s*s[uú][cč]iastk|"
    r"nezapne|nezapína|(základn\w*\s*)?dosk\w*\s*(nefunk|odišl|zl[aá]|vadn|chyb)|"
    r"pod\s*vodou|vo\s*vode|vytopen|navlhn|ohnut|zabanovan|\bban\b|prevodom\s*vopred|krabica\s*od|iba\s*krabic", re.I)
FAULT_RX = re.compile(
    r"na\s*opravu|nefunk[čc]n[ýy]\s+(telef|mobil|kus)|(všetko|vsetko|vsetky|všetky)\s+(funguje\s+|funkčné\s+|ide\s+)?okrem|funguje\s+(všetko|vsetko)\s+okrem|"
    r"face\s*id\s*(nefung|nejde|nefunk)|nefunguje\s*face|"
    r"nefunguje\s*(kamer|fotoapar|nabíjan|nabijan|reproduk|mikrof|wi-?fi|bluetooth|sign[aá]l|vibr|tlačidl|true\s*tone)|"
    r"(kamer|nabíjan|nabijan|reproduk|mikrof|tlačidl)\w*\s*(nefung|nejde|nefunk)", re.I)
# iPhony, kde sa zadné sklo dá vymeniť len laserom (iPhone 14/15/16/17 bez Pro 14 už majú vyberateľné sklo)
LASER_GLASS = re.compile(r"iPhone (8|X|XR|XS|SE|1[0-3]\b|14 Pro)", re.I)
def samsung_repair(name, label, cost):
    """Odhad opravy Samsungov (originálny diel + práca). Zadné sklo ide teplom, bez lasera."""
    if not name.startswith("Galaxy"):
        return cost
    if label == "displej":
        if re.search(r"Fold|Flip", name):
            return None                                   # ohybný displej ~300–500 € a veľké riziko
        if "Ultra" in name:
            return 230
        if re.search(r"\bFE\b", name):
            return 120
        return 160                                        # S23–S26, S+ (displej s rámom)
    if label == "zadné sklo":
        return 40
    return cost


REPAIR_FAULT_COST = 120          # Face ID / kamera / nabíjanie… – drahšie a riskantnejšie
REPAIR_BAT_LIMIT = 84            # batéria pod touto hodnotou = kanál na opravy
REPAIR_BAT_COST = 35
REPAIR_MIN_PROFIT = int(os.getenv("REPAIR_MIN_PROFIT", "150"))
REPAIR_ON = bool(os.getenv("TELEGRAM_TOKEN_OPRAVY") and os.getenv("TELEGRAM_CHAT_ID_OPRAVY"))
# Príslušenstvo v NADPISE ("Kryt na iPhone 15", "Obal pre…") – v popise ("dám aj puzdro") nevadí
TITLE_ACCESSORY = re.compile(r"^\W*(nov[ýéá]\s+|originál\w*\s+)?(obal|kryt|puzdr|púzdr|sklo|fólia|folia|nabíjač|nabijac|kábel|kabel|držiak|remienok)|"
                             r"\b(obal|kryt|puzdro|púzdro|sklo|fólia)\s+(na|pre|for)\b|"
                             r"\b(obal\w*|kryt\w*|puzdr\w*|púzdr\w*|ochrann\w*\s+skl\w*|tvrden\w*\s+skl\w*|fóli\w*|foli\w*|case|cover|"
                             r"nabíjač\w*|nabijac\w*|adaptér\w*|kábel|kabel|držiak\w*|remien\w*|náramok|naramok|magsafe\s+(peňaženk|penazenk|nabíj))\b[^|]{0,40}\b(na|pre|for|k)\s+(iphone|apple|samsung|galaxy|macbook|ipad|watch|garmin|ps5)", re.I)
_NEG = re.compile(r"(\bnie\b|\bnikdy\b|\bnebol\w*|\bnebola\b|\bnebolo\b|\bbez\b|\bani\b|\bnemá\b|\bnemal\w*|\bžiadn\w*|\bziadn\w*|"
                  r"\bneboli\b|\bnik\w*|\bnehrozí\b|\bno\b)[^.,;!?]{0,25}$", re.I)


_NEG_IN = re.compile(r"\b(bez|nie|ani|nemá|nema|žiadn\w*|ziadn\w*|nikdy)\b", re.I)


def neg_search(rx, text):
    """Ako rx.search, ale ignoruje zhody so záporom pred nimi ("nebol pod vodou", "nikdy nepraskol")
    aj vo vnútri zhody ("displej bez poškodenia", "displej nie je prasknutý")."""
    for m in rx.finditer(text):
        if _NEG.search(text[max(0, m.start() - 30):m.start()]) or _NEG_IN.search(m.group(0)):
            continue
        return m
    return None
# "Predávam fotku telefónu, nie telefón", "len krabica" a pod. (SK/CZ/PL/EN/DE/IT/FR/ES)
PHOTO_SCAM = re.compile(
    r"(predávam|predavam|prodávám|prodavam|sprzedaj\w*|selling|sell|verkaufe|vendo|vends?)\s+(len\s+|iba\s+|jen\s+|pouze\s+|tylko\s+|only\s+|nur\s+|solo\s+|seulement\s+)?"
    r"(the\s+|a\s+|an\s+|das\s+|ein\s+|la\s+|une?\s+)?(fotk|fotograf|obr[aá]z|zdj[eę]ci|photo|picture|pic\b|image|bild|foto)|"
    r"(len|iba|jen|pouze|tylko|only|nur|solo|seulement)\s+(the\s+|das\s+|la\s+)?(fotk|fotograf|obr[aá]z|zdj[eę]ci|photo|picture|bild|foto|krabic|pude[lł]k|box|karton|schachtel|scatola|bo[iî]te)|"
    r"\bnie\s+(je\s+)?telef[oó]n|nen[ií]\s+telefon|\bnie\s+telefon|not\s+(the\s+|a\s+)?(phone|device|iphone)|kein\s+(handy|telefon|iphone)|"
    r"non\s+(il\s+)?telefono|pas\s+(le\s+)?t[eé]l[eé]phone|no\s+(el\s+)?tel[eé]fono|"
    r"(fotk|fotograf|zdj[eę]ci|photo|picture|bild|foto)\w*\s+(telef[oó]n|telefonu|phone|iphone|handy)\w*\s*,?\s*(nie|not|nicht|non|pas|no)\b|"
    r"pr[aá]zdn\w*\s+krabic|pust\w*\s+pude[lł]k|empty\s+box|leere\s+(box|schachtel|verpackung)", re.I)
# Nadpis začína "Foto/Fotka/Zdjęcie/Photo …" alebo značka je "zdjęcie/foto" = predáva sa obrázok
TITLE_PHOTO = re.compile(
    r"^\W*(foto|fotka|fotku|fotografi\w*|zdj[eę]ci\w*|photo|picture|bild|obr[aá]z\w*|image)\b|"
    r"(značka|znacka|brand|marka):\s*(zdj[eę]ci\w*|foto\w*|photo|picture|obr[aá]z\w*|bild)\b", re.I)
# Odpočty za opravy (€)
DAMAGE = [
    (re.compile(r"(displej|obrazovk|lcd)[^.]{0,40}(?<!ne)(rozbit|prask|pukn|poškod|čiar|nefunk)|"
                r"(?<!ne)(rozbit|prask|pukn)\w*[^.]{0,25}(displej|obrazovk)", re.I), 110, "displej"),
    (re.compile(r"(zadn\w* skl|chrbt|zad[oe]?k\b|zadn[áa] (strana|časť|cast))[^.]{0,30}(?<!ne)(rozbit|prask|pukn)|"
                r"(?<!ne)(rozbit|prask|pukn)\w*[^.]{0,25}(zadn|zad[oe]?k\b)", re.I), 50, "zadné sklo"),
    (re.compile(r"neorigin\w*\s+displej|menen\w* displej|vymenen\w* displej|neznám\w* diel", re.I), 40, "neoriginálny diel"),
    (re.compile(r"neorigin\w*\s+bat|menen\w*\s+bat|vymenen\w*\s+bat|nová\s+batéria\s+(nie\s+)?origin|dôležitá\s+správa|neoveren\w*\s+bat", re.I), 20, "neoriginálna batéria"),
]
# ------------------------------------------------ konzoly a ovládače (€)
# Rozpoznávajú sa iba podľa NADPISU (v popise býva "+ 2 ovládače", "+ hry" a pod.)
CONSOLE_VALUES = {
    "dualsense_edge": ("DualSense Edge", 150),
    "dualsense": ("Ovládač DualSense", 48),
    "ps5_pro": ("PS5 Pro", 650),
    "ps5_slim_digital": ("PS5 Slim Digital", 470),
    "ps5_slim": ("PS5 Slim s mechanikou", 510),
    "ps5_digital": ("PS5 Digital", 400),
    "ps5": ("PS5 s mechanikou", 450),
    "deck_oled_1tb": ("Steam Deck OLED 1TB", 615),
    "deck_oled": ("Steam Deck OLED 512GB", 515),
    "deck_lcd_512": ("Steam Deck LCD 512GB", 340),
    "deck_lcd": ("Steam Deck LCD", 300),
    "switch2": ("Nintendo Switch 2", 400),
    "switch_oled": ("Nintendo Switch OLED", 240),
    "xbox_x_digital": ("Xbox Series X Digital", 280),
    "xbox_x": ("Xbox Series X", 320),
}
# Inzeráty, ktoré iba spomínajú konzolu (hry, príslušenstvo, PS Portal…)
CONSOLE_JUNK = re.compile(
    r"portal|\bvr2?\b|psvr|headset|slúchad|sluchad|volant|stojan|nabíj|nabij|\bdok\b|dock|skin|cover|"
    r"kábel|kabel|chladen|vymením\s+za|hľadám|hladam|\b(na|pre|for)\s+(ps\s?5|playstation|switch|steam|xbox)|"
    # Vinted (PL/CZ/EN): volanty, disky, panely, kamery, slúchadlá, nabíjačky…
    r"kierownic|\bwheel|thrustmaster|logitech|\bg29\b|\bg92[03]\b|\bt300|\bt248|pedał|pedal|shifter|"
    r"dysk|\bssd\b|nvme|panel|osłon|oslon|obudow|naklejk|kamera|camera|słuchawk|sluchawk|ładowark|ladowark|stacja|"
    r"\bdo\s+(ps\s?5|playstation|konsol)", re.I)
GAMES = re.compile(r"\bhr(a|y|u|e|ou|ami)\b|\bhier\b|\bgames?\b|\bcd\b|\bdlc\b|\bkód\b|\bkod\b|"
                   r"\bgr(a|y|ę)\b|\bgier\b|edycj|edition|collector|kolekcjon|steelbook|\bpl\s*ps|nowa\s+foli", re.I)
CONSOLE_NAMES = {v[0] for v in CONSOLE_VALUES.values()}
GAME_DESC = re.compile(r"^\W*(predám|predam|ponúkam|ponukam)?\s*(hru|hry|hra)\b|\bhr(u|a)\s+(na|pre)\s+(ps|playstation|switch|nintendo)", re.I)


def too_cheap_console(name, value, price, text=""):
    """Konzola za zlomok ceny = takmer vždy hra/príslušenstvo, nie konzola."""
    if name not in CONSOLE_NAMES:
        return False
    return price < 0.4 * value or bool(GAME_DESC.search(text or ""))
BUNDLE = re.compile(r"\+|konzol|\bs\s+hr|\ba\s+hr|\bplus\b", re.I)
# Dedikované hľadania, aby sa konzoly nestratili medzi ostatnými inzerátmi
CONSOLE_SEARCHES = ["ps5", "playstation 5", "dualsense", "ovládač ps5", "xbox series x"]
SKIP_MODELS = ("Nintendo", "Steam Deck")      # predávajú sa veľmi pomaly – nesledujeme
# Ďalšie cielené hľadania: (sekcia Bazoša, dotaz)
EXTRA_SEARCHES = [("mobil", "apple watch"), ("mobil", "garmin"), ("mobil", "galaxy s2"), ("pc", "macbook pro")]   # Mac mini / iMac vyradené (12/2026)
DRONES_ON = os.getenv("DRONES_ON", "0") == "1"           # drony DJI vypnuté
GARMIN_MIN_PROFIT = int(os.getenv("GARMIN_MIN_PROFIT", "100"))   # Garmin: hodinky sú lacnejšie – 100 € je reálna hranica
WATCH_MIN_PROFIT = int(os.getenv("WATCH_MIN_PROFIT", "80"))       # Apple Watch: 80 €
GARMIN_SLOW_EXTRA = int(os.getenv("GARMIN_SLOW_EXTRA", "30"))     # Epix, Venu, Instinct: +30 € (predávajú sa pomalšie)
# Príslušenstvo – v NADPISE znamená, že to nie je samotné zariadenie
ACCESSORY = re.compile(
    # nadpis ZAČÍNA príslušenstvom ("Batéria DJI Mini 3", "Stojan na Mac mini")
    r"^\W*(predám|predam|nová|nový|nove|original\w*)?\s*(batéri|bateri|vrtul|nabíja|nabija|filtr|filter|držiak|drziak|stojan|"
    r"hub\b|adaptér|adapter|kábel|kabel|klávesnic|klavesnic|myš|mys\b|chladič|chladic|kryt|obal|puzdr|taška|taska|ovládač|ovladac|rc\b|"
    r"remien|náramok|naramok|sklo|sklíčk|fóli|foli|ochrann|goggles|okuliar|motion\s*controller|rc\s*motion)"
    # príslušenstvo "na/pre" zariadenie, celé počítače/notebooky, výmeny a dopyty
    r"|\b(na|pre|for|do)\s+(dji|mac|imac|rtx|rx|grafik|apple|watch|garmin|galaxy|samsung|s2\d|fenix|forerunner|avata|mavic)|\bpc\b|počítač|pocitac|zostav|notebook|laptop|"
    r"vymením\s+za|hľadám|hladam", re.I)


def is_accessory_or_bundle(name, title, price, value):
    """Pre Mac mini/iMac, grafiky a drony: vyradiť príslušenstvo, celé PC/notebooky a podozrivo lacné kusy."""
    if not any(k in name for k in ("Mac mini", "iMac", "RTX 50", "RX ", "DJI", "Apple Watch Series", "Apple Watch SE",
                                   "Garmin", "Galaxy S2", "MacBook Pro 14")):
        return False
    if ACCESSORY.search(title):
        return True
    return price < 0.35 * value


def console_estimate(title):
    t = title.lower()
    if CONSOLE_JUNK.search(t) or (GAMES.search(t) and not BUNDLE.search(t)):
        return None
    is_pad = re.search(r"dualsense|ovl[aá]d[aá][cč]|gamepad|joystick|\bpad\b|kontroler|controller|scuf", t)
    is_console = re.search(r"\+|konzol|xbox\s*series|ps5\s*(slim|pro|digital|disc)|playstation\s*5\s*(slim|pro|digital|disc)|"
                           r"\b(825|1)\s?(gb|tb)\b", t)
    if is_pad and not is_console:
        key = "dualsense_edge" if "edge" in t else ("dualsense" if re.search(r"dualsense|ps5|playstation", t) else None)
        return CONSOLE_VALUES[key] if key else None
    if re.search(r"ps\s?5|playstation\s*5", t):
        if re.search(r"\bpro\b", t):
            return CONSOLE_VALUES["ps5_pro"]
        digital = re.search(r"digit", t)
        if "slim" in t:
            return CONSOLE_VALUES["ps5_slim_digital" if digital else "ps5_slim"]
        return CONSOLE_VALUES["ps5_digital" if digital else "ps5"]
    if "steam deck" in t or "steamdeck" in t:
        if "oled" in t:
            return CONSOLE_VALUES["deck_oled_1tb" if re.search(r"\b1\s?tb", t) else "deck_oled"]
        return CONSOLE_VALUES["deck_lcd_512" if "512" in t else "deck_lcd"]
    if re.search(r"xbox\s*series\s*x\b|\bxsx\b", t) and not re.search(r"series\s*s\b|x\s*[/|-]\s*s\b", t) \
            and not re.match(r"\W*(predám\s+|predam\s+|nový\s+|novy\s+)?(ovl[aá]d[aá][cč]|gamepad|joystick)", t):
        return CONSOLE_VALUES["xbox_x_digital" if re.search(r"digit", t) else "xbox_x"]
    if "switch" in t and re.search(r"nintendo|switch\s*(oled|2)\b", t):
        if re.search(r"switch\s*2\b", t):
            return CONSOLE_VALUES["switch2"]
        if "oled" in t:
            return CONSOLE_VALUES["switch_oled"]
    return None


GAME_VALUE = int(os.getenv("GAME_VALUE", "10"))      # € za hru v balíku s konzolou (predaj zvlášť)
PAD_VALUE = int(os.getenv("PAD_VALUE", "30"))        # € za druhý a ďalší ovládač
_NUM = r"(\d{1,2}|dve|dva|tri|štyri|styri|päť|pat|šesť|sest|two|three|four|five)"
_WORDNUM = {"dve": 2, "dva": 2, "tri": 3, "štyri": 4, "styri": 4, "päť": 5, "pat": 5, "šesť": 6, "sest": 6,
            "two": 2, "three": 3, "four": 4, "five": 5}
GAMES_N_RE = re.compile(_NUM + r"\s*x?\s*(hr(a|y|ami|ier|u)|hier|her|gier|gry|games?)\b", re.I)
GAMES_ANY_RE = re.compile(r"(\+|\bs\b|\ba\b|\bplus\b|\bvrátane\b|\bwith\b|\bi\b)\s*(\d+\s*)?(hr(y|ami|a)|hier|gry|games)\b", re.I)
PADS_N_RE = re.compile(_NUM + r"\s*x?\s*(ovl[aá]d[aá][cč]\w*|dualsense\w*|gamepad\w*|pad\w*|controller\w*)", re.I)


def _num(x):
    return int(x) if x.isdigit() else _WORDNUM.get(x.lower(), 0)


def console_extras(name, text):
    """Hodnota hier a ďalších ovládačov v balíku s konzolou: (€, popis) alebo (0, '')."""
    if name not in CONSOLE_NAMES or "DualSense" in name or "Ovládač" in name:
        return 0, ""
    games = max((_num(m.group(1)) for m in GAMES_N_RE.finditer(text)), default=0)
    if not games and GAMES_ANY_RE.search(text):
        games = 2                                   # "+ hry" bez počtu – opatrne rátam 2
    games = min(games, 8)                           # viac ako 8 hier sa ťažko predáva
    pads = max((_num(m.group(1)) for m in PADS_N_RE.finditer(text)), default=0)
    extra_pads = min(max(pads - 1, 0), 2)           # prvý ovládač je súčasť konzoly
    value = games * GAME_VALUE + extra_pads * PAD_VALUE
    hw = "hra" if games == 1 else ("hry" if games < 5 else "hier")
    parts = ([f"{games} {hw}"] if games else []) + ([f"+{extra_pads} ovládač"] if extra_pads else [])
    return value, (f"🎮 v balíku {', '.join(parts)} (~{value} € pri predaji zvlášť)" if value else "")


def required_profit(value, name=""):
    """Minimálny zisk: 100 €, pri drahých veciach aspoň 10 % z ceny; pomaly predajné +40 €.
    Hodinky majú vlastnú hranicu: Apple Watch 80 €, Garmin 100 € (Epix/Venu/Instinct 130 €)."""
    if name.startswith("Apple Watch"):
        return max(WATCH_MIN_PROFIT, round(value * MIN_PROFIT_PCT))
    if name.startswith("Garmin"):
        return max(GARMIN_MIN_PROFIT, round(value * MIN_PROFIT_PCT)) + (GARMIN_SLOW_EXTRA if SLOW_RE.search(name) else 0)
    if value < 250:
        need = max(MIN_PROFIT_ABS, min(MIN_PROFIT, round(value * 0.3)))
    else:
        need = max(MIN_PROFIT, round(value * MIN_PROFIT_PCT))
    if name.startswith("Garmin"):
        need = max(need, GARMIN_MIN_PROFIT)
    return need + (SLOW_EXTRA if SLOW_RE.search(name) else 0)


MODEL_RE = re.compile(r"iph?one\s*(1[2-8])\s*(pro\s*max|pro|plus|mini|e)?\b|iphone\s*(17\s*)?air", re.I)
GB_RE = re.compile(r"\b(64|128|256|512)\s?gb|\b(1)\s?tb", re.I)
BAT_RE = re.compile(r"(\d{2,3})\s?%")


# ------------------------------------------------------------------ helpers
_blocked_until = 0.0
_offline = [0.0]          # čas začiatku výpadku internetu (0 = online)
_empty = [0]              # koľkokrát po sebe bola stránka bez inzerátov
_catchup = [True]         # po štarte / noci / výpadku prejdi viac strán, nech nič neujde
CATCHUP_PAGES = int(os.getenv("CATCHUP_PAGES", "12"))
_day = {"date": "", "alerts": 0, "offline_min": 0, "sent": False}
COOLDOWN = 600            # pri zablokovaní Bazošom pauza 10 minút
import threading
_tl = threading.local()                    # každé vlákno (hlavné, rýchla kontrola, Vinted) má vlastné spojenie
_lock = threading.Lock()
_alerted = {}                              # id -> čas: čo už odišlo do Telegramu (ochrana pred dvojitým upozornením)


def _session():
    s = getattr(_tl, "s", None)
    if s is None:
        s = _tl.s = requests.Session()
    return s


def fetch(url, quick=False):
    """Šetrné sťahovanie: krátka pauza pred každou požiadavkou, pri zablokovaní (403/429/503) dlhá pauza.
    quick=True: detail inzerátu / RSS / hodnotenia – kratšia pauza, lebo rozhodujú sekundy."""
    global _blocked_until
    if time.time() < _blocked_until:
        return None
    for attempt in range(2):
        time.sleep(1.2 + random.random())         # rovnaká pauza pre všetko – kratšia viedla k blokovaniu (14.12.)
        try:
            r = _session().get(url, headers=UA, timeout=20)
        except requests.RequestException as e:
            if isinstance(e, requests.ConnectionError):
                if not _offline[0]:
                    _offline[0] = time.time()
                    print(f"{time.strftime('%d.%m. %H:%M')} [!] bez internetu – čakám", file=sys.stderr)
                return None
            print(f"[!] sieť: {e.__class__.__name__}", file=sys.stderr)
            time.sleep(5)
            continue
        if _offline[0]:
            mins = int((time.time() - _offline[0]) // 60)
            print(f"{time.strftime('%d.%m. %H:%M')} internet je späť (výpadok {mins} min)", file=sys.stderr)
            if mins >= 10:
                send_telegram(f"⚠️ Bot bol {mins} min bez internetu (od {time.strftime('%H:%M', time.localtime(_offline[0]))}). "
                              "Inzeráty z tohto času mohli prísť neskoro.", preview=False)
            _offline[0] = 0.0
            _day["offline_min"] += mins
            if mins >= 2:
                _catchup[0] = True                    # dobehni inzeráty z času výpadku
        if r.status_code == 200:
            return r.text
        if r.status_code in (403, 429, 503):
            _blocked_until = time.time() + COOLDOWN
            print(f"[!] Bazoš brzdí (HTTP {r.status_code}) – pauza {COOLDOWN // 60} min", file=sys.stderr)
            return None
        print(f"[!] HTTP {r.status_code}: {url[:60]}", file=sys.stderr)
        time.sleep(3)
    return None


def forget(state, key, prev):
    """Inzerát sa nepodarilo spracovať / poslať -> v ďalšom kole sa skúsi znova."""
    if prev is None:
        state.pop(key, None)
    else:
        state[key] = prev


def interrupted():
    """True, keď práve nie je internet alebo Bazoš brzdí (detail sa nenačítal naozaj)."""
    return bool(_offline[0]) or time.time() < _blocked_until


def few_new(items, state):
    """True = na strane nie je ani jeden nový inzerát -> ďalšie strany netreba.
    (Predtým stačilo pár videných – topované inzeráty ale zaplnia prvú stranu a nové sa ocitnú na 2.–3. strane.)"""
    return not any(it["id"] not in state for it in items)


def parse_list(html, base):
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for box in soup.select("div.inzeraty"):
        a = box.select_one("h2.nadpis a") or box.select_one("h2 a")
        if not a:
            continue
        href = a.get("href", "")
        m = re.search(r"/inzerat/(\d+)/", href)
        if not m:
            continue
        price_txt = (box.select_one(".inzeratycena") or {}).get_text(" ", strip=True) if box.select_one(".inzeratycena") else ""
        price = int(re.sub(r"[^\d]", "", price_txt) or 0)
        loc = box.select_one(".inzeratylok")
        loc = re.sub(r"\s+", " ", loc.get_text(" ", strip=True)) if loc else ""
        popis = box.select_one(".popis")
        out.append({
            "id": m.group(1),
            "url": href if href.startswith("http") else base + href,
            "title": a.get_text(strip=True),
            "price": price,
            "loc": loc,
            "snippet": popis.get_text(" ", strip=True) if popis else "",
        })
    return out


_detail_cache = {}


def detail_page(url):
    """(text popisu, lokalita) z detailu inzerátu; 10 min si pamätá, aby sa ten istý inzerát nesťahoval dvakrát."""
    c = _detail_cache.get(url)
    if c and time.time() - c[0] < 600:
        return c[1], c[2]
    html = fetch(url, quick=True)
    if not html:
        return "", ""
    soup = BeautifulSoup(html, "html.parser")
    d = soup.select_one(".popisdetail")
    text = re.sub(r"\s+", " ", d.get_text(" ", strip=True)) if d else ""
    loc = ""
    full = soup.get_text(" ", strip=True)
    m = re.search(r"Lokalita:?\s*(.{0,80})", full)
    if m:
        psc = re.search(r"(\d{3})\s?(\d{2})", m.group(1))
        if psc:
            town = re.sub(r"[\d:]+", " ", m.group(1)[psc.end():psc.end() + 40]).split("  ")[0].strip()
            town = re.split(r"\s(Videlo|Vidělo|Meno|Cena|Pridané)\b", town)[0].strip() or "?"
            loc = f"{town} {psc.group(1)} {psc.group(2)}"
    # Bazoš nemá na profil obyčajný odkaz: <span onclick="odeslatakci('rating','20369255','21147828','Diana')">
    oc = re.search(r"odeslatakci\(\s*'rating'\s*,\s*'(\d+)'\s*,\s*'(\d+)'\s*,\s*'([^']*)'", html)
    link = (f"https://www.bazos.sk/hodnotenie.php?idmail={oc.group(1)}&idphone={oc.group(2)}"
            f"&jmeno={requests.utils.quote(oc.group(3))}") if oc else ""
    if oc:
        form = soup.find("input", attrs={"name": "postv1"})
        form = form.find_parent("form") if form else None
        _rating_form[link] = (form.get("action") or "", [i.get("name") for i in form.find_all("input") if i.get("name")],
                              oc.groups()) if form else None
    ph = re.search(r"Telef[oó]n:?\s*(\+?421\s?|0)(\d{3})\s?(\d{3})\s?(\d{3})", full)
    _seller[url] = (link, f"0{ph.group(2)}{ph.group(3)}{ph.group(4)}" if ph else "")
    if len(_detail_cache) > 300:
        _detail_cache.clear()
        _seller.clear()
    _detail_cache[url] = (time.time(), text, loc)
    return text, loc


# ---- podvodníci: ručne blokovaní (telefón / časť odkazu na profil) + automaticky podľa zlých hodnotení
_seller = {}                                   # url inzerátu -> (odkaz na hodnotenia predajcu, telefón)
BLOCK_FILE = Path(__file__).with_name("blokovani.txt")   # jeden telefón alebo kus odkazu na riadok
BLOCK_DEFAULT = {"0944809753",                 # „Peter“, Bratislava – 2× hodnotený ako podvodník (12/2026)
                 "0940134875"}                 # „Ive“, Bratislava – falošné PS5, pýta zálohu (12/2026)
BAD_RATING = re.compile(r"podvod|scam|neposlal|nepošle|neposle|nekupujte|z[aá]loh\w*\s+(dopredu|vopred)|pozor\s+na|"
                        r"nedoru[cč]|okradn|zlodej", re.I)
_rating_cache = {}
_rating_form = {}              # odkaz -> (action formulára, názvy polí, (id1, id2, meno)) – záloha, keby GET nestačil
RATING_TTL = 2 * 3600          # podvodníci dostanú zlé hodnotenia za pár hodín – nepamätať si „čistého“ predajcu dlho


def blocked_list():
    try:
        extra = {ln.strip().replace(" ", "") for ln in BLOCK_FILE.read_text(encoding="utf-8").splitlines()
                 if ln.strip() and not ln.startswith("#")}
    except OSError:
        extra = set()
    return BLOCK_DEFAULT | extra


def _seller_ids(link):
    """Stále ID predajcu z odkazu na hodnotenia (idmail=…, idphone=…) – rovnaké pre všetky jeho inzeráty."""
    return re.findall(r"id(?:mail|phone)=\d+", link or "")


def block_remember(phone, link, why):
    """Automaticky zablokovaného predajcu zapíše do blokovani.txt – platí aj po reštarte a pre jeho ďalšie inzeráty."""
    new = [x for x in ([phone] if phone else []) + _seller_ids(link) if x not in blocked_list()]
    if not new:
        return
    try:
        with BLOCK_FILE.open("a", encoding="utf-8") as f:
            f.write(f"# {time.strftime('%d.%m.%Y')} auto: {why}\n" + "".join(x + "\n" for x in new))
    except OSError:
        pass


def _is_rating_page(html):
    return bool(html) and re.search(r"hodnotenia\s+u[zž][ií]vate[lľ]a|nikto\s+zatia[lľ]", html, re.I) is not None


def rating_page(link):
    """Stránka hodnotení predajcu. Najprv GET s ID z onclick, keď to nie je jeho profil, odošle formulár ako prehliadač."""
    html = fetch(link, quick=True)
    if _is_rating_page(html):
        return html
    f = _rating_form.get(link)
    if not f or time.time() < _blocked_until:
        return None
    action, names, (a, b, name) = f
    data = {n: "" for n in names}
    vals = ["rating", a, b, name]
    keys = [n for n in names if not n.startswith("postv")][:1] + [n for n in names if n.startswith("postv")]
    data.update(dict(zip(keys, vals)))
    url = action if action.startswith("http") else "https://www.bazos.sk/" + action.lstrip("/") if action else link
    try:
        time.sleep(1.2 + random.random())
        r = _session().post(url, data=data, headers=UA, timeout=20)
        if r.status_code == 200 and _is_rating_page(r.text):
            return r.text
    except requests.RequestException:
        pass
    return None


def seller_bad(url, fetch_ok=True):
    """(\"block\", dôvod) = neposielať · (\"warn\", dôvod) = poslať s varovaním · None = v poriadku.
    fetch_ok=False: len blokovaní a už známe hodnotenia (bez sťahovania – upozornenie nečaká)."""
    if url not in _seller:
        detail_page(url)
    link, phone = _seller.get(url, ("", ""))
    ids = _seller_ids(link)
    for b in blocked_list():
        if (phone and b == phone) or (link and b in link) or b in ids:
            return "block", f"blokovaný predajca {b}"
    if not link:
        print(f"{time.strftime('%d.%m. %H:%M')} [!] hodnotenia: odkaz na profil sa nenašiel ({url[-40:]})", file=sys.stderr)
        return None
    c = _rating_cache.get(link)
    fresh = c and time.time() - c[0] < RATING_TTL
    if not fresh and not fetch_ok:
        return None
    if not fresh:
        html = rating_page(link)
        if not html:                                           # nestiahlo sa – nepamätať si ako „čistý“, skúsi sa znova
            print(f"{time.strftime('%d.%m. %H:%M')} [!] hodnotenia sa nestiahli: {link[-60:]}", file=sys.stderr)
            return None
        txt = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
        parts = re.split(r"Hodnotenie od:", txt)[:-1]          # každá časť končí textom jedného hodnotenia
        hits = [BAD_RATING.search(p[-400:]) for p in parts]
        bad = [m.group(0) for m in hits if m]
        m = re.search(r"hodnotenia\s+u[zž][ií]vate[lľ]a\s*\((\d+)\)", txt, re.I)
        total = int(m.group(1)) if m else len(parts)
        c = (time.time(), len(bad), max(total, len(bad)), bad[0] if bad else "")
        if len(_rating_cache) > 500:
            _rating_cache.clear()
        _rating_cache[link] = c
    _, nbad, total, word = c
    if not nbad:
        return None
    if nbad * 2 > total:                                       # väčšina hodnotení je zlá = podvodník
        if phone:
            BLOCK_DEFAULT.add(phone)
        block_remember(phone, link, f"zlé hodnotenia {nbad} z {total}")
        return "block", f"zlé hodnotenia {nbad} z {total} („{word}“)"
    return "warn", f"⚠️ predajca má zlé hodnotenie {nbad} z {total} („{word}“) – pozri profil"


def detail_text(url):
    return detail_page(url)[0]


# Okresy, ktoré bot vynecháva: Komárno, Dunajská Streda, Rimavská Sobota, Lučenec, Veľký Krtíš, Rožňava, Senica/Skalica (Záhorie)
EXCLUDE_PSC = {
    "945", "946", "947",          # Komárno, Kolárovo, Hurbanovo
    "929", "930", "931",          # Dunajská Streda, Veľký Meder, Šamorín
    "979", "980",                 # Rimavská Sobota, Hnúšťa, Tisovec
    "984", "985", "986",          # Lučenec, Fiľakovo
    "990", "991", "992",          # Veľký Krtíš, Modrý Kameň, Dolná Strehová
    "048", "049",                 # Rožňava, Dobšiná
    "905", "906",                 # Senica + dediny okolo (Sobotište, Jablonica, Brezová…)
    "908", "909",                 # Šaštín, Kúty, Holíč, Gbely, Skalica (Záhorie – ďaleko)
}


def region(loc):
    """Vráti (oblasť, náklady elektronika, náklady auto, režim) alebo None (východ SK / neznáme PSČ).
    režim: 'osobne' = domáca zóna, 'znami' = Bratislavský kraj (kúpia známi), 'posta' = zvyšok západu a stredu."""
    m = re.search(r"(\d{3})\s?\d{2}\s*$", loc)
    if not m:
        return None
    p3 = m.group(1)
    if p3 in EXCLUDE_PSC:
        return None                                                  # vylúčené okresy (ďaleko / nechcem)
    town = re.sub(r"\s*\d{3}\s?\d{2}\s*$", "", loc).strip() or p3
    if p3 in REGIONS:
        area, cost = REGIONS[p3]
        return area, cost, cost, "osobne"
    if p3[:2] == "04" and re.match(r"ko[sš]ice", town, re.I):        # iba mesto Košice (nie okolie)
        return "Košice", KE_COST, None, "kosice"
    if p3[0] == "8" or p3 in ("900", "901", "902", "903"):          # Bratislavský kraj
        return town, BA_COST, CAR_BA_COST, "znami"
    if p3[0] == "9" or p3[:2] in ("01", "02", "03"):                 # zvyšok západu a stredu
        return town, POST_COST, CAR_FAR_COST, "posta"
    return None                                                      # východ (04x–09x)


# ---- reálne predajné ceny zo štatistického bota (GitHub) – „istá“ cena, za ktorú sa model naozaj predáva
SOLD_URL = os.getenv("SOLD_URL", "https://raw.githubusercontent.com/redblacck4-code/bazos-statistiky/main/data/predajne_ceny.json")
SOLD_CACHE = Path(__file__).with_name("predajne_ceny.json")
SOLD_MIN_N = int(os.getenv("SOLD_MIN_N", "5"))      # aspoň toľko predajov, aby sme cene verili
_sold = {"t": 0.0, "ceny": {}}


def sold_price(name):
    """(cena, počet) – medián reálnych predajov za 45 dní, alebo None. Obnovuje sa každých 6 h."""
    if time.time() - _sold["t"] > 6 * 3600:
        _sold["t"] = time.time()
        data = None
        try:
            r = requests.get(SOLD_URL, timeout=15)
            if r.status_code == 200:
                data = r.json()
                SOLD_CACHE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        if data is None:
            try:
                data = json.loads(SOLD_CACHE.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        _sold["ceny"] = data.get("ceny") or {}
    e = _sold["ceny"].get(name)
    if not e or not e.get("cena") or (e.get("n") or 0) < SOLD_MIN_N:
        return None
    return int(e["cena"]), int(e["n"])


HEU_FILE = Path(__file__).with_name("heureka_data.json")   # ceny NOVÝCH kusov (heureka.py, každú noc)
HEU_CAP = float(os.getenv("HEUREKA_CAP", "0.85"))           # bazár nepredáš drahšie ako 85 % novej ceny
_heu_cache = {"mtime": None, "ceny": {}}


def heureka_new(name):
    """Cena nového kusu na Heureke – medián posledných 3 dní (jeden chybný deň neprepíše cenu), alebo None."""
    try:
        mt = HEU_FILE.stat().st_mtime
        if mt != _heu_cache["mtime"]:
            dni = json.loads(HEU_FILE.read_text(encoding="utf-8")).get("dni", {})
            last = [dni[d] for d in sorted(dni)[-3:]]
            keys = {k for d in last for k in d}
            ceny = {}
            for k in keys:
                v = sorted(d[k] for d in last if k in d)
                ceny[k] = v[len(v) // 2]
            _heu_cache.update(mtime=mt, ceny=ceny)
    except Exception:
        return None
    return _heu_cache["ceny"].get(name)


PRICES_FILE = Path(__file__).with_name("ceny.json")   # automaticky prepočítané ceny (python ceny.py)
_prices = {"mtime": None, "data": {}}
TREND_URL = "https://raw.githubusercontent.com/redblacck4-code/bazos-statistiky/main/data/web.json"
TREND_MIN = 0.85                 # najviac −15 %; zdraženie sa nepoužíva (opatrnosť pri nákupe)
_trend = {"t": 0, "data": {}, "mkt": {}}
MKT_RATIO = float(os.getenv("MKT_RATIO", "2"))       # pomer ponuka/predaje aspoň 2× vyšší ako bežne na trhu = nasýtený model
SLOW_DAYS = float(os.getenv("SLOW_DAYS", "10"))      # medián dní do predaja, od ktorého chceme vyšší zisk
OLD_DAYS = float(os.getenv("OLD_DAYS", "3"))         # inzerát visí aspoň toľko dní -> predajca je ochotnejší zjednávať
OLD_GAP = int(os.getenv("OLD_GAP", "130"))          # o koľko € môže chýbať do hranice pri starom zlacnenom inzeráte


def trend(name):
    """Denný trend zo štatistík: o koľko zlacneli predaje modelu od nedeľného prieskumu (1.0 = bez zmeny)."""
    if time.time() - _trend["t"] > 3 * 3600:
        _trend["t"] = time.time()
        try:
            d = requests.get(TREND_URL, timeout=20).json()
            _trend["data"] = {x["m"]: x["tr"] for x in d.get("modely", []) if x.get("tr")}
            _trend["mkt"] = {x["m"]: (x.get("act") or 0, max(x.get("sold") or 0, x.get("n30") or 0), x.get("days"))
                             for x in d.get("modely", [])}
            rs = sorted(a / s for a, s, _ in _trend["mkt"].values() if a >= 8 and s >= 1)
            _trend["med"] = rs[len(rs) // 2] if rs else None      # bežný pomer na Bazoši (~2,7: väčšina inzerátov visí dlho)
        except Exception:
            pass                     # bez siete ostane posledný známy trend
    best = None
    for m in _trend["data"]:
        if (name == m or name.startswith(m + " ")) and (best is None or len(m) > len(best)):
            best = m
    f = _trend["data"].get(best, 1.0) if best else 1.0
    return max(TREND_MIN, f) if f < 0.98 else 1.0


def market_state(name):
    """(v ponuke, predaných za 30 dní, medián dní do predaja) zo štatistík, alebo None."""
    trend(name)                                       # obnoví dáta (raz za 3 h)
    best = None
    for m in _trend["mkt"]:
        if (name == m or name.startswith(m + " ")) and (best is None or len(m) > len(best)):
            best = m
    return _trend["mkt"].get(best) if best else None


def adjust_market(ev):
    """Nasýtený trh: veľa kusov v ponuke oproti predajom -> predáš lacnejšie; pomalý predaj -> chceme vyšší zisk.
    Upraví ev na mieste (hodnota, zisk, poznámky) a vráti príplatok k požadovanému zisku."""
    st = market_state(ev["name"])
    if not st:
        return 0
    act, sold, days = st
    extra = 0
    ratio = act / max(sold, 1)
    med = _trend.get("med")
    if med and act >= 8 and ratio >= MKT_RATIO * med:
        f = 0.92 if ratio < 3 * med else 0.88
        cut = round(ev["value"] * (1 - f))
        ev["value"] -= cut
        ev["profit"] -= round(cut * SELL_FACTOR)
        ev["notes"].append(f"⚠️ {act} v ponuke, {sold} predaných/30 dní – predáš lacnejšie (−{cut} €)")
    if days and days >= SLOW_DAYS and not SLOW_RE.search(ev["name"]):
        extra = 30
        ev["notes"].append(f"⚠️ predaj trvá ~{days:.0f} dní (chcem o 30 € vyšší zisk)")
    return extra


def market_prices():
    """Trhové ceny z ceny.json (ak existuje); znovu načíta, keď sa súbor zmení."""
    try:
        mt = PRICES_FILE.stat().st_mtime
    except OSError:
        return {}
    if mt != _prices["mtime"]:
        try:
            d = json.loads(PRICES_FILE.read_text(encoding="utf-8"))
            data = d.get("ceny", {})
            if d.get("v") != 2:      # starý formát = už reálna predajná cena -> prepočítaj na "bežnú" (predaj ~7 % pod ňou)
                data = {k: round(v / SELL_FACTOR / 5) * 5 for k, v in data.items()}
            _prices["data"] = data
        except Exception:
            _prices["data"] = {}
        _prices["mtime"] = mt
    return _prices["data"]


def estimate(title, text, raw=False):
    """Vráti (názov, bežná cena, poznámky) alebo None. Cenu prepíše trhová z ceny.json (ak je)."""
    r = _estimate_raw(title, text)
    if r and r[0].startswith("DJI") and not DRONES_ON:
        return None                                     # drony nesledujeme
    if r and r[0].startswith(SKIP_MODELS):
        return None                                     # Nintendo, Steam Deck – takmer sa nepredávajú
    if r and not raw and (r[0].startswith(("Galaxy S23", "iPad", "Mac mini", "iMac")) or r[0] in ("Galaxy S24 FE", "Galaxy Z Flip 7 FE")):
        return None                                     # S23, S24 FE, Flip 7 FE, iPady (aj klávesnice), Mac mini a iMac – nekupujem, neposielať
    if r and not raw:
        mp = market_prices().get(r[0])
        if mp:
            tf = trend(r[0])
            return r[0], int(round(mp * tf)), r[2] + ([f"📉 trh od nedele {round((tf - 1) * 100)} %"] if tf < 1 else [])
    return r


OTHER_BRAND = re.compile(r"\b(honor|huawei|xiaomi|redmi|poco|oppo|oneplus|one\s*plus|vivo|realme|motorola|moto\s*g|"
                         r"pixel|nothing\s*phone|lenovo|asus|zte|nokia|sony\s*xperia|tcl|infinix|tecno|ulefone|doogee)\b", re.I)
OUR_BRAND = re.compile(r"iphone|apple|macbook|samsung|galaxy|playstation|ps5|xbox|nintendo|steam\s*deck|garmin|dji|airpods|ipad", re.I)


_NORM = [(re.compile(r"\b(?:i|aj|ay)\s+ph?one\b", re.I), "iphone"), (re.compile(r"\bip?hone(?=\d)", re.I), "iphone "),
         (re.compile(r"\bmac\s+book\b", re.I), "macbook"), (re.compile(r"\bplay\s+station\b", re.I), "playstation"),
         (re.compile(r"\bmac\s*book(?=air|pro)", re.I), "macbook "), (re.compile(r"\bapple\s*watch(?=\d)", re.I), "apple watch ")]
_IPH_FALLBACK = re.compile(r"(?:iphone|model)\D{0,20}?\b(1[2-8])\s*(pro\s*max|pro|plus|mini|e)?\b", re.I)


BRAND_HINT = re.compile(r"iphone|macbook|galaxy|samsung|playstation|ps\s?5|xbox|nintendo|switch|steam\s*deck|"
                        r"garmin|apple\s*watch|airpods|ipad|\bdji\b|mac\s*mini|imac", re.I)


# nadpis jasne pomenúva model, ktorý nesledujeme (Galaxy A37, Tab, iPhone 11…) – popis ("výmena za S25 Ultra") vtedy nečítame
UNTRACKED_TITLE = re.compile(
    r"\b(?:galaxy|samsung)\b.{0,20}?\b(?:[amfj]\d{1,3}s?|tab|note\s?\d*|xcover|watch\s?\d*|buds\d*|s2[0-2])\b"
    r"|\bgalaxy\s*z?\s*(?:fold|flip)\s*[1-4]\b"
    r"|\biph?one\s*(?:[4-9]|1[01]|se|x[rs]?)\b", re.I)


def normalize(s):
    for rx, rep in _NORM:
        s = rx.sub(rep, s)
    return s


def _estimate_raw(title, text):
    """Vráti (názov, bežná cena, poznámky) alebo None."""
    notes = []
    title, text = normalize(title), normalize(text or "")
    if OTHER_BRAND.search(title) and not OUR_BRAND.search(title):
        return None                        # iná značka (Honor, Xiaomi…) – v popise len prirovnanie "ako Fold"
    c = console_estimate(title)
    if c:
        return c[0], c[1], notes
    tl = title.lower()
    if UNTRACKED_TITLE.search(tl) and not MODEL_RE.search(tl) and not any(re.search(rx, tl, re.I) for rx, _, _ in OTHER):
        return None                        # nadpis = nesledovaný model; výmena/porovnanie v popise sa neráta
    t = f"{title} {text}".lower()
    m = MODEL_RE.search(tl)                          # model z nadpisu má prednosť pred popisom
    if not m:
        for rx, name, value in OTHER:                # Samsung/Mac/hodinky v nadpise prebijú iPhone v popise
            if re.search(rx, tl, re.I):
                return name, value, notes
        m = MODEL_RE.search(t)
    if not m and "iphone" in t:
        m = _IPH_FALLBACK.search(t)                # "Predám iPhone … Model: 15 Pro"
    if m:
        if m.group(1):
            model = m.group(1) + (" " + re.sub(r"\s+", " ", m.group(2).lower()) if m.group(2) else "")
            model = model.replace("16 e", "16e").replace("17 e", "17e")
        else:
            model = "air"
        prices = IPHONE.get(model)
        if not prices:
            return None
        g = GB_RE.search(t)
        gb = (1024 if g.group(2) else int(g.group(1))) if g else None
        if gb is None:                                   # "14 Pro Max 256" bez "GB"
            g2 = re.search(r"\b(128|256|512)\b(?!\s*(€|eur|,-|e\b|%|mah|hz|km|x))", t)
            gb = int(g2.group(1)) if g2 else None
        if gb is None or gb not in prices:
            if gb is not None and gb < min(prices):
                return None          # 64 GB a pod – ignorujeme
            gb = min(prices)
            notes.append("GB neuvedené – rátam s najnižšou")
        pretty = model.replace("pro max", "Pro Max").replace("pro", "Pro").replace("plus", "Plus").replace("air", "Air")
        name = f"iPhone {pretty} {str(gb) + ' GB' if gb < 1024 else '1 TB'}"
        return name, prices[gb], notes
    for src in (title.lower(), t):                   # najprv nadpis – popis často spomína iné modely
        for rx, name, value in OTHER:                # ("vymením za Fold 8", "lepší ako S24"…)
            if re.search(rx, src, re.I):
                return name, value, notes
    return None


# ---- pamäť MacBookov a Samsungov (bežná cena platí pre základnú konfiguráciu)
_RAM = re.compile(r"\b(8|16|18|24|32|36|48|64)\s?gb?\s*(ram|rám|unified|/|,|\s*a\b)|\b(8|16|18|24|32|36|48|64)\s*/\s*(256|512|1|2)(?!\d)", re.I)
_SSD = re.compile(r"\b(256|512)\s?gb\s*(ssd|disk|úložisk|ulozisk)?|\b(256|512)\s?g\s*(ssd|disk)|\b([124])\s?tb\b", re.I)
_SAM_GB = re.compile(r"\b(128|256|512)\s?gb|\b(1)\s?tb\b", re.I)


def mem_info(name, t):
    """(ram, ssd v GB) pre MacBook, (None, kapacita) pre Samsung; None = neuvedené."""
    if name.startswith("MacBook"):
        r = _RAM.search(t)
        ram = int(r.group(1) or r.group(3)) if r else None
        d = _SSD.search(t)
        ssd = (int(d.group(1) or d.group(3)) if d.group(1) or d.group(3) else int(d.group(5)) * 1024) if d else None
        if ssd is None and r and r.group(4):
            ssd = int(r.group(4)) * (1024 if r.group(4) in ("1", "2") else 1)
        return ram, ssd
    if name.startswith("Galaxy"):
        g = _SAM_GB.search(t)
        return None, (1024 if g and g.group(2) else int(g.group(1))) if g else None
    return None, None


def mem_known(name, t):
    ram, ssd = mem_info(name, t)
    if name.startswith("MacBook"):
        return ram is not None and ssd is not None
    if name.startswith("Galaxy"):
        return ssd is not None
    return True


def mem_adjust(name, t):
    """Príplatok/zrážka k bežnej cene podľa pamäte + poznámka. Neuvedené = základná konfigurácia."""
    ram, ssd = mem_info(name, t)
    adj, note = 0, []
    if name.startswith("MacBook"):
        pro = re.search(r"Pro/Max|M[1-5] Pro", name)
        base_ram = 16 if (pro or re.search(r"M[45]", name)) else 8
        if re.search(r"M[45] Pro/Max", name):
            base_ram = 24          # M4/M5 Pro má základ 24 GB
        elif "M3 Pro/Max" in name:
            base_ram = 18          # M3 Pro má základ 18 GB
        base_ssd = 512 if (pro or name.startswith("MacBook Pro 14")) else 256
        if ram and ram > base_ram:
            adj += {16: 60, 18: 60, 24: 90, 32: 120, 36: 120}.get(ram, 150) if base_ram == 8 else \
                   {24: 60, 32: 90, 36: 90}.get(ram, 120)
        if ssd and ssd > base_ssd:
            adj += 60 if ssd == base_ssd * 2 else (120 if ssd == base_ssd * 4 else 180)
        if ram or ssd:
            note.append(f"{ram or '?'} GB RAM / {('%d TB' % (ssd // 1024)) if ssd and ssd >= 1024 else (str(ssd) + ' GB' if ssd else '?')}"
                        + (f" (+{adj} €)" if adj else ""))
        else:
            note.append("RAM/SSD neuvedené – rátam so základnou")
    elif name.startswith("Galaxy") and not re.search(r"Fold|Flip", name):
        base = 128 if " FE" in name else 256
        if ssd:
            adj = {128: -30, 256: 0, 512: 40, 1024: 90}.get(ssd, 0) - (0 if base == 256 else {128: -30, 256: 0}.get(base, 0))
            if base == 128 and ssd == 256:
                adj = 30
            note.append(f"{ssd if ssd < 1024 else 1024} GB" + (f" ({'+' if adj > 0 else ''}{adj} €)" if adj else ""))
        else:
            note.append("kapacita neuvedená – rátam s 256 GB" if base == 256 else "kapacita neuvedená")
    return adj, note


def evaluate(item, text, repair_ok=None):
    """repair_ok: povoliť opraviteľné vady (Face ID, kamera…) – pre kanál na opravy. None = podľa nastavenia."""
    if repair_ok is None:
        repair_ok = REPAIR_ON
    full = f"{item['title']} {text}"
    if PHOTO_SCAM.search(full) or TITLE_PHOTO.search(item["title"]) or TITLE_ACCESSORY.search(item["title"]):
        return None
    if neg_search(ALWAYS_EXCLUDE if repair_ok else HARD_EXCLUDE, full):
        return None
    est = estimate(item["title"], text)
    if not est:
        return None
    name, value, notes = est
    sp = sold_price(name)
    if sp and sp[0] < value * SELL_FACTOR:          # reálne sa predáva lacnejšie, než by sme odhadli
        value = round(sp[0] / SELL_FACTOR)
        notes.append(f"podľa {sp[1]} reálnych predajov ~{sp[0]} €")
    madj, mnote = mem_adjust(name, full)
    value += madj
    notes += mnote
    hkey = name                                        # iPhone má kapacitu v názve, Samsung ju dostane tu
    if name.startswith("Galaxy"):
        ssd = mem_info(name, full)[1] or (128 if name.endswith(" FE") else 256)
        hkey = f"{name} {ssd // 1024} TB" if ssd >= 1024 else f"{name} {ssd} GB"
    hn = heureka_new(hkey)
    if hn and value * SELL_FACTOR > HEU_CAP * hn:      # nový kus v obchode je lacnejší – bazár pôjde za ním
        value = round(HEU_CAP * hn / SELL_FACTOR)
        notes.append(f"🛒 nový v obchode ~{hn} € (Heureka) – rátam predaj max ~{round(HEU_CAP * hn)} €")
    if too_cheap_console(name, value, item["price"], text):
        return None
    if is_accessory_or_bundle(name, item["title"], item["price"], value):
        return None
    repair, broken = 0, False
    for rx, cost, label in DAMAGE:
        if neg_search(rx, full):
            if label == "zadné sklo" and LASER_GLASS.match(name):
                return None                  # zadné sklo len laserom (iPhone 13 a starší, 14 Pro) – nerobíme
            cost = samsung_repair(name, label, cost)
            if cost is None:
                return None                  # Fold/Flip displej – drahé a riskantné, nerobíme
            repair += cost
            notes.append(f"{label} (−{cost} €)")
            broken = broken or label in ("displej", "zadné sklo")
    if repair_ok and neg_search(FAULT_RX, full):
        repair += REPAIR_FAULT_COST
        notes.append(f"⚠️ vada – Face ID/kamera/nabíjanie… over (−{REPAIR_FAULT_COST} €)")
        broken = True
    bats = [int(b) for b in BAT_RE.findall(full) if 50 <= int(b) <= 100]
    phone = name.startswith(("iPhone", "Galaxy"))
    if bats and not phone:
        notes.append(f"batéria {bats[0]} %" + (" – over" if bats[0] < 80 else ""))   # MacBook/hodinky: batéria nie je oprava
    elif bats and bats[0] < REPAIR_BAT_LIMIT:
        repair += REPAIR_BAT_COST
        notes.append(f"batéria {bats[0]} % (−{REPAIR_BAT_COST} €)")
        broken = True
    elif bats and bats[0] < 85:
        repair += 30
        notes.append(f"batéria {bats[0]} % (−30 €)")
    elif bats:
        notes.append(f"batéria {bats[0]} %")
    if item["price"] < 0.12 * value:
        return None                          # 7 € za „iPhone“ = puzdro, sklo, krabica…
    if item["price"] < 0.35 * value:
        notes.append("⚠️ podozrivo lacné – over si to")
    bonus, btxt = console_extras(name, full)
    if bonus:
        notes.append(btxt)
    profit = round(value * SELL_FACTOR + bonus - item["price"] - repair)
    return {"name": name, "value": value, "repair": repair, "profit": profit, "notes": notes, "broken": broken}


SIGNATURE = os.getenv("SELLER_NAME", "Andrej")


# ---- „Skús zjednať“: kusy tesne pod hranicou zisku, kde je predajca ochotný pustiť
NEGOTIATE_GAP = int(os.getenv("NEGOTIATE_GAP", "50"))      # o koľko € môže chýbať do hranice
NEGOTIATE_RE = re.compile(r"dohod|rokova|zjedna|\bjedna[tť]|zľav|zlav|nie\s+je\s+konečn|nie\s+je\s+konecn|"
                          r"ponúknite|ponuknite|vaše\s+ponuky|vase\s+ponuky|rýchl\w*\s+jednan|rychl\w*\s+jednan|\bvb\b|"
                          r"súrne|surne|urgent|musím\s+predať|musim\s+predat|sťahovan|stahovan", re.I)


def negotiable(prev, price, text):
    """Predajca už zlacnil, alebo v inzeráte píše, že sa dá dohodnúť."""
    return (prev is not None and price < prev) or bool(NEGOTIATE_RE.search(text or ""))


def negotiate_offer(price, missing):
    """Cena, pri ktorej by to už bol obchod (zaokrúhlené nadol na 5 €). None = nereálna ponuka."""
    offer = int((price - missing) // 5 * 5)
    return offer if offer >= 0.82 * price else None


def offer_price(price):
    """Ponuka ~10 % pod cenou, zaokrúhlená na 5 €."""
    return max(5, int(round(price * 0.9 / 5.0)) * 5)


def seller_questions(name, text):
    """Otázky presne podľa typu zariadenia; vynechá to, čo už je v popise."""
    t = text.lower()
    n = name.lower()
    has_bat = bool(re.search(r"(\d{2,3})\s?%", t))
    q = []
    if n.startswith("iphone") or "ipad" in n:
        if not has_bat:
            q.append("aký je stav batérie v %")
        if "icloud" not in t:
            q.append("či je odhlásený z iCloudu")
        if n.startswith("iphone") and not re.search(r"face\s*id", t):
            q.append("či funguje Face ID")
        q.append("či nebol opravovaný (displej, batéria)")
    elif any(k in n for k in ("macbook", "mac mini", "imac")):
        if "macbook" in n and not re.search(r"cykl", t):
            q.append("koľko cyklov má batéria")
        q.append("či je odhlásené Apple ID a nie je na ňom firemný profil (MDM)")
    elif any(k in n for k in ("galaxy", "pixel", "xiaomi")):
        if not has_bat:
            q.append("v akom stave je batéria")
        q.append("či je odhlásený z Google účtu")
        q.append("či nebol opravovaný")
    elif "watch" in n:
        if not has_bat:
            q.append("aký je stav batérie")
        q.append("či sú odpojené od účtu")
    elif "garmin" in n:
        q.append("koľko dní vydrží batéria")
        q.append("či sú odpojené od Garmin Connect účtu")
    elif "airpods" in n:
        q.append("či sú originál a máte k nim doklad o kúpe")
    elif any(k in n for k in ("ps5", "steam deck", "switch", "dualsense", "xbox")):
        if "dualsense" in n:
            q.append("či nemá drift páčok")
        else:
            q.append("či konzola nie je zabanovaná")
            q.append("či ovládače nemajú drift")
    elif "rtx" in n or n.startswith("rx "):
        q.append("či sa na nej ťažilo")
        q.append("či máte doklad o kúpe / platí ešte záruka")
    elif "dji" in n:
        q.append("či mal dron niekedy pád")
        q.append("či je odpojený od DJI účtu")
        q.append("koľko má batérií a cyklov")
    else:
        q.append("či je všetko plne funkčné")
    return q


def seller_message(item, ev, text, mode="osobne"):
    qs = seller_questions(ev["name"], text)
    if len(qs) > 1:
        q_txt = " Chcel by som sa spýtať, " + ", ".join(qs[:-1]) + " a " + qs[-1] + "."
    elif qs:
        q_txt = " Chcel by som sa spýtať, " + qs[0] + "."
    else:
        q_txt = ""
    if mode == "posta":
        return (f"Dobrý deň, je inzerát na {ev['name']} ešte aktuálny? Ak áno, mám záujem. "
                f"Viete ho poslať Packetou alebo na dobierku? Ďakujem, {SIGNATURE}")
    return (f"Dobrý deň, je inzerát na {ev['name']} ešte aktuálny? Ak áno, mám záujem, "
            f"prídem osobne a zaplatím v hotovosti. Ďakujem, {SIGNATURE}")


TOP_PCT = float(os.getenv("TOP_PCT", "0.30"))     # 30 % a viac pod trhom = TOP ponuka
FAST_RE = re.compile(r"iphone|macbook|ps5|playstation|xbox|switch|steam deck|galaxy s2\d", re.I)


def top_banner(name, price, value):
    """Hlavička pre výnimočné ponuky (≥30 % pod trhom)."""
    if not value or price > (1 - TOP_PCT) * value:
        return ""
    pct = round((1 - price / value) * 100)
    fast = " · rýchlo predajné" if FAST_RE.search(name) else ""
    return f"🔥🔥 <b>TOP PONUKA – {pct} % pod trhom{fast}</b>\nBer hneď, dohodni stretnutie ešte dnes!\n"


def send_telegram(msg, preview=True, opravy=False, kanal=None):
    """preview: True/False, alebo URL inzerátu -> pod správou sa zobrazí jeho fotka.
    opravy=True: pošle do samostatného bota na opravy (TELEGRAM_TOKEN_OPRAVY / TELEGRAM_CHAT_ID_OPRAVY).
    Vráti True, keď Telegram správu prijal. Pri chybe skúsi znova bez fotky a nakoniec ako obyčajný text."""
    sfx = "_OPRAVY" if opravy else (f"_{kanal}" if kanal else "")
    token, chat = os.getenv("TELEGRAM_TOKEN" + sfx), os.getenv("TELEGRAM_CHAT_ID" + sfx)
    if kanal and not token:
        token = os.getenv("TELEGRAM_TOKEN")             # vlastný kanál môže používať aj hlavného bota (skupina)
    if not token or not chat:
        print(msg + "\n---")
        return True
    token, chat = token.strip("'\" "), chat.strip("'\" ")
    data = {"chat_id": chat, "text": msg, "parse_mode": "HTML"}
    if isinstance(preview, str):
        data["link_preview_options"] = json.dumps({"url": preview, "prefer_large_media": True})
    else:
        data["disable_web_page_preview"] = "false" if preview else "true"
    for attempt in range(4):
        try:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20)
            if r.ok:
                return True
            print(f"{time.strftime('%d.%m. %H:%M')} [!] Telegram {r.status_code}: {r.text[:150]}", file=sys.stderr)
            if r.status_code == 429:                          # príliš veľa správ naraz – počkaj, koľko Telegram chce
                try:
                    wait = int(r.json().get("parameters", {}).get("retry_after", 5))
                except ValueError:
                    wait = 5
                time.sleep(min(wait, 60) + 1)
                continue
            if "link_preview_options" in data:                # 1. záloha: bez fotky
                data.pop("link_preview_options")
                data["disable_web_page_preview"] = "true"
            elif "parse_mode" in data:                        # 2. záloha: obyčajný text bez formátovania
                data.pop("parse_mode")
                data["text"] = _html.unescape(re.sub(r"<[^>]+>", "", msg))
            else:
                return False
        except requests.RequestException as e:
            print(f"{time.strftime('%d.%m. %H:%M')} [!] Telegram: {e.__class__.__name__}", file=sys.stderr)
            time.sleep(5)
    return False


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def short_loc(loc):
    """'Galanta 925 22' -> 'Galanta'"""
    return re.sub(r"\s*\d{3}\s?\d{2}\s*$", "", loc or "").strip() or loc


_ids = []          # (čas, najvyššie ID na 1. strane) – z toho rýchlosť pribúdania inzerátov na Bazoši


def note_ids(items):
    """Zapamätá si najnovšie ID z 1. strany (ID na Bazoši rastú pre celý web rovnomerne)."""
    nums = [int(i["id"]) for i in items if str(i.get("id", "")).isdigit()]
    if nums:
        now = time.time()
        _ids.append((now, max(nums)))
        while _ids and now - _ids[0][0] > 1800:
            _ids.pop(0)


def listing_age(item_id):
    """Odhad, pred koľkými sekundami bol inzerát pridaný (podľa ID a rýchlosti pribúdania). None = nevieme."""
    if not str(item_id).isdigit() or len(_ids) < 2:
        return None
    (t0, i0), (t1, i1) = min(_ids), max(_ids, key=lambda x: x[1])
    if t1 - t0 < 120 or i1 <= i0:
        return None
    rate = (i1 - i0) / (t1 - t0)                       # inzerátov za sekundu na celom Bazoši
    return max(0, round((i1 - int(item_id)) / rate + (time.time() - t1)))


def age_note(item_id):
    a = listing_age(item_id)
    if a is None or a > 6 * 3600:
        return None
    return f"⏱ pridané asi pred {a} s" if a < 120 else f"⏱ pridané asi pred {round(a / 60)} min"


def short_notes(notes):
    """Len to, čo mení rozhodnutie: varovania, opravy, batéria, neuvedené GB."""
    keep = [n for n in notes if "⚠️" in n or "⏱" in n or "(−" in n or "(+" in n or "(-" in n or n.startswith("batéria")
            or "GB neuvedené" in n or "neuvedené" in n]
    return "; ".join(keep)


_STORAGE_RX = re.compile(r"\b(1|2)\s?TB\b|\b(64|128|256|512)\s?GB\b", re.I)


def headline(name, title=""):
    """'Galaxy S25' + pamäť z inzerátu -> 'Galaxy S25 · 256 GB' (ak je pamäť uvedená a nie je už v názve)."""
    m = _STORAGE_RX.search(title or "")
    if not m or re.search(r"\d\s?(GB|TB)", name, re.I):
        return name
    st = f"{m.group(1)} TB" if m.group(1) else f"{m.group(2)} GB"
    return f"{name} · {st}"


def compact_alert(icon, name, price, profit, value, url, where, notes="", prev=None, item_id=None, sell=None, title=""):
    """Notifikácia (12/2026 krátke riadky): názov, miesto + odkaz, cena, zisk, predaj, poznámky, číslo inzerátu."""
    top = value and price <= (1 - TOP_PCT) * value
    if top:
        icon = "🔥"
    sell = sell if sell is not None else round(value * SELL_FACTOR / 5) * 5
    drop = f"  <i>(zlacnené z {prev:.0f})</i>" if prev else ""
    pct = f"  (−{round((1 - price / value) * 100)} %)" if top else ""
    lines = [f"{icon} <b>{esc(headline(name, title))}</b>",
             f"📍 {esc(where)} · <a href=\"{url}\">Otvoriť inzerát</a>", "",
             f"💶 Cena      <b>{price:.0f} €</b>{drop}",
             f"✅ Zisk      <b>+{profit} €</b>{pct}",
             f"🏷 Predáš   ~{sell} €"]
    if notes:
        lines.append(f"⚠️ {esc(notes.replace('⚠️ ', ''))}")
    if item_id:
        lines += ["", f"📋 <code>{item_id}</code>"]
    return "\n".join(lines)


# =====================================================================
#                              VINTED
# =====================================================================
# Vinted sa kontroluje zriedkavo (predvolene ~každých 20 min), aby nás neblokoval.
VINTED_ON = os.getenv("VINTED_ON", "1") == "1"
VINTED_EVERY = int(os.getenv("VINTED_EVERY", "15"))   # každý N-tý beh (pri intervale 120 s = ~30 min)
VINTED_SHIP = int(os.getenv("VINTED_SHIP", "8"))      # poštovné odhadom (SK/CZ/PL) €
VINTED_VERIFY = int(os.getenv("VINTED_VERIFY", "5"))  # overenie elektroniky na Vinted €
VINTED_BASE = "https://www.vinted.sk"
# (hľadanie, cena do, cena od) – široké hľadania: všetky iPhony naraz, cena od odfiltruje kryty a príslušenstvo,
# takže každú minútu stačia 3 požiadavky a nový inzerát sa nájde hneď v najbližšom prechode
# Na Vinted len telefóny, hodinky a konzoly; MacBooky iba od predajcov zo Slovenska (CZ/PL klávesnica sa tu nepredá)
VINTED_QUERIES = [                 # 12/2026: na Vinted len iPhony, Samsungy, Apple Watch a MacBooky (menej požiadaviek = menšie riziko blokovania)
    ("iphone", 1200, 150),
    ("samsung galaxy", 1200, 150),
    ("apple watch", 700, 60),
    ("macbook", 1500, 250),         # MacBooky len od predajcov zo Slovenska (VINTED_SK_ONLY)
]
VINTED_SK_ONLY = re.compile(r"macbook", re.I)      # tieto len zo Slovenska
_vdet = {"country": None}
# Vinted (ochrana DataDome) spoznáva obyčajný Python podľa „odtlačku“ spojenia a blokuje ho (403).
# curl_cffi sa pripája presne ako prehliadač Chrome – ak je nainštalované (pip install curl_cffi), použije sa.
try:
    from curl_cffi import requests as _cffi
    _vinted_session = _cffi.Session(impersonate=os.getenv("VINTED_IMPERSONATE", "chrome"))
    _VHDR = {}                      # hlavičky dodá curl_cffi rovnaké ako skutočný Chrome (vlastný User-Agent by nesedel)
    VINTED_CLIENT = "curl_cffi (Chrome)"
except Exception:
    _vinted_session = requests.Session()
    _VHDR = UA
    VINTED_CLIENT = "requests (bez curl_cffi – Vinted môže blokovať)"
_vb = {"n": 0}


def _vinted_backoff():
    """Pri zablokovaní najprv krátka pauza (5 min), pri opakovaní dlhšia – až 60 min."""
    _vb["n"] += 1
    mins = min(60, 5 * 2 ** (_vb["n"] - 1))
    print(f"{time.strftime('%d.%m. %H:%M')} [!] Vinted brzdí – pauza {mins} min", file=sys.stderr)
    return mins * 60
_vinted_blocked_until = 0.0
_vinted_ready = False


def _vinted_cookie():
    """Získa anonymnú cookie (bez prihlásenia), ktorú Vinted vyžaduje pre API."""
    global _vinted_ready
    _vinted_session.cookies.clear()
    r = _vinted_session.get(VINTED_BASE + "/", headers=_VHDR, timeout=20)
    _vinted_ready = r.status_code == 200
    return _vinted_ready


def _vinted_get(path):
    global _vinted_blocked_until, _vinted_ready
    if time.time() < _vinted_blocked_until:
        return None
    for attempt in range(2):
        if not _vinted_ready and not _vinted_cookie():
            break
        time.sleep(2 + random.random() * 2)
        r = _vinted_session.get(VINTED_BASE + path, headers={**_VHDR, "Accept": "application/json"}, timeout=20)
        if r.status_code == 200:
            try:
                return r.json()
            except ValueError:
                return None
        if r.status_code == 401:                 # cookie vypršala – obnov a skús znova
            _vinted_ready = False
            continue
        if r.status_code in (403, 429, 503):
            _vinted_blocked_until = time.time() + _vinted_backoff()
            print(f"[!] Vinted HTTP {r.status_code}", file=sys.stderr)
            return None
        print(f"[!] Vinted HTTP {r.status_code}", file=sys.stderr)
        return None
    return None


_A_RE = re.compile(r"<a\b[^>]*>", re.I)
# Príslušenstvo na Vinted (SK/CZ/PL/EN) – nadpis tým začína alebo je "na/do/for <zariadenie>"
VINTED_ACC = re.compile(
    r"^\W*(nov[ýéá]\s+|nowe?\s+|orygina\w*\s+|origin\w*\s+)?(etui|obudow|case|pokrowie|obal|kryt|pouzdr|puzdr|"
    r"szk[łl]o|sklo|sklíčk|folia|fólia|ładowark|ladowark|nabíj|nabij|kabel|kábel|cover|charger|plecki|"
    r"ochran|ochron|stojan|uchwyt|držiak|drziak|pasek|remien|náramok|klawiatur|klávesnic)"
    r"|\b(etui|obudowa|case|pokrowiec|obal|kryt)\s+(na|do|pre|for)\b", re.I)


def _vinted_search_html(q, max_price, min_price=0):
    """Katalóg Vinted ako HTML (rovnako ako v prehliadači). Vráti zoznam položiek ako z API."""
    global _vinted_blocked_until
    if time.time() < _vinted_blocked_until:
        return None
    time.sleep(0.3 + random.random() * 0.4)
    url = (f"{VINTED_BASE}/catalog?search_text={requests.utils.quote(q)}&order=newest_first&price_to={max_price}"
           + (f"&price_from={min_price}" if min_price else ""))
    r = _vinted_session.get(url, headers=_VHDR, timeout=30)
    if r.status_code in (403, 429, 503):
        _vinted_blocked_until = time.time() + _vinted_backoff()
        print(f"[!] Vinted HTTP {r.status_code}", file=sys.stderr)
        return None
    if r.status_code != 200:
        print(f"[!] Vinted HTTP {r.status_code}", file=sys.stderr)
        return None
    _vb["n"] = 0
    items, seen = [], set()
    page = r.text
    links = list(re.finditer(r'href="([^"]*/items/(\d+)[^"]*)"', page))
    for n, h in enumerate(links):
        if h.group(2) in seen:
            continue
        # názov a cena: kedysi v title odkazu, od 11/2026 v title vnútri odkazu, od 12/2026 v skrytom span za odkazom
        # a v alt obrázku pred odkazom – skús všetky miesta
        end = links[n + 1].start() if n + 1 < len(links) else h.end() + 4000
        after = page[h.start():min(end, h.end() + 4000)]
        t = (re.search(r'title="([^"]*€[^"]*)"', after) or re.search(r'hidden="">([^<]*€[^<]*)</span>', after)
             or list(re.finditer(r'alt="([^"]*€[^"]*)"', page[max(0, h.start() - 2500):h.start()]))[-1:] and
             list(re.finditer(r'alt="([^"]*€[^"]*)"', page[max(0, h.start() - 2500):h.start()]))[-1])
        if not t:
            continue
        title_attr = _html.unescape(t.group(1))
        prices = [re.sub(r"[\s\u00a0\u202f]", "", x) for x in
                  re.findall(r"(\d{1,3}(?:[\s\u00a0\u202f]\d{3})*(?:[.,]\d+)?)\s?€", title_attr)]
        if not prices:
            continue
        seen.add(h.group(2))
        href = h.group(1) if h.group(1).startswith("http") else VINTED_BASE + h.group(1)
        items.append({"id": h.group(2), "title": re.split(r",\s*(?:značka|stav|model|veľkosť)\s*:", title_attr, flags=re.I)[0],
                      "full": title_attr, "price": prices[0], "total_item_price": prices[-1], "url": href.split("?")[0]})
    return {"items": items}


def _money(v):
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


_FEEDBACK_RE = re.compile(r'\\?"(?:feedback_count|feedbackCount|positive_feedback_count|positiveFeedbackCount)\\?"\s*:\s*(\d+)')
_REVIEWS_TXT_RE = re.compile(r"(\d+)\s*(?:recenzi|hodnoten|reviews?|opini|ocen|bewertung)", re.I)
VINTED_MIN_REVIEWS = int(os.getenv("VINTED_MIN_REVIEWS", "1"))   # predajca bez recenzií = väčšinou scam účet


def _vinted_detail(url):
    """(popis, počet recenzií predajcu alebo None) z detailu inzerátu – iba pre kandidátov."""
    try:
        time.sleep(0.4 + random.random() * 0.4)
        t = _vinted_session.get(url, headers=_VHDR, timeout=20).text
    except Exception:
        return "", None
    desc = ""
    m = re.search(r'"description":"((?:[^"\\]|\\.)*)"', t)
    if m:
        try:
            desc = json.loads('"' + m.group(1) + '"')[:900]
        except Exception:
            desc = m.group(1)[:900]
    else:                                   # Next.js payload s escapovanými úvodzovkami
        m = re.search(r'\\"description\\":\\"(.*?)\\"[,}]', t)
        if m:
            desc = m.group(1).replace("\\\\n", "\n")[:900]
    cm = (re.search(r'country_(?:iso_)?code\\?"\s*:\s*\\?"([A-Z]{2})', t)
          or re.search(r'"countryCode\\?"\s*:\s*\\?"([A-Z]{2})', t))
    if cm:
        _vdet["country"] = cm.group(1)
    elif re.search(r'country_title(?:_local)?\\?"\s*:\s*\\?"(Slovensko|Slovakia)', t):
        _vdet["country"] = "SK"
    else:
        _vdet["country"] = None
    fb = _FEEDBACK_RE.search(t)
    if fb:
        reviews = int(fb.group(1))
    else:
        rt = _REVIEWS_TXT_RE.search(t)
        reviews = int(rt.group(1)) if rt else None
    return desc, reviews


def _vinted_desc(url):
    return _vinted_detail(url)[0]


VINTED_MIN_PROFIT = int(os.getenv("VINTED_MIN_PROFIT", "100"))    # na Vinted prísnejšie – kupuješ naslepo


def vinted_need(value, name):
    """Hodinky majú vlastnú (nižšiu) hranicu aj na Vinted, ostatné aspoň VINTED_MIN_PROFIT."""
    if name.startswith(("Apple Watch", "Garmin")):
        return required_profit(value, name)
    return max(VINTED_MIN_PROFIT, required_profit(value, name))
VINTED_MAX_ALERTS = int(os.getenv("VINTED_MAX_ALERTS", "3"))     # max. počet tipov z jedného prechodu
VINTED_MAX_RATIO = 0.75        # cena s poštovným najviac 75 % bežnej ceny
# --- 🤝 Zjednaj: inzeráty, kde zisk vyjde až po zľave (posiela sa do samostatného bota, aby sa to nemiešalo)
NEGO_ON = bool(os.getenv("TELEGRAM_CHAT_ID_ZJEDNAJ"))
NEGO_PCT = float(os.getenv("VINTED_NEGO_PCT", "15")) / 100        # najviac koľko % zľavy rátame
NEGO_FIRST = float(os.getenv("VINTED_NEGO_FIRST", "20")) / 100    # prvá ponuka – o koľko % menej
NEGO_MIN_PRICE = int(os.getenv("VINTED_NEGO_MIN", "250"))        # lacnejšie kusy sa zjednávať neoplatí
VINTED_FEE_PCT, VINTED_FEE_FIX = 0.05, 0.70                      # ochrana kupujúceho: 5 % + 0,70 €


def nego_ok(name, price):
    return NEGO_ON and name.startswith(("iPhone", "Galaxy")) and price >= NEGO_MIN_PRICE


def vinted_base(total_with_fee):
    """Cena s ochranou -> cena, ktorú zadávaš v ponuke (bez poplatku Vinted)."""
    return (total_with_fee - VINTED_FEE_FIX) / (1 + VINTED_FEE_PCT)


def nego_alert(name, price, req, profit_full, need, value, url, where, notes="", title=""):
    """price = cena s ochranou, req = o koľko € (s ochranou) musí cena klesnúť, aby bol zisk aspoň need."""
    base = vinted_base(price)
    max_offer = int(vinted_base(price - req) // 5 * 5)                    # nad túto ponuku nejdi
    first = int(min(max_offer, base * (1 - NEGO_FIRST)) // 5 * 5)
    def paid(offer):
        return round(offer * (1 + VINTED_FEE_PCT) + VINTED_FEE_FIX + VINTED_SHIP + VINTED_VERIFY)
    def prof(offer):
        return round(profit_full + price - (offer * (1 + VINTED_FEE_PCT) + VINTED_FEE_FIX))
    sell = round(value * SELL_FACTOR / 5) * 5
    lines = [f"🤝 <b>{esc(headline(name, title))}</b>",
             f"📍 {esc(where)} · <a href=\"{url}\">Otvoriť inzerát</a>", "",
             f"💶 Cena      <b>{base:.0f} €</b>",
             f"💬 Ponúkni   <b>{first} €</b>   (+{prof(first)} €)",
             f"🛑 Max       <b>{max_offer} €</b>   (+{prof(max_offer)} €)",
             f"🏷 Predáš   ~{sell} €", "",
             f"<i>zjednať −{round((1 - max_offer / base) * 100)} % · ceny bez poplatku · "
             f"zaplatíš {paid(first)} / {paid(max_offer)} € (s poplatkom, poštou a overením)</i>"]
    if notes:
        lines.append(f"⚠️ {esc(notes.replace('⚠️ ', ''))}")
    return "\n".join(lines)
VINTED_BAD = re.compile(
    r"uszkodz|na\s+części|na\s+czesci|pękni|pekni|pęknię|rozbit|zbit|nie\s+działa|nie\s+dziala|zablokow|blokad|"
    r"icloud\s*(lock|blok|zablok)|simlock|poškoden|poskoden|prasknut|nefunk|na\s+diely|na\s+díly|"
    r"vadn|ohnut|wymian\w*\s+(ekran|wyświetl)|neorigin|nieorygin|zamiennik|replika|kopia|podróbk", re.I)
# Znaky podvodu – platba alebo kontakt mimo Vinted (SK/CZ/PL/EN)
VINTED_SCAM = re.compile(
    r"\bblik\b|50\s*/\s*50|polovic\w*\s+(vopred|teraz|dopredu)|połow\w*|zálohu|zaloh|zadatek|zaliczk|"
    r"przelew|prevod\w*\s+na\s+účet|prevodom|bankov\w*\s+(prevod|účet)|revolut|paypal|western\s*union|"
    r"inpost|paczkomat|packet\w*\s+mimo|mimo\s+vinted|poza\s+vinted|outside\s+vinted|"
    r"whats\s*app|telegram|signal|viber|\+?\d{3}[\s-]?\d{3}[\s-]?\d{3}|@gmail|@seznam|@azet|@wp\.pl|@o2\.pl|"
    r"kontaktuj\w*\s+(ma|mě|mnie)|napíšte\s+(mi\s+)?(na|súkrom)|pisz\s+(na|prywat)|priv\b|\bpv\b|"
    r"nie\s+przez\s+kup|nie\s+kupuj|neklikajte\s+kúpiť|nekupujte\s+cez|cez\s+kúpiť\s+teraz\s+nie|"
    r"zarezerwuj|rezervuj\w*\s+(si\s+)?pre\s+mňa|dla\s+ciebie|"
    # predaj cez inú platformu / mimo tlačidla "Kúpiť"
    r"allegro|\bolx\b|sbazar|bazoš|bazos|marketplace|"
    r"buy\s*it\s*now|kup\s*teraz|kúpiť\s*teraz|koupit\s*hned|"
    r"nie\s+sprzedaj\w*\s+przez|nepred[aá]v\w*\s+cez|neprod[aá]v\w*\s+p[rř]es|"
    r"odbi[oó]r\w*\s+osobist|osobn[yý]\s+odber|osobn[ií]\s+odb[eě]r|odbi[oó]r\s+w\s+|"
    r"firmow\w*\s+kont|firemn\w*\s+[uú][cč]et", re.I)
VINTED_BAD_STATE = re.compile(r"Stav:\s*(Uspokojivé|Uspokojivý|Satisfactory|Dostateczny)", re.I)


VINTED_PER_PASS = int(os.getenv("VINTED_PER_PASS", "2"))   # koľko ostatných hľadaní na prechod (striedajú sa)
VINTED_PRIORITY = re.compile(os.getenv("VINTED_PRIORITY", "."), re.I)   # "." = všetky hľadania pri každom prechode   # tieto sa hľadajú pri každom prechode
_vinted_pos = 0


def vinted_lang(t):
    """Hrubý odhad jazyka popisu: SK / CZ / PL / None."""
    t = t.lower()
    sc = {"SK": len(re.findall(r"\b(predám|predam|batéria|klávesnica|stav|veľmi|použív|nabíjačk|funkčn[ýá])\w*", t)),
          "CZ": len(re.findall(r"\b(prodám|prodam|baterie|klávesnice|velmi|používán|nabíječk|funkční|řádně)\w*", t)),
          "PL": len(re.findall(r"\b(sprzedam|bateria|klawiatur|bardzo|stan|używan|ładowark|sprawn|jest)\w*", t))}
    best = max(sc, key=sc.get)
    return best if sc[best] >= 2 and sc[best] > sorted(sc.values())[-2] else None


_vstat = {"t": time.time(), "passes": 0, "items": 0, "new": 0, "fail": 0}
_vhealth = {"empty": 0, "warned": False}
VINTED_EMPTY_WARN = int(os.getenv("VINTED_EMPTY_WARN", "40"))   # ~10 min prázdnych prechodov = Vinted zmenil stránku
VINTED_EMPTY_RESET = int(os.getenv("VINTED_EMPTY_RESET", "3"))  # po N prázdnych prechodoch obnov spojenie (nové cookies)
_vreset = {"last": 0.0, "n": 0}


def _vinted_reset():
    """12/2026: dlho bežiaci bot občas dostáva od Vinted prázdne stránky (pokazené cookies) – reštart to vyriešil.
    Vytvorí nové spojenie, ako po reštarte bota. Najviac raz za 10 min."""
    global _vinted_session, _vinted_ready
    if time.time() - _vreset["last"] < 600:
        return False
    _vreset["last"] = time.time()
    _vreset["n"] += 1
    try:
        _vinted_session.close()
    except Exception:
        pass
    try:
        from curl_cffi import requests as _cf
        _vinted_session = _cf.Session(impersonate=os.getenv("VINTED_IMPERSONATE", "chrome"))
    except Exception:
        _vinted_session = requests.Session()
    _vinted_ready = False
    print(f"{time.strftime('%d.%m. %H:%M')} [!] Vinted: prázdne stránky – obnovujem spojenie (nové cookies)", file=sys.stderr)
    return True


def vinted_health(loaded, found):
    """Stránky sa načítali, ale ani v jednom hľadaní nie je inzerát -> po ~10 min pošli varovanie (raz, kým sa to neopraví)."""
    if not loaded:
        return                                     # výpadok / blokovanie rieši backoff, to nie je zmena stránky
    if found:
        if _vhealth["warned"]:
            send_telegram("✅ Vinted už zase funguje – bot nachádza inzeráty.", preview=False)
        if _vhealth["empty"] >= VINTED_EMPTY_RESET:
            print(f"{time.strftime('%d.%m. %H:%M')} Vinted: po obnovení spojenia zase nachádza inzeráty", file=sys.stderr)
        _vhealth.update(empty=0, warned=False)
        return
    _vhealth["empty"] += 1
    if _vhealth["empty"] % VINTED_EMPTY_RESET == 0:
        _vinted_reset()                            # najčastejšia príčina: pokazené spojenie, nie zmena stránky
    if _vhealth["empty"] >= VINTED_EMPTY_WARN and not _vhealth["warned"]:
        _vhealth["warned"] = True
        send_telegram("⚠️ <b>Vinted</b>: stránka sa načítava, ale bot v nej už ~10 min nenachádza žiadne inzeráty "
                      "ani po obnovení spojenia (asi zmena stránky). Bazoš beží ďalej. Skús reštart bota, inak napíš Claudovi.", preview=False)


def process_vinted(state):
    global _vinted_pos
    _vstat["passes"] += 1
    if not VINTED_ON:
        return 0
    cands = []
    prio = [qq for qq in VINTED_QUERIES if VINTED_PRIORITY.search(qq[0])]
    rest = [qq for qq in VINTED_QUERIES if not VINTED_PRIORITY.search(qq[0])]
    n = min(VINTED_PER_PASS, len(rest))
    batch = prio + [rest[(_vinted_pos + i) % len(rest)] for i in range(n)] if rest else prio
    _vinted_pos = (_vinted_pos + n) % len(rest) if rest else 0
    loaded = found = nego_sent = 0
    for q, max_price, *mn in batch:
        data = _vinted_search_html(q, max_price, mn[0] if mn else 0)
        if data is not None:
            loaded += 1
            found += len(data.get("items", []))
        if data is None:
            _vstat["fail"] += 1
            if time.time() < _vinted_blocked_until:
                break
            continue
        for x in data.get("items", []):
            key = f"v{x.get('id')}"
            _vstat["items"] += 1
            if key not in state:
                _vstat["new"] += 1
            price = _money(x.get("total_item_price") or x.get("price"))
            prev = state.get(key)
            if not price or (prev is not None and price >= prev):
                continue
            state[key] = price
            if prev is not None and not DROP_ALERTS:
                continue
            title = x.get("title") or ""
            full = x.get("full", "")
            model_attr = re.search(r"Model:\s*([^,]+)", full, re.I)
            if model_attr and model_attr.group(1).lower() not in title.lower():
                title = f"{title} {model_attr.group(1)}"
            quick = estimate(title, title)
            if TITLE_PHOTO.search(x.get("title") or "") or TITLE_PHOTO.search(full):
                continue                       # "Foto iPhonu 17 Pro", značka "zdjęcie" = predáva obrázok
            if not quick or VINTED_ACC.search(title) or neg_search(VINTED_BAD, title) or VINTED_BAD_STATE.search(full):
                continue
            # telefóny majú na Vinted v atribútoch "Model: …" – kryty a príslušenstvo nie
            if quick[0].startswith(("iPhone", "Galaxy", "Pixel", "Xiaomi")) and "model:" not in full.lower():
                continue
            total = price + VINTED_SHIP + VINTED_VERIFY      # cena s ochranou + poštovné + overenie elektroniky
            if price < 0.55 * quick[1]:
                continue
            req_q = max(vinted_need(quick[1], quick[0]) - (quick[1] * SELL_FACTOR - total),
                        total - VINTED_MAX_RATIO * quick[1], 0)
            if req_q > 0 and not (nego_ok(quick[0], price) and req_q <= NEGO_PCT * price):
                continue                       # ani po zľave 15 % by to nevyšlo
            url = x.get("url") or f"{VINTED_BASE}/items/{x.get('id')}"
            desc, reviews = _vinted_detail(url)
            if reviews is not None and reviews < VINTED_MIN_REVIEWS:
                continue                       # predajca bez recenzií – typický scam účet
            country = _vdet["country"]
            if VINTED_SK_ONLY.search(quick[0]):
                lang = vinted_lang(f"{title} {desc}")
                if (country and country != "SK") or lang in ("PL", "CZ") \
                        or re.search(r"klawiatur|polsk|česk[áa]\s*kl[aá]vesnic|cz\s*kl[aá]vesnic|\b(us|uk|en)\s*(layout|kl[aá]vesnic)", desc or "", re.I):
                    continue                   # MacBook mimo Slovenska / CZ, PL klávesnica – tu sa nepredá
            text = desc or title
            if neg_search(VINTED_BAD, text):
                continue                       # na Vinted iba nepoškodené kusy (batéria je OK)
            if VINTED_SCAM.search(f"{title} {text}") or PHOTO_SCAM.search(f"{title} {text}"):
                continue                       # platba/kontakt mimo Vinted = typický podvod
            item = {"title": title, "price": round(total), "loc": "Vinted", "url": url, "snippet": ""}
            if too_cheap_console(quick[0], quick[1], total, text) or is_accessory_or_bundle(quick[0], title, total, quick[1]):
                continue
            ev = evaluate(item, text, repair_ok=False)
            if not ev or any("GB neuvedené" in n for n in ev["notes"]):
                continue
            if any(k in n for n in ev["notes"] for k in ("displej", "zadné sklo", "neoriginálny")):
                continue
            need = vinted_need(ev["value"], ev["name"])
            req = max(need - ev["profit"], total - VINTED_MAX_RATIO * quick[1], 0)
            if req > 0:
                if not (nego_ok(ev["name"], price) and req <= NEGO_PCT * price):
                    continue
                if nego_sent < VINTED_MAX_ALERTS:
                    nn = [n for n in ev["notes"] if not n.startswith("cena s ochranou")]
                    if reviews is None:
                        nn.append("⚠️ počet recenzií sa nezistil – pozri profil")
                    if not desc:
                        nn.append("⚠️ popis sa nenačítal – prečítaj ho pred kúpou")
                    nego_sent += 1
                    if not send_telegram(nego_alert(ev["name"], price, req, ev["profit"], need, ev["value"], url,
                                                    "Vinted" + (f" · ⭐{reviews}" if reviews is not None else ""),
                                                    short_notes(nn), title=title), preview=url, kanal="ZJEDNAJ"):
                        forget(state, key, prev)
                continue
            ev["notes"].insert(0, f"cena s ochranou {price:.0f} € + poštovné ~{VINTED_SHIP} € + overenie {VINTED_VERIFY} €")
            if not desc:
                ev["notes"].append("⚠️ popis sa nenačítal – prečítaj ho pred kúpou")
            ev["notes"].append(f"⭐ predajca: {reviews} recenzií" if reviews is not None
                               else "⚠️ počet recenzií sa nezistil – pozri profil")
            cands.append((ev["profit"], price, prev, url, ev))
            if len(cands) <= VINTED_MAX_ALERTS:          # posli HNEĎ, nečakaj na ostatné hľadania
                stars = f" · ⭐{reviews}" if reviews is not None else ""
                if not send_telegram(compact_alert("🟢", ev["name"], price, ev["profit"], ev["value"], url,
                                                   "Vinted" + stars, short_notes(ev["notes"]), prev, title=title), preview=url):
                    forget(state, key, prev)
    vinted_health(loaded, found)
    return min(len(cands), VINTED_MAX_ALERTS)


# Cielené hľadania na striedačku – poistka, aby bot videl naozaj všetko (nielen zoznam najnovších)
# (sekcia, dotaz, cena od)
SEARCH_ROTATION = [("mobil", f"iphone {n}", 80) for n in range(12, 19)] + [
    ("mobil", "iphone air", 200), ("mobil", "galaxy s23", 80), ("mobil", "galaxy s24", 80), ("mobil", "galaxy s25", 80),
    ("mobil", "galaxy s26", 80), ("mobil", "galaxy z fold", 150), ("mobil", "galaxy z flip", 80),
    ("mobil", "apple watch", 50), ("mobil", "garmin", 80),
    ("pc", "macbook air", 150), ("pc", "macbook pro", 150),
    ("pc", "ps5", 120), ("pc", "playstation 5", 120), ("pc", "xbox series x", 120)]
SEARCH_PER_CYCLE = int(os.getenv("SEARCH_PER_CYCLE", "4"))   # koľko hľadaní v jednom kole (~1 min) -> celé kolo ~6 min
SEARCH_MAX_PAGES = 4                                         # hlbšie strany len keď sú na nich nové inzeráty
OLD_ID_GAP = 30000           # inzerát starší ako ~20 h, ktorý bot nikdy nevidel (z hľadania) -> len zapamätať, neposielať
STATE_MAX = 60000
_search_i = 0

def handle_items(items, state, depth, max_id, first_run):
    """Vyhodnotí inzeráty zo zoznamu a pošle upozornenia. Vráti (počet upozornení, prerušiť?)."""
    alerts = 0
    for it in items:
        prev = state.get(it["id"])
        if prev is not None and it["price"] >= prev:
            continue                      # už videné a nezlacnelo
        state[it["id"]] = it["price"]
        if depth and prev is None and it["id"].isdigit() and int(it["id"]) < max_id - OLD_ID_GAP:
            continue                      # starý inzerát z hľadania (napr. pri prvom spustení) – len zapamätaj
        if prev is not None and not DROP_ALERTS:
            continue                      # zlacnený starý inzerát = nikto nemal záujem, neposielaj
        if first_run:
            continue                      # úplne prvý beh: len si zapamätaj, nespamuj starými inzerátmi
        reg = region(it["loc"])
        if not reg or it["price"] <= 0:
            continue
        area, travel, _, mode = reg
        quick = estimate(it["title"], it["snippet"])
        text = None
        if not quick and it["price"] >= 80 and BRAND_HINT.search(normalize(it["title"] + " " + it["snippet"])):
            text = detail_text(it["url"])          # model je len v celom popise ("Predám iPhone, model 15 Pro…")
            if not text and interrupted():
                forget(state, it["id"], prev)
                return alerts, True
            quick = estimate(it["title"], text) if text else None
        if quick and (too_cheap_console(quick[0], quick[1], it["price"], it["snippet"])
                      or is_accessory_or_bundle(quick[0], it["title"], it["price"], quick[1])):
            continue
        if quick:                         # pamäť z nadpisu; ak chýba, rátaj s možným príplatkom a over v inzeráte
            t0 = f"{it['title']} {it['snippet']}"
            headroom = 0 if mem_known(quick[0], t0) else (120 if quick[0].startswith("MacBook") else 40)
            qv = quick[1] + mem_adjust(quick[0], t0)[0] + headroom
        age = listing_age(it["id"])
        old = bool(age and age > OLD_DAYS * 86400 and prev is not None and it["price"] < prev)   # dlho visí a zlacnil
        gap = (OLD_GAP if old else NEGOTIATE_GAP) if quick and negotiable(prev, it["price"], f"{it['title']} {it['snippet']}") else 0
        if not quick or qv * SELL_FACTOR - it["price"] - travel < required_profit(qv, quick[0]) - gap:
            continue                      # ani bez opráv to nevychádza (pri zjednávaní s rezervou)
        if text is None:
            text = detail_text(it["url"])
        if not text and interrupted():
            forget(state, it["id"], prev)          # detail sa nenačítal pre výpadok – skús v ďalšom kole
            return alerts, True
        text = text or it["snippet"]
        ev = evaluate(it, text)
        if ev:
            ev["profit"] -= travel
            if mode == "posta" and re.search(r"(iba|len|výhradne)\s+osobn|osobný\s+odber\s+(iba|len)", text, re.I):
                ev["notes"].append("⚠️ iba osobný odber")
        extra = adjust_market(ev) if ev else 0
        to_repair = bool(ev and ev.get("broken") and REPAIR_ON)
        need = REPAIR_MIN_PROFIT if to_repair else (required_profit(ev["value"], ev["name"]) + extra if ev else 0)
        icon = "🔧" if to_repair else "💰"
        if ev and ev["profit"] < need:
            offer = negotiate_offer(it["price"], need - ev["profit"])
            if not to_repair and offer and ev["profit"] >= need - (OLD_GAP if old else NEGOTIATE_GAP) and negotiable(prev, it["price"], text):
                icon = "💬"
                why = (f"visí ~{age / 86400:.0f} dní a už zlacnil" if old else
                       "už zlacnil" if prev is not None and it["price"] < prev else "píše, že sa dá dohodnúť")
                ev["notes"].insert(0, f"⚠️ skús zjednať na {offer} € (predajca {why}) – potom zisk ~{need} €")
            else:
                continue
        if not ev:
            continue
        bad = seller_bad(it["url"])                       # hodnotenia predajcu PRED odoslaním (+~1–2 s) – podvodník nepríde vôbec
        if bad and bad[0] == "block":
            print(f"{time.strftime('%d.%m. %H:%M')} preskočené {it['id']}: {bad[1]}")
            continue
        if bad:
            ev["notes"].insert(0, bad[1])
        tag = {"posta": " 📦", "znami": " 🤝BA", "kosice": " 🤝KE"}.get(mode, "")
        an = None
        if prev is None and it.get("pub"):
            a = max(0, round(time.time() - it["pub"]))
            an = f"⏱ pridané pred {a} s" if a < 120 else (f"⏱ pridané pred {round(a / 60)} min" if a < 6 * 3600 else None)
        elif prev is None:
            an = age_note(it["id"])
        elif age and age > 86400:
            an = f"⏱ v ponuke ~{age / 86400:.0f} dní"
        if an:
            ev["notes"].append(an)
        key = f"{it['id']}:{it['price']}"
        with _lock:
            if key in _alerted:
                continue                  # už poslalo druhé vlákno (rýchla kontrola / veľké kolo)
            _alerted[key] = time.time()
            if len(_alerted) > 3000:
                for k in sorted(_alerted, key=_alerted.get)[:1000]:
                    _alerted.pop(k, None)
        if send_telegram(compact_alert(icon, ev["name"], it["price"], ev["profit"], ev["value"],
                                       it["url"], short_loc(it["loc"]) + tag, short_notes(ev["notes"]), prev, it["id"],
                                       title=it.get("title", "")),
                         preview=it["url"], opravy=to_repair):
            alerts += 1
            if not bad:
                late = seller_bad(it["url"])
                if late:
                    send_telegram(("⛔ NEKUPUJ – " if late[0] == "block" else "") +
                                  f"{ev['name']} {it['price']} € (č. {it['id']}): {late[1].replace('⚠️ ', '')}",
                                  preview=False, opravy=to_repair)
        else:
            with _lock:
                _alerted.pop(key, None)
            forget(state, it["id"], prev)          # neodišlo – pošle sa v ďalšom kole
    return alerts, False


# --------------------------------------------------------------------- main
_cycle = 0
_fast = {"last": 0.0, "n": 0}     # kedy naposledy bola prečítaná 1. strana najnovších + počet rýchlych kontrol
_last_targeted = 0.0
_last_vinted = 0.0
TARGETED_MIN = int(os.getenv("TARGETED_MIN", "10"))                       # cielené hľadania každých X min
VINTED_MIN = int(os.getenv("VINTED_MIN", str(VINTED_EVERY * 2)))          # (staré nastavenie, nepoužíva sa)
VINTED_SEC = int(os.getenv("VINTED_SEC", "15"))                            # Vinted každých X sekúnd


def main():
    global _cycle, _last_targeted, _last_vinted, _search_i
    _cycle += 1
    targeted = time.time() - _last_targeted >= TARGETED_MIN * 60
    if targeted:
        _last_targeted = time.time()
    state = load_state()
    first_run = not state
    snap = _fstate.copy()                 # kópia je atomická – vlákno rýchlej kontroly medzitým môže zapisovať
    state.update({k: v for k, v in snap.items() if k not in state})                   # čo už spracovala rýchla kontrola, veľké kolo znova neotvára
    alerts = 0
    # zoznam stránok na prejdenie: najnovšie inzeráty v sekciách + cielené hľadania konzol
    pages = []
    catchup = _catchup[0]
    if catchup:
        targeted = True
        _last_targeted = time.time()
    for sec in SECTIONS:
        for page in range(CATCHUP_PAGES if catchup else PAGES):
            off = f"{page * 20}/" if page else ""
            pages.append((sec, f"?hledat=&{LOC}cenaod=50&cenado=", off, 0))
    for sec, q in (EXTRA_SEARCHES if targeted else []):
        pages.append((sec, f"?hledat={requests.utils.quote(q)}&{LOC}cenaod=50&cenado=", "", 0))
    for q in (CONSOLE_SEARCHES if targeted else []):
        pages.append(("pc", f"?hledat={requests.utils.quote(q)}&{LOC}cenaod=15&cenado=", "", 0))
    # striedavé cielené hľadania (po dobehnutí noci/výpadku všetky naraz)
    batch = SEARCH_ROTATION if catchup else [SEARCH_ROTATION[(_search_i + k) % len(SEARCH_ROTATION)]
                                             for k in range(SEARCH_PER_CYCLE)]
    if not catchup:
        _search_i = (_search_i + SEARCH_PER_CYCLE) % len(SEARCH_ROTATION)
    for sec, q, od in batch:
        pages.append((sec, f"?hledat={requests.utils.quote(q)}&{LOC}cenaod={od}&cenado=", "", 1))
    nums = [int(k) for k in state if k.isdigit()]
    max_id = max(nums) if nums else 0

    done_secs = set()                 # sekcie, kde sme už narazili na videné inzeráty
    if not _fthread["on"] or first_run:
        _fast["last"] = time.time()          # veľké kolo začína RSS (najnovšie inzeráty)
        try:
            alerts += process_rss(state, first_run)
            rss_report()
        except Exception as e:
            print(f"[!] RSS: {e}", file=sys.stderr)
    for sec, query, off, depth in pages:
        if off and query.startswith("?hledat=&") and sec in done_secs:
            continue                      # hlbšie strany netreba – nové sú len na začiatku
        base = f"https://{sec}.bazos.sk"
        html = fetch(f"{base}/{off}{query}")
        if not html:
            if time.time() < _blocked_until or _offline[0]:
                break                         # Bazoš brzdí / nie je internet – zvyšok behu preskoč
            print(f"[!] {sec} {off or 'strana 0'} {query[:40]} sa nenačítala", file=sys.stderr)
            continue
        items = parse_list(html, base)
        if query.startswith("?hledat=&") and not off:
            note_ids(items)
            _empty[0] = 0 if items else _empty[0] + 1
            if _empty[0] == 10:                       # stránka sa načíta, ale bez inzerátov = Bazoš zmenil web
                send_telegram("⚠️ Bazoš sa načítava, ale bot v ňom nenachádza inzeráty (asi zmena stránky). "
                              "Napíš Claudovi, treba upraviť kód.", preview=False)
        if query.startswith("?hledat=&") and few_new(items, state):
            done_secs.add(sec)
        if depth and len(items) >= 20 and not few_new(items, state) and depth < (3 if catchup else SEARCH_MAX_PAGES):
            pages.append((sec, query, f"{depth * 20}/", depth + 1))   # nové aj na ďalšej strane hľadania – pokračuj
        a, stop = handle_items(items, state, depth, max_id, first_run)
        alerts += a
        if stop:
            break
        if interrupted():
            break
        time.sleep(1.5)
    if catchup and not interrupted():
        _catchup[0] = False                           # dobehnuté
        print(f"{time.strftime('%d.%m. %H:%M')} Dobehnuté inzeráty po prestávke/výpadku")
    if VINTED_ON and not _vthread["on"] and time.time() - _last_vinted >= VINTED_SEC:
        _last_vinted = time.time()
        try:
            alerts += process_vinted(state)
        except Exception as e:
            print(f"[!] Vinted chyba: {e}", file=sys.stderr)
    # drž stav menší – nechaj posledných STATE_MAX ID (hľadania vracajú aj staršie inzeráty)
    if len(state) > STATE_MAX:
        state = dict(list(state.items())[-STATE_MAX:])
    save_state(state)
    _day["alerts"] += alerts
    blocked = " · Bazoš brzdí, pauza" if time.time() < _blocked_until else ""
    fastn = f" · rýchle kontroly: {_fast['n']}" if FAST_SEC else ""
    _fast["n"] = 0
    print(f"{time.strftime('%d.%m. %H:%M')} Hotovo. Upozornení: {alerts}{' (prvý beh)' if first_run else ''}{fastn}{blocked}")


FAST_SEC = int(os.getenv("FAST_SEC", "0"))     # rýchla kontrola najnovších (RSS mobil + pc) každých X s; 0 = vypnuté
_fthread = {"on": False}
_fstate = {}                                     # videné inzeráty rýchlej kontroly (v pamäti, zlučuje sa s hlavným stavom)


# ---- RSS: najnovšie inzeráty bez topovaných (zoznam v sekcii má prvých ~10 strán topovaných)
RSS_URLS = {"mobil": "https://www.bazos.sk/rss.php?rub=mo", "pc": "https://www.bazos.sk/rss.php?rub=pc"}
_rss_found = set()
_rss_ages = []                     # oneskorenie RSS – vypisuje sa každých 30 min do logu
_rss_rep = [time.time()]


def rss_report():
    if time.time() - _rss_rep[0] < 1800:
        return
    _rss_rep[0] = time.time()
    a = sorted(_rss_ages)
    _rss_ages.clear()
    if a:
        msg = (f"RSS oneskorenie (30 min, {len(a)} nových): najrýchlejšie {a[0]:.0f} s, "
               f"medián {a[len(a) // 2]:.0f} s, 90 % do {a[int(len(a) * 0.9)]:.0f} s")
        print(f"{time.strftime('%d.%m. %H:%M')} {msg}")
        _day["rss"] = msg


def rss_url(sec):
    """Adresa RSS sekcie – overí ju raz z odkazu „RSS“ na stránke sekcie."""
    if sec not in _rss_found:
        html = fetch(f"https://{sec}.bazos.sk/") or ""
        m = re.search(r'href="([^"]*rss\.php[^"]*)"', html, re.I)
        if m:
            u = m.group(1)
            RSS_URLS[sec] = u if u.startswith("http") else "https://www.bazos.sk/" + u.lstrip("/")
        _rss_found.add(sec)
    return RSS_URLS.get(sec)


def parse_rss(xml):
    from email.utils import parsedate_to_datetime
    out = []
    for item in re.findall(r"<item>(.*?)</item>", xml or "", re.S):
        link = re.search(r"<link>\s*(.*?)\s*</link>", item, re.S)
        m = re.search(r"/inzerat/(\d+)/", link.group(1) if link else "")
        if not m:
            continue
        t = re.search(r"<title>(.*?)</title>", item, re.S)
        title = _html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", t.group(1) if t else "")).strip()
        price = 0
        pm = re.search(r":\s*([\d\s]+)\s*(€|eur)?\s*$", title, re.I)
        if pm and pm.group(1).strip():
            price = int(re.sub(r"\D", "", pm.group(1)) or 0)
            title = title[:pm.start()].strip()
        d = re.search(r"<description>(.*?)</description>", item, re.S)
        desc = re.sub(r"<!\[CDATA\[|\]\]>", "", d.group(1) if d else "")
        desc = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", desc))).strip()
        pub = None
        pd = re.search(r"<pubDate>(.*?)</pubDate>", item, re.S)
        try:
            pub = parsedate_to_datetime(pd.group(1).strip()).timestamp() if pd else None
        except Exception:
            pub = None
        out.append({"id": m.group(1), "url": link.group(1).strip(), "title": title, "price": price,
                    "loc": "", "snippet": desc, "pub": pub})
    return out


def process_rss(state, first_run=False):
    """Nové inzeráty z RSS: predvýber podľa nadpisu a ceny, lokalitu doplní z detailu, potom bežné vyhodnotenie."""
    nums = [int(k) for k in state if k.isdigit()]
    max_id = max(nums) if nums else 0
    alerts = 0
    for sec in SECTIONS:
        u = rss_url(sec)
        xml = fetch(u, quick=True) if u else None
        if not xml:
            continue
        items = parse_rss(xml)
        note_ids(items)
        for it in items:
            if it["id"] not in state and it.get("pub") and not first_run:
                _rss_ages.append(max(0, time.time() - it["pub"]))   # ako starý je inzerát, keď ho prvýkrát vidíme
            if it["id"] in state or it["price"] < 50 or TITLE_ACCESSORY.search(it["title"]):
                state.setdefault(it["id"], it["price"])     # bez ceny / príslušenstvo – len zapamätaj
                continue
            quick = estimate(it["title"], it["snippet"])
            t0 = f"{it['title']} {it['snippet']}"
            if quick:
                headroom = 0 if mem_known(quick[0], t0) else (120 if quick[0].startswith("MacBook") else 40)
                qv = quick[1] + mem_adjust(quick[0], t0)[0] + headroom
            if first_run or not quick or qv * SELL_FACTOR - it["price"] < required_profit(qv, quick[0]):
                state[it["id"]] = it["price"]          # nezaujímavé – len zapamätaj
                continue
            text, loc = detail_page(it["url"])
            if not text and interrupted():
                break
            it["loc"] = loc
            a, stop = handle_items([it], state, 0, max_id, first_run)
            alerts += a
            if stop:
                break
    return alerts


def fast_check():
    """Medzi veľkými kolami: len prvá strana najnovších inzerátov v sekciách – nové kúsky pošle do ~20 s."""
    if time.time() < _blocked_until or _offline[0] or _catchup[0]:
        return
    state = load_state()
    if not state:
        return
    nums = [int(k) for k in state if k.isdigit()]
    max_id = max(nums) if nums else 0
    alerts = process_rss(state)
    save_state(state)
    if alerts:
        _day["alerts"] += alerts
        print(f"{time.strftime('%d.%m. %H:%M')} Rýchla kontrola: upozornení {alerts}")


def fast_loop():
    """Rýchla kontrola vo vlastnom vlákne – beží stále, aj keď hlavné kolo prechádza stránky a hľadania.
    Predtým stála počas veľkého kola (30–60 s naslepo) – odtiaľ oneskorené upozornenia."""
    mtime = 0.0
    while True:
        try:
            if quiet_seconds():
                time.sleep(60)
                continue
            start = time.time()
            if time.time() >= _blocked_until and not _offline[0] and not _catchup[0]:
                try:
                    m = STATE_FILE.stat().st_mtime
                except OSError:
                    m = 0.0
                if m != mtime:                    # hlavné kolo uložilo stav – prevezmi, čo videlo
                    mtime = m
                    disk = load_state()
                    with _lock:
                        for k, v in disk.items():
                            _fstate.setdefault(k, v)
                if _fstate:
                    n = process_rss(_fstate)
                    _fast["n"] += 1
                    rss_report()
                    if n:
                        _day["alerts"] += n
                        print(f"{time.strftime('%d.%m. %H:%M:%S')} Rýchla kontrola: upozornení {n}")
                    with _lock:
                        if len(_fstate) > STATE_MAX:
                            for k in list(_fstate)[:len(_fstate) - STATE_MAX]:
                                _fstate.pop(k, None)
            time.sleep(max(2, FAST_SEC * random.uniform(0.85, 1.15) - (time.time() - start)))
        except Exception as e:
            print(f"{time.strftime('%d.%m. %H:%M')} [!] rýchla kontrola: {e}", file=sys.stderr)
            time.sleep(20)


def start_fast_thread():
    if FAST_SEC and not _fthread["on"]:
        threading.Thread(target=fast_loop, daemon=True, name="rychla").start()
        _fthread["on"] = True


BREAK_CHANCE = float(os.getenv("BREAK_CHANCE", "0"))      # prestávky vypnuté – dobré ponuky miznú do pár minút
QUIET_FROM = int(os.getenv("QUIET_FROM", "22"))   # nočný kľud od (hodina)
QUIET_TO = int(os.getenv("QUIET_TO", "5"))        # do (hodina)


def quiet_seconds():
    """Koľko sekúnd ešte trvá nočný kľud (0 = nie je noc)."""
    if QUIET_FROM == QUIET_TO:
        return 0
    now = time.localtime()
    h = now.tm_hour
    night = (h >= QUIET_FROM or h < QUIET_TO) if QUIET_FROM > QUIET_TO else (QUIET_FROM <= h < QUIET_TO)
    if not night:
        return 0
    secs_now = h * 3600 + now.tm_min * 60 + now.tm_sec
    left = QUIET_TO * 3600 - secs_now
    return left if left > 0 else left + 86400


HC_URL = (os.getenv("HC_URL") or "").strip("'\" ")   # healthchecks.io – ozve sa, keď bot stíchne
_hc_last = [0.0]


def heartbeat(force=False):
    """Daj vonkajšej strážnej službe vedieť, že bot žije (najviac raz za 4 min).
    Keď telefón bota zmrazí alebo zabije, pingy prestanú a služba ti pošle upozornenie."""
    if not HC_URL or (not force and time.time() - _hc_last[0] < 240):
        return
    _hc_last[0] = time.time()
    try:
        requests.get(HC_URL, timeout=10)
    except requests.RequestException:
        pass                                   # bez internetu – služba to zistí sama


def daily_summary():
    """Pred nočným kľudom pošle krátky prehľad dňa. Keď večer nepríde, bot nebeží – treba ho skontrolovať."""
    today = time.strftime("%d.%m.")
    if _day["date"] != today or _day["sent"]:
        return
    _day["sent"] = True
    off = _day["offline_min"]
    send_telegram(f"🌙 Bot beží ✅ Dnes {_day['alerts']} upozornení"
                  + (f", bez internetu spolu {off} min" if off else ", internet celý deň OK") + "."
                  + (f"\n{_day['rss']}" if _day.get("rss") else ""), preview=False)


def loop(interval):
    """Nepretržitý režim pre server/VPS/starý mobil: prechádza Bazoš každých `interval` sekúnd."""
    print(f"Strážca beží v slučke, interval {interval} s. Zastavíš Ctrl+C.")
    last_cache_clear = time.time()
    heartbeat(force=True)
    start_vinted_thread()
    start_fast_thread()
    while True:
        try:
            heartbeat()
            today = time.strftime("%d.%m.")
            if _day["date"] != today and not quiet_seconds():
                _day.update(date=today, alerts=0, offline_min=0, sent=False)
            auto_survey()
            auto_heureka()
            q = quiet_seconds()
            if q:
                daily_summary()
                print(f"{time.strftime('%d.%m. %H:%M')} Nočný kľud do {QUIET_TO}:00 – spím {q // 60} min")
                time.sleep(min(q, 600))               # po kúskoch (10 min) – aj v noci dáva vedieť, že žije
                _catchup[0] = True                    # ráno dobehni nočné inzeráty
                continue
            start = time.time()
            try:
                main()
            except Exception as e:                      # nech jedna chyba nezastaví strážcu
                print(f"{time.strftime('%d.%m. %H:%M')} [!] chyba v behu: {e}", file=sys.stderr)
            wait = interval * random.uniform(0.8, 1.2) - (time.time() - start)   # nepravidelný rytmus
            if random.random() < BREAK_CHANCE:
                wait = random.uniform(2, 4) * 60                                 # občasná dlhšia prestávka
                print(f"{time.strftime('%d.%m. %H:%M')} Prestávka {wait // 60:.0f} min")
            end = time.time() + max(10, wait)
            while time.time() < end:                    # medzi behmi Bazoša kontroluj Vinted častejšie
                heartbeat()
                vinted_tick()
                if FAST_SEC and not _fthread["on"] and time.time() - _fast["last"] >= FAST_SEC * random.uniform(0.85, 1.15) and end - time.time() > 4:
                    _fast["last"] = time.time()
                    _fast["n"] += 1
                    try:
                        fast_check()                    # najnovšie inzeráty – rýchla cesta
                    except Exception as e:
                        print(f"[!] rýchla kontrola: {e}", file=sys.stderr)
                time.sleep(max(1, min(5, end - time.time())))
        except KeyboardInterrupt:
            raise
        except Exception as e:                          # posledná poistka – slučka nesmie nikdy skončiť
            print(f"{time.strftime('%d.%m. %H:%M')} [!] neočakávaná chyba: {e}", file=sys.stderr)
            time.sleep(30)


SURVEY_WEEKDAY = int(os.getenv("SURVEY_WEEKDAY", "0"))   # prieskum cien každý týždeň: 0 = pondelok
SURVEY_HOUR = int(os.getenv("SURVEY_HOUR", "20"))         # o 20:00


_survey_try = [0.0]


def auto_survey():
    """Každý pondelok od 20:00 spusti ceny.py (raz za týždeň). Počas prieskumu (~15 min) bot čaká."""
    now = time.localtime()
    if now.tm_wday != SURVEY_WEEKDAY or now.tm_hour < SURVEY_HOUR:
        return
    if time.time() - _survey_try[0] < 20 * 3600:          # najviac jeden pokus za noc
        return
    try:
        last = json.loads(PRICES_FILE.read_text(encoding="utf-8")).get("updated", 0)
    except Exception:
        last = 0
    if time.time() - last < 5 * 86400:                    # tento týždeň už prebehol
        return
    script = Path(__file__).with_name("ceny.py")
    if not script.exists():
        return
    _survey_try[0] = time.time()
    print(f"{time.strftime('%d.%m. %H:%M')} Spúšťam automatický prieskum cien…")
    try:
        subprocess.run([sys.executable, str(script), "--auto"], cwd=str(script.parent), timeout=3 * 3600)
    except Exception as e:
        print(f"[!] prieskum cien: {e}", file=sys.stderr)


_heu = {"day": None}


def auto_heureka():
    """Každú noc po polnoci (raz za deň) spusti heureka.py na pozadí – ceny nových kusov v obchodoch."""
    if os.getenv("HEUREKA_ON", "1") != "1":
        return
    today = time.strftime("%Y-%m-%d")
    if _heu["day"] == today or time.localtime().tm_hour >= 6:   # len medzi 0:00 a 6:00
        return
    script = Path(__file__).with_name("heureka.py")
    if not script.exists():
        return
    try:
        if today in json.loads(script.with_name("heureka_data.json").read_text(encoding="utf-8")).get("dni", {}):
            _heu["day"] = today
            return
    except Exception:
        pass
    _heu["day"] = today
    print(f"{time.strftime('%d.%m. %H:%M')} Spúšťam prieskum cien na Heureke (na pozadí)…")
    try:
        subprocess.Popen([sys.executable, str(script)], cwd=str(script.parent),
                         stdout=open(script.with_name("heureka_log.txt"), "w"), stderr=subprocess.STDOUT)
    except Exception as e:
        print(f"[!] heureka: {e}", file=sys.stderr)


_vthread = {"on": False}


def vinted_loop():
    """Vinted vo vlastnom vlákne – beží stále, nečaká na Bazoš. Nový inzerát pošle do ~15 s."""
    if not VINTED_STATE.exists():                    # prvé spustenie: prevezmi už videné Vinted inzeráty
        old = {k: v for k, v in load_state().items() if k.startswith("v")}
        save_state(old, VINTED_STATE)
    while True:
        try:
            if quiet_seconds():
                time.sleep(60)
                continue
            start = time.time()
            state = load_state(VINTED_STATE)
            n = process_vinted(state)
            if len(state) > 20000:
                state = dict(list(state.items())[-20000:])
            save_state(state, VINTED_STATE)
            if n:
                _day["alerts"] += n
                print(f"{time.strftime('%d.%m. %H:%M')} Vinted: upozornení {n}")
            if time.time() - _vstat["t"] >= 3600:            # raz za hodinu: dôkaz, že Vinted beží
                print(f"{time.strftime('%d.%m. %H:%M')} Vinted za hodinu: {_vstat['passes']} prechodov, "
                      f"{_vstat['items']} inzerátov ({_vstat['new']} nových), chýb {_vstat['fail']}")
                _vstat.update(t=time.time(), passes=0, items=0, new=0, fail=0)
            time.sleep(max(2, VINTED_SEC - (time.time() - start)))
        except Exception as e:
            print(f"{time.strftime('%d.%m. %H:%M')} [!] Vinted chyba: {e}", file=sys.stderr)
            time.sleep(30)


def start_vinted_thread():
    if VINTED_ON and not _vthread["on"]:
        import threading
        threading.Thread(target=vinted_loop, daemon=True, name="vinted").start()
        _vthread["on"] = True
        print(f"{time.strftime('%d.%m. %H:%M')} Vinted beží cez {VINTED_CLIENT}, každých {VINTED_SEC} s")
        print(f"{time.strftime('%d.%m. %H:%M')} 🤝 Zjednaj tipy: " + (f"zapnuté (do −{NEGO_PCT * 100:.0f} %, od {NEGO_MIN_PRICE} €)"
              if NEGO_ON else "vypnuté (chýba TELEGRAM_CHAT_ID_ZJEDNAJ)"))


def vinted_tick():
    """Rýchla kontrola Vinted mimo hlavného behu (každých VINTED_SEC sekúnd)."""
    global _last_vinted
    if not VINTED_ON or _vthread["on"] or time.time() - _last_vinted < VINTED_SEC or quiet_seconds():
        return
    _last_vinted = time.time()
    try:
        state = load_state()
        n = process_vinted(state)
        save_state(state)
        if n:
            _day["alerts"] += n
            print(f"{time.strftime('%d.%m. %H:%M')} Vinted: upozornení {n}")
    except Exception as e:
        print(f"[!] Vinted chyba: {e}", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--loop":
        loop(int(sys.argv[2]) if len(sys.argv) > 2 else 60)
    else:
        main()
