"""Qualitätskontrolle – Integritäts-Check (Update 37, Wunsch Sophy 03.12.2026: «alles muss perfekt stimmen»).

Rechnet die wichtigsten Zahlen unabhängig nach und zeigt je Prüfung Ergebnis, Toleranz, Erklärung und was zu tun ist:

1. **Tracker gegen Dozenten-App** – Stückzahlen, Cash, Marktwert Aktien und Treasuries (clean/dirty), Gesamtvermögen,
   Rendite seit Start, Benchmark-Rendite, realisierte Gewinne, Zinsen/Kupons.
2. **Rechnungen im Dashboard** – Szenario-Wahrscheinlichkeiten, gewichtete Szenariowerte, Taktik (Summen, Bänder, Duration),
   IPS-Struktur, Sektorallokation (Nullsumme, IPS-Grenze), Indexgewichte, Benchmark-Datei.
3. **Daten & Abläufe** – FRED/SOFR, Kurse für den Bestand, Transaktionen vollständig, Monitoring-Lauf, Stichtage.
4. **Bekannte Lücken** – Dividenden (Tracker bucht keine; Abruf der Ex-Tage bei Yahoo auf Knopfdruck).

Dazu die **offenen Fragen an den Dozenten** (Antworten im Blatt «einstellungen», `dozfrage|<id>`) mit fertigem Mailtext und
ein **Prüfprotokoll als PDF**.
"""
from __future__ import annotations

import html
import json
import math
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout

import numpy as np
import pandas as pd
import streamlit as st

import cashzins as CZ
import portfolio as PF
import seitenpdf as SP
from makro import config as C
from makro import ui
from storage import jetzt

OK, WARN, FEHLER, INFO, OFFEN = "ok", "warnung", "fehler", "info", "offen"
FARBE = {OK: "#2F855A", WARN: "#B7791F", FEHLER: "#B93A32", INFO: "#1F4E8C", OFFEN: "#8A94A3"}
NAME = {OK: "OK", WARN: "Warnung", FEHLER: "Fehler", INFO: "Hinweis", OFFEN: "nicht prüfbar"}
SYMBOL = {OK: "✓", WARN: "!", FEHLER: "✕", INFO: "i", OFFEN: "–"}
RANG = {FEHLER: 0, WARN: 1, OFFEN: 2, INFO: 3, OK: 4}
B_DOZ, B_RECH, B_DATEN, B_LUECKEN = ("Tracker gegen Dozenten-App", "Rechnungen im Dashboard", "Daten & Abläufe", "Bekannte Lücken")
B_ABG = "Abgaben: Dashboard gegen Dozenten-App"
BEREICHE = [B_DOZ, B_ABG, B_RECH, B_DATEN, B_LUECKEN]
BEREICH_TEXT = {
    B_DOZ: "Stimmt unser Tracker (Seite «Portfolio») mit dem offiziellen Simulationsportfolio überein? Grundlage für alle "
           "Kennzahlen, Monitoring-Mails und das Rebalancing.",
    B_RECH: "Gehen die Rechnungen im Dashboard auf (Summen, Nullsummen, Grenzen)? Unabhängig nachgerechnet.",
    B_DATEN: "Sind die Daten aktuell und vollständig, laufen die automatischen Abläufe?",
    B_LUECKEN: "Bekannte Vereinfachungen des Trackers – was sie ausmachen und ob die Dozenten-App es anders rechnet.",
    B_ABG: "Steht im Dashboard dasselbe wie in der Dozenten-App (Taktik, Erwartungen, IPS, Benchmark)? Bewertet wird, was in der "
           "Dozenten-App steht – das Dashboard muss es spiegeln, damit Monitoring, Rebalancing und Widerspruchs-Detektor stimmen.",
}


def P(bereich: str, name: str, status: str, ergebnis: str, soll: str = "", text: str = "", tun: str = "", **daten) -> dict:
    return dict(bereich=bereich, name=name, status=status, ergebnis=ergebnis, soll=soll, text=text, tun=tun, daten=daten)


def _ok(x) -> bool:
    return x is not None and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))


def _usd(x, d: int = 0, vz: bool = False) -> str:
    return "–" if not _ok(x) else f"{ui.de(float(x), d, vz)} USD"


def _stufe(abw: float, ok: float, warn: float) -> str:
    a = abs(abw)
    return OK if a <= ok else WARN if a <= warn else FEHLER


def _alter_tage(zeit) -> float | None:
    try:
        t = pd.Timestamp(str(zeit)[:19])
        return (pd.Timestamp.now() - t).total_seconds() / 86400
    except Exception:  # noqa: BLE001
        return None


def _werktage_seit(d) -> int | None:
    try:
        return int(np.busday_count(pd.Timestamp(d).date(), pd.Timestamp.today().date()))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Unser Tracker (gleiche Rechnung wie die Seite «Portfolio»)
# ---------------------------------------------------------------------------
def tracker(ctx, fred: dict, lade_kurse) -> dict | None:
    tab = ctx.tabellen
    kapital, _ = PF._einstellungen(tab.get("einstellungen"))
    tx = PF.transaktionen(tab.get("transaktionen"))
    if not len(tx):
        return None
    pos, cash_delta, real = PF.positionen(tx)
    aktien = tuple(sorted({p["ticker"].upper() for p in pos.values() if p["klasse"] == "Aktie"}))
    kurse, fehlt = {}, []
    if aktien and lade_kurse is not None:
        try:
            kurse = lade_kurse(aktien)[0] or {}
        except Exception:  # noqa: BLE001
            kurse = {}
        fehlt = [t for t in aktien if t not in kurse]
    heute = pd.Timestamp.today().normalize()
    b = PF.bewerte(pos, kurse, fred, heute)
    try:
        zins = CZ.zins_bis(tx, kapital, fred)
    except Exception:  # noqa: BLE001
        zins = 0.0
    cash = kapital + cash_delta + zins
    ak = float(b.loc[b["klasse"] == "Aktie", "wert"].sum()) if len(b) else 0.0
    tr = float(b.loc[b["klasse"] == "Treasury", "wert"].sum()) if len(b) else 0.0
    stz = float(b.loc[b["klasse"] == "Treasury", "zins"].sum()) if len(b) else 0.0
    kupons = float(b["kupons_erhalten"].sum()) if "kupons_erhalten" in b else 0.0
    total = ak + tr + stz + cash
    tr_quelle = sorted(set(b.loc[b["klasse"] == "Treasury", "quelle"])) if len(b) and "quelle" in b else []
    return dict(tx=tx, pos=pos, b=b, kapital=kapital, cash=cash, zins_cash=zins, aktien=ak, treas=tr, stueckzins=stz, total=total,
                real=real, kupons=kupons, fehlt=fehlt, kurse=kurse, tr_quelle=tr_quelle)


# ---------------------------------------------------------------------------
# 1. Tracker gegen Dozenten-App
# ---------------------------------------------------------------------------
def _dozent() -> dict | None:
    """Antworten der Dozenten-App (Zwischenspeicher der Seite Simulationsportfolio, notfalls neu geladen)."""
    import simulation_api as S
    import simulation_seite as SS

    erg = SS.daten()
    if erg is None:
        return None
    ant = erg["antworten"]
    g = lambda p: (ant.get(p) or {}).get("daten")  # noqa: E731
    pi = S.portfolio_info(g("portfolio")) if g("portfolio") is not None else None
    team = S.team_info(g("team")) if g("team") is not None else {}
    perf_lang = S.renditen_lang(g("performance")) if g("performance") is not None else pd.DataFrame()
    perf = S.renditen_breit(perf_lang, "Portfolio") if len(perf_lang) else pd.DataFrame()
    return dict(erg=erg, ant=ant, pi=pi, team=team, perf=perf, zeit=erg.get("zeit"))


