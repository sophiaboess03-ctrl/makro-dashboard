"""Qualitätskontrolle – Widerspruchs-Detektor (Update 38, Wunsch Sophy 03.12.2026).

Prüft, ob die Abgaben eines Monats zusammenpassen: Erwartungsfragen ↔ Taktik (Aktienquote, Duration, TIPS, Sektoren),
Erwartungen untereinander, Szenarien ↔ Erwartungen und Taktik, Sektorallokation ↔ Taktik, Trigger, Begründungen vollständig.

Status je Regel: **Widerspruch** (die Abgaben sagen Gegenteiliges), **Spannung** (möglich, aber in der Begründung erklären),
**stimmig**, **fehlt** (Angabe oder Begründung fehlt noch). Alles regelbasiert und ohne KI – die Regeln stehen in `REGELN_TEXT`.
"""
from __future__ import annotations

import html
import json
import math

import numpy as np
import pandas as pd
import streamlit as st

import seitenpdf as SP
from makro import config as C
from makro import ui
from storage import zahl

WID, SPA, STI, FEHLT = "widerspruch", "spannung", "stimmig", "fehlt"
FARBE = {WID: "#B93A32", SPA: "#B7791F", STI: "#2F855A", FEHLT: "#8A94A3"}
NAME = {WID: "Widerspruch", SPA: "Spannung", STI: "stimmig", FEHLT: "fehlt"}
SYMBOL = {WID: "✕", SPA: "!", STI: "✓", FEHLT: "○"}
RANG = {WID: 0, SPA: 1, FEHLT: 2, STI: 3}
B_ERW, B_ERW2, B_SZ, B_SEK, B_BEGR = ("Erwartungen ↔ Taktik", "Erwartungen untereinander", "Szenarien ↔ Erwartungen & Taktik",
                                       "Sektorallokation ↔ Taktik", "Begründungen & Vollständigkeit")
BEREICHE = [B_ERW, B_ERW2, B_SZ, B_SEK, B_BEGR]
GROWTH = ["IT", "Kommunikation", "Zykl. Konsum"]          # Näherung für den Growth-Stil (IWF-Schwergewichte)

# Schwellen (Pp. bzw. Jahre)
TILT = 0.5          # Aktienquote: ab ±0,5 Pp. gegen die SAA gilt als bewusste Wette
SEK = 0.25          # Sektor: ab ±0,25 Pp. des Aktienteils (wie die Richtungsprüfung der Sektorallokation)
DUR = 0.25          # Duration gegen die Benchmark
KORB = 0.5          # Körbe (defensiv/zyklisch, Growth)
MODELL_TIEF = 25    # Modell-Wahrscheinlichkeit der gewählten Antwort unter 25 % → Spannung
UEB_LUECKE = 20     # Überzeugung − Modell > 20 Pp. → Spannung
BEGR_MIN = 30


def W(bereich: str, name: str, status: str, ergebnis: str, text: str = "", tun: str = "") -> dict:
    return dict(bereich=bereich, name=name, status=status, ergebnis=ergebnis, text=text, tun=tun)


def _f(x, d=2, vz=True, e=""):
    return "–" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{ui.de(float(x), d, vz)}{e}"


# ---------------------------------------------------------------------------
# Daten eines Monats
# ---------------------------------------------------------------------------
def antworten(tab: pd.DataFrame | None, monat_id: str) -> dict:
    """{Fragennummer bzw. 'haupt': {antwort, ueberzeugung, begruendung, modell_p, modell_antwort, person, zeit}}."""
    if tab is None or tab.empty:
        return {}
    d = tab[tab["monat"].astype(str) == monat_id].sort_values("zeit").drop_duplicates("frage", keep="last")
    out = {}
    for _, r in d.iterrows():
        k = r["frage"] if str(r["frage"]) == "haupt" else int(float(r["frage"]))
        out[k] = dict(antwort=str(r.get("antwort") or ""), ueberzeugung=str(r.get("ueberzeugung") or ""),
                      begruendung=str(r.get("begruendung") or "").strip(), modell_p=zahl(r.get("modell_p")),
                      modell_antwort=str(r.get("modell_antwort") or ""), person=str(r.get("person") or ""), zeit=str(r.get("zeit"))[:16])
    return out


def _app(teil: str):
    try:
        import simulation_seite as SS

        return SS.cache_daten(teil)
    except Exception:  # noqa: BLE001
        return None


def antworten_app(monat_id: str) -> dict | None:
    """Abgegebene Antworten aus der Dozenten-App (Zwischenspeicher, Update 39) im Format von `antworten`."""
    import dozent_schema as DS

    ew = _app("erwartungen")
    if not DS.ist_erwartungen(ew):
        return None
    x = DS.erwartungen(ew).get(monat_id)
    if not x or not x["gespeichert"]:
        return None
    out = {}
    for nr, a in x["antworten"].items():
        antwort = json.dumps({"oben": a.get("oben", []), "unten": a.get("unten", [])}, ensure_ascii=False) if nr == 12 else (a.get("antwort") or "")
        out[nr] = dict(antwort=antwort, ueberzeugung=a.get("ueberzeugung") or "", begruendung=a.get("begruendung", ""), modell_p=None,
                       modell_antwort="", person="Dozenten-App", zeit="")
    if x.get("szenario"):
        out["haupt"] = dict(antwort="", ueberzeugung="", begruendung=x["szenario"], modell_p=None, modell_antwort="", person="Dozenten-App", zeit="")
    return out


def taktik_app(monat_id: str) -> dict | None:
    """In der Dozenten-App erfasste Taktik des Monats: {aktien, anleihen, cash, sektoren (% Vermögen)} oder None."""
    import dozent_schema as DS

    al = _app("allokation")
    if not DS.ist_allokation(al):
        return None
    m = next((x for x in al.get("monate") or [] if str(x.get("monat")) == monat_id), None)
    if not m or m.get("herkunft") != "erfasst":
        return None
    k = {DS.KLASSE.get(a): float(v) for a, v in (m.get("klassen") or {}).items()}
    return dict(aktien=k.get("Aktien", 0.0), anleihen=k.get("Treasuries", 0.0), cash=k.get("Cash", 0.0),
                sektoren={DS.GICS[str(c)]: float(v) for c, v in (m.get("sektoren") or {}).items() if str(c) in DS.GICS},
                status=m.get("status"))


