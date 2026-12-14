#!/usr/bin/env python3
"""Jednorazový test (10 min): ktorý zdroj na Bazoši ukazuje nové inzeráty najskôr.
Spusti, keď je strážca zastavený (aby sa požiadavky nesčítali):
    pkill -f bazos_strazca; python zdroje_test.py
Porovnáva RSS so zoznamami sekcie a podkategórií – pre každý inzerát si pamätá, kedy ho ktorý zdroj ukázal prvý."""
import re
import time
import random
import requests

UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"}
ROUNDS, GAP = 10, 60
s = requests.Session()


def get(url):
    time.sleep(1.5 + random.random())
    try:
        r = s.get(url, headers=UA, timeout=20)
    except requests.RequestException as e:
        print("  chyba:", url, e.__class__.__name__)
        return ""
    if r.status_code != 200:
        print("  HTTP", r.status_code, url)
        if r.status_code in (403, 429, 503):
            raise SystemExit("Bazoš brzdí – test zastavený. Spusti strážcu znova.")
        return ""
    return r.text


ids = lambda html: {int(m) for m in re.findall(r"/inzerat/(\d+)/", html)}

# 1. test (14.12.): RSS sa obnovuje po dávkach (~8 min), hlavná stránka Mobilov je samé staré/topované.
# 2. test: podkategórie a hľadanie (zoradené od najnovších)
sources = {
    "RSS": "https://www.bazos.sk/rss.php?rub=mo",
    "Apple (podkat.)": "https://mobil.bazos.sk/iphone/",
    "Samsung (podkat.)": "https://mobil.bazos.sk/samsung/",
    "hľadanie iphone": "https://mobil.bazos.sk/?hledat=iphone&cenaod=50",
    "hľadanie všetko": "https://mobil.bazos.sk/?hledat=&cenaod=50",
}
print("Zdroje:", ", ".join(f"{k} ({v})" for k, v in sources.items()))

first = {k: {} for k in sources}          # zdroj -> {id: kedy prvý raz videný}
start = time.time()
for rnd in range(ROUNDS):
    t0 = time.time()
    for name, url in sources.items():
        for i in ids(get(url)):
            first[name].setdefault(i, time.time())
    newest = {k: max(v) if v else 0 for k, v in first.items()}
    print(f"kolo {rnd + 1}/{ROUNDS}: najnovšie ID – " + ", ".join(f"{k}: {v}" for k, v in newest.items()))
    if rnd < ROUNDS - 1:
        time.sleep(max(5, GAP - (time.time() - t0)))

# vyhodnotenie: inzeráty, ktoré pribudli počas testu (nie tie, čo tam boli od začiatku)
print("\n=== VÝSLEDOK ===")
rss = first["RSS"]
base = min(rss) if rss else 0
for name, seen in first.items():
    fresh = {i: t for i, t in seen.items() if t - start > 30}            # objavili sa až počas testu
    both = [rss[i] - t for i, t in fresh.items() if i in rss and rss[i] - start > 30]
    only = [i for i in fresh if i not in rss]
    line = f"{name}: nových {len(fresh)}"
    if name != "RSS" and both:
        both.sort()
        line += f", oproti RSS skôr o medián {both[len(both) // 2]:.0f} s (z {len(both)} spoločných)"
    if name != "RSS":
        line += f", v RSS vôbec neboli: {len(only)}"
    print(line)
print("\nPošli Claudovi screenshot tohto výsledku. Potom spusti strážcu znova:")
print("nohup sh ~/.termux/boot/strazca.sh >/dev/null 2>&1 &")