def pruefe_dozent(ctx, fred, lade_kurse, tr: dict | None) -> list[dict]:
    import simulation_api as S
    import simulation_seite as SS

    out = []
    try:
        dz = _dozent()
    except Exception as e:  # noqa: BLE001
        return [P(B_DOZ, "Dozenten-App erreichbar", OFFEN, f"Abruf fehlgeschlagen ({type(e).__name__})", "",
                  "Die Zahlen der Dozenten-App konnten nicht geladen werden.", "Später erneut prüfen (Seite Simulationsportfolio → «Neu laden»).")]
    if dz is None:
        return [P(B_DOZ, "Dozenten-App erreichbar", OFFEN, "kein API-Schlüssel", "", "Ohne Schlüssel kein Vergleich möglich.",
                  "Schlüssel in den Streamlit-Secrets eintragen (Abschnitt [simulation]).")]
    pi = dz["pi"]
    if pi is None or not pi.get("total"):
        return [P(B_DOZ, "Dozenten-App erreichbar", OFFEN, "Portfolio-Daten fehlen", "", "Der Bereich «Portfolio» der Dozenten-App hat "
                  "noch nicht geantwortet.", "In ein paar Minuten erneut prüfen.")]
    if tr is None:
        return [P(B_DOZ, "Tracker vorhanden", OFFEN, "keine Transaktionen", "", "Unser Tracker ist leer.",
                  "Transaktionsliste der Dozenten-App importieren (Seite Portfolio → Transaktionen).")]
    stand = f"Dozenten-App Stand {dz['zeit']}"
    total_d = float(pi["total"])

    # Stückzahlen
    try:
        eb = SS.eigener_bestand(ctx)
        ab = S.abgleich(pi["positionen"], eb["positionen"])
        n = ab["Status"].value_counts().to_dict() if len(ab) else {}
        abw = int(n.get("Abweichung", 0)) + int(n.get("Nur Dozenten-App", 0)) + int(n.get("Nur unser Tracker", 0))
        schlecht = ab["Status"].isin(["Abweichung", "Nur Dozenten-App", "Nur unser Tracker"]) if len(ab) else []
        bsp = ", ".join(f"{t} ({s_})" for t, s_ in zip(ab.loc[schlecht, "Titel"].head(6), ab.loc[schlecht, "Status"].head(6))) if abw else ""
        out.append(P(B_DOZ, "Stückzahlen je Titel", OK if abw == 0 else FEHLER,
                     f"{len(ab) - abw} von {len(ab)} gleich" + (f" · abweichend: {bsp}" if bsp else ""), "alle gleich",
                     "Gleiche Titel, gleiche Stückzahl bzw. gleiches Nominal wie in der Dozenten-App.",
                     "" if abw == 0 else "Transaktionsliste der Dozenten-App importieren (Seite Portfolio → Transaktionen) – "
                                         "der Import gleicht Kurse, Stück und Handelstage an."))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_DOZ, "Stückzahlen je Titel", OFFEN, f"nicht auswertbar ({type(e).__name__})"))

    # Cash
    cash_d = pi.get("cash")
    if _ok(cash_d):
        d = tr["cash"] - float(cash_d)
        out.append(P(B_DOZ, "Cash", _stufe(d, 1.0, max(100.0, total_d * 1e-5)),
                     f"Tracker {_usd(tr['cash'], 2)} · Dozenten-App {_usd(cash_d, 2)} · Differenz {_usd(d, 2, True)}",
                     "±1 USD (Warnung bis ±0,001 % des Vermögens)",
                     f"Tracker-Cash = Startkapital + Käufe/Verkäufe inkl. Marchzins + Kupons + Zins auf Cash ({_usd(tr['zins_cash'], 2)} "
                     "seit Start, SOFR − 0,5 %). Typische Ursachen einer Differenz: Marchzins anders gerechnet, Dividenden "
                     "(bucht unser Tracker nicht), andere Zinskonvention beim Cash.",
                     "" if abs(d) <= 1 else "Unten «Bekannte Lücken → Dividenden» prüfen und die offenen Fragen zum Cash-Zins klären.",
                     diff=d))
    else:
        out.append(P(B_DOZ, "Cash", OFFEN, "Cash der Dozenten-App nicht erkannt"))

    # Marktwerte
    pos_d = pi["positionen"]
    ohne_stz = False                        # rechnet die Dozenten-App die Treasuries ohne aufgelaufenen Marchzins?
    ak_d = float(pos_d.loc[pos_d["klasse"] == "Aktie", "wert"].sum()) if len(pos_d) else 0.0
    tr_d = float(pos_d.loc[pos_d["klasse"] == "Treasury", "wert"].sum()) if len(pos_d) else 0.0
    d = tr["aktien"] - ak_d
    rel = d / ak_d * 100 if ak_d else 0.0
    out.append(P(B_DOZ, "Marktwert Aktien", _stufe(rel, 0.05, 0.3),
                 f"Tracker {_usd(tr['aktien'])} · Dozenten-App {_usd(ak_d)} · {ui.de(rel, 3, True)} %",
                 "±0,05 % (Warnung bis ±0,3 %)",
                 "Tracker = Stück × letzter Kurs von Yahoo Finance, Dozenten-App = Schlusskurs der Simulation. Kleine Unterschiede "
                 "entstehen, wenn Yahoo schon einen neueren Kurs hat (während der US-Handelszeit).",
                 "" if abs(rel) <= 0.05 else "Nach US-Börsenschluss (22:00 CH) erneut prüfen; bleibt es, Stückzahlen und Kurse abgleichen."))
    if tr_d or tr["treas"]:
        clean, dirty = tr["treas"], tr["treas"] + tr["stueckzins"]
        dc, dd = clean - tr_d, dirty - tr_d
        basis, dx = ("clean (ohne Marchzins)", dc) if abs(dc) <= abs(dd) else ("dirty (mit Marchzins)", dd)
        ohne_stz = abs(dc) < abs(dd) and tr["stueckzins"] > 0
        rel = dx / tr_d * 100 if tr_d else 0.0
        modell = any("Näherung" in q or "Kurve" in q for q in tr["tr_quelle"])
        out.append(P(B_DOZ, "Marktwert Treasuries", _stufe(rel, 0.1, 0.5),
                     f"Tracker {_usd(clean)} clean / {_usd(dirty)} dirty · Dozenten-App {_usd(tr_d)} → passt zu {basis}, "
                     f"{ui.de(rel, 3, True)} %", "±0,1 % (Warnung bis ±0,5 %)",
                     ("Unser Tracker bewertet die Treasuries mit der FRED-Zinskurve (Rendite beim Kauf + Veränderung der Kurve) – "
                      "eine Näherung; die Dozenten-App nutzt Marktkurse. " if modell else "")
                     + f"Aufgelaufene Stückzinsen heute {_usd(tr['stueckzins'])}.",
                     "" if abs(rel) <= 0.1 else "Für Kennzahlen und Rebalancing die Werte der Dozenten-App verwenden "
                                                "(Seite Simulationsportfolio); Differenz ist eine Bewertungsfrage, kein Buchungsfehler."))

    # Gesamtvermögen – auf derselben Basis wie die Dozenten-App (mit oder ohne aufgelaufenen Marchzins)
    total_t = tr["total"] - (tr["stueckzins"] if ohne_stz else 0.0)
    d = total_t - total_d
    rel = d / total_d * 100
    out.append(P(B_DOZ, "Gesamtvermögen", _stufe(rel, 0.02, 0.1),
                 f"Tracker {_usd(total_t)} · Dozenten-App {_usd(total_d)} · {_usd(d, 0, True)} ({ui.de(rel, 3, True)} %)",
                 "±0,02 % (Warnung bis ±0,1 %)", "Summe aus Aktien, Treasuries, Cash"
                 + (" – wie die Dozenten-App ohne aufgelaufenen Marchzins der Treasuries. " if ohne_stz else " (Treasuries inkl. Marchzins). ")
                 + stand + ".", "" if abs(rel) <= 0.02 else "Die Zeilen darüber zeigen, woher die Differenz kommt.", total_t=total_t))
    if ohne_stz:
        out.append(P(B_DOZ, "Aufgelaufener Marchzins im Vermögen", INFO,
                     f"Dozenten-App ohne, unser Tracker mit: {_usd(tr['stueckzins'])} "
                     f"({ui.de(tr['stueckzins'] / total_d * 100, 3)} % des Vermögens)", "",
                     "Die Dozenten-App bewertet die Treasuries offenbar zum Clean-Preis. Den beim Kauf bezahlten Marchzins hat sie "
                     "aber vom Cash abgezogen – bis zum nächsten Kupon erscheint er darum als Verlust und kommt mit dem Kupon zurück. "
                     "Ökonomisch gehört er zum Vermögen (Dirty-Preis). Für Vergleiche mit der Dozenten-App rechnet dieser Check ohne.",
                     "Mit dem Dozenten klären (Frage «Treasury-Kurse und Marchzins»); in Präsentationen erwähnen, falls die Rendite "
                     "deshalb tiefer aussieht."))

    try:
        out += pruefe_einstand(tr, pi)
    except Exception as e:  # noqa: BLE001
        out.append(P(B_DOZ, "Einstand je Titel", OFFEN, f"nicht auswertbar ({type(e).__name__})"))
    # Rendite seit Start, Gewinne, Kupons
    try:
        perf = dz["perf"]
        k = SS.kennzahlen_dozent(ctx, dz["ant"], dz["team"], pi, perf)
        r_t = ((tr["total"] - (tr["stueckzins"] if ohne_stz else 0.0)) / tr["kapital"] - 1) * 100
        r_d = k.get("twr") if "twr" not in k["quelle_tracker"] else k.get("gewinn_pct")
        if _ok(r_d):
            d = r_t - r_d
            out.append(P(B_DOZ, "Rendite seit Start", _stufe(d, 0.01, 0.05),
                         f"Tracker {ui.de(r_t, 3, True)} % · Dozenten-App {ui.de(r_d, 3, True)} % · {ui.de(d, 3, True)} Pp.",
                         "±0,01 Pp. (Warnung bis ±0,05 Pp.)",
                         "Tracker: Gesamtvermögen / Startkapital − 1 (ohne Ein-/Auszahlungen gleich TWR)"
                         + (", auf derselben Basis wie die Dozenten-App (ohne aufgelaufenen Marchzins)." if ohne_stz else "."),
                         "" if abs(d) <= 0.01 else "Folgt aus der Differenz beim Gesamtvermögen."))
        bv = SS._benchmark_vergleich(ctx, perf, k, fred, lade_kurse)
        dz_bm = bv.get("Seit Start") if bv.get("Seit Start", (0, 0, ""))[2] == "Dozenten-App" else None
        eigen = st.session_state.get("sim_bm_tracker")
        if dz_bm is not None:
            if eigen is None or eigen[0] != f"{pd.Timestamp.today():%Y-%m-%d}":
                import leistung as LS

                eigen = (f"{pd.Timestamp.today():%Y-%m-%d}", LS._realisiert(ctx, fred, lade_kurse))
                st.session_state["sim_bm_tracker"] = eigen
            dd = eigen[1]
            if dd is None or not len(dd.get("r_b", [])):
                out.append(P(B_DOZ, "Benchmark-Rendite seit Start", OFFEN, f"Dozenten-App {ui.de(dz_bm[1], 3, True)} % · Dashboard-Benchmark "
                             "nicht berechenbar (Kurse von Yahoo fehlen)", "", "", "Später erneut prüfen."))
            else:
                rb = float((1 + dd["r_b"]).prod() - 1) * 100
                d = rb - dz_bm[1]
                out.append(P(B_DOZ, "Benchmark-Rendite seit Start", _stufe(d, 0.03, 0.15),
                             f"Dashboard {ui.de(rb, 3, True)} % · Dozenten-App {ui.de(dz_bm[1], 3, True)} % · {ui.de(d, 3, True)} Pp.",
                             "±0,03 Pp. (Warnung bis ±0,15 Pp.)",
                             "Dashboard: 50 % SPY (inkl. Dividenden) / 50 % Treasury-ETF der Einstellungen, täglich rebalanciert. "
                             "Abweichungen deuten auf eine andere Rebalancing-Regel, Preis- statt Total-Return-Index oder einen "
                             "anderen Treasury-Index hin.",
                             "" if abs(d) <= 0.03 else "Offene Frage «Benchmark» an den Dozenten (unten)."))
        else:
            out.append(P(B_DOZ, "Benchmark-Rendite seit Start", OFFEN, "die Dozenten-App liefert (noch) keine Benchmark-Rendite"))
        if "real" not in k["quelle_tracker"] and _ok(k.get("real")):
            d = tr["real"] - float(k["real"])
            out.append(P(B_DOZ, "Realisierte Gewinne", _stufe(d, 1, 100),
                         f"Tracker {_usd(tr['real'], 2)} · Dozenten-App {_usd(k['real'], 2)} · {_usd(d, 2, True)}", "±1 USD",
                         "Tracker: gleitender Einstandskurs (Durchschnittskosten) inkl. Marchzins.",
                         "" if abs(d) <= 1 else "Prüfen, ob die Dozenten-App FIFO statt Durchschnittskosten rechnet."))
        if "zinsen" not in k["quelle_tracker"] and _ok(k.get("zinsen")):
            z_d = float(k["zinsen"])
            kand = [("Kupons", tr["kupons"]), ("Kupons + Zins auf Cash", tr["kupons"] + tr["zins_cash"])]
            was, z_t = min(kand, key=lambda x: abs(x[1] - z_d))
            d = z_t - z_d
            out.append(P(B_DOZ, "Zinsen und Coupons", _stufe(d, 1, 50),
                         f"Dozenten-App {_usd(z_d, 2)} · Tracker {was} {_usd(z_t, 2)} · {_usd(d, 2, True)}", "±1 USD",
                         f"Tracker: Kupons {_usd(tr['kupons'], 2)}, Zins auf Cash {_usd(tr['zins_cash'], 2)} (SOFR − 0,5 %, Act/360, "
                         "Gutschrift monatlich). Weicht es ab, rechnet die Dozenten-App den Cash-Zins anders (Satz, Tage, Gutschrift).",
                         "" if abs(d) <= 1 else "Offene Frage «Zins auf Cash» an den Dozenten; danach cashzins.py angleichen."))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_DOZ, "Rendite seit Start", OFFEN, f"nicht auswertbar ({type(e).__name__})"))
    return out


