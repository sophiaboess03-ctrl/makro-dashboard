"""Feste Zuordnung der Felder der Dozenten-App (Lese-Schnittstelle /extern/v1, Update 39).

Grundlage: echte Antworten vom 03.12.2026 16:30 (Datei «Dozenten-App_Antworten_2026-12-03_1631.json»). Bis Update 38 wurden die
Felder über Namenslisten erraten (simulation_api), was bei Einstand, Tagesgewinn, Wertgewinn, Renditen «seit Start» und den
Sektorcodes falsch oder gar nicht zugeordnet hat. Erkennt eine Funktion hier das bekannte Format, gilt ausschliesslich diese
Zuordnung; sonst bleibt die tolerante Auswertung von simulation_api als Rückfall.

Bekanntes Format (Auszug):
- portfolio: stand, cash, reserviert, verfuegbar, titelwert, gesamt, einzahlungen, performance (Dezimal), positionen[
  symbol, name, sektor (englisch), art Equity|Bond, rendite (YTM % bei Bonds), marchzins (% vom Nominal), menge (Stück bzw.
  Nominal), kurs (USD bzw. % clean), kursTag, kursZeitUtc, wert, einstandBetrag, einstandKurs (nur Aktien), gewinn,
  gewinnProzent, vortagKurs, aenderung, aenderungProzent, tagGewinn], ergebnis{tagGewinn, tagProzent, gesamtGewinn,
  gesamtProzent, offenAktien, offenAnleihen, realisiert, zinsenCoupons}.
- performance: zeilen[schluessel P | K:EQ/K:BOND/K:CASH | S:EQ:<GICS> | T:<Symbol>, ebene portfolio/klasse/sektor/titel,
  heute/monat/hpr{bm, comp} als Dezimal], tage, live{stand}, konkurrenz (leer = kein Rang).
- allokation: strategie{Equity, Bond, Cash}, bandbreiten, monate[monat, wirksamAb, offen, status, klassen{Equity, Bond, Cash},
  sektoren{GICS: % Vermögen}, sektorBenchmark{GICS: % Aktien}].
- sektoren: zeilen[segment CASH|BOND|EQ:<GICS>, ziel, ist (% Vermögen inkl. Cash des Segments), benchmarkGewicht, marktwert, cash].
- benchmark: gewichte{basis, aktuell, monate[monat, wirksam{GICS: % Aktien}]}, rendite{heute, monat, seitStart}.
- erwartungen: fragen[id q1…q14, klassen[key A/B/C, text]], ueberzeugung[[1, gering, 50], [2, mittel, 70], [3, hoch, 90]],
  monate[monat, gesperrt, gespeichert{erwartung{antworten{q1: {klasse, ueberzeugung, begruendung} | q12: {oben, unten}}, szenario}}].
- ips: gespeichert{ips{zahlen{renditeMin, …, durationMax}, faktoren, ausgeschlosseneTitel}}.
"""
from __future__ import annotations

import pandas as pd

from makro import config as C

GICS = {"10": "Energie", "15": "Grundstoffe", "20": "Industrie", "25": "Zykl. Konsum", "30": "Basiskonsum", "35": "Gesundheit",
        "40": "Finanzen", "45": "IT", "50": "Kommunikation", "55": "Versorger", "60": "Immobilien"}
KLASSE = {"Equity": "Aktien", "Bond": "Treasuries", "Cash": "Cash", "K:EQ": "Aktien", "K:BOND": "Treasuries", "K:CASH": "Cash"}
POS_KLASSE = {"Equity": "Aktie", "Bond": "Treasury"}
PERIODE = {"heute": "Heute", "monat": "Monat", "hpr": "Seit Start"}
SEITE = {"comp": "Composite", "bm": "Benchmark"}
EBENE = {"portfolio": "Portfolio", "klasse": "Klasse", "sektor": "Sektor", "titel": "Titel"}
# IPS-Zahlen der Dozenten-App → Feld im Dashboard (ips.FELDER)
IPS_FELDER = {"renditeMin": "rendite_min", "renditeZiel": "rendite_ziel", "aktivZiel": "rendite_rel", "maxVerlust": "verlust_max",
              "maxVola": "vola_max", "teMax": "te_max", "betaMin": "beta_min", "betaMax": "beta_max", "saaAktien": "saa_aktien",
              "saaAnleihen": "saa_anleihen", "saaCash": "saa_cash", "aktienMin": "aktien_min", "aktienMax": "aktien_max",
              "anleihenMin": "anleihen_min", "anleihenMax": "anleihen_max", "cashMin": "cash_min", "cashMax": "cash_max",
              "toleranz": "rebal_toleranz", "sektorAbweichung": "sektor_abw_max", "maxPosition": "titel_max",
              "minTitel": "aktien_anzahl_min", "asMin": "active_share_min", "asMax": "active_share_max",
              "durationMin": "duration_min", "durationMax": "duration_max"}
