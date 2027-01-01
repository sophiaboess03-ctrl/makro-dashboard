"""Faktor-Score je Titel (Update 41): bewertet jede Aktie im Bestand nach den Faktoren des IPS.

Messung (je Faktor das Mittel der verfügbaren Grössen, höher = besser im Sinn des Faktors):
  Value             Gewinnrendite (erwartetes EPS / Kurs), Buchwert / Kurs, FCF-Rendite (nicht bei Finanzen, Immobilien, Versorgern)
  Size (klein)      − ln(Marktkapitalisierung)
  Momentum          Kursrendite der letzten 12 Monate ohne den letzten Monat (252 bis 21 Handelstage zurück)
  Gewinnrevisionen  Änderung der EPS-Schätzung (laufendes und nächstes Jahr) in 30 und 90 Tagen
  Low Beta          − Beta gegen den S&P 500 (1 Jahr, Tagesrenditen)
  Quality           ROE, operative Marge, − Nettoverschuldung / EBITDA (nicht bei Finanzen)
  Low Volatility    − Volatilität (1 Jahr)
  Growth            Umsatz- und Gewinnwachstum
  Dividendenrendite
  ESG               keine Daten → zählt nie

Rechnung: je Grösse Abweichung vom Median des eigenen Sektors (die Sektorgewichte bleiben Sache der Sektorallokation), geteilt durch
die Streuung dieser Abweichungen über alle Titel, begrenzt auf ±2,5. Score = gewichtetes Mittel der Faktoren mit Daten, auf alle Titel
im Bestand standardisiert: 50 = Durchschnitt, 20 Punkte = eine Standardabweichung, 0–100.
"""
from __future__ import annotations

import json
import math
import time

import numpy as np
import pandas as pd
import streamlit as st

from makro import config as C
from storage import jetzt

FAKTOREN = ["Value", "Size (klein)", "Momentum", "Gewinnrevisionen", "Low Beta", "Quality", "Low Volatility", "Growth",
            "Dividendenrendite"]
IPS_NAMEN = {"Gewinnrevisionen": ("Gewinnrevisionen", "Earnings Revisions", "Revisionen")}
IPS_ERSATZ = ["Value", "Size (klein)", "Momentum", "Gewinnrevisionen", "Low Beta"]       # «besser» im abgegebenen IPS (30.11.2026)
OHNE_FCF = ("Finanzen", "Immobilien", "Versorger")
SCHWACH = 25            # Score darunter → «Ersatz prüfen»
MIN_ABDECKUNG = 60      # % des Gewichts mit Daten, darunter keine Empfehlung aus dem Score
MIN_SEKTOR = 3          # weniger Titel im Sektor → Vergleich nur eingeschränkt
SCHLUESSEL = "faktor|gewichte"


# ---------------------------------------------------------------------------
# Gewichte
# ---------------------------------------------------------------------------
def ips_wahl(ips: dict) -> dict:
    """{Faktor: besser|neutral|schlechter} aus dem IPS des Dashboards (nur getroffene Wahlen)."""
    import ips as I

    out = {}
    for i, n in enumerate(I.FAKTOREN):
        w = str((ips or {}).get(f"faktor_{i}") or "").strip().lower()
        if w in ("besser", "neutral", "schlechter"):
            out[n] = w
    return out


def _passt(f: str, name: str) -> bool:
    return name == f or name in IPS_NAMEN.get(f, ()) or (f == "Gewinnrevisionen" and "revision" in name.lower())


def standard(ips: dict) -> tuple[dict, str]:
    """Startgewichte: «besser»-Faktoren des IPS zu gleichen Teilen, alles andere 0."""
    wahl = ips_wahl(ips)
    gut = [f for f in FAKTOREN if any(_passt(f, n) and w == "besser" for n, w in wahl.items())]
    quelle = "IPS im Dashboard: «besser»-Faktoren zu gleichen Teilen"
    if not gut:
        gut = list(IPS_ERSATZ)
        quelle = "abgegebenes IPS (30.11.2026): «besser»-Faktoren zu gleichen Teilen"
    return {f: (100 / len(gut) if f in gut else 0.0) for f in FAKTOREN}, quelle


def vorlagen(ips: dict) -> dict:
    """{Name: Gewichte}. «Mehr …» = ein Faktor 50 %, die übrigen IPS-Faktoren teilen sich den Rest."""
    s, _ = standard(ips)
    out = {"IPS-Standard": s}
    for name, f in (("Mehr Momentum", "Momentum"), ("Mehr Value", "Value")):
        rest = [x for x in FAKTOREN if s[x] > 0 and x != f]
        out[name] = {x: 50.0 if x == f else (50 / len(rest) if x in rest and rest else 0.0) for x in FAKTOREN}
    return out