def pruefe_einstand(tr: dict, pi: dict) -> list[dict]:
    """Einstand je Titel: unser Tracker (gleitend, Treasuries clean ohne Marchzins) gegen «einstandBetrag» der Dozenten-App."""
    import simulation_api as S

    pos = pi["positionen"]
    if "einstand_betrag" not in pos or pos["einstand_betrag"].isna().all():
        return []
    ein_t = {S.titel_schluessel(q["klasse"], q["ticker"], q["name"]): float(q["einstand"]) for q in tr["pos"].values()}
    abw, n, summe = [], 0, 0.0
    for _, r in pos.iterrows():
        if pd.isna(r.get("einstand_betrag")):
            continue
        k = S.titel_schluessel(r["klasse"], r["ticker"], r["name"], r.get("isin"))
        if k not in ein_t:
            continue
        n += 1
        d = ein_t[k] - float(r["einstand_betrag"])
        summe += d
        if abs(d) > 1:
            abw.append((abs(d), f"{r['ticker']} {_usd(d, 2, True)}"))
    abw.sort(reverse=True)
    return [P(B_DOZ, "Einstand je Titel", OK if not abw else WARN if len(abw) <= 3 and abs(summe) < 1000 else FEHLER,
              f"{n - len(abw)} von {n} gleich" + (f" · Summe der Abweichungen {_usd(summe, 2, True)} · grösste: "
                                                  + ", ".join(x for _, x in abw[:6]) if abw else ""),
              "±1 USD je Titel", "Einstand = bezahlter Betrag (Aktien Stück × Kurs, Treasuries Nominal × Kurs clean, ohne Marchzins), "
              "bei Teilverkäufen gleitender Durchschnitt. Er bestimmt «Wertgewinn offen» und «Realisiert».",
              "" if not abw else "Transaktionsliste der Dozenten-App erneut importieren (Seite Portfolio → Transaktionen).")]