UEB_NAME = {1: "tief", 2: "mittel", 3: "hoch"}           # Stufen der Dozenten-App → Namen im Dashboard


def ticker(sym) -> str:
    """Symbol der Dozenten-App → Yahoo-Ticker wie im Tracker: Reuters-Klassen «BFb» → «BF-B», «BRK.B» → «BRK-B»."""
    import re

    s = str(sym or "").strip()
    if re.fullmatch(r"[A-Z]{1,5}[a-z]", s):
        return f"{s[:-1]}-{s[-1].upper()}"
    return s.upper().replace(".", "-").replace("/", "-")


def _z(x) -> float | None:
    try:
        return None if x is None or x == "" else float(x)
    except (TypeError, ValueError):
        return None


def sektor(code) -> str | None:
    c = str(code or "").split(":")[-1]
    return GICS.get(c)


# ---------------------------------------------------------------------------
# Erkennen
# ---------------------------------------------------------------------------
def ist_portfolio(p) -> bool:
    return isinstance(p, dict) and isinstance(p.get("positionen"), list) and "gesamt" in p and isinstance(p.get("ergebnis"), dict)


def ist_performance(p) -> bool:
    z = p.get("zeilen") if isinstance(p, dict) else None
    return isinstance(z, list) and bool(z) and isinstance(z[0], dict) and "schluessel" in z[0] and "hpr" in z[0]


def ist_allokation(a) -> bool:
    return isinstance(a, dict) and isinstance(a.get("monate"), list) and isinstance(a.get("strategie"), dict)


def ist_sektoren(s) -> bool:
    z = s.get("zeilen") if isinstance(s, dict) else None
    return isinstance(z, list) and bool(z) and isinstance(z[0], dict) and "segment" in z[0] and "ist" in z[0]


def ist_benchmark(b) -> bool:
    return isinstance(b, dict) and isinstance(b.get("gewichte"), dict) and isinstance(b.get("rendite"), dict)


def ist_erwartungen(e) -> bool:
    return isinstance(e, dict) and isinstance(e.get("fragen"), list) and isinstance(e.get("monate"), list)


def ist_ips(i) -> bool:
    return isinstance(i, dict) and isinstance((((i.get("gespeichert") or {}).get("ips") or {}).get("zahlen")), dict)


# ---------------------------------------------------------------------------
# Portfolio
# ---------------------------------------------------------------------------
SPALTEN = ["ticker", "isin", "name", "klasse", "sektor", "stueck", "kurs", "wert", "gewicht", "einstand", "einstand_betrag",
           "gewinn", "gewinn_pct", "tag_usd", "tag_pct", "vortag_kurs", "marchzins_pct", "ytm", "kurs_tag", "kurs_zeit",
           "kupon_roh", "faellig_roh", "sektor_app", "kupon", "faelligkeit"]