def richtung(f: dict, antwort: str) -> int | None:
    """−1 = tiefer/fällt/Senkung, 0 = Mitte, +1 = höher/steigt/Erhöhung (Vorzeichen der Simulationsgrösse)."""
    for txt, lo, hi in f.get("optionen", []):
        if txt == antwort:
            return -1 if lo is None else 1 if hi is None else 0
    return None


def taktik_monat(ctx, monat: dict) -> dict:
    """Taktik des Monats (gespeichert) – sonst die gültige Taktik des Dashboards, mit Hinweis."""
    import taktik as T

    t = T.lese(ctx.tabellen.get("taktik"), monat["id"])
    ta = taktik_app(monat["id"])
    if ta is not None:            # Update 39: bewertet wird die in der Dozenten-App erfasste Taktik (Duration/TIPS aus dem Dashboard)
        basis = t or dict(duration=ctx.alloc.get("duration"), tips=ctx.alloc.get("tips"), begruendung="", person="", zeit="")
        t_app = dict(basis, aktien=ta["aktien"], anleihen=ta["anleihen"], cash=ta["cash"], sektoren=ta["sektoren"],
                     person="Dozenten-App", zeit=str(basis.get("zeit") or ""))
        a = T.alloc_dict(t_app, monat, ctx.alloc["neutral"], ctx.ips, ctx.alloc.get("regeln", []), ctx.gew, ctx.tabellen)
        quelle = (f"Taktik {monat['name']} aus der Dozenten-App ({ta['status']}); Duration und TIPS aus dem Dashboard"
                  + ("" if t is not None else " (gültige Taktik)"))
        gespeichert = t is not None
    elif t is not None:
        a = T.alloc_dict(t, monat, ctx.alloc["neutral"], ctx.ips, ctx.alloc.get("regeln", []), ctx.gew, ctx.tabellen)
        quelle = f"Taktik {monat['name']} ({t['person']}, {t['zeit'][:10]})"
        gespeichert = True
    else:
        a = ctx.alloc
        quelle = f"noch keine Taktik für {monat['name']} gespeichert – geprüft wird {a.get('quelle_txt', 'die gültige Taktik')}"
        gespeichert = False
    neutral = a["neutral"]
    sek = a["sektoren"].set_index("sektor") if isinstance(a["sektoren"], pd.DataFrame) else pd.DataFrame()
    aktiv = {s: float(sek.loc[s, "anteil_aktien"] - sek.loc[s, "sp500"]) for s in C.SEKTOREN if s in sek.index}
    return dict(aktien=float(a["aktien"]), anleihen=float(a["anleihen"]), cash=float(a["cash"]),
                tilt=float(a["aktien"]) - float(neutral["aktien"]), tilt_anl=float(a["anleihen"]) - float(neutral["anleihen"]),
                duration=a.get("duration"), tips=a.get("tips"), tips_neutral=neutral.get("tips"), aktiv=aktiv,
                begruendung=str(a.get("begruendung") or (t or {}).get("begruendung") or ""), quelle=quelle, gespeichert=gespeichert)


def _offen(monat: dict) -> bool:
    import taktik as T

    try:
        return pd.Timestamp.now() < T.frist(monat)
    except Exception:  # noqa: BLE001
        return True


# ---------------------------------------------------------------------------
# Regeln
# ---------------------------------------------------------------------------
def _gleich_wette(name: str, s: int, wert: float, schwelle: float, was: str, mass: str, bereich: str = B_ERW,
                  hart: bool = True, mitte_max: float | None = None, antwort: str = "") -> dict:
    """Erwartung in Richtung s (−1/0/+1) gegen eine Portfolio-Wette `wert` (gleiches Vorzeichen = stimmig)."""
    erw = f"Antwort «{antwort}»" if antwort else f"Erwartung {'↑' if s > 0 else '↓' if s < 0 else 'seitwärts'}"
    if s == 0:
        if mitte_max is not None and abs(wert) > mitte_max:
            return W(bereich, name, SPA, f"{erw} · {mass} {_f(wert)}",
                     f"Ihr erwartet keine grosse Bewegung, haltet aber eine deutliche Wette ({was}).",
                     "In der Begründung der Taktik erklären, warum die Wette trotzdem sinnvoll ist (z. B. Carry, anderer Horizont).")
        return W(bereich, name, STI, f"{erw} · {mass} {_f(wert)}")
    if s * wert < -schwelle:
        return W(bereich, name, WID if hart else SPA, f"{erw} · {mass} {_f(wert)}",
                 f"Die Erwartung spricht für {'mehr' if s > 0 else 'weniger'} {was}, die Taktik setzt das Gegenteil um.",
                 "Taktik anpassen oder die Erwartung ändern – sonst verliert ihr bei Eintreffen eurer eigenen Prognose." if hart
                 else "Kein harter Widerspruch (indirekter Zusammenhang), aber in der Taktik-Begründung erklären.")
    if s * wert > schwelle:
        return W(bereich, name, STI, f"{erw} · {mass} {_f(wert)}", "Erwartung und Taktik zeigen in dieselbe Richtung.")
    return W(bereich, name, STI if not hart else SPA, f"{erw} · {mass} {_f(wert)} (neutral)",
             "Die Erwartung ist gerichtet, die Taktik bleibt neutral – vertretbar bei tiefer Überzeugung.",
             "" if not hart else "Falls die Überzeugung mittel/hoch ist: die Erwartung auch im Portfolio umsetzen.")