def pruefe_abgaben(ctx, ant: dict) -> list[dict]:
    """Taktik, Erwartungen, IPS und Benchmark: Dashboard gegen das, was in der Dozenten-App gespeichert ist."""
    import dozent_schema as DS
    import taktik as T

    out = []
    g = lambda p: (ant.get(p) or {}).get("daten")  # noqa: E731
    al, ew, ip, bm = g("allokation"), g("erwartungen"), g("ips"), g("benchmark")
    # Taktik je Monat
    if DS.ist_allokation(al):
        for m in al.get("monate") or []:
            mid = str(m.get("monat"))
            name = C.MONAT_BY_ID.get(mid, {}).get("name", mid)
            t = T.lese(ctx.tabellen.get("taktik"), mid)
            app_k = {DS.KLASSE.get(k): float(v) for k, v in (m.get("klassen") or {}).items()}
            app_s = {DS.GICS.get(str(c)): float(v) for c, v in (m.get("sektoren") or {}).items()}
            erfasst = m.get("herkunft") == "erfasst"
            if t is None:
                out.append(P(B_ABG, f"Taktik {name}", INFO if not erfasst else WARN,
                             "im Dashboard noch nicht gespeichert" + (f" · Dozenten-App: erfasst ({m.get('status')})" if erfasst else
                                                                       " · Dozenten-App übernimmt den Vormonat"), "",
                             "", "Taktik im Dashboard speichern (Seite Taktik)." if erfasst else ""))
                continue
            dk = {"Aktien": t["aktien"] - app_k.get("Aktien", 0), "Treasuries": t["anleihen"] - app_k.get("Treasuries", 0),
                  "Cash": t["cash"] - app_k.get("Cash", 0)}
            sek_d = {s_: float((t.get("sektoren") or {}).get(s_, 0.0)) - app_s.get(s_, 0.0) for s_ in C.SEKTOREN} if app_s else {}
            gross = [f"{k_} {ui.de(v, 3, True)} Pp." for k_, v in {**dk, **sek_d}.items() if abs(v) > 0.0051]
            klein = max([abs(v) for v in {**dk, **sek_d}.values()] or [0])
            if not erfasst:
                st_ = INFO if not gross else WARN
                txt = "In der Dozenten-App noch nicht erfasst – sie übernimmt den Vormonat. "
            else:
                st_ = OK if not gross else FEHLER
                txt = ""
            out.append(P(B_ABG, f"Taktik {name}", st_,
                         ("Dashboard = Dozenten-App" + (f" (Rundung ≤ {ui.de(klein, 3)} Pp.)" if klein > 1e-9 else "")) if not gross
                         else "abweichend: " + "; ".join(gross[:8]), "gleich (die App speichert 2 Nachkommastellen)",
                         txt + f"Dozenten-App: Status {m.get('status')}, wirksam ab {m.get('wirksamAb')}.",
                         "" if not gross else ("Abgabe in der Dozenten-App korrigieren (vor der Frist) oder die Taktik im Dashboard "
                                                "auf den abgegebenen Stand setzen." if erfasst else "Taktik in der Dozenten-App erfassen.")))
    # Erwartungen je Monat
    if DS.ist_erwartungen(ew):
        import dozent as D

        app = DS.erwartungen(ew)
        for mid, x in app.items():
            name = C.MONAT_BY_ID.get(mid, {}).get("name", mid)
            dash = D.antworten(ctx.tabellen.get("erwartungen"), mid)
            if not x["gespeichert"]:
                out.append(P(B_ABG, f"Erwartungen {name}", INFO, "in der Dozenten-App noch nicht gespeichert"
                             + (f" · im Dashboard {len([k for k in dash if k != 'haupt'])} Antworten" if dash else ""), "", "",
                             "Vor der Frist in der Dozenten-App speichern." if dash else ""))
                continue
            abw = []
            for nr, a in x["antworten"].items():
                d = dash.get(nr)
                if d is None:
                    abw.append(f"F{nr} fehlt im Dashboard")
                    continue
                if nr == 12:
                    try:
                        j = json.loads(d["antwort"])
                    except (ValueError, TypeError):
                        j = {}
                    if set(j.get("oben", [])) != set(a.get("oben", [])) or set(j.get("unten", [])) != set(a.get("unten", [])):
                        abw.append(f"F12 App oben {', '.join(a['oben'])} / unten {', '.join(a['unten'])}")
                elif d.get("antwort") != a.get("antwort"):
                    abw.append(f"F{nr} App «{a.get('antwort')}», Dashboard «{d.get('antwort')}»")
                if a.get("ueberzeugung") and d.get("ueberzeugung") != a.get("ueberzeugung"):
                    abw.append(f"F{nr} Überzeugung App {a['ueberzeugung']}, Dashboard {d.get('ueberzeugung') or '–'}")
            out.append(P(B_ABG, f"Erwartungen {name}", OK if not abw else FEHLER,
                         f"{len(x['antworten'])} Antworten gleich" if not abw else "; ".join(abw[:8]) + (f" (+{len(abw) - 8})" if len(abw) > 8 else ""),
                         "Antwort und Überzeugung gleich", "Bewertet werden die Antworten in der Dozenten-App"
                         + (" (Monat gesperrt)." if x["gesperrt"] else "."),
                         "" if not abw else "Dashboard (Seite «Erwartungen (Dozent)») auf den abgegebenen Stand setzen, damit Feedback, "
                                            "Brier-Score und Widerspruchs-Detektor mit den echten Antworten rechnen."))
        u = DS.ueberzeugung(ew)
        if u:
            out.append(P(B_ABG, "Überzeugungsstufen", OK if [p_ for *_, p_ in u] == [p_ for _, p_ in C.UEBERZEUGUNG] else WARN,
                         " / ".join(f"{n} {ui.de(p_, 0)} %" for _, n, p_ in u), "gleich wie im Dashboard",
                         "Werden aus der Dozenten-App übernommen (früher angenommen: 55 / 70 / 85 %)."))
    # IPS
    if DS.ist_ips(ip):
        z = DS.ips_zahlen(ip)
        abw = []
        for k_, v in z.items():
            dv = (ctx.ips or {}).get(k_)
            if dv is None or abs(float(dv) - v) > 1e-6:
                import ips as IPS

                abw.append(f"{IPS.FELDER.get(k_, {}).get('titel', k_)}: App {ui.de(v, 2)}, Dashboard {ui.de(dv, 2) if dv is not None else '–'}")
        out.append(P(B_ABG, "IPS (Zahlen)", OK if not abw else FEHLER, f"{len(z)} Zahlen gleich" if not abw else "; ".join(abw),
                     "gleich", "Grenzen aus der Dozenten-App gelten für die Bewertung; das Monitoring prüft gegen die Werte im Dashboard.",
                     "" if not abw else "Seite IPS im Dashboard angleichen."))
    # Benchmark-Sektorgewichte
    if DS.ist_benchmark(bm):
        try:
            import benchmark as BM

            m = DS.monat_wirksam((bm.get("gewichte") or {}).get("monate") or [])
            app = {DS.GICS[str(c)]: float(v) for c, v in ((m or {}).get("wirksam") or {}).items() if str(c) in DS.GICS}
            dash = BM.sektor_gewichte("gueltig")
            d = {s_: dash.get(s_, 0) - v for s_, v in app.items()}
            mx = max((abs(v) for v in d.values()), default=0)
            idx = (ctx.sek_index or {}).get("gewichte") or {}
            di = {s_: idx.get(s_, 0) - v for s_, v in app.items()}
            mi = max((abs(v) for v in di.values()), default=0)
            out.append(P(B_ABG, "Benchmark-Sektorgewichte", OK if mx <= 0.011 else WARN,
                         f"wirksam {m.get('monat') if m else ''} (Stichtag {m.get('stichtag') if m else '?'}): grösste Abweichung der "
                         f"Benchmark-Datei im Dashboard {ui.de(mx, 2)} Pp. · Indexgewichte der Sektorallokation {ui.de(mi, 2)} Pp.",
                         "≤ 0,01 Pp. (Rundung)", "Die Dozenten-App misst Sektorabweichungen gegen diese wirksamen Gewichte. Die "
                         "Indexgewichte der Sektorallokation werden mit den Sektor-ETFs fortgeschrieben und dürfen leicht abweichen.",
                         "" if mx <= 0.011 else "Benchmark-Datei der Dozenten-App neu hochladen (Analyse → Benchmark & Active Share)."))
        except Exception as e:  # noqa: BLE001
            out.append(P(B_ABG, "Benchmark-Sektorgewichte", OFFEN, f"nicht auswertbar ({type(e).__name__})"))
    return out