def portfolio_info(p: dict) -> dict:
    """Wie simulation_api.portfolio_info, aber mit fester Zuordnung und allen Feldern der Dozenten-App."""
    import simulation_api as S

    total = _z(p.get("gesamt"))
    zeilen = []
    for r in p.get("positionen") or []:
        art = POS_KLASSE.get(r.get("art"), "Aktie")
        sym = str(r.get("symbol") or "").strip()
        menge, betrag = _z(r.get("menge")), _z(r.get("einstandBetrag"))
        ein = _z(r.get("einstandKurs"))
        if ein is None and betrag is not None and menge:
            ein = betrag / menge * (100 if art == "Treasury" else 1)     # Treasuries: Einstand in % vom Nominal (clean)
        isin = S.isin_aus_symbol(sym) if art == "Treasury" else None
        z = dict(ticker=ticker(sym) if art == "Aktie" else sym, isin=isin,
                 name=r.get("name") or sym, klasse=art, sektor=r.get("sektor") or "", stueck=menge, kurs=_z(r.get("kurs")),
                 wert=_z(r.get("wert")), gewicht=(_z(r.get("wert")) / total * 100) if total and _z(r.get("wert")) is not None else None,
                 einstand=ein, einstand_betrag=betrag, gewinn=_z(r.get("gewinn")),
                 gewinn_pct=(_z(r.get("gewinnProzent")) * 100) if _z(r.get("gewinnProzent")) is not None else None,
                 tag_usd=_z(r.get("tagGewinn")),
                 tag_pct=(_z(r.get("aenderungProzent")) * 100) if _z(r.get("aenderungProzent")) is not None else None,
                 vortag_kurs=_z(r.get("vortagKurs")), marchzins_pct=_z(r.get("marchzins")),
                 ytm=_z(r.get("rendite")) if art == "Treasury" else None, kurs_tag=r.get("kursTag"), kurs_zeit=r.get("kursZeitUtc"),
                 kupon_roh=None, faellig_roh=None)
        z["sektor_app"] = S.sektor_name(z["sektor"]) if art == "Aktie" and z["sektor"] else None
        kupon, faellig = S.treasury_details(z) if art == "Treasury" else (None, None)
        z["kupon"], z["faelligkeit"] = kupon, faellig
        zeilen.append(z)
    pos = pd.DataFrame(zeilen, columns=SPALTEN)
    e = p.get("ergebnis") or {}
    wert_pos = _z(p.get("titelwert"))
    if wert_pos is None and len(pos):
        wert_pos = float(pos["wert"].sum())
    return dict(total=total, cash=_z(p.get("cash")), datum=p.get("stand"), positionen=pos, roh=pd.DataFrame(p.get("positionen") or []),
                pfad="Portfolio › Positionen", wert_pos=wert_pos, tag_usd=_z(e.get("tagGewinn")), anzahl=len(pos),
                reserviert=_z(p.get("reserviert")), verfuegbar=_z(p.get("verfuegbar")), einzahlungen=_z(p.get("einzahlungen")),
                performance=_z(p.get("performance")), ergebnis=e, ohne_kurs=list(p.get("ohneKurs") or []), schema="v1")


def kennzahlen(pi: dict, team: dict | None = None) -> dict:
    """Kennzahlen der Portfolio-Kachel exakt aus der Dozenten-App (Felder `portfolio` und `portfolio.ergebnis`)."""
    e = pi.get("ergebnis") or {}
    pos = pi["positionen"]
    total, cash = pi.get("total"), pi.get("cash")
    einz = pi.get("einzahlungen") or (team or {}).get("startkapital")
    gp = _z(e.get("gesamtProzent"))
    gp = gp * 100 if gp is not None else None
    tp = _z(e.get("tagProzent"))
    return dict(total=total, einz=einz, heute=_z(e.get("tagGewinn")), heute_pct=tp * 100 if tp is not None else None,
                gewinn=_z(e.get("gesamtGewinn")), gewinn_pct=gp, rang=None, teams=None,
                aktien=float(pos.loc[pos["klasse"] == "Aktie", "wert"].sum()) if len(pos) else 0.0,
                anleihen=float(pos.loc[pos["klasse"] == "Treasury", "wert"].sum()) if len(pos) else 0.0,
                cash=cash, reserviert=pi.get("reserviert"), wertschriften=pi.get("wert_pos"),
                wg_a=_z(e.get("offenAktien")), wg_t=_z(e.get("offenAnleihen")), real=_z(e.get("realisiert")),
                zinsen=_z(e.get("zinsenCoupons")),
                # TWR = MWR = Total Gewinn %, solange ausser dem Startkapital keine Ein-/Auszahlungen erfolgen (wie in der App)
                twr=gp, mwr=gp, quelle_tracker=set(), abgeleitet={"twr", "mwr"}, datum=pi.get("datum"),
                unvollstaendig=list(e.get("tagUnvollstaendig") or []), schema="v1")


# ---------------------------------------------------------------------------
# Renditen
# ---------------------------------------------------------------------------
def renditen_lang(perf: dict) -> pd.DataFrame:
    """(ebene, name, seite, periode, wert als Dezimal, pfad) – Seit Start = hpr der Dozenten-App."""
    zeilen = []
    for z in perf.get("zeilen") or []:
        ebene = EBENE.get(z.get("ebene"))
        if ebene is None:
            continue
        if ebene == "Portfolio":
            name = "Gesamtportfolio"
        elif ebene == "Klasse":
            name = KLASSE.get(z.get("schluessel"), z.get("name"))
        elif ebene == "Sektor":
            name = sektor(z.get("segment") or z.get("schluessel")) or z.get("name")
        else:
            name = ticker(z.get("symbol")) if z.get("symbol") else str(z.get("name") or "")
        for pk, per in PERIODE.items():
            for sk, seite in SEITE.items():
                w = _z((z.get(pk) or {}).get(sk))
                if w is None:
                    continue
                zeilen.append(dict(ebene=ebene, name=name, seite=seite, periode=per, wert=w,
                                   pfad=f"performance › {z.get('schluessel')} › {pk} › {sk}"))
    return pd.DataFrame(zeilen, columns=["ebene", "name", "seite", "periode", "wert", "pfad"])