def regeln_erwartung_taktik(ctx, a: dict, tk: dict) -> list[dict]:
    out = []
    if not any(k != "haupt" for k in a):
        return [W(B_ERW, "Erwartungsfragen ↔ Taktik", FEHLT, "noch keine Erwartungsfrage für diesen Monat gespeichert",
                  "Die Prüfung gegen die Taktik startet, sobald die ersten Antworten gespeichert sind.", "Seite «Erwartungen (Dozent)».")]
    F = C.FRAGE_BY_NR
    bench_dur = (ctx.bond or {}).get("duration")
    dur_diff = (float(tk["duration"]) - float(bench_dur)) if tk.get("duration") is not None and bench_dur is not None else None

    def s_(nr):
        x = a.get(nr)
        return richtung(F[nr], x["antwort"]) if x else None

    def fehlt(nr, was):
        return W(B_ERW, f"Frage {nr} ↔ {was}", FEHLT, "Frage noch nicht beantwortet", "", "Seite «Erwartungen (Dozent)».")

    # 1 S&P 500 ↔ Aktienquote
    s = s_(1)
    out.append(fehlt(1, "Aktienquote") if s is None else
               _gleich_wette("Frage 1 (S&P 500) ↔ Aktienquote", s, tk["tilt"], TILT, "Aktien", "Aktienquote vs. SAA (Pp.)", mitte_max=3,
                             antwort=a[1]["antwort"]))
    # 2 Aktien vs. Anleihen ↔ relative Quote
    s = s_(2)
    out.append(fehlt(2, "Aktien vs. Anleihen") if s is None else
               _gleich_wette("Frage 2 (Aktien vs. Anleihen) ↔ Quoten", s, tk["tilt"] - tk["tilt_anl"], TILT,
                             "Aktien gegenüber Anleihen", "Aktien − Anleihen vs. SAA (Pp.)", mitte_max=4,
                             antwort=a[2]["antwort"]))
    # 3 VIX ↔ Aktienquote (weich)
    s = s_(3)
    if s is None:
        out.append(fehlt(3, "Aktienquote"))
    else:
        out.append(_gleich_wette("Frage 3 (VIX) ↔ Aktienquote", -s, tk["tilt"], TILT, "Aktien (ein steigender VIX spricht für weniger)",
                                 "Aktienquote vs. SAA (Pp.)", hart=False, antwort=a[3]["antwort"]))
    # 4 Fed ↔ Duration, 5 10-J. ↔ Duration
    for nr, name, hart in ((4, "Frage 4 (Fed) ↔ Duration", False), (5, "Frage 5 (Rendite 10 J.) ↔ Duration", True)):
        s = s_(nr)
        if s is None:
            out.append(fehlt(nr, "Duration"))
        elif dur_diff is None:
            out.append(W(B_ERW, name, FEHLT, "Duration der Taktik oder der Benchmark fehlt"))
        else:
            # fallende Renditen/Senkung (s = −1) → längere Duration (dur_diff > 0) ist stimmig
            out.append(_gleich_wette(name, -s, dur_diff, DUR, "Duration (fallende Zinsen → länger)",
                                     f"Duration vs. Benchmark ({ui.de(bench_dur, 1)} J.) in J.", hart=hart, mitte_max=1.5 if nr == 5 else None,
                                     antwort=a[nr]["antwort"]))
    # 7 CPI ↔ TIPS
    s = s_(7)
    if s is None:
        out.append(fehlt(7, "TIPS"))
    else:
        tips, tn = tk.get("tips"), tk.get("tips_neutral")
        if s > 0 and (tips is None or float(tips) <= 0):
            out.append(W(B_ERW, "Frage 7 (CPI) ↔ TIPS", SPA, f"Erwartung: Inflation höher · TIPS {_f(tips, 0, False, ' %')}",
                         "Ihr erwartet eine höhere Inflationsrate, haltet aber keine TIPS.",
                         "TIPS-Anteil prüfen oder begründen (z. B. Breakevens schon hoch eingepreist)."))
        elif s < 0 and tips is not None and tn is not None and float(tips) > float(tn) + 5:
            out.append(W(B_ERW, "Frage 7 (CPI) ↔ TIPS", SPA, f"Erwartung: Inflation tiefer · TIPS {_f(tips, 0, False, ' %')} (neutral {_f(tn, 0, False, ' %')})",
                         "Ihr erwartet sinkende Inflation, haltet aber mehr TIPS als neutral.", "TIPS-Anteil begründen oder reduzieren."))
        else:
            out.append(W(B_ERW, "Frage 7 (CPI) ↔ TIPS", STI, f"Erwartung {['tiefer', 'gleich', 'höher'][s + 1]} · TIPS {_f(tips, 0, False, ' %')}"))
    # 10 Öl ↔ Energie
    s = s_(10)
    out.append(fehlt(10, "Energie") if s is None else
               _gleich_wette("Frage 10 (Öl) ↔ Gewicht Energie", s, tk["aktiv"].get("Energie", 0.0), SEK, "Energie",
                             "Energie aktiv (Pp. Aktienteil)", antwort=a[10]["antwort"]))
    # 12 Sektoren oben/unten ↔ aktive Sektorgewichte
    x = a.get(12)
    if not x:
        out.append(fehlt(12, "Sektoren"))
    else:
        try:
            j = json.loads(x["antwort"])
            oben, unten = list(j.get("oben", [])), list(j.get("unten", []))
        except (ValueError, TypeError):
            oben, unten = [], []
        beide = sorted(set(oben) & set(unten))
        wid = [f"{s_} oben erwartet, aber {_f(tk['aktiv'].get(s_))} Pp." for s_ in oben if tk["aktiv"].get(s_, 0) < -SEK]
        wid += [f"{s_} unten erwartet, aber {_f(tk['aktiv'].get(s_))} Pp." for s_ in unten if tk["aktiv"].get(s_, 0) > SEK]
        neutral = [s_ for s_ in oben + unten if abs(tk["aktiv"].get(s_, 0)) <= SEK]
        if beide:
            out.append(W(B_ERW, "Frage 12 (Sektoren) ↔ Taktik", WID, f"{', '.join(beide)} gleichzeitig oben und unten",
                         "", "Antwort korrigieren."))
        elif wid:
            out.append(W(B_ERW, "Frage 12 (Sektoren) ↔ Taktik", WID, "; ".join(wid),
                         "Ein Sektor, der den Index schlagen soll, ist untergewichtet (bzw. umgekehrt).",
                         "Sektorgewicht anpassen oder die Auswahl der Sektoren überdenken."))
        else:
            out.append(W(B_ERW, "Frage 12 (Sektoren) ↔ Taktik", STI if not neutral else SPA,
                         f"oben: {', '.join(oben) or '–'} · unten: {', '.join(unten) or '–'}"
                         + (f" · neutral gewichtet: {', '.join(neutral)}" if neutral else ""),
                         "" if not neutral else "Einige erwartete Gewinner/Verlierer sind nicht als Wette im Portfolio umgesetzt.",
                         "" if not neutral else "Bewusst so? Sonst über- bzw. untergewichten."))
    # 13 Growth/Value ↔ Sektor-Näherung
    s = s_(13)
    if s is None:
        out.append(fehlt(13, "Stil"))
    else:
        g = sum(tk["aktiv"].get(x_, 0.0) for x_ in GROWTH)
        out.append(_gleich_wette("Frage 13 (Growth vs. Value) ↔ Sektoren", s, g, KORB, "Growth-Sektoren",
                                 f"Growth-Sektoren aktiv ({', '.join(GROWTH)}, Pp.)", hart=False, antwort=a[13]["antwort"]))
    # 14 Defensiv vs. zyklisch ↔ Körbe
    s = s_(14)
    if s is None:
        out.append(fehlt(14, "Körbe"))
    else:
        d = sum(tk["aktiv"].get(x_, 0.0) for x_ in C.DEFENSIV) - sum(tk["aktiv"].get(x_, 0.0) for x_ in C.ZYKLISCH)
        out.append(_gleich_wette("Frage 14 (defensiv vs. zyklisch) ↔ Körbe", s, d, KORB, "defensive gegenüber zyklischen Sektoren",
                                 "defensiv − zyklisch aktiv (Pp.)", antwort=a[14]["antwort"]))
    return out