def gespeichert(einst: pd.DataFrame | None) -> list[dict]:
    """Alle gespeicherten Gewichtungen, neuste zuerst: {gewichte, grund, person, zeit}."""
    if einst is None or einst.empty:
        return []
    out = []
    for _, r in einst[einst["schluessel"].astype(str) == SCHLUESSEL].sort_values("zeit", ascending=False).iterrows():
        try:
            j = json.loads(r["wert"])
            g = {f: max(0.0, float(j["gewichte"].get(f, 0) or 0)) for f in FAKTOREN}
        except Exception:  # noqa: BLE001
            continue
        if sum(g.values()) > 0:
            out.append(dict(gewichte=g, grund=str(j.get("grund") or ""), person=str(r["person"]), zeit=str(r["zeit"])))
    return out


def gueltig(ctx) -> tuple[dict, str]:
    """Gewichte, die gerade gelten: im Team gespeichert, sonst IPS-Standard."""
    g = gespeichert(ctx.tabellen.get("einstellungen"))
    if g:
        return g[0]["gewichte"], f"gespeichert von {g[0]['person']} am {pd.Timestamp(g[0]['zeit'][:10]):%d.%m.%Y}"
    return standard(ctx.ips)


def speicher_zeile(person: str, gewichte: dict, grund: str) -> dict:
    tot = sum(gewichte.values())
    return dict(zeit=jetzt(), person=person, schluessel=SCHLUESSEL,
                wert=json.dumps(dict(gewichte={f: round(v / tot * 100, 2) for f, v in gewichte.items()}, grund=grund), ensure_ascii=False))


# ---------------------------------------------------------------------------
# Rohdaten
# ---------------------------------------------------------------------------
def _num(x) -> float | None:
    try:
        x = float(x)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _kurs_groessen(s: pd.Series | None, spx: pd.Series | None) -> dict:
    """Momentum 12−1, Beta und Volatilität aus Tageskursen."""
    out: dict = {}
    if s is None or len(s) < 60:
        return out
    s = s.dropna()
    if len(s) >= 253:
        out["mom"] = (float(s.iloc[-22]) / float(s.iloc[-253]) - 1) * 100
    r = s.pct_change().dropna().iloc[-252:]
    if len(r) >= 120:
        out["vola"] = float(r.std(ddof=1) * math.sqrt(252) * 100)
        if spx is not None and len(spx) > 120:
            d = pd.concat([r, spx.pct_change()], axis=1, join="inner").dropna()
            if len(d) >= 120 and d.iloc[:, 1].var() > 0:
                out["beta"] = float(d.iloc[:, 0].cov(d.iloc[:, 1]) / d.iloc[:, 1].var())
    return out


def _firma_groessen(f: dict | None, sektor: str, kurs: float | None) -> dict:
    """Bewertung, Grösse, Revisionen, Qualität, Wachstum aus den gesammelten Yahoo-Daten (unternehmen.json)."""
    import newsdaten as N

    if not f:
        return {}
    i = f.get("info") or {}
    bk = N.bilanz_kennzahlen(f, sektor)
    kurs = kurs or _num(i.get("currentPrice"))
    out: dict = {}
    eps = _num(i.get("forwardEps"))
    if eps is None:
        eps = _num(i.get("trailingEps"))
    if eps is not None and kurs:
        out["ep"] = eps / kurs * 100
    buch = _num(i.get("bookValue"))
    if buch is not None and kurs:
        out["bp"] = buch / kurs * 100
    elif (_num(i.get("priceToBook")) or 0) > 0:
        out["bp"] = 100 / float(i["priceToBook"])
    if sektor not in OHNE_FCF and _num(bk.get("fcf_rendite")) is not None:
        out["fcf"] = float(bk["fcf_rendite"]) * 100
    if (_num(i.get("marketCap")) or 0) > 0:
        out["mcap"] = float(i["marketCap"])
    sch = bk.get("schaetzungen") or {}
    revs = [_num((sch.get(p) or {}).get(k)) for p in ("0y", "+1y") for k in ("p30", "p90")]
    revs = [max(-50.0, min(50.0, x)) for x in revs if x is not None]
    if revs:
        out["rev"] = sum(revs) / len(revs)
    for k, v, m in (("roe", bk.get("roe"), 100), ("marge", i.get("operatingMargins"), 100), ("wu", i.get("revenueGrowth"), 100),
                    ("wg", i.get("earningsGrowth"), 100), ("div", i.get("dividendYield"), 100)):
        if _num(v) is not None:
            out[k] = float(v) * m
    if "div" not in out and "mcap" in out and not f.get("teilweise"):
        out["div"] = 0.0                               # Yahoo lässt das Feld bei Titeln ohne Dividende weg
    if sektor != "Finanzen" and _num(bk.get("nd_ebitda")) is not None:
        out["nd"] = float(bk["nd_ebitda"])
    return out