def reihen(perf: dict) -> list[tuple[str, pd.DataFrame]]:
    """Verlauf (seit Start, in %) des Gesamtportfolios und der Benchmark."""
    tage = perf.get("tage") or []
    for z in perf.get("zeilen") or []:
        if z.get("ebene") == "portfolio":
            r = z.get("reihe") or {}
            d = {}
            for k, n in (("comp", "Portfolio"), ("bm", "Benchmark")):
                v = r.get(k) or []
                if len(v) == len(tage):
                    d[n] = [float(x) / 100 for x in v]          # die App liefert die Reihe in %, Anzeige erwartet Dezimal
            if d:
                return [("Seit Start", pd.DataFrame(d, index=pd.to_datetime(tage)))]
    return []


# ---------------------------------------------------------------------------
# Gewichte: Allokation, Sektoren, Benchmark
# ---------------------------------------------------------------------------
def monat_wirksam(monate: list, heute: pd.Timestamp | None = None) -> dict | None:
    """Monat, dessen Taktik heute gilt (letzter mit wirksamAb ≤ heute), sonst der erste."""
    h = (heute or pd.Timestamp.today()).normalize()
    gueltig = [m for m in monate if m.get("wirksamAb") and pd.Timestamp(m["wirksamAb"]) <= h]
    return (gueltig[-1] if gueltig else (monate[0] if monate else None))


def allokation_lang(a: dict) -> pd.DataFrame:
    """Zeilen (art, name, mass, wert, pfad). Masse: Ziel (= Taktik des heute gültigen Monats, % Vermögen), «Taktik <Monat>»,
    Strategie, Min, Max; Sektoren zusätzlich «Benchmark (% Aktien)»."""
    zeilen = []

    def add(art, name, mass, wert, pfad):
        w = _z(wert)
        if name and w is not None:
            zeilen.append(dict(art=art, name=name, mass=mass, wert=w, pfad=pfad))
    for k, v in (a.get("strategie") or {}).items():
        add("klasse", KLASSE.get(k), "Strategie", v, f"strategie › {k}")
    for k, b in (a.get("bandbreiten") or {}).items():
        add("klasse", KLASSE.get(k), "Min", (b or {}).get("min"), f"bandbreiten › {k} › min")
        add("klasse", KLASSE.get(k), "Max", (b or {}).get("max"), f"bandbreiten › {k} › max")
    monate = a.get("monate") or []
    w = monat_wirksam(monate)
    for m in monate:
        massen = [f"Taktik {m.get('monat')}"] + (["Ziel"] if m is w else [])
        for mass in massen:
            for k, v in (m.get("klassen") or {}).items():
                add("klasse", KLASSE.get(k), mass, v, f"monate › {m.get('monat')} › klassen › {k}")
            for c, v in (m.get("sektoren") or {}).items():
                add("sektor", GICS.get(str(c)), mass, v, f"monate › {m.get('monat')} › sektoren › {c}")
        if m is w:
            for c, v in (m.get("sektorBenchmark") or {}).items():
                add("sektor", GICS.get(str(c)), "Benchmark (% Aktien)", v, f"monate › {m.get('monat')} › sektorBenchmark › {c}")
    return pd.DataFrame(zeilen, columns=["art", "name", "mass", "wert", "pfad"])


def sektoren_lang(s: dict) -> pd.DataFrame:
    """Ist und Ziel je Sektor in % des Vermögens (Ist inkl. Cash im Segment, wie in der App), Benchmark, Marktwert."""
    zeilen = []
    for z in s.get("zeilen") or []:
        seg = str(z.get("segment") or "")
        if seg.startswith("EQ:"):
            art, name = "sektor", sektor(seg)
        elif seg in ("BOND", "CASH"):
            art, name = "klasse", "Treasuries" if seg == "BOND" else "Cash"
        else:
            continue
        for mass, feld in (("Ist", "ist"), ("Ziel", "ziel"), ("Benchmark (% Vermögen)", "benchmarkGewicht"),
                           ("Marktwert USD", "marktwert"), ("Cash im Segment USD", "cash")):
            w = _z(z.get(feld))
            if name and w is not None:
                zeilen.append(dict(art=art, name=name, mass=mass, wert=w, pfad=f"sektoren › {seg} › {feld}"))
    return pd.DataFrame(zeilen, columns=["art", "name", "mass", "wert", "pfad"])