def regeln_erwartungen(ctx, a: dict) -> list[dict]:
    out = []
    F = C.FRAGE_BY_NR
    r = {nr: richtung(F[nr], a[nr]["antwort"]) for nr in F if nr in a and F[nr]["art"] != "sektoren"}
    if r.get(4) is not None and r.get(5) is not None:
        if r[4] > 0 and r[5] < 0:
            out.append(W(B_ERW2, "Fed (4) ↔ Rendite 10 J. (5)", SPA, "Fed erhöht, 10-J.-Rendite fällt",
                         "Möglich (starkes Bull Flattening, Wachstumssorgen), aber erklärungsbedürftig.", "In der Begründung von Frage 5 erklären."))
        elif r[4] < 0 and r[5] > 0:
            out.append(W(B_ERW2, "Fed (4) ↔ Rendite 10 J. (5)", SPA, "Fed senkt, 10-J.-Rendite steigt",
                         "Möglich (Bear Steepening: Inflations- oder Fiskalsorgen), aber erklärungsbedürftig.", "Begründen."))
        else:
            out.append(W(B_ERW2, "Fed (4) ↔ Rendite 10 J. (5)", STI, "passt zusammen"))
    if r.get(7) is not None and r.get(4) is not None:
        if r[7] > 0 and r[4] < 0:
            out.append(W(B_ERW2, "Inflation (7) ↔ Fed (4)", SPA, "Inflation steigt, Fed senkt",
                         "Eine Senkung trotz steigender Inflation braucht einen Grund (z. B. Arbeitsmarkt kippt).", "Begründen."))
        else:
            out.append(W(B_ERW2, "Inflation (7) ↔ Fed (4)", STI, "passt zusammen"))
    if r.get(1) is not None and r.get(3) is not None:
        if r[1] > 0 and r[3] > 0:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ VIX (3)", SPA, "Aktien steigen deutlich, VIX steigt deutlich",
                         "Selten gleichzeitig (VIX und Aktien laufen meist gegenläufig).", "Eine der beiden Antworten prüfen oder begründen."))
        elif r[1] < 0 and r[3] < 0:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ VIX (3)", WID, "Aktien fallen deutlich, VIX sinkt deutlich",
                         "Widerspricht dem üblichen Zusammenhang (fallende Kurse → steigende Volatilität).", "Antwort prüfen."))
        else:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ VIX (3)", STI, "passt zusammen"))
    if r.get(1) is not None and r.get(2) is not None and r.get(5) is not None:
        if r[1] > 0 and r[2] < 0 and r[5] >= 0:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ Aktien vs. Anleihen (2) ↔ 10 J. (5)", WID,
                         "Aktien > +2 %, Anleihen sollen aber besser sein, obwohl die Renditen nicht fallen",
                         "Anleihen schlagen Aktien um 2 Pp. nur mit deutlich fallenden Renditen – das passt nicht zu +2 % Aktien.", "Antworten abstimmen."))
        elif r[1] < 0 and r[2] > 0:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ Aktien vs. Anleihen (2)", WID, "Aktien < −2 %, aber Aktien besser als Anleihen",
                         "Dafür müssten Anleihen um mehr als 4 % fallen – sehr unwahrscheinlich in einem Monat.", "Antworten abstimmen."))
        else:
            out.append(W(B_ERW2, "S&P 500 (1) ↔ Aktien vs. Anleihen (2)", STI, "passt zusammen"))
    if r.get(10) is not None and 12 in a:
        try:
            j = json.loads(a[12]["antwort"])
        except (ValueError, TypeError):
            j = {}
        if r[10] > 0 and "Energie" in j.get("unten", []):
            out.append(W(B_ERW2, "Öl (10) ↔ Sektoren (12)", SPA, "Öl steigt, Energie bei den schwächsten Sektoren", "", "Begründen."))
        elif r[10] < 0 and "Energie" in j.get("oben", []):
            out.append(W(B_ERW2, "Öl (10) ↔ Sektoren (12)", SPA, "Öl fällt, Energie bei den stärksten Sektoren", "", "Begründen."))
    if r.get(14) is not None and 12 in a:
        try:
            j = json.loads(a[12]["antwort"])
        except (ValueError, TypeError):
            j = {}
        oben_def = sum(x in C.DEFENSIV for x in j.get("oben", []))
        oben_zyk = sum(x in C.ZYKLISCH for x in j.get("oben", []))
        if r[14] > 0 and oben_zyk >= 2 and oben_def == 0:
            out.append(W(B_ERW2, "Defensiv (14) ↔ Sektoren (12)", SPA, "Defensive besser erwartet, oben aber nur zyklische Sektoren", "", "Begründen."))
        elif r[14] < 0 and oben_def >= 2 and oben_zyk == 0:
            out.append(W(B_ERW2, "Defensiv (14) ↔ Sektoren (12)", SPA, "Zyklische besser erwartet, oben aber nur defensive Sektoren", "", "Begründen."))
    return out