# ---------------------------------------------------------------------------
# 2. Rechnungen im Dashboard
# ---------------------------------------------------------------------------
def pruefe_rechnungen(ctx) -> list[dict]:
    out = []
    # Szenario-Wahrscheinlichkeiten
    try:
        p = ctx.szen["p"].astype(float)
        s = float(p.sum())
        out.append(P(B_RECH, "Szenario-Wahrscheinlichkeiten", _stufe(s - 100, 0.01, 0.5),
                     " · ".join(f"{ctx.szen.loc[i, 'kurz'] if 'kurz' in ctx.szen else i} {ui.de(v, 1)} %" for i, v in p.items())
                     + f" = {ui.de(s, 2)} %", "Summe 100 %", "Gilt für alle gewichteten Werte, IC, Erwartungen und Risiko."))
        # gewichtete Werte unabhängig nachrechnen
        w = {sid: float(ctx.szen.loc[sid, "p"]) / 100 for sid in ctx.szdef}
        mx, wo = 0.0, ""
        for par in C.PARAMETER:
            soll = sum(w[s_] * float(ctx.szdef[s_]["param"].get(par["id"], 0) or 0) for s_ in ctx.szdef)
            ist = float(ctx.gew["param"].get(par["id"], 0) or 0)
            if abs(ist - soll) > mx:
                mx, wo = abs(ist - soll), par.get("name", par["id"])
        out.append(P(B_RECH, "Gewichtete Szenariowerte", OK if mx < 1e-9 else FEHLER,
                     f"{len(C.PARAMETER)} Parameter nachgerechnet · grösste Abweichung {ui.de(mx, 6)}" + (f" ({wo})" if mx >= 1e-9 else ""),
                     "Σ Wahrscheinlichkeit × Szenariowert", "Unabhängig aus Szenario-Definitionen und Wahrscheinlichkeiten gerechnet."))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_RECH, "Szenario-Wahrscheinlichkeiten", OFFEN, f"nicht auswertbar ({type(e).__name__})"))

    # Taktik
    a = ctx.alloc
    ips = ctx.ips
    try:
        s = float(a["aktien"]) + float(a["anleihen"]) + float(a["cash"])
        out.append(P(B_RECH, "Taktik: Summe der Anlageklassen", _stufe(s - 100, 0.0005, 0.01),
                     f"Aktien {ui.de(a['aktien'], 3)} + Treasuries {ui.de(a['anleihen'], 3)} + Cash {ui.de(a['cash'], 3)} = {ui.de(s, 3)} %",
                     "100,000 %", a.get("quelle_txt", "")))
        sek = a["sektoren"]
        ss_ = float(pd.to_numeric(sek["gewicht"], errors="coerce").sum())
        d = ss_ - float(a["aktien"])
        out.append(P(B_RECH, "Taktik: Sektoren = Aktienquote", _stufe(d, 0.0015, 0.05),
                     f"Σ Sektoren {ui.de(ss_, 3)} % · Aktien {ui.de(a['aktien'], 3)} % · {ui.de(d, 3, True)} Pp.", "±0,001 Pp.",
                     "Die Sektorgewichte der Taktik (in % des Vermögens) müssen zusammen die Aktienquote ergeben."))
        verl = []
        for k, n in (("aktien", "Aktien"), ("anleihen", "Treasuries"), ("cash", "Cash")):
            v, lo, hi = float(a[k]), float(ips[f"{k}_min"]), float(ips[f"{k}_max"])
            dlo, dhi = C.DOZENT_BAND[k]
            if not (lo - 1e-9 <= v <= hi + 1e-9):
                verl.append(f"{n} {ui.de(v, 3)} % ausserhalb IPS {ui.de(lo, 0)}–{ui.de(hi, 0)} %")
            if not (dlo - 1e-9 <= v <= dhi + 1e-9):
                verl.append(f"{n} {ui.de(v, 3)} % ausserhalb der Dozenten-Bandbreite {dlo}–{dhi} %")
        out.append(P(B_RECH, "Taktik in den IPS-Bändern", OK if not verl else FEHLER, "; ".join(verl) or "alle drei Klassen innerhalb",
                     "IPS-Band und Bandbreite des Dozenten", "", "Taktik oder IPS anpassen." if verl else ""))
        dur = a.get("duration")
        if _ok(dur):
            lo, hi = float(ips["duration_min"]), float(ips["duration_max"])
            ok_ = lo - 1e-9 <= float(dur) <= hi + 1e-9
            out.append(P(B_RECH, "Taktik: Duration im IPS-Band", OK if ok_ else FEHLER,
                         f"{ui.de(dur, 2)} J. · IPS {ui.de(lo, 1)}–{ui.de(hi, 1)} J.", "innerhalb"))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_RECH, "Taktik", OFFEN, f"nicht auswertbar ({type(e).__name__})"))

    # IPS-Struktur
    try:
        import ips as IPS

        pr = IPS.pruefungen(ips)
        f_ = [f"{t}: {x}" for s_, t, x in pr if s_ == "fehler"]
        w_ = [f"{t}" for s_, t, x in pr if s_ == "warnung"]
        out.append(P(B_RECH, "IPS: Struktur und Grenzen", FEHLER if f_ else WARN if w_ else OK,
                     "; ".join(f_) if f_ else (("offen: " + ", ".join(w_)) if w_ else f"{len(pr)} Regeln erfüllt"),
                     "SAA = 100 %, Bänder in der Dozenten-Bandbreite, Min ≤ Max, Pflichtfelder ausgefüllt",
                     "Gleiche Prüfung wie auf der Seite IPS.", "Seite IPS ergänzen." if (f_ or w_) else ""))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_RECH, "IPS", OFFEN, f"nicht auswertbar ({type(e).__name__})"))

    # Sektorallokation
    try:
        import sektoren as SK

        sa = SK.lade_allokation(ctx.tabellen.get("sektor_allokation"))["sektoren"]
        idx = ctx.sek_index["gewichte"]
        z = SK.ziele(sa, idx)
        fest = {s_: v for s_, v in z.items() if v is not None}
        abw = {s_: v - idx[s_] for s_, v in fest.items()}
        summe = sum(abw.values())
        ohne = [s_ for s_, v in z.items() if v is None]
        out.append(P(B_RECH, "Sektorallokation: Nullsumme", _stufe(summe, 0.0015, 0.05) if not ohne else WARN,
                     f"Σ Abweichungen {ui.de(summe, 3, True)} Pp." + (f" · ohne Zahl: {', '.join(ohne)}" if ohne else ""),
                     "Σ (Ziel − Index) = 0",
                     "Über- und Untergewichte müssen sich aufheben, sonst stimmt die Summe der Sektorziele nicht mit 100 % des Aktienteils.",
                     ("Abweichung für " + ", ".join(ohne) + " festlegen. " if ohne else "") + ("Abweichungen so anpassen, dass die Summe 0 ist." if abs(summe) > 0.0015 else "")))
        gmax = float(ips.get("sektor_abw_max") or 0)
        zu = [f"{s_} {ui.de(v, 2, True)}" for s_, v in abw.items() if gmax and abs(v) > gmax + 1e-9]
        out.append(P(B_RECH, "Sektorallokation: IPS-Grenze je Sektor", OK if not zu else FEHLER,
                     "; ".join(zu) or f"grösste Abweichung {ui.de(max((abs(v) for v in abw.values()), default=0), 2)} Pp.",
                     f"|Abweichung| ≤ {ui.de(gmax, 1)} Pp. (IPS)"))
        si = sum(float(v) for v in idx.values())
        out.append(P(B_RECH, "Indexgewichte der Sektoren", _stufe(si - 100, 0.01, 0.2), f"Σ {ui.de(si, 3)} % · Stichtag "
                     f"{ctx.sek_index.get('stichtag', '?')} ({ctx.sek_index.get('quelle', '')}), fortgeschrieben mit Sektor-ETFs",
                     "Summe 100 %"))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_RECH, "Sektorallokation", OFFEN, f"nicht auswertbar ({type(e).__name__})"))

    # Benchmark-Datei
    try:
        import benchmark as BM

        d = BM.aktuell()
        w = BM.gewichte("gueltig", d)
        sg = BM.sektor_gewichte("gueltig", d)
        s1, s2 = float(w.sum()) * 100, sum(sg.values())
        out.append(P(B_RECH, "Benchmark-Datei (S&P-500-Titel)", OK if abs(s1 - 100) < 0.01 and abs(s2 - 100) < 0.5 else WARN,
                     f"{len(w)} Titel, Σ {ui.de(s1, 2)} % · Sektoren Σ {ui.de(s2, 2)} %", "Summen 100 %", BM.beschreibung(d),
                     "Am Monatsende die neue Datei der Dozenten-App hochladen (Analyse → Benchmark & Active Share)."))
    except Exception as e:  # noqa: BLE001
        out.append(P(B_RECH, "Benchmark-Datei", OFFEN, f"nicht auswertbar ({type(e).__name__})"))
    return out