# Faktor → [(Rohgrösse, Vorzeichen, Umrechnung)]
GROESSEN = {
    "Value": [("ep", 1, None), ("bp", 1, None), ("fcf", 1, None)],
    "Size (klein)": [("mcap", -1, math.log)],
    "Momentum": [("mom", 1, None)],
    "Gewinnrevisionen": [("rev", 1, None)],
    "Low Beta": [("beta", -1, None)],
    "Quality": [("roe", 1, None), ("marge", 1, None), ("nd", -1, None)],
    "Low Volatility": [("vola", -1, None)],
    "Growth": [("wu", 1, None), ("wg", 1, None)],
    "Dividendenrendite": [("div", 1, None)],
}
ROH_TEXT = {"ep": ("Gewinnrendite", "%"), "bp": ("Buchwert / Kurs", "%"), "fcf": ("FCF-Rendite", "%"), "mcap": ("Börsenwert", "Mrd."),
            "mom": ("12 Monate ohne den letzten", "%"), "rev": ("EPS-Schätzungen 30/90 Tage", "%"), "beta": ("Beta", ""),
            "roe": ("ROE", "%"), "marge": ("operative Marge", "%"), "nd": ("Nettoschulden / EBITDA", "×"), "vola": ("Volatilität", "%"),
            "wu": ("Umsatzwachstum", "%"), "wg": ("Gewinnwachstum", "%"), "div": ("Dividendenrendite", "%")}


def sektor_z(x: pd.Series, sektor: pd.Series) -> pd.Series:
    """Abweichung vom Sektormedian / Streuung dieser Abweichungen über alle Titel, ±2,5. NaN bleibt NaN."""
    x = pd.to_numeric(x, errors="coerce")
    if x.notna().sum() < 3:
        return pd.Series(np.nan, index=x.index)
    # Ausreisser vorher kappen, damit ein einzelner Extremwert die Streuung nicht aufbläht
    x = x.clip(x.quantile(0.02), x.quantile(0.98))
    d = x - x.groupby(sektor).transform("median")
    sd = float(d.std(ddof=1))
    if not sd or not math.isfinite(sd):
        return pd.Series(np.where(x.notna(), 0.0, np.nan), index=x.index)
    return (d / sd).clip(-2.5, 2.5)


def faktorwerte(roh: pd.DataFrame) -> pd.DataFrame:
    """z-Werte je Faktor (Spalten = FAKTOREN). roh: Index Ticker, Spalte sektor + Rohgrössen."""
    Z = pd.DataFrame(index=roh.index)
    for f, teile in GROESSEN.items():
        zs = []
        for k, vz, fn in teile:
            if k not in roh:
                continue
            s = pd.to_numeric(roh[k], errors="coerce")
            if fn is not None:
                s = s.map(lambda v: fn(v) if pd.notna(v) and v > 0 else np.nan)
            zs.append(vz * sektor_z(s, roh["sektor"]))
        Z[f] = pd.concat(zs, axis=1).mean(axis=1, skipna=True) if zs else np.nan
    return Z


def score(Z: pd.DataFrame, gewichte: dict) -> pd.DataFrame:
    """score (0–100) und abdeckung (% des Gewichts mit Daten)."""
    g = pd.Series({f: max(0.0, float(gewichte.get(f, 0) or 0)) for f in Z.columns})
    tot = float(g.sum())
    if tot <= 0 or not len(Z):
        return pd.DataFrame(dict(score=np.nan, abdeckung=0.0), index=Z.index)
    da = Z.notna()
    gew = da.mul(g, axis=1).sum(axis=1)
    roh = Z.fillna(0.0).mul(g, axis=1).sum(axis=1) / gew.where(gew > 0)
    sd = float(roh.std(ddof=1)) if roh.notna().sum() > 2 else 0.0
    s = (50 + 20 * (roh - roh.mean()) / sd) if sd > 1e-12 else roh * 0 + 50
    return pd.DataFrame(dict(score=s.clip(0, 100), abdeckung=gew / tot * 100), index=Z.index)


