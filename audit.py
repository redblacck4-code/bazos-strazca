"""Kontrola, či strážca vidí všetko: python audit.py   (alebo: python audit.py 24  = posledných 24 h)
Porovná inzeráty, ktoré zachytil štatistický bot (GitHub), s tým, čo má strážca v seen.json.
- „nevidel“ = strážca o inzeráte vôbec nevie (unikol mu)
- „výhodné“ = podľa nadpisu a ceny by mal prísť do Telegramu (bez započítania cesty a stavu)"""
import json, re, sys, time
from pathlib import Path
import requests
import bazos_strazca as b

HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 12
URL = "https://raw.githubusercontent.com/redblacck4-code/bazos-statistiky/main/data/listings.json"

L = requests.get(URL, timeout=60).json()
seen = json.loads(Path(b.STATE_FILE).read_text(encoding="utf-8")) if Path(b.STATE_FILE).exists() else {}
now = time.time()
rows = [(i, r) for i, r in L.items() if now - r["f"] <= HOURS * 3600 and r.get("p", 0) >= 50]

def psc(r):
    m = re.search(r"\|([^|]*?(\d{3})\s?(\d{2}))\s*\|", r.get("h", ""))
    return m.group(1) if m else ""

missed, good, good_missed = [], [], []
for i, r in rows:
    in_bot = i in seen
    if not in_bot:
        missed.append((i, r))
    est = b.estimate(r["t"], r["t"])
    if not est:
        continue
    name, value, _ = est
    value += b.mem_adjust(name, r["t"])[0]
    loc = psc(r)
    reg = b.region(loc) if loc else None
    if loc and not reg:
        continue                                   # vylúčený okres / východ
    travel = reg[1] if reg else b.POST_COST
    profit = round(value * b.SELL_FACTOR - r["p"] - travel)
    if profit >= b.required_profit(value, name) and r["p"] >= 0.35 * value:
        good.append((i, r, name, profit, loc))
        if not in_bot:
            good_missed.append((i, r, name, profit, loc))

print(f"Posledných {HOURS:g} h: štatistiky zachytili {len(rows)} inzerátov (od 50 €)")
print(f"  strážca ich videl: {len(rows) - len(missed)}  ({100 * (len(rows) - len(missed)) // max(1, len(rows))} %)")
print(f"  strážca NEVIDEL:   {len(missed)}")
print(f"\nVýhodné podľa nadpisu a ceny: {len(good)}, z toho strážca NEVIDEL: {len(good_missed)}")
for i, r, name, profit, loc in good_missed[:20]:
    t = time.strftime("%d.%m %H:%M", time.localtime(r["f"]))
    print(f"  ❌ {t}  {name}  {r['p']} € · zisk ~{profit} € · {loc or '?'}\n     {r['u']}")
if good and not good_missed:
    print("  ✅ všetky výhodné kusy strážca videl (či prišli do Telegramu, rozhodol ešte popis, stav a lokalita)")
if missed and len(missed) <= 15:
    print("\nNevidené (všetky):")
    for i, r in missed:
        print(f"  {time.strftime('%d.%m %H:%M', time.localtime(r['f']))}  {r['p']} €  {r['t'][:50]}")