def benchmark_lang(b: dict) -> pd.DataFrame:
    g = b.get("gewichte") or {}
    zeilen = []
    m = monat_wirksam(g.get("monate") or [])
    quellen = [("Wirksam (% Aktien)", (m or {}).get("wirksam") or {}), ("Aktuell (% Aktien)", (g.get("aktuell") or {}).get("gewichte") or {}),
               (f"Basis {(g.get('basis') or {}).get('bezeichnung', '')}".strip(), (g.get("basis") or {}).get("gewichte") or {})]
    for mass, d in quellen:
        for c, v in d.items():
            w = _z(v)
            if GICS.get(str(c)) and w is not None:
                zeilen.append(dict(art="sektor", name=GICS[str(c)], mass=mass, wert=w, pfad=f"benchmark › {mass} › {c}"))
    return pd.DataFrame(zeilen, columns=["art", "name", "mass", "wert", "pfad"])


def benchmark_renditen(b: dict) -> pd.DataFrame:
    r = b.get("rendite") or {}
    zeilen = [dict(ebene="Portfolio", name="Benchmark 50/50", seite="Benchmark", periode=per, wert=_z(r.get(k)), pfad=f"benchmark › rendite › {k}")
              for k, per in (("heute", "Heute"), ("monat", "Monat"), ("seitStart", "Seit Start")) if _z(r.get(k)) is not None]
    return pd.DataFrame(zeilen, columns=["ebene", "name", "seite", "periode", "wert", "pfad"])


# ---------------------------------------------------------------------------
# Erwartungen und IPS
# ---------------------------------------------------------------------------
def ueberzeugung(e: dict) -> list[tuple[int, str, float]]:
    out = []
    for x in e.get("ueberzeugung") or []:
        try:
            out.append((int(x[0]), str(x[1]), float(x[2])))
        except (TypeError, ValueError, IndexError):
            pass
    return out


def erwartungen(e: dict) -> dict:
    """{Monat: {gesperrt, antworten {Frage-Nr: {antwort (Text wie im Dashboard), stufe, ueberzeugung (Name), begruendung} |
    12: {oben [Sektoren], unten [...]}}, szenario}}. Frage-Nr = Nummer im Dashboard (aus der id q7 → 7)."""
    texte = {}
    for f in e.get("fragen") or []:
        try:
            nr = int(str(f.get("id", "")).lstrip("q"))
        except ValueError:
            continue
        texte[nr] = {k.get("key"): k.get("text") for k in f.get("klassen") or []}
    out = {}
    for m in e.get("monate") or []:
        g = (((m.get("gespeichert") or {}).get("erwartung")) or {})
        ant = {}
        for qid, a in (g.get("antworten") or {}).items():
            try:
                nr = int(str(qid).lstrip("q"))
            except ValueError:
                continue
            stufe = int(a["ueberzeugung"]) if _z(a.get("ueberzeugung")) is not None else None
            x = dict(stufe=stufe, ueberzeugung=UEB_NAME.get(stufe), begruendung=str(a.get("begruendung") or "").strip())
            if "oben" in a or "unten" in a:
                x.update(oben=[GICS.get(str(c), str(c)) for c in a.get("oben") or []],
                         unten=[GICS.get(str(c), str(c)) for c in a.get("unten") or []])
            else:
                x.update(klasse=a.get("klasse"), antwort=texte.get(nr, {}).get(a.get("klasse")))
            ant[nr] = x
        out[m.get("monat")] = dict(gesperrt=bool(m.get("gesperrt")), antworten=ant, szenario=str(g.get("szenario") or ""),
                                   gespeichert=bool(g))
    return out


def ips_zahlen(i: dict) -> dict:
    """{Dashboard-Feld: Wert} aus dem in der Dozenten-App gespeicherten IPS."""
    z = (((i.get("gespeichert") or {}).get("ips") or {}).get("zahlen")) or {}
    return {IPS_FELDER[k]: _z(v) for k, v in z.items() if k in IPS_FELDER and _z(v) is not None}


def ueberzeugung_anwenden(e: dict) -> bool:
    """Prozentwerte der Überzeugungsstufen aus der Dozenten-App in die Konfiguration übernehmen (tief/mittel/hoch)."""
    u = ueberzeugung(e)
    if len(u) != 3:
        return False
    neu = [(UEB_NAME.get(n, name), p) for n, name, p in sorted(u)]
    if neu != list(C.UEBERZEUGUNG):
        C.UEBERZEUGUNG[:] = neu
    return True