# ---------------------------------------------------------------------------
# Laden für den Bestand
# ---------------------------------------------------------------------------
def lade(ctx, B: dict, lade_kurse, direkt: bool = False) -> dict:
    """Rohdaten und z-Werte aller Aktien im Bestand B (rebalancing.bestand). direkt=True: fehlende Firmendaten bei Yahoo holen.
    Ergebnis je Sitzung 30 Minuten zwischengespeichert."""
    ak = B["ak"]
    ticker = tuple(sorted(ak["ticker"].astype(str)))
    merk = st.session_state.get("fk_roh")
    if merk and not direkt and merk["ticker"] == ticker and time.time() - merk["ts"] < 1800:
        return merk
    spx = (lade_kurse(("^GSPC",))[0] or {}).get("^GSPC")
    if spx is None:
        spx = (ctx.kurse or {}).get("^GSPC")
    try:
        import sektor_news_seite as SNS

        U, _ = SNS.lade("unternehmen.json")
        U = dict(U or {})
    except Exception:  # noqa: BLE001
        U = {}
    import unternehmen_seite as US

    ohne = [t for t in ticker if len((U.get(t) or {}).get("info") or {}) <= 3]
    if direkt and ohne:
        info = US._yahoo_direkt(tuple(ohne))
        for t in ohne:
            U[t] = {**(info.get(t) or {})}
    schaetz = [t for t in ticker if not (U.get(t) or {}).get("eps_trend")]
    if direkt and schaetz:
        bil = US._bilanz_direkt(schaetz)
        for t in schaetz:
            U[t] = {**(U.get(t) or {}), **{k: v for k, v in (bil.get(t) or {}).items() if v}}
    else:                                      # schon einmal direkt geladen? (Seite Unternehmen oder Knopf)
        for t in ohne:
            z = US._yahoo_speicher().get(t)
            if z:
                U[t] = {**z[1]}
        for t in schaetz:
            b = US._bilanz_aus_speicher(t)
            if b:
                U[t] = {**(U.get(t) or {}), **{k: v for k, v in b.items() if v}}
    zeilen = {}
    for _, r in ak.iterrows():
        t, sek = str(r["ticker"]), str(r["sektor"])
        zeilen[t] = dict(name=str(r.get("name") or ""), sektor=sek, **_kurs_groessen(B["kurse"].get(t), spx),
                         **_firma_groessen(U.get(t), sek, _num(r.get("kurs"))))
    roh = pd.DataFrame.from_dict(zeilen, orient="index")
    ohne = [t for t in ticker if "mcap" not in zeilen[t]]
    ohne_rev = [t for t in ticker if "rev" not in zeilen[t]]
    stand = max((str((U.get(t) or {}).get("stand") or "") for t in ticker), default="")
    merk = dict(ticker=ticker, ts=time.time(), roh=roh, Z=faktorwerte(roh), ohne=ohne, ohne_rev=ohne_rev, stand=stand,
                n_sektor=roh["sektor"].value_counts().to_dict())
    st.session_state["fk_roh"] = merk
    return merk


def bewerten(ctx, D: dict, gewichte: dict) -> pd.DataFrame:
    """Score je Titel + Scores der Vorlagen (Spalten v|<Name>) für die Stabilität."""
    df = D["roh"][["name", "sektor"]].join(score(D["Z"], gewichte))
    for n, g in vorlagen(ctx.ips).items():
        df[f"v|{n}"] = score(D["Z"], g)["score"]
    df["n_sektor"] = df["sektor"].map(D["n_sektor"])
    return df


def nutzbar(df: pd.DataFrame, spalte: str = "score") -> dict:
    """{Ticker: Score} nur für Titel mit genug Daten – Grundlage für die Titelauswahl im Handelsplan."""
    return {t: float(r[spalte]) for t, r in df.iterrows() if pd.notna(r[spalte]) and r["abdeckung"] >= MIN_ABDECKUNG}


