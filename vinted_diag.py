#!/usr/bin/env python3
"""Diagnostika Vinted: prejde aktuálny katalóg rovnako ako strážca a pri každom kandidátovi vypíše, prečo prešiel / neprešiel.
Spustenie:  cd ~/bazos-strazca && python vinted_diag.py
Pošle ~10 požiadaviek na Vinted, nič neposiela do Telegramu."""
import re
import sys
import collections

sys.argv = ["x"]
import bazos_strazca as b  # noqa: E402

why = collections.Counter()
unknown = []
for q, max_price, *mn in b.VINTED_QUERIES[:3]:                 # iphone, macbook, samsung galaxy
    data = b._vinted_search_html(q, max_price, mn[0] if mn else 0)
    if data is None:
        print("hľadanie", q, "sa nenačítalo (blokovanie?)")
        continue
    print(f"\n=== {q}: {len(data['items'])} inzerátov ===")
    for x in data["items"]:
        title, full = x["title"], x["full"]
        m = re.search(r"Model:\s*([^,]+)", full, re.I)
        if m and m.group(1).lower() not in title.lower():
            title = f"{title} {m.group(1)}"
        quick = b.estimate(title, title)
        if not quick:
            why["nepoznaný model"] += 1
            unknown.append(title[:50])
            continue
        if b.VINTED_ACC.search(title) or b.neg_search(b.VINTED_BAD, title) or b.VINTED_BAD_STATE.search(full):
            why["príslušenstvo / zlý stav v nadpise"] += 1
            continue
        if quick[0].startswith(("iPhone", "Galaxy", "Pixel", "Xiaomi")) and "model:" not in full.lower():
            why["chýba 'model:' (kryt/príslušenstvo)"] += 1
            continue
        price = b._money(x.get("total_item_price") or x.get("price"))
        total = price + b.VINTED_SHIP
        if price < 0.55 * quick[1] or total > b.VINTED_MAX_RATIO * quick[1]:
            why["cena mimo rozsahu (<55 % alebo príliš drahé)"] += 1
            continue
        if quick[1] * b.SELL_FACTOR - total < b.vinted_need(quick[1], quick[0]):
            why["malý zisk (rýchly odhad)"] += 1
            continue
        # kandidát – rovnaké kroky ako bot
        desc, reviews = b._vinted_detail(x["url"])
        text = desc or title
        line = f"  KANDIDÁT {quick[0]} {price:.0f} € | recenzie {reviews} | krajina {b._vdet['country']} | popis {len(desc)} zn."
        if reviews is not None and reviews < b.VINTED_MIN_REVIEWS:
            print(line, "-> ZAMIETNUTÉ: predajca bez recenzií"); why["bez recenzií"] += 1; continue
        if b.neg_search(b.VINTED_BAD, text):
            print(line, "-> ZAMIETNUTÉ: poškodenie v popise"); why["poškodenie v popise"] += 1; continue
        if b.VINTED_SCAM.search(f"{title} {text}") or b.PHOTO_SCAM.search(f"{title} {text}"):
            print(line, "-> ZAMIETNUTÉ: podozrenie na podvod"); why["podvod"] += 1; continue
        item = {"title": title, "price": round(total), "loc": "Vinted", "url": x["url"], "snippet": ""}
        if b.too_cheap_console(quick[0], quick[1], total, text) or b.is_accessory_or_bundle(quick[0], title, total, quick[1]):
            print(line, "-> ZAMIETNUTÉ: príslušenstvo/balík"); why["balík"] += 1; continue
        ev = b.evaluate(item, text, repair_ok=False)
        if not ev:
            print(line, "-> ZAMIETNUTÉ: evaluate() nič nevrátil"); why["evaluate None"] += 1; continue
        need = b.vinted_need(ev["value"], ev["name"])
        if ev["profit"] < need:
            print(line, f"-> ZAMIETNUTÉ: zisk {ev['profit']} < {need} ({'; '.join(ev['notes'])})"); why["malý zisk po detaile"] += 1; continue
        if any("GB neuvedené" in n for n in ev["notes"]):
            print(line, "-> ZAMIETNUTÉ: GB neuvedené"); why["GB neuvedené"] += 1; continue
        if any(k in n for n in ev["notes"] for k in ("displej", "zadné sklo", "neoriginálny")):
            print(line, "-> ZAMIETNUTÉ: oprava"); why["oprava"] += 1; continue
        print(line, f"-> PRÍDE do Telegramu (zisk {ev['profit']} €)"); why["PRÍDE"] += 1

print("\nSÚHRN:", dict(why))
print("Nepoznané modely (prvých 12):", unknown[:12])