def regeln_szenarien(ctx, a: dict, tk: dict, monat: dict) -> list[dict]:
    out = []
    # Antworten gegen die eigenen Szenarien (Modell-Wahrscheinlichkeit, heute neu gerechnet)
    try:
        import dozent as D

        prog = D.prognose(ctx, monat["id"])
    except Exception:  # noqa: BLE001
        prog = None
    stufe = dict(C.UEBERZEUGUNG)
    tief, luecke, veraltet = [], [], []
    offen = _offen(monat)            # nach der Frist sind die Antworten endgültig → «seit den Antworten geändert» entfällt
    for f in C.FRAGEN:
        x = a.get(f["nr"])
        if not x or f["art"] == "sektoren":
            continue
        opts = [o[0] for o in f["optionen"]]
        p_heute = None
        if prog and f["nr"] in prog.get("fragen", {}) and x["antwort"] in opts:
            p_heute = float(prog["fragen"][f["nr"]]["probs"][opts.index(x["antwort"])])
        p = p_heute if p_heute is not None else x["modell_p"]
        if p is None:
            continue
        if p < MODELL_TIEF:
            tief.append(f"F{f['nr']} «{x['antwort']}» {ui.de(p, 0)} %")
        u = stufe.get(x["ueberzeugung"])
        if u is not None and u - p > UEB_LUECKE:
            luecke.append(f"F{f['nr']} {x['ueberzeugung']} ({u} %) vs. Modell {ui.de(p, 0)} %")
        if offen and p_heute is not None and x["modell_p"] is not None and abs(p_heute - x["modell_p"]) >= 10:
            veraltet.append(f"F{f['nr']} damals {ui.de(x['modell_p'], 0)} % → heute {ui.de(p_heute, 0)} %")
    if a:
        out.append(W(B_SZ, "Antworten ↔ eigene Szenarien", SPA if tief else STI,
                     "; ".join(tief) if tief else "jede Antwort hat in euren Szenarien mindestens 25 %",
                     "Eure Szenarien geben diesen Antworten nur wenig Wahrscheinlichkeit. Das ist erlaubt (eigene Sicht), muss aber in der "
                     "Begründung stehen – sonst wirkt es, als widersprächen sich Szenarien und Prognose." if tief else "",
                     "Begründung ergänzen oder Szenario-Wahrscheinlichkeiten anpassen." if tief else ""))
        out.append(W(B_SZ, "Überzeugung ↔ Modell-Wahrscheinlichkeit", SPA if luecke else STI,
                     "; ".join(luecke) if luecke else "Überzeugungsstufen passen zu den Szenarien",
                     "Die gewählte Überzeugung ist deutlich höher als die Wahrscheinlichkeit aus euren Szenarien – kostet in der "
                     "Bewertung, wenn die Antwort falsch ist." if luecke else "", "Überzeugung senken oder begründen." if luecke else ""))
        if veraltet:
            out.append(W(B_SZ, "Szenarien seit den Antworten geändert", SPA, "; ".join(veraltet),
                         "Die Szenarien bzw. Wahrscheinlichkeiten haben sich seit dem Speichern der Antworten verändert.",
                         "Antworten auf der Seite «Erwartungen (Dozent)» nochmals ansehen."))
    # Taktik gegen die Orientierung der Szenarien
    g = ctx.gew.get("alloc", {})
    o_t, o_d = g.get("aktien_tilt"), g.get("duration")
    if o_t is not None:
        d = tk["tilt"] - float(o_t)
        if (tk["tilt"] > TILT and o_t < -1) or (tk["tilt"] < -TILT and o_t > 1):
            st_ = WID
        elif abs(d) > 3:
            st_ = SPA
        else:
            st_ = STI
        out.append(W(B_SZ, "Aktienquote ↔ Szenario-Orientierung", st_,
                     f"Taktik {_f(tk['tilt'])} Pp. vs. SAA · Szenarien (gewichtet) {_f(o_t)} Pp.",
                     "Die gewichteten Szenarien (Seite Szenarien → Taktik-Orientierung) zeigen in die andere Richtung." if st_ == WID else
                     "Grosse Abweichung zur Orientierung der eigenen Szenarien." if st_ == SPA else "",
                     "" if st_ == STI else "Taktik oder Szenarien anpassen, sonst in der Taktik-Begründung erklären."))
    if o_d is not None and tk.get("duration") is not None:
        d = float(tk["duration"]) - float(o_d)
        out.append(W(B_SZ, "Duration ↔ Szenario-Orientierung", SPA if abs(d) > 1 else STI,
                     f"Taktik {ui.de(tk['duration'], 2)} J. · Szenarien (gewichtet) {ui.de(o_d, 2)} J. · {_f(d)} J.",
                     "Mehr als ein Jahr Abstand zur Orientierung der Szenarien." if abs(d) > 1 else "",
                     "Begründen oder angleichen." if abs(d) > 1 else ""))
    # Bear-Wahrscheinlichkeit gegen Aktien-Übergewicht
    try:
        bear = next((float(ctx.szen.loc[i, "p"]) for i in ctx.szen.index if "bear" in str(i).lower()), None)
    except Exception:  # noqa: BLE001
        bear = None
    if bear is not None:
        st_ = SPA if bear >= 30 and tk["tilt"] > 2 else STI
        out.append(W(B_SZ, "Bear-Wahrscheinlichkeit ↔ Aktien-Übergewicht", st_,
                     f"Bear {ui.de(bear, 0)} % · Aktienquote {_f(tk['tilt'])} Pp. vs. SAA",
                     "Fast jedes dritte Szenario ist ein Bear-Markt, trotzdem deutlich mehr Aktien als neutral." if st_ == SPA else "",
                     "Risikobudget prüfen (Seite Risiko) und begründen." if st_ == SPA else ""))
    # Hauptszenario
    h = a.get("haupt")
    try:
        top = ctx.szen["p"].astype(float).idxmax()
        top_kurz = str(ctx.szen.loc[top, "kurz"]) if "kurz" in ctx.szen else str(top)
    except Exception:  # noqa: BLE001
        top, top_kurz = None, ""
    if not h or not h.get("begruendung"):
        out.append(W(B_SZ, "Hauptszenario ↔ Wahrscheinlichkeiten", FEHLT, "Hauptszenario noch nicht formuliert", "", "Seite «Erwartungen (Dozent)»."))
    elif top_kurz:
        txt = h["begruendung"].lower()
        andere = [str(ctx.szen.loc[i, "kurz"]) for i in ctx.szen.index if i != top and str(ctx.szen.loc[i, "kurz"]).lower() in txt]
        genannt = top_kurz.lower() in txt
        out.append(W(B_SZ, "Hauptszenario ↔ Wahrscheinlichkeiten", STI if genannt else SPA,
                     f"wahrscheinlichstes Szenario: {top_kurz} ({ui.de(float(ctx.szen.loc[top, 'p']), 0)} %) – im Text "
                     + ("genannt" if genannt else "nicht genannt") + (f"; erwähnt: {', '.join(andere)}" if andere else ""),
                     "" if genannt else "Das Hauptszenario sollte das wahrscheinlichste Szenario eurer Szenario-Seite sein (oder erklären, warum nicht).",
                     "" if genannt else "Text des Hauptszenarios ergänzen."))
    return out