# ---------------------------------------------------------------------------
# Titelauswahl im Sektor (für rebalancing.plan)
# ---------------------------------------------------------------------------
def verteile(werte: dict, soll: float, scores: dict, deckel: float, max_anteil: float = 0.5) -> tuple[dict, float]:
    """Bringt die Summe eines Sektors auf «soll»: Verkauf zuerst beim tiefsten, Kauf zuerst beim höchsten Score.
    Je Titel höchstens max_anteil seiner Position verkaufen bzw. dazukaufen, nie über das Titel-Maximum (deckel). Was so nicht
    unterkommt, wird im gleichen Verhältnis verteilt. Titel ohne nutzbaren Score kommen zuletzt. Gibt (Werte, nicht verteilbar)."""
    neu = {t: min(max(float(v), 0.0), deckel) for t, v in werte.items()}        # über dem Maximum: immer kürzen
    rest = soll - sum(neu.values())
    if not neu:
        return neu, max(rest, 0.0)
    if rest < 0:
        for t in sorted((x for x in neu if x in scores), key=lambda x: scores[x]):
            ab = min(-rest, max(0.0, neu[t] - float(werte[t]) * (1 - max_anteil)))
            neu[t] -= ab
            rest += ab
            if rest >= -1e-6:
                break
        if rest < -1e-6:
            summe = sum(neu.values())
            f = max(0.0, (summe + rest) / summe) if summe else 0.0
            neu = {t: v * f for t, v in neu.items()}
        return neu, 0.0
    for t in sorted((x for x in neu if x in scores and scores[x] >= 50), key=lambda x: -scores[x]):
        zu = min(rest, max(0.0, min(deckel, float(werte[t]) * (1 + max_anteil)) - neu[t]))
        neu[t] += zu
        rest -= zu
        if rest <= 1e-6:
            return neu, 0.0
    for _ in range(50):                      # Rest im gleichen Verhältnis, bis das Maximum greift
        frei = {t: v for t, v in neu.items() if v < deckel - 1e-6}
        basis = sum(frei.values())
        if rest <= 1e-6 or basis <= 0:
            break
        for t, v in frei.items():
            zu = min(deckel - v, rest * v / basis)
            neu[t] += zu
        rest = soll - sum(neu.values())
    return neu, max(0.0, rest)


# ---------------------------------------------------------------------------
# Gegenprobe (Update 42): Verhalten sich die Titel auch wie ihr Faktor?
# ---------------------------------------------------------------------------
FAKTOR_ETF = {"Value": ("VLUE", "iShares MSCI USA Value"), "Size (klein)": ("RSP", "S&P 500 gleich gewichtet"),
              "Momentum": ("MTUM", "iShares MSCI USA Momentum"), "Quality": ("QUAL", "iShares MSCI USA Quality"),
              "Low Volatility": ("USMV", "iShares MSCI USA Min Vol"), "Growth": ("IWF", "iShares Russell 1000 Growth")}


def ladungen(R: pd.DataFrame, spy: pd.Series, etf: pd.Series) -> pd.Series:
    """Steigung b je Titel aus (r_Titel − r_SPY) = a + b × (r_ETF − r_SPY), Tagesrenditen."""
    d = pd.concat([etf - spy], axis=1, keys=["f"]).join(R.sub(spy, axis=0), how="inner").dropna(subset=["f"])
    v = float(d["f"].var())
    if len(d) < 120 or v <= 0:
        return pd.Series(np.nan, index=R.columns)
    return d[R.columns].apply(lambda s: s.cov(d["f"]) / v if s.notna().sum() >= 120 else np.nan)


def gegenprobe(D: dict, kurse: dict, hist: dict) -> pd.DataFrame:
    """Rangkorrelation (Spearman) je Faktor zwischen unserem Faktorwert und der Faktorladung aus den Kursen, beide gegen den Sektormedian.
    Die Ladung nutzt nur Kurse, der Faktorwert meist Firmendaten – zwei unabhängige Wege zur gleichen Aussage."""
    spy = hist.get("SPY")
    sek = D["roh"]["sektor"]
    out = []
    px = pd.DataFrame({t: kurse[t] for t in D["ticker"] if t in kurse}).sort_index()
    R = px.pct_change(fill_method=None).iloc[-252:]
    for f, (e, name) in FAKTOR_ETF.items():
        s = hist.get(e)
        n, rho = 0, None
        if spy is not None and s is not None and f in D["Z"]:
            b = ladungen(R, spy.pct_change(), s.pct_change())
            x = pd.DataFrame(dict(z=D["Z"][f], b=b)).dropna()
            if len(x) >= 20:
                x["b"] = x["b"] - x["b"].groupby(sek.reindex(x.index)).transform("median")
                n, rho = len(x), float(x["z"].rank().corr(x["b"].rank()))
        out.append(dict(Faktor=f, Vergleich=f"{name} ({e}) minus S&P 500", Titel=n, rho=rho,
                        Urteil="keine Daten" if rho is None else "bestätigt" if rho >= 0.3 else "schwach" if rho >= 0.1 else "nicht bestätigt"))
    return pd.DataFrame(out)