# ---------------------------------------------------------------------------
# 3. Daten & Abläufe
# ---------------------------------------------------------------------------
def pruefe_daten(ctx, fred: dict, tr: dict | None) -> list[dict]:
    out = []
    fehlt = list(ctx.fred_fehler or [])
    out.append(P(B_DATEN, "FRED-Reihen geladen", OK if not fehlt else WARN, "alle Reihen da" if not fehlt else
                 f"{len(fehlt)} fehlen: {', '.join(fehlt[:8])}", "alle", ctx.fred_stand,
                 "" if not fehlt else "Seite neu laden; fehlt es weiterhin, ist FRED gestört (betroffene Ampeln zeigen «keine Daten»)."))
    s = fred.get("SOFR")
    if s is not None and len(s.dropna()):
        letzte = s.dropna().index[-1]
        wt = _werktage_seit(letzte)
        out.append(P(B_DATEN, "SOFR für den Cash-Zins", OK if (wt or 0) <= 3 else WARN,
                     f"{ui.de(float(s.dropna().iloc[-1]), 2)} % vom {pd.Timestamp(letzte):%d.%m.%Y} ({wt} Werktage alt)",
                     "höchstens 3 Werktage alt", "FRED veröffentlicht SOFR mit einem Werktag Verzögerung."))
    else:
        out.append(P(B_DATEN, "SOFR für den Cash-Zins", FEHLER, "SOFR fehlt – Zins auf Cash fällt auf den Fed-Satz zurück", "geladen"))
    if tr is not None:
        out.append(P(B_DATEN, "Kurse für alle Aktien im Bestand", OK if not tr["fehlt"] else WARN,
                     "alle da" if not tr["fehlt"] else f"{len(tr['fehlt'])} ohne Kurs: {', '.join(tr['fehlt'][:10])}", "alle",
                     "Ohne Kurs rechnet der Tracker mit dem Einstandskurs.", "" if not tr["fehlt"] else "Ticker-Schreibweise prüfen (z. B. BRK-B)."))
        tx = tr["tx"]
        ak = tx[tx["klasse"] == "Aktie"]
        ohne_sek = sorted(set(ak.loc[ak["sektor"].astype(str).str.strip().isin(["", "nan", "None"]), "ticker"]))
        tq = tx[tx["klasse"] == "Treasury"]
        ohne_k = sorted(set(tq.loc[tq["kupon"].isna() | tq["faelligkeit"].isna(), "ticker"]))
        msg = []
        if ohne_sek:
            msg.append(f"Aktien ohne Sektor: {', '.join(ohne_sek[:8])}")
        if ohne_k:
            msg.append(f"Treasuries ohne Kupon/Fälligkeit: {', '.join(ohne_k[:5])}")
        out.append(P(B_DATEN, "Transaktionen vollständig", OK if not msg else WARN, "; ".join(msg) or f"{len(tx)} Buchungen vollständig",
                     "Sektor je Aktie, Kupon + Fälligkeit je Treasury",
                     "Ohne Sektor fehlt der Titel in der Sektorprüfung; ohne Kupon/Fälligkeit keine Duration, Kupons, Stückzinsen.",
                     "In der Seite Portfolio → Transaktionen ergänzen." if msg else ""))
        out.append(P(B_DATEN, "Cash nicht negativ", OK if tr["cash"] >= 0 else FEHLER, _usd(tr["cash"], 2), "≥ 0"))
    ml = ctx.tabellen.get("monitor_log")
    if ml is not None and len(ml) and "zeit" in ml:
        z = ml["zeit"].astype(str).max()
        al = _alter_tage(z)
        wt = _werktage_seit(z[:10])
        st_ = OK if (wt is not None and wt <= 1) else WARN if (wt is not None and wt <= 3) else FEHLER
        out.append(P(B_DATEN, "Monitoring-Lauf (E-Mails)", st_, f"letzter protokollierter Lauf {z[:16]}" + (f" (vor {ui.de(al * 24, 0)} Std.)" if al is not None and al < 2 else ""),
                     "spätestens am letzten Werktag",
                     "Der Lauf schreibt bei jedem Versand eine Zeile ins Blatt «monitor_log».",
                     "" if st_ == OK else "GitHub → Actions → Monitoring: letzten Lauf ansehen "
                                          "(github.com/sophiaboess03-ctrl/makro-dashboard/actions/workflows/monitoring.yml)."))
    else:
        out.append(P(B_DATEN, "Monitoring-Lauf (E-Mails)", WARN, "noch kein protokollierter Lauf", "täglich"))
    try:
        stt = pd.Timestamp(ctx.sek_index.get("stichtag"))
        alt = (pd.Timestamp.today() - stt).days
        out.append(P(B_DATEN, "Stichtag der Sektor-Indexgewichte", OK if alt <= 35 else WARN, f"{stt:%d.%m.%Y} ({alt} Tage)",
                     "nicht älter als ein Monat", "Danach fortgeschrieben mit den Kursen der Sektor-ETFs."))
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------------------------------------------------------------------
# 4. Bekannte Lücken: Dividenden
# ---------------------------------------------------------------------------
@st.cache_data(ttl=6 * 3600, show_spinner="Lade Dividenden von Yahoo Finance …")
def lade_dividenden(ticker: tuple[str, ...], start: str) -> tuple[dict, list]:
    """{Ticker: Series Dividende je Aktie am Ex-Tag} seit `start`."""
    def _hole():
        import yfinance as yf

        return yf.download(list(ticker), start=start, interval="1d", actions=True, auto_adjust=False, group_by="ticker",
                           progress=False, threads=False, timeout=20)
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        df = ex.submit(_hole).result(timeout=90)
    except (FutTimeout, Exception):  # noqa: BLE001
        return {}, list(ticker)
    finally:
        ex.shutdown(wait=False)
    out, fehlt = {}, []
    for t in ticker:
        try:
            s = df[t]["Dividends"] if isinstance(df.columns, pd.MultiIndex) else df["Dividends"]
            s = s.dropna()
            s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
            out[t] = s[s > 0].astype(float)
        except Exception:  # noqa: BLE001
            fehlt.append(t)
    return out, fehlt


def dividenden(tx: pd.DataFrame, div: dict) -> pd.DataFrame:
    """Anspruch je Ex-Tag: Stück im Bestand am Vortag (Kauf am Ex-Tag → kein Anspruch) × Dividende je Aktie."""
    zeilen = []
    heute = pd.Timestamp.today().normalize()
    for t, s in div.items():
        for ex_tag, betrag in s.items():
            if ex_tag > heute:
                continue
            pos, _, _ = PF.positionen(tx, ex_tag - pd.Timedelta(days=1))
            m = sum(p["menge"] for p in pos.values() if p["klasse"] == "Aktie" and p["ticker"].upper() == t)
            if m > 0:
                zeilen.append(dict(ticker=t, ex_tag=ex_tag, je_aktie=float(betrag), stueck=float(m), betrag=float(betrag) * m))
    return pd.DataFrame(zeilen, columns=["ticker", "ex_tag", "je_aktie", "stueck", "betrag"])


def pruefe_dividenden(ctx, tr: dict | None, cash_diff: float | None) -> list[dict]:
    if tr is None:
        return [P(B_LUECKEN, "Dividenden", OFFEN, "keine Transaktionen")]
    tx = tr["tx"]
    ak = tx[tx["klasse"] == "Aktie"]
    if not len(ak):
        return [P(B_LUECKEN, "Dividenden", OK, "keine Aktien")]
    ticker = tuple(sorted(set(ak["ticker"].str.upper())))
    start = (ak["datum"].min() - pd.Timedelta(days=3)).strftime("%Y-%m-%d")
    div, fehlt = lade_dividenden(ticker, start)
    if not div and fehlt:
        return [P(B_LUECKEN, "Dividenden", OFFEN, "Yahoo Finance nicht erreichbar", "", "", "Später erneut prüfen.")]
    d = dividenden(tx, div)
    st.session_state["integ_div"] = d
    summe = float(d["betrag"].sum()) if len(d) else 0.0
    n = d["ticker"].nunique() if len(d) else 0
    txt = ("Unser Tracker bucht keine Dividenden. Anspruch = Stück am Vortag des Ex-Tags × Dividende je Aktie (brutto, keine "
           "Steuern in der Simulation). Gutgeschrieben wird in der Realität am Zahltag (meist 2–4 Wochen nach dem Ex-Tag).")
    if summe == 0:
        return [P(B_LUECKEN, "Dividenden", OK, f"seit Kauf kein Ex-Tag bei unseren {len(ticker)} Aktien", "", txt)]
    erkl = ""
    status = WARN
    if cash_diff is not None and summe:
        q = -cash_diff / summe      # cash_diff = Tracker − Dozent; bucht die App Dividenden, ist der Tracker um ≈ summe tiefer
        if 0.9 <= q <= 1.1:
            erkl = f" Die Cash-Differenz zur Dozenten-App ({_usd(cash_diff, 2, True)}) entspricht den Dividenden → die Dozenten-App bucht sie."
        elif abs(cash_diff) < 0.1 * summe:
            erkl = " Die Dozenten-App zeigt im Cash keine entsprechende Gutschrift → sie bucht (noch) keine Dividenden oder erst am Zahltag."
            status = INFO
    return [P(B_LUECKEN, "Dividenden", status,
              f"{n} Titel mit Ex-Tag seit Kauf · Anspruch {_usd(summe, 2)} ({ui.de(summe / tr['kapital'] * 1e4, 2)} bp des Startkapitals)",
              "im Tracker gebucht, wenn die Dozenten-App sie bucht", txt + erkl,
              "Beim Dozenten klären (offene Frage «Dividenden»); bucht die App sie, Dividenden als Transaktion «Dividende» erfassen.")]