def regeln_sektoren(ctx, tk: dict) -> list[dict]:
    import sektoren as SK

    out = []
    sa = SK.lade_allokation(ctx.tabellen.get("sektor_allokation"))["sektoren"]
    wid, ok = [], 0
    for s in C.SEKTOREN:
        r_ = sa[s]["richtung"]
        akt = tk["aktiv"].get(s)
        if akt is None:
            continue
        if r_ == "Übergewicht" and akt < -SEK or r_ == "Untergewicht" and akt > SEK:
            wid.append(f"{s}: {r_}, Taktik {_f(akt)} Pp.")
        elif r_ == "Übergewicht" and akt < SEK or r_ == "Untergewicht" and akt > -SEK:
            wid.append(f"{s}: {r_}, Taktik nur {_f(akt)} Pp.")
        else:
            ok += 1
    hart = [w for w in wid if "nur" not in w]
    out.append(W(B_SEK, "Richtung je Sektor ↔ Taktik", WID if hart else SPA if wid else STI,
                 "; ".join(wid) if wid else f"alle {ok} Sektoren in der beschlossenen Richtung",
                 "Die Sektorallokation (Team-Beschluss) und die Sektorgewichte der Taktik zeigen in verschiedene Richtungen." if wid else "",
                 "Taktik → Sektoren «aus der Sektorallokation übernehmen» oder die Sektorallokation anpassen." if wid else ""))
    try:
        tl = SK.trigger_liste(sa, ctx.fred, ctx.kurse or {})
        aus = [t for t in tl if t.get("ausgeloest") and t["richtung"] != "Neutral"]
        out.append(W(B_SEK, "Ausgelöste Trigger ↔ Gewichtung", SPA if aus else STI,
                     "; ".join(f"{t['sektor']} ({t['richtung']}): {t['regel']}, aktuell {t['wert']}" for t in aus) if aus
                     else "kein Ausstiegs-Trigger ausgelöst",
                     "Der beim Beschluss festgelegte Ausstiegs-Trigger ist erreicht, die Wette besteht aber weiter." if aus else "",
                     "Im Team entscheiden: Wette auflösen oder bewusst halten (Entscheid mit Begründung erfassen)." if aus else ""))
    except Exception:  # noqa: BLE001
        pass
    return out


def regeln_begruendungen(ctx, a: dict, tk: dict, monat: dict) -> list[dict]:
    import sektoren as SK

    out = []
    if not tk["gespeichert"]:
        out.append(W(B_BEGR, f"Taktik {monat['name']}", FEHLT, "noch nicht gespeichert", tk["quelle"], "Seite «Taktik»."))
    b = tk.get("begruendung", "")
    out.append(W(B_BEGR, "Begründung der Taktik", STI if len(b) >= BEGR_MIN else FEHLT,
                 f"{len(b)} Zeichen" if b else "leer", "", "" if len(b) >= BEGR_MIN else "Seite «Taktik» → Begründung."))
    offen = [f["nr"] for f in C.FRAGEN if f["nr"] not in a]
    kurz = [nr for nr in a if nr != "haupt" and len(a[nr]["begruendung"]) < BEGR_MIN]
    out.append(W(B_BEGR, f"Erwartungsfragen {monat['name']}", STI if not offen and not kurz else FEHLT,
                 (f"offen: {', '.join(f'F{n}' for n in offen)}" if offen else "alle beantwortet")
                 + (f" · Begründung zu kurz: {', '.join(f'F{n}' for n in kurz)}" if kurz else ""),
                 "", "" if not offen and not kurz else "Seite «Erwartungen (Dozent)» (Frist " + str(monat.get("frist", ""))[:10] + ")."))
    sa = SK.lade_allokation(ctx.tabellen.get("sektor_allokation"))["sektoren"]
    ohne_b = [s for s in C.SEKTOREN if sa[s]["richtung"] != "Neutral" and len(str(sa[s].get("begruendung") or "").strip()) < 20]
    ohne_g = [s for s in C.SEKTOREN if sa[s]["richtung"] != "Neutral" and len(str(sa[s].get("gegenargument") or "").strip()) < 10]
    ohne_t = [s for s in C.SEKTOREN if sa[s]["richtung"] != "Neutral" and not str(sa[s].get("trigger") or "").strip()]
    teile = []
    if ohne_b:
        teile.append("ohne Begründung: " + ", ".join(ohne_b))
    if ohne_g:
        teile.append("ohne Gegenargument: " + ", ".join(ohne_g))
    if ohne_t:
        teile.append("ohne Ausstiegs-Trigger: " + ", ".join(ohne_t))
    out.append(W(B_BEGR, "Sektorwetten begründet", FEHLT if teile else STI, "; ".join(teile) or "jede Wette mit Begründung, Gegenargument und Trigger",
                 "", "Seite «Sektorallokation»." if teile else ""))
    try:
        import entscheide as E

        d = E.liste(ctx.tabellen.get("entscheide"))
        if len(d):
            d = d[d["status"].astype(str).str.lower() != "verworfen"] if "status" in d else d
            luecke = []
            for _, r in d.iterrows():
                fehlt_ = [n for n, k in (("Begründung", "begruendung"), ("Quelle 1", "quelle1"), ("Quelle 2", "quelle2"),
                                         ("Gegenargument", "gegenargument")) if not str(r.get(k) or "").strip() or str(r.get(k)) == "nan"]
                if fehlt_:
                    luecke.append(f"«{str(r.get('titel'))[:40]}»: {', '.join(fehlt_)}")
            out.append(W(B_BEGR, "Entscheide nach Teamregel", FEHLT if luecke else STI,
                         "; ".join(luecke[:6]) + (f" (+{len(luecke) - 6})" if len(luecke) > 6 else "") if luecke
                         else f"{len(d)} Entscheide mit Begründung, 2 Quellen und Gegenargument",
                         "Teamregel: jeder Entscheid mit Begründung, zwei Quellen und Gegenargument.", "Seite «Entscheide» ergänzen." if luecke else ""))
        else:
            out.append(W(B_BEGR, "Entscheide nach Teamregel", FEHLT, "noch kein Entscheid protokolliert", "",
                         "Taktik- und Sektorentscheide auf der Seite «Entscheide» festhalten."))
    except Exception:  # noqa: BLE001
        pass
    return out


def alle(ctx, monat: dict) -> tuple[list[dict], dict]:
    a_app = antworten_app(monat["id"])
    a = a_app if a_app is not None else antworten(ctx.tabellen.get("erwartungen"), monat["id"])
    tk = taktik_monat(ctx, monat)
    tk["quelle_antworten"] = "Dozenten-App (abgegeben)" if a_app is not None else "Dashboard"
    out = []
    for f in (lambda: regeln_erwartung_taktik(ctx, a, tk), lambda: regeln_erwartungen(ctx, a), lambda: regeln_szenarien(ctx, a, tk, monat),
              lambda: regeln_sektoren(ctx, tk), lambda: regeln_begruendungen(ctx, a, tk, monat)):
        try:
            out += f()
        except Exception as e:  # noqa: BLE001
            out.append(W(B_BEGR, "Prüfung nicht möglich", FEHLT, f"{type(e).__name__}: {str(e)[:160]}"))
    return out, tk


REGELN_TEXT = f"""
- **Erwartungen ↔ Taktik:** Jede gerichtete Erwartung wird mit der Wette verglichen, die sie im Portfolio betrifft (laut
  Dozenten-App «Bezug zum Portfolio»): Frage 1/2/3 → Aktienquote gegen die SAA, Frage 4/5 → Duration gegen die Benchmark,
  Frage 7 → TIPS, Frage 10 → Energie, Frage 12 → aktive Sektorgewichte, Frage 13 → Growth-Sektoren ({', '.join(GROWTH)}),
  Frage 14 → defensive minus zyklische Sektoren. Gegenteilige Wette = **Widerspruch**; neutrale Umsetzung einer gerichteten
  Erwartung = **Spannung**. Schwellen: Aktienquote ±{TILT} Pp., Sektor ±{SEK} Pp. des Aktienteils, Duration ±{DUR} J., Körbe ±{KORB} Pp.
- **Erwartungen untereinander:** Fed ↔ 10 J., Inflation ↔ Fed, S&P 500 ↔ VIX, S&P 500 ↔ Aktien vs. Anleihen ↔ 10 J., Öl ↔ Energie
  in Frage 12, Defensiv (14) ↔ Sektoren (12).
- **Szenarien:** Antworten mit weniger als {MODELL_TIEF} % Wahrscheinlichkeit in euren eigenen Szenarien (heute neu gerechnet),
  Überzeugung mehr als {UEB_LUECKE} Pp. über dem Modell, Taktik gegen die gewichtete Taktik-Orientierung der Szenarien,
  Bear ≥ 30 % bei Aktien > +2 Pp., Hauptszenario-Text nennt das wahrscheinlichste Szenario.
- **Sektorallokation:** beschlossene Richtung je Sektor gegen das aktive Gewicht der Taktik; ausgelöste Ausstiegs-Trigger bei
  bestehender Wette.
- **Begründungen:** Taktik gespeichert und begründet (≥ {BEGR_MIN} Zeichen), alle Fragen beantwortet und begründet, jede Sektorwette
  mit Begründung, Gegenargument und Trigger, Entscheide mit Begründung, zwei Quellen und Gegenargument.
"""


# ---------------------------------------------------------------------------
# Anzeige
# ---------------------------------------------------------------------------
def _zaehlen(res: list[dict]) -> dict:
    return {s: sum(r["status"] == s for r in res) for s in (WID, SPA, FEHLT, STI)}


def _karte(r: dict) -> str:
    f = FARBE[r["status"]]
    e = html.escape
    return (f"<div style='border-left:4px solid {f};background:{f}0D;border-radius:6px;padding:7px 12px;margin:0 0 7px 0'>"
            f"<div style='display:flex;justify-content:space-between;gap:8px'><b>{e(r['name'])}</b>"
            f"<span style='color:{f};font-weight:700;font-size:12px;white-space:nowrap'>{SYMBOL[r['status']]} {NAME[r['status']]}</span></div>"
            f"<div style='font-size:13px;color:#24303f;margin-top:2px'>{e(r['ergebnis'])}</div>"
            + (f"<div style='font-size:12px;color:#556070;margin-top:2px'>{e(r['text'])}</div>" if r.get("text") else "")
            + (f"<div style='font-size:12px;color:{f};margin-top:3px'>→ {e(r['tun'])}</div>" if r.get("tun") else "")
            + "</div>")