def pruefe_luecken_fest() -> list[dict]:
    return [P(B_LUECKEN, "Aktienrenditen im Backtest vs. Tracker", INFO,
              "Backtests rechnen mit dividendenbereinigten Kursen, der Tracker mit Schlusskursen ohne Dividenden",
              "", "Darum ist die realisierte Rendite einer Aktie gegenüber dem Backtest leicht gedrückt (Dividendenrendite des S&P 500 "
                  "≈ 1,2 % p.a. ≈ 0,1 % pro Monat).", "")]


# ---------------------------------------------------------------------------
# Offene Fragen an den Dozenten
# ---------------------------------------------------------------------------
FRAGEN = [
    ("cashzins", "Zins auf Cash", "Wie genau wird der Cash verzinst: SOFR welches Tages, Tageskonvention (Act/360?), tägliche oder "
     "monatliche Gutschrift, und zählt der Zins im Feld «Zinsen und Coupons»?"),
    ("treasury_kurs", "Treasury-Kurse und Marchzins", "Sind die Treasury-Kurse clean (ohne Marchzins) und wird der Marchzins nach "
     "Act/Act (ICMA) separat gebucht? (Die Transaktionsliste deutet darauf hin.) Wie wird bewertet: Schlusskurs welcher Quelle?"),
    ("kupons", "Kupons", "Werden Kupons am Kupontag ins Cash gebucht (an den Bestand vom Vortag)?"),
    ("dividenden", "Dividenden", "Werden Dividenden gutgeschrieben – am Ex-Tag oder am Zahltag, brutto? Erscheinen sie im Cash oder "
     "in einem eigenen Feld?"),
    ("benchmark", "Benchmark", "Wird die Benchmark 50 % S&P 500 / 50 % Treasuries täglich oder monatlich rebalanciert, als Total "
     "Return (mit Dividenden/Kupons) und mit welchem Treasury-Index?"),
    ("sektorstichtag", "Sektorgewichte der Benchmark", "Gegen welche Sektorgewichte misst die Dozenten-App im Dezember (und danach "
     "jeweils): Stand Ende Vormonat oder ein früherer Stichtag?"),
    ("ueberzeugung", "Überzeugungsstufen", "Welchen Wahrscheinlichkeiten entsprechen die Überzeugungsstufen tief/mittel/hoch bei "
     "den Erwartungsfragen, und wie werden sie bewertet?"),
    ("bewertung", "Bewertung", "Wie fliessen Performance, Rang, Prozess (IPS, Taktik, Begründungen) und die Erwartungsfragen in "
     "die Note ein? Gibt es ein Bewertungsraster?"),
]


def fragen_stand(tab: pd.DataFrame | None) -> dict:
    out = {}
    if tab is None or tab.empty or "schluessel" not in tab:
        return out
    d = tab[tab["schluessel"].astype(str).str.startswith("dozfrage|")].sort_values("zeit")
    for _, r in d.iterrows():
        try:
            v = json.loads(str(r["wert"]))
        except (ValueError, TypeError):
            v = {"antwort": str(r["wert"]), "geklaert": True}
        out[str(r["schluessel"]).split("|", 1)[1]] = dict(v, person=str(r.get("person", "")), zeit=str(r.get("zeit", ""))[:16])
    return out


def mailtext(offen: list[tuple[str, str, str]], person: str) -> str:
    zeilen = ["Grüezi", "", "Damit unser Dashboard genau gleich rechnet wie die Dozenten-App, hätten wir noch "
              f"{'eine Frage' if len(offen) == 1 else f'{len(offen)} Fragen'} zur Simulation:", ""]
    for i, (_, t, f) in enumerate(offen, 1):
        zeilen.append(f"{i}. {t}: {f}")
    zeilen += ["", "Vielen Dank und freundliche Grüsse", f"{person} (Team GMLS Portfolio Management)"]
    return "\n".join(zeilen)


def fragen_bereich(ctx):
    stand = fragen_stand(ctx.tabellen.get("einstellungen"))
    offen = [(i, t, f) for i, t, f in FRAGEN if not stand.get(i, {}).get("geklaert")]
    st.markdown(f"**{len(FRAGEN) - len(offen)} von {len(FRAGEN)} geklärt.** Sobald eine Antwort da ist, hier eintragen – "
                "danach passe ich die Rechnung im Dashboard an, wo nötig.")
    for i, t, f in FRAGEN:
        s = stand.get(i, {})
        ok_ = bool(s.get("geklaert"))
        with st.expander(f"{'✓' if ok_ else '○'} {t}" + (f" – {s.get('antwort', '')[:70]}" if ok_ and s.get("antwort") else ""), expanded=False):
            st.markdown(f"*{f}*")
            if s:
                st.caption(f"Zuletzt: {s.get('person', '')}, {s.get('zeit', '')}")
            with st.form(f"integ_frage_{i}", border=False):
                antw = st.text_area("Antwort des Dozenten", value=s.get("antwort", ""), key=f"integ_fa_{i}", height=80)
                gk = st.checkbox("Geklärt", value=ok_, key=f"integ_fg_{i}")
                if st.form_submit_button("Speichern", disabled=ctx.nur_lesen):
                    ctx.speichern("einstellungen", [dict(zeit=jetzt(), person=ctx.person, schluessel=f"dozfrage|{i}",
                                                         wert=json.dumps(dict(antwort=antw.strip(), geklaert=bool(gk)), ensure_ascii=False))],
                                  f"Frage «{t}» gespeichert.")
    if offen:
        st.markdown("##### Mail an den Dozenten (offene Fragen)")
        st.code(mailtext(offen, ctx.person or "Team"), language=None, wrap_lines=True)
        st.caption("Oben rechts im Kasten kopieren.")


# ---------------------------------------------------------------------------
# Alle Prüfungen
# ---------------------------------------------------------------------------
def alle(ctx, fred: dict, lade_kurse, mit_dividenden: bool = False) -> list[dict]:
    fred = fred if fred is not None else ctx.fred
    out = []
    try:
        tr = tracker(ctx, fred, lade_kurse)
    except Exception as e:  # noqa: BLE001
        tr = None
        out.append(P(B_DOZ, "Unser Tracker", FEHLER, f"Tracker nicht berechenbar ({type(e).__name__}: {str(e)[:120]})"))
    out += pruefe_dozent(ctx, fred, lade_kurse, tr)
    try:
        dz = _dozent()
        if dz is not None:
            out += pruefe_abgaben(ctx, dz["ant"])
    except Exception as e:  # noqa: BLE001
        out.append(P(B_ABG, "Abgaben", OFFEN, f"nicht auswertbar ({type(e).__name__}: {str(e)[:120]})"))
    out += pruefe_rechnungen(ctx)
    out += pruefe_daten(ctx, fred, tr)
    cash_diff = next((p["daten"].get("diff") for p in out if p["bereich"] == B_DOZ and p["name"] == "Cash"), None)
    if mit_dividenden:
        try:
            out += pruefe_dividenden(ctx, tr, cash_diff)
        except Exception as e:  # noqa: BLE001
            out.append(P(B_LUECKEN, "Dividenden", OFFEN, f"nicht auswertbar ({type(e).__name__})"))
    else:
        out.append(P(B_LUECKEN, "Dividenden", OFFEN, "nicht geprüft", "", "Unser Tracker bucht keine Dividenden.",
                     "Häkchen «Dividenden mitprüfen» setzen und neu prüfen (lädt die Ex-Tage bei Yahoo Finance)."))
    out += pruefe_luecken_fest()
    return out


# ---------------------------------------------------------------------------
# Anzeige
# ---------------------------------------------------------------------------
def _zaehlen(res: list[dict]) -> dict:
    return {s: sum(r["status"] == s for r in res) for s in (OK, WARN, FEHLER, INFO, OFFEN)}