def pdf(res: list[dict], monat: dict, tk: dict, person: str) -> bytes:
    n = _zaehlen(res)
    R = SP.Sammler(f"Widerspruchs-Detektor {monat['name']}", f"{tk['quelle']} · geprüft von {person}", kurz="Widersprüche", quer=True)
    R.kpis([("Widersprüche", str(n[WID]), ""), ("Spannungen", str(n[SPA]), "begründen"), ("Fehlt", str(n[FEHLT]), ""),
            ("Stimmig", str(n[STI]), "")])
    for b in BEREICHE:
        teil = sorted([r for r in res if r["bereich"] == b], key=lambda r: RANG[r["status"]])
        if not teil:
            continue
        R.h(b)
        df = pd.DataFrame([{"Status": NAME[r["status"]], "Prüfung": r["name"], "Ergebnis": r["ergebnis"],
                            "Erklärung / was tun": (r["text"] + (" → " + r["tun"] if r["tun"] else "")).strip()} for r in teil])
        farben = [[tuple(int(c + (255 - c) * 0.78) for c in SP.rgb(FARBE[r["status"]])), None, None, None] for r in teil]
        R.tabelle(df, breiten=(9, 22, 35, 40), farben=farben, max_zeilen=60)
    R.h("Regeln")
    R.text(REGELN_TEXT, klein=True)
    return R.pdf()


def seite(ctx):
    import taktik as T

    ss = st.session_state
    st.markdown("Passen die Abgaben eines Monats zusammen? Prüft Erwartungsfragen, Taktik, Szenarien und Sektorallokation "
                "gegeneinander – **Widerspruch** = die Abgaben sagen Gegenteiliges, **Spannung** = möglich, aber in der Begründung "
                "erklären, **fehlt** = Angabe oder Begründung fehlt noch.")
    monate = {m["name"]: m for m in C.MONATE}
    vor = T.monat_in_arbeit()["name"]
    wahl = st.segmented_control("Monat", list(monate), default=vor, key="wid_monat") or vor
    monat = monate[wahl]
    res, tk = alle(ctx, monat)
    n = _zaehlen(res)
    farbe = FARBE[WID] if n[WID] else FARBE[SPA] if n[SPA] else FARBE[FEHLT] if n[FEHLT] else FARBE[STI]
    urteil = ("Widersprüche offen" if n[WID] else "Spannungen begründen" if n[SPA] else "Angaben fehlen" if n[FEHLT] else "alles stimmig")
    ui.kopf_kpis([("Widersprüche", f"<span style='color:{FARBE[WID]}'>{n[WID]}</span>", "auflösen"),
                  ("Spannungen", f"<span style='color:{FARBE[SPA]}'>{n[SPA]}</span>", "in der Begründung erklären"),
                  ("Fehlt", f"<span style='color:{FARBE[FEHLT]}'>{n[FEHLT]}</span>", "ergänzen"),
                  ("Gesamturteil", f"<span style='color:{farbe}'>{urteil}</span>", f"{n[STI]} Punkte stimmig")])
    if not _offen(monat):
        st.info(f"Die Frist für {monat['name']} ist vorbei – die Abgaben sind endgültig. Die Prüfung zeigt, wie stimmig sie waren "
                "(nützlich für den Rückblick und die Präsentation).", icon=":material/lock:")
    st.caption(f"Grundlage: {tk['quelle']} · Antworten: {tk.get('quelle_antworten', 'Dashboard')} · Aktien {ui.de(tk['aktien'], 3, False)} % ({_f(tk['tilt'])} Pp. vs. SAA) · Duration "
               f"{ui.de(tk['duration'], 2) if tk.get('duration') is not None else '–'} J. (Benchmark {ui.de((ctx.bond or {}).get('duration'), 2)} J.)")
    nur = st.segmented_control("Zeigen", ["Alle", "Nur Probleme"], default="Nur Probleme", key="wid_filter") or "Nur Probleme"
    for b in BEREICHE:
        teil = sorted([r for r in res if r["bereich"] == b], key=lambda r: RANG[r["status"]])
        if nur == "Nur Probleme":
            teil = [r for r in teil if r["status"] != STI]
        if not teil:
            continue
        nb = _zaehlen(teil)
        kopf = " · ".join(f"<span style='color:{FARBE[s]};font-weight:700'>{v} {NAME[s]}</span>" for s, v in nb.items() if v)
        st.markdown(f"#### {html.escape(b)} &nbsp;<span style='font-size:13px'>{kopf}</span>", unsafe_allow_html=True)
        karten = [_karte(r) for r in teil]
        c1, c2 = st.columns(2)
        mitte = (len(karten) + 1) // 2
        c1.markdown("".join(karten[:mitte]), unsafe_allow_html=True)
        c2.markdown("".join(karten[mitte:]), unsafe_allow_html=True)
    if nur == "Nur Probleme" and not any(r["status"] != STI for r in res):
        st.success("Keine Widersprüche, Spannungen oder Lücken – die Abgaben passen zusammen.", icon=":material/check_circle:")
    with st.expander("Nach welchen Regeln wird geprüft?"):
        st.markdown(REGELN_TEXT)
    c1, c2, _ = st.columns([1.2, 1.2, 3])
    if c1.button("Als PDF", icon=":material/picture_as_pdf:", key="wid_pdf"):
        try:
            ss["wid_pdfdata"] = pdf(res, monat, tk, ctx.person or "")
            ss["wid_pdfname"] = f"Widersprueche_{monat['id']}_{pd.Timestamp.now():%Y-%m-%d}.pdf"
        except Exception as e:  # noqa: BLE001
            st.error(f"PDF konnte nicht erstellt werden: {e}")
    if ss.get("wid_pdfdata"):
        c2.download_button("PDF herunterladen", ss["wid_pdfdata"], ss.get("wid_pdfname") or "Widersprueche.pdf", "application/pdf",
                           icon=":material/download:", key="wid_pdfdl")