def _karte(r: dict) -> str:
    f = FARBE[r["status"]]
    e = html.escape
    return (f"<div style='border-left:4px solid {f};background:{f}0D;border-radius:6px;padding:7px 12px;margin:0 0 7px 0'>"
            f"<div style='display:flex;justify-content:space-between;gap:8px'><b>{e(r['name'])}</b>"
            f"<span style='color:{f};font-weight:700;font-size:12px;white-space:nowrap'>{SYMBOL[r['status']]} {NAME[r['status']]}</span></div>"
            f"<div style='font-size:13px;color:#24303f;margin-top:2px'>{e(r['ergebnis'])}</div>"
            + (f"<div style='font-size:12px;color:#6B7685;margin-top:2px'>Soll: {e(r['soll'])}</div>" if r.get("soll") else "")
            + (f"<div style='font-size:12px;color:#556070;margin-top:2px'>{e(r['text'])}</div>" if r.get("text") else "")
            + (f"<div style='font-size:12px;color:{f};margin-top:3px'>→ {e(r['tun'])}</div>" if r.get("tun") else "")
            + "</div>")


def protokoll_pdf(res: list[dict], zeit: str, person: str) -> bytes:
    n = _zaehlen(res)
    R = SP.Sammler("Prüfprotokoll Integritäts-Check", f"geprüft {zeit} von {person}", kurz="Integritäts-Check", quer=True)
    R.kpis([("OK", str(n[OK]), "Prüfungen"), ("Warnungen", str(n[WARN]), ""), ("Fehler", str(n[FEHLER]), ""),
            ("Hinweise / nicht prüfbar", f"{n[INFO]} / {n[OFFEN]}", "")])
    for b in BEREICHE:
        teil = sorted([r for r in res if r["bereich"] == b], key=lambda r: RANG[r["status"]])
        if not teil:
            continue
        R.h(b)
        R.text(BEREICH_TEXT[b], klein=True)
        df = pd.DataFrame([{"Status": NAME[r["status"]], "Prüfung": r["name"], "Ergebnis": r["ergebnis"], "Soll": r["soll"],
                            "Erklärung / was tun": (r["text"] + (" → " + r["tun"] if r["tun"] else "")).strip()} for r in teil])
        farben = [[tuple(int(c + (255 - c) * 0.78) for c in SP.rgb(FARBE[r["status"]])), None, None, None, None] for r in teil]
        R.tabelle(df, breiten=(9, 17, 30, 14, 40), farben=farben, max_zeilen=80)
    return R.pdf()


def seite(ctx, fred, lade_kurse):
    ss = st.session_state
    st.markdown("Rechnet die wichtigsten Zahlen **unabhängig nach** – Tracker gegen Dozenten-App, Summen und Grenzen, "
                "Datenstand, bekannte Lücken. Vor jeder Abgabe einmal laufen lassen; das Prüfprotokoll gibt es als PDF.")
    c1, c2, c3 = st.columns([1.2, 1.6, 3])
    los = c1.button("Jetzt prüfen" if "integ_res" not in ss else "Neu prüfen", type="primary", icon=":material/rule:", key="integ_los")
    mit_div = c2.checkbox("Dividenden mitprüfen", value=ss.get("integ_mit_div", False), key="integ_mit_div",
                          help="Lädt die Ex-Tage aller Aktien seit Kauf bei Yahoo Finance (etwa 20–40 Sekunden).")
    if los:
        with st.spinner("Prüfe … (lädt die Zahlen der Dozenten-App und die Kurse)"):
            res = alle(ctx, fred, lade_kurse, mit_div)
        ss["integ_res"], ss["integ_zeit"] = res, pd.Timestamp.now().strftime("%d.%m.%Y %H:%M")
    res = ss.get("integ_res")
    if not res:
        st.info("Noch nicht geprüft – «Jetzt prüfen» klicken (dauert etwa 10–60 Sekunden).", icon=":material/info:")
        return
    n = _zaehlen(res)
    c3.caption(f"Geprüft {ss.get('integ_zeit')} · {len(res)} Prüfungen")
    farbe = FARBE[FEHLER] if n[FEHLER] else FARBE[WARN] if n[WARN] else FARBE[OK]
    ui.kopf_kpis([("OK", f"<span style='color:{FARBE[OK]}'>{n[OK]}</span>", "Prüfungen bestanden"),
                  ("Warnungen", f"<span style='color:{FARBE[WARN]}'>{n[WARN]}</span>", "ansehen"),
                  ("Fehler", f"<span style='color:{FARBE[FEHLER]}'>{n[FEHLER]}</span>", "beheben"),
                  ("Gesamturteil", f"<span style='color:{farbe}'>{'alles stimmt' if not (n[FEHLER] or n[WARN]) else 'Fehler offen' if n[FEHLER] else 'fast alles stimmt'}</span>",
                   f"{n[INFO]} Hinweise · {n[OFFEN]} nicht prüfbar")])
    nur = st.segmented_control("Zeigen", ["Alle", "Nur Probleme"], default="Alle", key="integ_filter") or "Alle"
    for b in BEREICHE:
        teil = sorted([r for r in res if r["bereich"] == b], key=lambda r: RANG[r["status"]])
        if nur == "Nur Probleme":
            teil = [r for r in teil if r["status"] in (FEHLER, WARN, OFFEN)]
        if not teil:
            continue
        nb = _zaehlen(teil)
        kopf = " · ".join(f"<span style='color:{FARBE[s]};font-weight:700'>{v} {NAME[s]}</span>" for s, v in nb.items() if v)
        st.markdown(f"#### {html.escape(b)} &nbsp;<span style='font-size:13px'>{kopf}</span>", unsafe_allow_html=True)
        st.caption(BEREICH_TEXT[b])
        karten = [_karte(r) for r in teil]
        c1, c2 = st.columns(2)
        mitte = (len(karten) + 1) // 2
        c1.markdown("".join(karten[:mitte]), unsafe_allow_html=True)
        c2.markdown("".join(karten[mitte:]), unsafe_allow_html=True)
        if b == B_LUECKEN and isinstance(ss.get("integ_div"), pd.DataFrame) and len(ss["integ_div"]):
            with st.expander("Dividenden im Detail"):
                d = ss["integ_div"].sort_values(["ex_tag", "ticker"])
                st.dataframe(pd.DataFrame({"Titel": d["ticker"], "Ex-Tag": d["ex_tag"].dt.strftime("%d.%m.%Y"),
                                           "Dividende je Aktie": d["je_aktie"].map(lambda x: ui.de(x, 4)),
                                           "Stück": d["stueck"].map(lambda x: ui.de(x, 0)), "Betrag USD": d["betrag"].map(lambda x: ui.de(x, 2))}),
                             hide_index=True, width="stretch")
    c1, c2, _ = st.columns([1.2, 1.2, 3])
    if c1.button("Prüfprotokoll als PDF", icon=":material/picture_as_pdf:", key="integ_pdf"):
        try:
            ss["integ_pdfdata"] = protokoll_pdf(res, ss.get("integ_zeit", ""), ctx.person or "")
        except Exception as e:  # noqa: BLE001
            st.error(f"PDF konnte nicht erstellt werden: {e}")
    if ss.get("integ_pdfdata"):
        c2.download_button("PDF herunterladen", ss["integ_pdfdata"], f"Pruefprotokoll_{pd.Timestamp.now():%Y-%m-%d_%H%M}.pdf",
                           "application/pdf", icon=":material/download:", key="integ_pdfdl")


# ---------------------------------------------------------------------------
# Seite «Qualitätskontrolle»
# ---------------------------------------------------------------------------
def seite_qualitaet(ctx, fred, lade_kurse):
    ui.seitenkopf("Qualitätskontrolle", "Stimmen alle Zahlen? Passt alles zusammen? Vor jeder Abgabe einmal durchgehen.")
    reiter = st.tabs(["Integritäts-Check", "Widerspruchs-Detektor", "Fragen an den Dozenten"])
    with reiter[0]:
        seite(ctx, fred, lade_kurse)
    with reiter[1]:
        try:
            import widerspruch as WD

            WD.seite(ctx)
        except Exception as e:  # noqa: BLE001
            st.warning(f"Widerspruchs-Detektor nicht verfügbar ({type(e).__name__}: {str(e)[:160]}).", icon=":material/warning:")
    with reiter[2]:
        fragen_bereich(ctx)
