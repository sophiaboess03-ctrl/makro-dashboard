"""Heatmap der Aktien im Portfolio (Update 36, Wunsch Sophy 03.12.2026).

Treemap nach Sektoren gruppiert:
- **Fläche**: Gewicht im Portfolio (Standard) oder aktives Gewicht gegen die Benchmark (|unser Gewicht − 50 % × S&P-500-Gewicht|),
  im aktiven Modus optional mit den grössten nicht gehaltenen Indextiteln (= unsere grössten Untergewichte).
- **Farbe**: Rendite · Rendite gegen den Sektor-ETF · Beitrag (zur Rendite bzw. zur Mehrrendite durch die Titelauswahl) ·
  Ampel des Titel-Checks. Zeiträume: letzter Handelstag, 5 Tage, 1 Monat, seit Kauf.

Update 40 (Wunsch Sophy 03.12. 20:22): lädt automatisch beim Öffnen des Reiters; Farbe zusätzlich nach Kennzahlen wie in der
Analyse (Sharpe, Sortino, Beta, Volatilität, Rendite p.a., Alpha, Max. Drawdown, VaR, Risikobeitrag ÷ Gewicht – gleiche Formeln
`analyse.kennzahlen`, gegen den S&P 500) und nach Korrelation (zum Rest des Portfolios, zum S&P 500, mit einem gewählten Titel);
Ansichten «Korrelationen» (Sektor-Matrix, alle Titel, Paare, Diversifikation) und «Kennzahlen je Titel».

Grundlage sind dieselben Daten wie beim Titel-Check (`leistung.titel_daten`, unser Tracker + Yahoo-Kurse); einmal geladen,
gelten sie für beide Reiter. Steht das Simulationsportfolio der Dozenten-App zur Verfügung, kommen Gewicht und Marktwert von dort.

Beiträge:
- «seit Kauf» exakt in USD: Gewinn/Verlust der Position bzw. Einstand × (Rendite − Rendite des Sektor-ETFs seit Kauf),
  geteilt durch das Startkapital → Basispunkte des Startkapitals (Summe = Beitrag der Aktien zur Rendite seit Start).
- kürzere Zeiträume als Näherung: Gewicht heute × Rendite im Zeitraum (in Basispunkten).
"""
from __future__ import annotations

import html
import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import leistung as LS
import seitenpdf as SP
from makro import config as C
from makro import ui

ROT, GELB, GRUEN = LS.ROT, LS.GELB, LS.GRUEN
MITTE = "#E6E9EE"            # Farbe für 0 (neutral)
NICHT_GEHALTEN = "#B9C0CA"
SEKTOR_GRAU = "#F1F3F6"
BENCH_AKTIEN = 50.0          # Strategie des Dozenten: 50 % S&P 500 / 50 % Treasuries
TOP_NICHT = 15

MODI = ["Rendite", "Rendite vs. Sektor-ETF", "Beitrag", "Kennzahl", "Korrelation", "Titel-Check (Ampel)"]
BLAU_N, ORANGE_N = "#2B6CB0", "#C05621"     # neutrale Skala (z. B. Beta: tief = blau, hoch = orange)
# Kennzahl: (Spalte, Einheit, Richtung +1 höher = besser / −1 höher = schlechter / 0 neutral, Mitte («median» oder Zahl),
#            Dezimalen, Vorzeichen, Schlüssel in analyse.kennzahlen, Erklärung)
KENNZAHLEN = {
    "Sharpe Ratio": ("k_sharpe", "", 1, "median", 2, True, "sharpe", "Überschussrendite über dem risikolosen Zins je Einheit Schwankung."),
    "Sortino Ratio": ("k_sortino", "", 1, "median", 2, True, "sortino", "Wie Sharpe, aber nur Schwankung nach unten zählt."),
    "Beta (S&P 500)": ("k_beta", "", 0, 1.0, 2, False, "beta", "Empfindlichkeit gegenüber dem S&P 500 (1 = gleich, unter 1 = defensiver)."),
    "Volatilität p.a.": ("k_vola", "%", -1, "median", 1, False, "vola", "Jährliche Schwankung der Tagesrenditen."),
    "Rendite p.a.": ("k_rendite", "%", 1, 0.0, 1, True, "rendite", "Annualisierte Rendite im Zeitraum (Kurs, dividendenbereinigt)."),
    "Alpha p.a. (Jensen)": ("k_alpha", "%", 1, 0.0, 1, True, "alpha", "Rendite über der, die das Beta gegenüber dem S&P 500 erklärt."),
    "Max. Drawdown": ("k_mdd", "%", 1, "median", 1, True, "mdd", "Grösster Rückgang vom Höchststand im Zeitraum."),
    "VaR 95 % (1 Tag)": ("k_var95", "%", -1, "median", 2, False, "var95", "An 1 von 20 Tagen verliert der Titel mindestens so viel."),
    "Risikobeitrag ÷ Gewicht": ("beitrag_q", "×", -1, 1.0, 2, False, None, "Anteil am Portfoliorisiko geteilt durch das Gewicht "
                                "(über 1 = treibt das Risiko überproportional)."),
}
KORR_ARTEN = ["zum Rest des Portfolios", "zum S&P 500", "mit einem Titel"]
MODUS_HILFE = {
    "Rendite": "Kursveränderung der Aktie im gewählten Zeitraum.",
    "Rendite vs. Sektor-ETF": "Rendite der Aktie minus Rendite des SPDR-Sektor-ETFs ihres Sektors – zeigt, ob die Titelauswahl "
                              "innerhalb des Sektors etwas bringt (unabhängig davon, ob der Sektor selbst gut lief).",
    "Beitrag": "Wie viel die Aktie zur Rendite bzw. zur Mehrrendite (Titelauswahl gegen den Sektor-ETF) beigetragen hat, in "
               "Basispunkten (1 bp = 0,01 %). Berücksichtigt das Gewicht: grosse Positionen zählen mehr.",
    "Kennzahl": "Kennzahlen wie in der Analyse (Einzeltitel), aus einem Jahr Tagesrenditen gegen den S&P 500.",
    "Korrelation": "Korrelation der Tagesrenditen (1 Jahr): zum Rest des Portfolios (tief = guter Diversifikationsbeitrag), zum "
                   "S&P 500 oder mit einem gewählten Titel.",
    "Titel-Check (Ampel)": "Ampel des Titel-Checks (rot = umschichten prüfen, gelb = beobachten, grün = unauffällig); "
                           "Begründung im Tooltip.",
}
ZEITRAEUME = {"Letzter Handelstag": "1", "5 Tage": "5", "1 Monat": "20", "Seit Kauf": "kauf"}
BEITRAG = ["zur Rendite", "zur Mehrrendite (Titelauswahl)"]
FLAECHEN = ["Gewicht im Portfolio", "Aktives Gewicht vs. Benchmark"]
AMPEL_FARBE = {"Rot": ROT, "Gelb": GELB, "Grün": GRUEN}
STUFEN = [0.02, 0.05, 0.1, 0.15, 0.2, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 8, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 2000]


# ---------------------------------------------------------------------------
# Rechnen
# ---------------------------------------------------------------------------
def _ok(x) -> bool:
    return x is not None and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))


def spez(modus: str, zeitraum: str, beitrag: str, kennzahl: str | None = None, korr: str | None = None,
         korr_titel: str | None = None) -> dict:
    """Farbgrösse: Beschreibung, Einheit, Richtung (+1/−1/0), Mitte, Dezimalen, Vorzeichen."""
    if modus == "Kennzahl":
        sp, e, r, m, dz, vz, _, txt = KENNZAHLEN.get(kennzahl or "", KENNZAHLEN["Sharpe Ratio"])
        return dict(beschr=f"{kennzahl or 'Sharpe Ratio'} (1 Jahr)", einheit=e, richtung=r, mitte=m, dez=dz, vz=vz, erkl=txt)
    if modus == "Korrelation":
        k = korr or KORR_ARTEN[0]
        b = (f"Korrelation mit {korr_titel}" if k == KORR_ARTEN[2] and korr_titel else f"Korrelation {k}") + " (1 Jahr)"
        return dict(beschr=b, einheit="", richtung=-1, mitte="median", dez=2, vz=False,
                    erkl="Tief = bringt Diversifikation, hoch = bewegt sich wie der Rest.")
    beschr, einheit = spalte_fuer(modus, zeitraum, beitrag)
    return dict(beschr=beschr, einheit=einheit, richtung=1, mitte=0.0, dez=1 if einheit == "bp" else 2, vz=True, erkl="")


def spalte_fuer(modus: str, zeitraum: str, beitrag: str) -> tuple[str, str]:
    """(Beschreibung, Einheit) der Farbgrösse."""
    z = {"1": "letzter Handelstag", "5": "5 Tage", "20": "1 Monat", "kauf": "seit Kauf"}[ZEITRAEUME[zeitraum]]
    if modus == "Rendite":
        return f"Rendite {z}", "%"
    if modus == "Rendite vs. Sektor-ETF":
        return f"Rendite gegen den Sektor-ETF, {z}", "Pp."
    if modus == "Beitrag":
        was = "Beitrag zur Rendite" if beitrag == BEITRAG[0] else "Beitrag zur Mehrrendite durch die Titelauswahl (vs. Sektor-ETF)"
        return f"{was}, {z}" + ("" if ZEITRAEUME[zeitraum] == "kauf" else " (Näherung: Gewicht × Rendite)"), "bp"
    return "Ampel des Titel-Checks", ""


def farbwerte(df: pd.DataFrame, modus: str, zeitraum: str, beitrag: str, kapital: float, kennzahl: str | None = None,
              korr: str | None = None, korr_titel: str | None = None) -> pd.Series:
    """Wert je Zeile (Index wie df) für die Farbe; NaN, wo nicht berechenbar."""
    z = ZEITRAEUME[zeitraum]
    num = lambda c: pd.to_numeric(df[c], errors="coerce") if c in df.columns else pd.Series(np.nan, index=df.index)  # noqa: E731
    if modus == "Kennzahl":
        return num(KENNZAHLEN.get(kennzahl or "", KENNZAHLEN["Sharpe Ratio"])[0])
    if modus == "Korrelation":
        k = korr or KORR_ARTEN[0]
        if k == KORR_ARTEN[0]:
            return num("korr_rest")
        if k == KORR_ARTEN[1]:
            return num("k_korr")
        R = (df.attrs.get("kz") or {}).get("R")
        if R is None or korr_titel not in getattr(R, "columns", []):
            return pd.Series(np.nan, index=df.index)
        c = R.corrwith(R[korr_titel])
        return df["ticker"].astype(str).str.upper().map(lambda t: np.nan if t == korr_titel else c.get(t, np.nan)).astype(float)
    r = num("r_kauf" if z == "kauf" else "r20" if z == "20" else f"r{z}")
    rel = num("rel_kauf" if z == "kauf" else "rel20" if z == "20" else f"rel{z}")
    if modus == "Rendite":
        return r
    if modus == "Rendite vs. Sektor-ETF":
        return rel
    if modus == "Beitrag":
        if z == "kauf":
            basis = num("gv_usd") if beitrag == BEITRAG[0] else num("auswahl_usd")
            return basis / kapital * 1e4 if kapital else pd.Series(np.nan, index=df.index)
        return num("gewicht") * (r if beitrag == BEITRAG[0] else rel)
    return pd.Series(np.nan, index=df.index)


def grenze(werte: pd.Series, einheit: str, mitte: float = 0.0) -> float:
    """Farbskala symmetrisch ± Grenze um die Mitte: 90 %-Quantil der Abstände, auf eine runde Stufe aufgerundet."""
    v = (werte.dropna() - mitte).abs()
    boden = {"bp": 1.0, "%": 0.5, "Pp.": 0.5}.get(einheit, 0.05)
    q = float(v.quantile(0.9)) if len(v) else boden
    q = max(q, boden)
    return next((s for s in STUFEN if s >= q), STUFEN[-1])


def _mischen(a: str, b: str, t: float) -> str:
    ra, rb = SP.rgb(a), SP.rgb(b)
    c = [round(x + (y - x) * t) for x, y in zip(ra, rb)]
    return "#{:02X}{:02X}{:02X}".format(*c)


def farbe(v, g: float, mitte: float = 0.0, richtung: int = 1) -> str:
    """Rot (ungünstig) – Grau (Mitte) – Grün (günstig); Richtung 0 = neutral blau (tief) – grau – orange (hoch).
    Werte jenseits der Grenze in der vollen Farbe."""
    if not _ok(v):
        return NICHT_GEHALTEN
    t = max(-1.0, min(1.0, (float(v) - mitte) / g)) if g else 0.0
    t = math.copysign(abs(t) ** 0.8, t)          # kleine Werte etwas kräftiger, damit sie sichtbar werden
    if richtung == 0:
        return _mischen(MITTE, ORANGE_N if t > 0 else BLAU_N, abs(t))
    t *= richtung
    return _mischen(MITTE, GRUEN if t > 0 else ROT, abs(t))


def text_farbe(f: str) -> str:
    return "#101828" if SP._hell(SP.rgb(f)) else "#FFFFFF"


def fmt(v, einheit: str, dez: int = 2, vz: bool = True) -> str:
    if not _ok(v):
        return "–"
    if einheit == "bp":
        return f"{ui.de(v, 1 if abs(v) < 10 else 0, True)} bp"
    if einheit == "":
        return ui.de(v, dez, vz)
    if einheit == "×":
        return f"{ui.de(v, dez)}×"
    return f"{ui.de(v, dez, vz)} {einheit}"


def _f(info: dict, v) -> str:
    return fmt(v, info["einheit"], info.get("dez", 2), info.get("vz", True))


def offizielle_gewichte(sim: dict | None) -> tuple[dict, dict]:
    """({Ticker: Gewicht in % des Vermögens}, {Ticker: Marktwert USD}) aus dem Simulationsportfolio der Dozenten-App."""
    if not sim or not sim.get("total"):
        return {}, {}
    b = sim["b"]
    a = b[b["klasse"] == "Aktie"]
    total = float(sim["total"])
    w = a.groupby(a["ticker"].astype(str).str.upper())["wert"].sum()
    return {t: float(v) / total * 100 for t, v in w.items()}, {t: float(v) for t, v in w.items()}


def benchmark_gewichte() -> tuple[pd.Series, dict, dict]:
    """(Gewicht je Titel in % des Benchmark-Vermögens = 50 % × S&P-Gewicht, Name, Sektor) – aus der Benchmark-Datei."""
    try:
        import benchmark as BM

        w = BM.gewichte("gueltig") * BENCH_AKTIEN
        name, sektor, _ = BM.infos()
        return w, name, sektor
    except Exception:  # noqa: BLE001
        return pd.Series(dtype=float), {}, {}


def aufbereiten(df: pd.DataFrame, modus: str, zeitraum: str, beitrag: str, flaeche: str, sim: dict | None = None,
                nicht_gehalten: bool = False, kennzahl: str | None = None, korr: str | None = None,
                korr_titel: str | None = None) -> dict:
    """Alles, was Grafik, Tabellen und PDF brauchen."""
    d = df.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper()
    kapital = float(df.attrs.get("kapital") or 0) or float(df.attrs.get("total") or 0)
    quelle = "unser Tracker"
    og, ow = offizielle_gewichte(sim)
    if og:
        nk = lambda t: str(t).upper().replace("-", "").replace(".", "").replace("/", "")  # noqa: E731 – BF-B = BFB = BF.B
        og_n, ow_n = {nk(k): v for k, v in og.items()}, {nk(k): v for k, v in ow.items()}
        schl = d["ticker"].map(nk)
        treffer = schl.isin(list(og_n))
        if treffer.mean() >= 0.8:                     # nur, wenn die Bestände zusammenpassen
            d.loc[treffer, "gewicht"] = schl[treffer].map(og_n)
            d.loc[treffer, "wert"] = schl[treffer].map(ow_n)
            quelle = "Dozenten-App"
    bw, bname, bsek = benchmark_gewichte()
    d["bench"] = d["ticker"].map(lambda t: float(bw.get(t, 0.0)) if len(bw) else np.nan)
    d["aktiv"] = d["gewicht"] - d["bench"]
    d.attrs = dict(df.attrs)
    d["wert_farbe"] = farbwerte(d, modus, zeitraum, beitrag, kapital, kennzahl, korr, korr_titel)
    sp = spez(modus, zeitraum, beitrag, kennzahl, korr, korr_titel)
    beschr, einheit = sp["beschr"], sp["einheit"]
    ampel = modus.startswith("Titel-Check")
    vv = pd.to_numeric(d["wert_farbe"], errors="coerce").dropna()
    mitte = float(vv.median()) if sp["mitte"] == "median" and len(vv) else (sp["mitte"] if sp["mitte"] != "median" else 0.0)
    g = grenze(d["wert_farbe"], einheit, mitte) if not ampel else 1.0
    d["farbe"] = (d["ampel"].map(AMPEL_FARBE).fillna(NICHT_GEHALTEN) if ampel
                  else d["wert_farbe"].map(lambda v: farbe(v, g, mitte, sp["richtung"])))
    if modus == "Korrelation" and korr == KORR_ARTEN[2] and korr_titel:
        d.loc[d["ticker"] == korr_titel, "farbe"] = "#1F2A44"         # gewählter Titel
    d["wert_txt"] = d["ampel"].astype(str) if ampel else d["wert_farbe"].map(lambda v: fmt(v, einheit, sp["dez"], sp["vz"]))
    if modus == "Korrelation" and korr == KORR_ARTEN[2] and korr_titel:
        d.loc[d["ticker"] == korr_titel, "wert_txt"] = "gewählt"
    aktiv_modus = flaeche == FLAECHEN[1]
    d["groesse"] = d["aktiv"].abs() if aktiv_modus else d["gewicht"]
    d["sektor"] = d["sektor"].replace("", "Ohne Sektor").fillna("Ohne Sektor")
    d["art"] = "gehalten"
    extra = pd.DataFrame()
    if aktiv_modus and nicht_gehalten and len(bw):
        fehlt = bw[~bw.index.isin(d["ticker"])].sort_values(ascending=False).head(TOP_NICHT)
        extra = pd.DataFrame({"ticker": fehlt.index, "name": [bname.get(t, t) for t in fehlt.index],
                              "sektor": [bsek.get(t) if bsek.get(t) in C.SEKTOREN else "Ohne Sektor" for t in fehlt.index],
                              "gewicht": 0.0, "bench": fehlt.values, "aktiv": -fehlt.values, "groesse": fehlt.values,
                              "farbe": NICHT_GEHALTEN, "wert_txt": "nicht gehalten", "wert_farbe": np.nan, "art": "nicht gehalten",
                              "ampel": "", "begruendung": "", "vorschlag": ""})
    alle = pd.concat([d, extra], ignore_index=True) if len(extra) else d
    alle = alle[pd.to_numeric(alle["groesse"], errors="coerce").fillna(0) > 0].copy()
    r_ = sp["richtung"]
    if modus in ("Kennzahl", "Korrelation"):
        lab = ("Am günstigsten", "Am ungünstigsten") if r_ else ("Am höchsten", "Am tiefsten")
    else:
        lab = ("Am stärksten", "Am schwächsten")
    return dict(d=d, alle=alle, beschr=beschr, einheit=einheit, grenze=g, ampel=ampel, aktiv_modus=aktiv_modus, quelle=quelle,
                kapital=kapital, modus=modus, zeitraum=zeitraum, mitte=mitte, richtung=r_, dez=sp["dez"], vz=sp["vz"],
                erkl=sp["erkl"], lab_gut=lab[0], lab_schlecht=lab[1], kennzahl=kennzahl, korr=korr, korr_titel=korr_titel)


def sektor_werte(info: dict) -> pd.DataFrame:
    """Farbwert je Sektor: Summe (Beiträge) bzw. gewichteter Durchschnitt (Renditen) der gehaltenen Titel."""
    d = info["d"]
    zeilen = []
    for s, g in d.groupby("sektor"):
        v = pd.to_numeric(g["wert_farbe"], errors="coerce")
        w = pd.to_numeric(g["gewicht"], errors="coerce").fillna(0)
        ok = v.notna() & (w > 0)
        if info["einheit"] == "bp":
            agg = float(v[ok].sum()) if ok.any() else np.nan
        else:
            agg = float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() and w[ok].sum() > 0 else np.nan
        zeilen.append(dict(sektor=s, wert=agg, gewicht=float(w.sum()), n=len(g),
                           aktiv=float(pd.to_numeric(g["aktiv"], errors="coerce").sum()) if g["aktiv"].notna().any() else np.nan,
                           rot=int((g["ampel"] == "Rot").sum()), gelb=int((g["ampel"] == "Gelb").sum())))
    return pd.DataFrame(zeilen)


# ---------------------------------------------------------------------------
# Grafik
# ---------------------------------------------------------------------------
def figur(info: dict, hoehe: int = 640) -> go.Figure:
    a = info["alle"]
    sw = sektor_werte(info).set_index("sektor")
    ids, labels, parents, values, farben, txt, tfarbe, hover = ["root"], ["Aktien"], [""], [0.0], ["#FFFFFF"], [""], ["#101828"], [""]
    for s in sorted(a["sektor"].unique(), key=lambda s_: -a.loc[a["sektor"] == s_, "groesse"].sum()):
        sv = sw["wert"].get(s, np.nan) if s in sw.index else np.nan
        f = SEKTOR_GRAU if info["ampel"] or not _ok(sv) else farbe(sv, info["grenze"], info["mitte"], info["richtung"])
        ids.append(f"S|{s}")
        labels.append(s)
        parents.append("root")
        values.append(0.0)
        farben.append(f)
        tfarbe.append(text_farbe(f))
        teil = [f"Sektor {html.escape(s)}"]
        if s in sw.index:
            z = sw.loc[s]
            teil.append(f"Gewicht {ui.de(z['gewicht'], 2)} % · {int(z['n'])} Titel")
            if _ok(z["aktiv"]):
                teil.append(f"aktiv vs. Benchmark (gehaltene Titel) {ui.de(z['aktiv'], 2, True)} Pp.")
            if info["ampel"]:
                teil.append(f"rot {int(z['rot'])} · gelb {int(z['gelb'])}")
            elif _ok(sv):
                teil.append(("Summe " if info["einheit"] == "bp" else "gewichtet ") + _f(info, sv))
        txt.append("" if info["ampel"] or not _ok(sv) else _f(info, sv))
        hover.append("<br>".join(teil))
    for _, r in a.iterrows():
        nicht = r["art"] != "gehalten"
        lab = str(r["ticker"])
        if info["aktiv_modus"] and _ok(r.get("aktiv")):
            lab += " ▲" if r["aktiv"] > 0 else " ▼"
        ids.append(f"{'N' if nicht else 'T'}|{r['ticker']}")
        labels.append(lab)
        parents.append(f"S|{r['sektor']}")
        values.append(float(r["groesse"]))
        farben.append(r["farbe"])
        tfarbe.append(text_farbe(r["farbe"]))
        txt.append(str(r["wert_txt"]))
        teil = [f"<b>{html.escape(str(r['ticker']))}</b> · {html.escape(str(r.get('name') or ''))}", html.escape(str(r["sektor"]))]
        if nicht:
            teil.append(f"nicht gehalten · Benchmark {ui.de(r['bench'], 3)} % → Untergewicht {ui.de(r['aktiv'], 3, True)} Pp.")
        else:
            teil.append(f"{info['beschr']}: <b>{html.escape(str(r['wert_txt']))}</b>")
            g_ = f"Gewicht {ui.de(r['gewicht'], 3)} %"
            if _ok(r.get("bench")):
                g_ += f" · Benchmark {ui.de(r['bench'], 3)} % · aktiv {ui.de(r['aktiv'], 3, True)} Pp."
            teil.append(g_)
            weitere = [f"{n} {fmt(r.get(c), e)}" for n, c, e in (("heute", "r1", "%"), ("5 T.", "r5", "%"), ("1 Mt.", "r20", "%"),
                                                                 ("seit Kauf", "r_kauf", "%")) if _ok(r.get(c))]
            if weitere:
                teil.append("Rendite: " + " · ".join(weitere))
            if _ok(r.get("gv_usd")):
                teil.append(f"G/V seit Kauf {ui.de(r['gv_usd'], 0, True)} USD")
            kz_ = [f"{n} {fmt(r.get(c), e, dz, vz)}" for n, c, e, dz, vz in (
                ("Sharpe", "k_sharpe", "", 2, True), ("Beta", "k_beta", "", 2, False), ("Vola", "k_vola", "%", 1, False),
                ("Max. DD", "k_mdd", "%", 1, True), ("Korr. Rest", "korr_rest", "", 2, False)) if _ok(r.get(c))]
            if kz_:
                teil.append("1 Jahr: " + " · ".join(kz_))
            if r.get("ampel"):
                teil.append(f"Titel-Check: {r['ampel']} – {html.escape(str(r.get('begruendung') or ''))[:220]}")
        hover.append("<br>".join(teil))
    fig = go.Figure(go.Treemap(
        ids=ids, labels=labels, parents=parents, values=values, branchvalues="remainder", sort=True,
        marker=dict(colors=farben, line=dict(color="#FFFFFF", width=1.2)),
        text=txt, textfont=dict(color=tfarbe), texttemplate="<b>%{label}</b><br>%{text}", textposition="middle center",
        customdata=hover, hovertemplate="%{customdata}<extra></extra>", pathbar=dict(visible=True, thickness=20),
        tiling=dict(pad=2), root=dict(color="#FFFFFF")))
    fig.update_layout(height=hoehe, margin=dict(l=4, r=4, t=26, b=4), uniformtext=dict(minsize=8, mode="hide"))
    return fig


def legende_html(info: dict) -> str:
    if info["ampel"]:
        chips = "".join(f"<span style='display:inline-block;width:12px;height:12px;background:{f};border-radius:2px;margin:0 4px -1px 10px'>"
                        f"</span>{n}" for n, f in AMPEL_FARBE.items())
        return f"<div style='font-size:12px;color:#556070'>Farbe = Ampel des Titel-Checks:{chips}</div>"
    g, m, r_ = info["grenze"], info["mitte"], info["richtung"]
    stops = ", ".join(farbe(v, g, m, r_) for v in np.linspace(m - g, m + g, 11))
    sinn = ("grün = günstig, rot = ungünstig" if r_ == 1 else "grün = tief (günstig), rot = hoch" if r_ == -1
            else "blau = tief, orange = hoch")
    mitte_txt = "0" if info["modus"] in ("Rendite", "Rendite vs. Sektor-ETF", "Beitrag") else (
        f"Median {_f(info, m)}" if KENNZAHLEN.get(info.get("kennzahl") or "", (0, 0, 0, "median"))[3] == "median"
        or info["modus"] == "Korrelation" else _f(info, m))
    return (f"<div style='font-size:12px;color:#556070;display:flex;align-items:center;gap:8px;flex-wrap:wrap'>"
            f"<span>{html.escape(info['beschr'])}:</span><span>{_f(info, m - g)}</span>"
            f"<span style='display:inline-block;width:220px;height:10px;border-radius:5px;background:linear-gradient(90deg,{stops})'></span>"
            f"<span>{_f(info, m + g)}</span><span>· grau = {html.escape(mitte_txt)} · {sinn}</span></div>")


# ---------------------------------------------------------------------------
# Tabellen
# ---------------------------------------------------------------------------
def tabelle(info: dict, d: pd.DataFrame | None = None) -> pd.DataFrame:
    d = info["d"] if d is None else d
    out = pd.DataFrame({
        "Titel": d["ticker"], "Name": d["name"], "Sektor": d["sektor"],
        "Gewicht %": d["gewicht"].map(lambda x: ui.de(x, 3) if _ok(x) else "–"),
        "Aktiv Pp.": d["aktiv"].map(lambda x: ui.de(x, 3, True) if _ok(x) else "–"),
        ("Ampel" if info["ampel"] else info["beschr"]): d["wert_txt"],
        "heute %": d.get("r1", pd.Series(np.nan, index=d.index)).map(lambda x: ui.de(x, 2, True) if _ok(x) else "–"),
        "1 Mt. %": d.get("r20", pd.Series(np.nan, index=d.index)).map(lambda x: ui.de(x, 2, True) if _ok(x) else "–"),
        "seit Kauf %": d.get("r_kauf", pd.Series(np.nan, index=d.index)).map(lambda x: ui.de(x, 2, True) if _ok(x) else "–"),
        "Titel-Check": d["ampel"].fillna(""),
    })
    if info["ampel"]:
        out = out.drop(columns=["Titel-Check"])
        out["Hauptgrund"] = d["begruendung"].map(_erster_grund)
    return out


def top_flop(info: dict, n: int = 8) -> tuple[pd.DataFrame, pd.DataFrame]:
    d = info["d"].copy()
    if info["ampel"]:
        rang = {"Rot": 0, "Gelb": 1, "Grün": 2}
        d["_r"] = d["ampel"].map(rang).fillna(3)
        schwach = d.sort_values(["_r", "punkte", "gewicht"], ascending=[True, False, False]).head(n)
        stark = d[d["ampel"] == "Grün"].sort_values("rel20", ascending=False).head(n)
    else:
        v = pd.to_numeric(d["wert_farbe"], errors="coerce") * (info.get("richtung") or 1)
        d = d.assign(_v=v)[v.notna()]
        stark = d.sort_values("_v", ascending=False).head(n)
        schwach = d.sort_values("_v", ascending=True).head(n)
    return stark, schwach


def _erster_grund(t) -> str:
    g = str(t or "").split(";")[0].strip()
    return g if len(g) <= 58 else g[:57] + "…"


def _kurz(info: dict, d: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame({"Titel": d["ticker"], "Sektor": d["sektor"], "Gewicht %": d["gewicht"].map(lambda x: ui.de(x, 2))})
    if info["ampel"]:
        out["Ampel"] = d["ampel"].astype(str)
        out["Hauptgrund"] = d["begruendung"].map(_erster_grund)
    else:
        out["Wert"] = d["wert_txt"]
    return out


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------
def sammler(info: dict, kpis: list, titel_zusatz: str = "") -> SP.Sammler:
    stand = info["d"].attrs.get("stand")
    unter = (f"{info['beschr']} · Fläche: {'aktives Gewicht vs. Benchmark' if info['aktiv_modus'] else 'Gewicht im Portfolio'}"
             f" · Gewichte: {info['quelle']}" + (f" · Kurse bis {pd.Timestamp(stand):%d.%m.%Y}" if stand is not None else ""))
    R = SP.Sammler(f"Heatmap der Aktien{titel_zusatz}", unter, kurz="Heatmap", quer=True)
    R.kpis(kpis)
    gruppen = []
    a = info["alle"]
    for s, g in a.groupby("sektor"):
        kach = []
        for _, r in g.iterrows():
            lab = str(r["ticker"])
            if info["aktiv_modus"] and _ok(r.get("aktiv")):
                lab += " +" if r["aktiv"] > 0 else " -"
            z2 = "nicht geh." if r["art"] != "gehalten" else ("" if info["ampel"] else str(r["wert_txt"]))
            kach.append((lab, float(r["groesse"]), SP.rgb(r["farbe"]), z2))
        sv = sektor_werte(info).set_index("sektor")["wert"].get(s, np.nan)
        gruppen.append((s + ("" if info["ampel"] or not _ok(sv) else f"  {_f(info, sv)}"), kach))
    R.treemap(gruppen, h=118)
    if info["ampel"]:
        R.text("Farbe = Ampel des Titel-Checks: rot = umschichten prüfen, gelb = beobachten, grün = unauffällig.", klein=True)
    else:
        m_, g_ = info["mitte"], info["grenze"]
        sinn = ("grün = günstig, rot = ungünstig" if info["richtung"] == 1 else "grün = tief, rot = hoch" if info["richtung"] == -1
                else "blau = tief, orange = hoch")
        R.text(f"Farbe: {info['beschr']} – Skala {_f(info, m_ - g_)} bis {_f(info, m_ + g_)}, grau = {_f(info, m_)}, {sinn}. "
               + (info.get("erkl") or "") + " Sektor-Kopfzeile: "
               + ("Summe der Beiträge." if info["einheit"] == "bp" else "gewichteter Durchschnitt der Titel."), klein=True)
    if info["aktiv_modus"]:
        R.text("Fläche = |unser Gewicht − Gewicht in der Benchmark (50 % × S&P-500-Gewicht)|; + = Übergewicht, - = Untergewicht"
               + (", grau = nicht gehaltene Indextitel." if (info["alle"]["art"] != "gehalten").any() else "."), klein=True)
    stark, schwach = top_flop(info, 10)
    R.neue_seite()
    R.h("Stärkste und schwächste Titel")
    a_, b_ = _kurz(info, stark).reset_index(drop=True), _kurz(info, schwach).reset_index(drop=True)
    links = "Grün, relativ am stärksten" if info["ampel"] else info["lab_gut"]
    rechts = "Rot und Gelb zuerst" if info["ampel"] else info["lab_schlecht"]
    n_ = max(len(a_), len(b_))
    a_, b_ = a_.reindex(range(n_)).fillna(""), b_.reindex(range(n_)).fillna("")
    a_.columns = [f"{links}: {c}" if i == 0 else c for i, c in enumerate(a_.columns)]
    b_.columns = [f"{rechts}: {c}" if i == 0 else f"{c} " for i, c in enumerate(b_.columns)]
    R.tabelle(pd.concat([a_, b_], axis=1), breiten=(9, 11, 7, 6, 27) * 2 if info["ampel"] else (14, 16, 10, 14) * 2)
    R.h("Alle Titel")
    d = info["d"].copy()
    if not info["ampel"]:
        d = d.assign(_v=pd.to_numeric(d["wert_farbe"], errors="coerce") * (info.get("richtung") or 1)).sort_values("_v", ascending=False)
    else:
        d = d.sort_values(["punkte", "gewicht"], ascending=[False, False])
    R.tabelle(tabelle(info, d), max_zeilen=200, breiten=(8, 20, 12, 8, 8, 7, 8, 8, 9, 34) if info["ampel"]
              else (8, 22, 12, 9, 9, 16, 8, 8, 9, 9))
    kz = info["d"].attrs.get("kz") or {}
    if kz.get("R") is not None and "k_sharpe" in info["d"].columns:
        R.neue_seite()
        R.h(f"Kennzahlen je Titel ({_zeitraum_txt(kz)})")
        R.text("Gleiche Formeln wie in der Analyse (Einzeltitel): Tagesrenditen, Beta/Alpha/Korrelation gegen den S&P 500, Sharpe "
               "und Sortino gegen den risikolosen Zins (3-Mt.-T-Bill). Korr. zum Rest = Korrelation mit dem übrigen Portfolio.", klein=True)
        t = kennzahlen_tabelle(info["d"], text=True)
        R.tabelle(t, max_zeilen=200, breiten=(8, 12, 8, 8, 8, 8, 8, 7, 7, 7, 7, 8, 7, 7, 8))
        sk = sektor_korrelation(info["d"])
        if sk is not None:
            R.neue_seite()
            R.h("Korrelation zwischen den Sektoren (Ø der Titelpaare)")
            R.tabelle(pd.DataFrame([[i] + [ui.de(v, 2) if _ok(v) else "–" for v in zeile] for i, zeile in zip(sk.index, sk.values)],
                                   columns=["", *[c[:11] for c in sk.columns]]))
            paare = korr_paare(info["d"])
            if paare is not None and len(paare):
                R.h2("Stärkste und schwächste Paare")
                R.tabelle(paare, breiten=(10, 10, 22, 22, 10, 14))
    return R


# ---------------------------------------------------------------------------
# Kennzahlen und Korrelationen (Update 40)
# ---------------------------------------------------------------------------
KZ_SPALTEN = [("Gewicht %", "gewicht", 3, False), ("Risikobeitrag %", "beitrag", 2, False), ("Risikobeitrag ÷ Gewicht", "beitrag_q", 2, False),
              ("Rendite p.a. %", "k_rendite", 1, True), ("Vola p.a. %", "k_vola", 1, False), ("Sharpe", "k_sharpe", 2, True),
              ("Sortino", "k_sortino", 2, True), ("Beta", "k_beta", 2, False), ("Alpha p.a. %", "k_alpha", 1, True),
              ("Max. DD %", "k_mdd", 1, True), ("VaR 95 % (1 T.)", "k_var95", 2, False), ("Korr. S&P 500", "k_korr", 2, False),
              ("Korr. zum Rest", "korr_rest", 2, False)]


def _zeitraum_txt(kz: dict) -> str:
    try:
        return f"{pd.Timestamp(kz['von']):%d.%m.%Y} – {pd.Timestamp(kz['bis']):%d.%m.%Y}, {kz['tage']} Handelstage"
    except Exception:  # noqa: BLE001
        return "1 Jahr"


def kennzahlen_tabelle(d: pd.DataFrame, text: bool = False) -> pd.DataFrame:
    """Kennzahlen je Titel wie in der Analyse (numerisch zum Sortieren bzw. als Text fürs PDF)."""
    d = d.sort_values(["sektor", "gewicht"], ascending=[True, False])
    out = pd.DataFrame({"Titel": d["ticker"].values, "Sektor": d["sektor"].values})
    for name, c, dz, vz in KZ_SPALTEN:
        v = pd.to_numeric(d[c], errors="coerce").values if c in d.columns else np.full(len(d), np.nan)
        out[name] = [ui.de(x, dz, vz) if _ok(x) else "–" for x in v] if text else v
    return out


def _R(d: pd.DataFrame) -> pd.DataFrame | None:
    R = (d.attrs.get("kz") or {}).get("R")
    return R if isinstance(R, pd.DataFrame) and R.shape[1] >= 2 else None


def _sektor_von(d: pd.DataFrame) -> dict:
    return dict(zip(d["ticker"].astype(str).str.upper(), d["sektor"]))


def sektor_korrelation(d: pd.DataFrame) -> pd.DataFrame | None:
    """Ø Korrelation der Titelpaare zwischen (bzw. innerhalb) der Sektoren, gleich gewichtet."""
    R = _R(d)
    if R is None:
        return None
    K = R.corr()
    sv = _sektor_von(d)
    gruppen = {}
    for t in K.columns:
        gruppen.setdefault(sv.get(t) or "Ohne Sektor", []).append(t)
    namen = sorted(gruppen, key=lambda x: (C.SEKTOREN.index(x) if x in C.SEKTOREN else 99, x))
    M = pd.DataFrame(index=namen, columns=namen, dtype=float)
    for a in namen:
        for b in namen:
            blk = K.loc[gruppen[a], gruppen[b]].to_numpy()
            if a == b:
                n = blk.shape[0]
                M.loc[a, b] = float(blk[~np.eye(n, dtype=bool)].mean()) if n > 1 else np.nan
            else:
                M.loc[a, b] = float(blk.mean())
    return M


def korr_paare(d: pd.DataFrame, oben: int = 10, unten: int = 5) -> pd.DataFrame | None:
    R = _R(d)
    if R is None:
        return None
    K = R.corr()
    sv = _sektor_von(d)
    p = K.where(np.triu(np.ones(K.shape, dtype=bool), 1)).stack().dropna().sort_values(ascending=False)
    if not len(p):
        return None
    sel = pd.concat([p.head(oben), p.tail(unten)])
    return pd.DataFrame({"Titel 1": [a for a, _ in sel.index], "Titel 2": [b for _, b in sel.index],
                         "Sektor 1": [sv.get(a, "") for a, _ in sel.index], "Sektor 2": [sv.get(b, "") for _, b in sel.index],
                         "Korrelation": [ui.de(v, 2) for v in sel.values],
                         "": ["stärkste"] * min(oben, len(p)) + ["schwächste"] * (len(sel) - min(oben, len(p)))})


def diversifikation(d: pd.DataFrame) -> dict:
    """Ø Korrelation (alle Paare, innerhalb/zwischen Sektoren) und Diversifikationsquote Σ wᵢσᵢ / σ_Aktienteil."""
    R = _R(d)
    if R is None:
        return {}
    K = R.corr().to_numpy()
    n = K.shape[0]
    oben = K[np.triu_indices(n, 1)]
    sv = _sektor_von(d)
    sek = np.array([sv.get(t, "") for t in R.columns])
    gleich = (sek[:, None] == sek[None, :])[np.triu_indices(n, 1)]
    w = d.set_index(d["ticker"].astype(str).str.upper())["gewicht"].reindex(R.columns).fillna(0).to_numpy(dtype=float)
    w = w / w.sum() if w.sum() > 0 else np.full(n, 1 / n)
    cov = R.cov().to_numpy() * 252
    sig = np.sqrt(np.diag(cov))
    sp = float(np.sqrt(w @ cov @ w))
    return dict(mittel=float(oben.mean()), innen=float(oben[gleich].mean()) if gleich.any() else np.nan,
                zwischen=float(oben[~gleich].mean()) if (~gleich).any() else np.nan,
                dr=float(w @ sig / sp) if sp > 0 else np.nan, vola_aktien=sp * 100, vola_gewichtet=float(w @ sig) * 100,
                doppel=int((oben >= 0.85).sum()))


def _korr_fig(M: pd.DataFrame, text: bool, hoehe: int, linien: list | None = None) -> go.Figure:
    fig = go.Figure(go.Heatmap(z=M.values.astype(float), x=list(M.columns), y=list(M.index), zmin=-1, zmax=1,
                               colorscale=[[0, "#B93A32"], [0.5, "#FFFFFF"], [1, ui.BLAU]],
                               text=[[ui.de(v, 2) if _ok(v) else "" for v in z] for z in M.values.astype(float)],
                               texttemplate="%{text}" if text else None,
                               hovertemplate="%{y} / %{x}: %{text}<extra></extra>", colorbar=dict(thickness=10)))
    fig.update_layout(height=hoehe, margin=dict(l=8, r=8, t=10, b=8))
    fig.update_yaxes(autorange="reversed")
    for pos_ in linien or []:
        fig.add_shape(type="line", x0=pos_, x1=pos_, y0=-0.5, y1=len(M) - 0.5, line=dict(color="#1F2A44", width=1))
        fig.add_shape(type="line", y0=pos_, y1=pos_, x0=-0.5, x1=len(M) - 0.5, line=dict(color="#1F2A44", width=1))
    return fig


def korrelation_ansicht(df: pd.DataFrame, key: str):
    d = df.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper()
    kz = df.attrs.get("kz") or {}
    if _R(d) is None:
        st.info("Für Korrelationen fehlen die Tagesrenditen – unten «Daten neu laden».")
        return
    dv = diversifikation(d)
    ui.kopf_kpis([("Ø Korrelation", ui.de(dv["mittel"], 2), f"alle {len(_R(d).columns)} Titel, je Paar"),
                  ("Innerhalb der Sektoren", ui.de(dv["innen"], 2), f"zwischen Sektoren {ui.de(dv['zwischen'], 2)}"),
                  ("Diversifikationsquote", ui.de(dv["dr"], 2) + "×",
                   f"Σ Gewicht × Vola {ui.de(dv['vola_gewichtet'], 1)} % ÷ Vola Aktienteil {ui.de(dv['vola_aktien'], 1)} %"),
                  ("Paare ≥ 0,85", str(dv["doppel"]), "mögliche Doppelungen")])
    st.caption(f"Tagesrenditen {_zeitraum_txt(kz)}. Diversifikationsquote: um wie viel die Schwankung des Aktienteils tiefer ist als "
               "die gewichtete Schwankung der einzelnen Titel (1× = keine Diversifikation).")
    art = st.segmented_control("Matrix", ["Sektoren (Ø der Titelpaare)", "Alle Titel"], default="Sektoren (Ø der Titelpaare)",
                               key=f"{key}_kmat") or "Sektoren (Ø der Titelpaare)"
    if art.startswith("Sektoren"):
        M = sektor_korrelation(d)
        ui.zeige(_korr_fig(M, True, max(360, 38 * len(M) + 80)))
        st.caption("Diagonale = Ø Korrelation der Titel innerhalb des Sektors, übrige Felder = Ø über alle Paare zweier Sektoren.")
    else:
        R = _R(d)
        sv = _sektor_von(d)
        g = d.set_index("ticker")["gewicht"]
        ordnung = sorted(R.columns, key=lambda t: (C.SEKTOREN.index(sv.get(t)) if sv.get(t) in C.SEKTOREN else 99, -float(g.get(t, 0))))
        M = R[ordnung].corr()
        grenzen, vor = [], None
        for i, t in enumerate(ordnung):
            if vor is not None and sv.get(t) != vor:
                grenzen.append(i - 0.5)
            vor = sv.get(t)
        ui.zeige(_korr_fig(M, False, max(500, min(1400, 11 * len(M) + 120)), grenzen))
        st.caption("Nach Sektoren sortiert (Linien = Sektorgrenzen), innerhalb nach Gewicht. Werte beim Darüberfahren.")
    p = korr_paare(d)
    if p is not None:
        st.markdown("##### Stärkste und schwächste Paare")
        st.dataframe(p, hide_index=True, width="stretch")
    sel = st.selectbox("Korrelation eines Titels mit allen anderen", sorted(_R(d).columns), key=f"{key}_kt",
                       help="Tipp: In der Heatmap unter «Farbe → Korrelation → mit einem Titel» als Farbe anzeigen.")
    if sel:
        R = _R(d)
        c = R.corrwith(R[sel]).drop(sel).sort_values(ascending=False)
        sv = _sektor_von(d)
        t = pd.DataFrame({"Titel": c.index, "Sektor": [sv.get(x, "") for x in c.index], "Korrelation": c.values})
        c1, c2 = st.columns(2)
        c1.markdown(f"**Am stärksten mit {sel}**")
        c1.dataframe(t.head(8), hide_index=True, width="stretch", column_config={"Korrelation": st.column_config.NumberColumn(format="%.2f")})
        c2.markdown(f"**Am schwächsten mit {sel}**")
        c2.dataframe(t.tail(8).iloc[::-1], hide_index=True, width="stretch",
                     column_config={"Korrelation": st.column_config.NumberColumn(format="%.2f")})


def kennzahlen_ansicht(df: pd.DataFrame, key: str):
    kz = df.attrs.get("kz") or {}
    if "k_sharpe" not in df.columns:
        st.info("Kennzahlen fehlen – unten «Daten neu laden».")
        return
    ka, ks, kp = kz.get("k_aktien") or {}, kz.get("k_spx") or {}, kz.get("k_port") or {}
    ui.kopf_kpis([("Sharpe Aktienteil", ui.de(ka.get("sharpe"), 2) if _ok(ka.get("sharpe")) else "–",
                   f"Portfolio {ui.de(kp.get('sharpe'), 2) if _ok(kp.get('sharpe')) else '–'} · S&P 500 {ui.de(ks.get('sharpe'), 2) if _ok(ks.get('sharpe')) else '–'}"),
                  ("Beta Aktienteil", ui.de(ka.get("beta"), 2) if _ok(ka.get("beta")) else "–",
                   f"Portfolio {ui.de(kp.get('beta'), 2) if _ok(kp.get('beta')) else '–'}"),
                  ("Vola Aktienteil", f"{ui.de(ka.get('vola'), 1)} %" if _ok(ka.get("vola")) else "–",
                   f"Portfolio {ui.de(kp.get('vola'), 1)} % · S&P 500 {ui.de(ks.get('vola'), 1)} %" if _ok(kp.get("vola")) else ""),
                  ("Max. Drawdown Aktienteil", f"{ui.de(ka.get('mdd'), 1)} %" if _ok(ka.get("mdd")) else "–",
                   f"S&P 500 {ui.de(ks.get('mdd'), 1)} %" if _ok(ks.get("mdd")) else "")])
    st.caption(f"Tagesrenditen {_zeitraum_txt(kz)} mit den heutigen Gewichten – gleiche Formeln wie in der Analyse (Einzeltitel): "
               "Beta, Alpha und Korrelation gegen den S&P 500, Sharpe und Sortino gegen den risikolosen Zins (3-Mt.-T-Bill), "
               "Risikobeitrag = Anteil am Risiko des ganzen Portfolios (Euler). Portfolio = Aktien + Treasuries (Treasury-ETF der "
               "Benchmark) + Cash. Spaltenkopf anklicken zum Sortieren.")
    t = kennzahlen_tabelle(df)
    cfg = {n: st.column_config.NumberColumn(format=f"%.{dz}f") for n, _, dz, _ in KZ_SPALTEN}
    st.dataframe(t, hide_index=True, width="stretch", height=min(38 + 35 * len(t), 700), column_config=cfg)
    st.download_button("Als CSV", kennzahlen_tabelle(df, text=True).to_csv(index=False, sep=";").encode("utf-8-sig"),
                       f"Kennzahlen_je_Titel_{pd.Timestamp.today():%Y-%m-%d}.csv", "text/csv", icon=":material/download:",
                       key=f"{key}_kzcsv")


# ---------------------------------------------------------------------------
# Anzeige
# ---------------------------------------------------------------------------
def _daten(ctx, fred, lade_kurse, tc_key: str) -> pd.DataFrame | None:
    ss = st.session_state
    h = LS._bestand_hash(ctx)
    df = ss.get(f"{tc_key}_df") if ss.get(f"{tc_key}_hash") == h else None
    if df is not None and ("r1" not in df.columns or "k_sharpe" not in df.columns):   # Daten von vor Update 40 → neu laden
        df = None
    return df


def _laden(ctx, fred, lade_kurse, tc_key: str) -> pd.DataFrame | None:
    ss = st.session_state
    h = LS._bestand_hash(ctx)
    bt = None
    for k_ in ("lst_bt", "simperf_bt"):
        if ss.get(k_ + "_hash") == h and ss.get(k_):
            bt = ss[k_]
    hist = (bt or {}).get("hist")
    with st.spinner("Lade ein Jahr Kursgeschichte aller Titel und rechne die Kennzahlen … (beim ersten Mal etwa 30 Sekunden)"):
        df = LS.titel_daten(ctx, fred if fred is not None else ctx.fred, lade_kurse, hist=hist,
                            beitrag=((bt or {}).get("erg_1") or {}).get("beitrag"))
    ss[f"{tc_key}_df"], ss[f"{tc_key}_hash"] = df, h
    return df


def bereich(ctx, fred, lade_kurse, key: str = "hm", tc_key: str = "tc", sim: dict | None = None, auto: bool = True):
    """Reiter «Heatmap». tc_key = Schlüssel des Titel-Checks derselben Seite (gemeinsame Daten). Lädt automatisch (auto=False:
    nur auf Knopfdruck – wenn alle Reiter bei jedem Seitenaufruf gerechnet werden, ältere Streamlit-Versionen)."""
    ss = st.session_state
    if lade_kurse is None:
        st.info("Die Heatmap ist hier nicht verfügbar.")
        return
    df = _daten(ctx, fred, lade_kurse, tc_key)
    if df is None and not auto and not ss.get(f"{key}_neu"):
        if st.button("Heatmap laden", type="primary", icon=":material/grid_view:", key=f"{key}_los"):
            ss[f"{key}_neu"] = True
            st.rerun()
        return
    if df is None or ss.pop(f"{key}_neu", False):
        try:
            df = _laden(ctx, fred, lade_kurse, tc_key)
        except Exception as e:  # noqa: BLE001
            st.error(f"Heatmap nicht möglich: {e}")
            if st.button("Nochmals versuchen", key=f"{key}_nochmal", icon=":material/refresh:"):
                st.rerun()
            return
    if not len(df):
        st.info("Keine Aktien im Bestand.")
        return

    ansicht = st.segmented_control("Ansicht", ["Heatmap", "Korrelationen", "Kennzahlen je Titel"], default="Heatmap",
                                   key=f"{key}_ansicht") or "Heatmap"
    if ansicht == "Korrelationen":
        korrelation_ansicht(df, key)
    elif ansicht == "Kennzahlen je Titel":
        kennzahlen_ansicht(df, key)
    else:
        _heatmap(ctx, df, key, sim)
    stand = df.attrs.get("stand")
    c1, c2 = st.columns([1, 4])
    if c1.button("Daten neu laden", key=f"{key}_reload", icon=":material/refresh:",
                 help="Kurse und Kennzahlen neu laden (gilt auch für den Titel-Check)."):
        ss[f"{key}_neu"] = True
        st.rerun()
    c2.caption(f"Kurse bis {pd.Timestamp(stand):%d.%m.%Y}" if stand is not None else "")


def _heatmap(ctx, df: pd.DataFrame, key: str, sim: dict | None):
    ss = st.session_state
    st.markdown("Alle Aktien auf einen Blick, nach Sektoren gruppiert. **Fläche** = Gewicht (oder aktives Gewicht gegen die "
                "Benchmark), **Farbe** = Rendite, relative Stärke, Beitrag, eine Kennzahl wie in der Analyse, Korrelation oder "
                "die Ampel des Titel-Checks. Details beim Darüberfahren; Klick auf einen Sektor zoomt hinein.")
    c1, c3 = st.columns([3.6, 1.6])
    modus = c1.segmented_control("Farbe", MODI, default=MODI[0], key=f"{key}_modus",
                                 help="\n\n".join(f"**{k}:** {v}" for k, v in MODUS_HILFE.items())) or MODI[0]
    flaeche = c3.segmented_control("Fläche", FLAECHEN, default=FLAECHEN[0], key=f"{key}_flaeche",
                                   help="Aktives Gewicht = unser Gewicht − Gewicht in der Benchmark (50 % × S&P-500-Gewicht). "
                                        "▲ Übergewicht, ▼ Untergewicht.") or FLAECHEN[0]
    ampel = modus.startswith("Titel-Check")
    zeitraum, beitrag, kennzahl, korr, korr_titel, nicht = "Letzter Handelstag", BEITRAG[0], None, None, None, False
    c4, c5, c6 = st.columns([2.2, 2.0, 2.2])
    if modus in ("Rendite", "Rendite vs. Sektor-ETF", "Beitrag"):
        zeitraum = c4.segmented_control("Zeitraum", list(ZEITRAEUME), default="Letzter Handelstag", key=f"{key}_zeit") or "Letzter Handelstag"
    if modus == "Beitrag":
        beitrag = c5.radio("Beitrag", BEITRAG, horizontal=True, key=f"{key}_beitrag",
                           help="Zur Rendite: Gewinn/Verlust der Position. Zur Mehrrendite: nur der Teil, der über den "
                                "Sektor-ETF hinausgeht – das ist der Beitrag der Titelauswahl (wie in der Brinson-Zerlegung "
                                "auf der Seite «Benchmark-Vergleich»).")
    if modus == "Kennzahl":
        kennzahl = c4.selectbox("Kennzahl", list(KENNZAHLEN), key=f"{key}_kz",
                                help="\n\n".join(f"**{k}:** {v[7]}" for k, v in KENNZAHLEN.items()))
    if modus == "Korrelation":
        korr = c4.selectbox("Korrelation", KORR_ARTEN, key=f"{key}_korr")
        if korr == KORR_ARTEN[2]:
            R = (df.attrs.get("kz") or {}).get("R")
            wahl = sorted(R.columns) if R is not None else []
            gross = df.sort_values("gewicht", ascending=False)["ticker"].astype(str).str.upper()
            vor = next((t for t in gross if t in wahl), wahl[0] if wahl else None)
            korr_titel = c5.selectbox("Titel", wahl, index=wahl.index(vor) if vor in wahl else 0, key=f"{key}_korrtitel") if wahl else None
    if flaeche == FLAECHEN[1]:
        nicht = c6.checkbox(f"Grösste nicht gehaltene Indextitel zeigen (Top {TOP_NICHT}, grau)", value=True, key=f"{key}_nicht",
                            help="Auch Titel, die wir nicht halten, sind eine Wette: ihr ganzes Benchmark-Gewicht ist unser "
                                 "Untergewicht.")
    info = aufbereiten(df, modus, zeitraum, beitrag, flaeche, sim, nicht, kennzahl, korr, korr_titel)
    d = info["d"]

    # Kopf
    v = pd.to_numeric(d["wert_farbe"], errors="coerce")
    kz = df.attrs.get("kz") or {}
    if ampel:
        n = d["ampel"].value_counts().to_dict()
        kpis = [("Rot", str(n.get("Rot", 0)), f"Gewicht {ui.de(d.loc[d['ampel'] == 'Rot', 'gewicht'].sum(), 2)} %"),
                ("Gelb", str(n.get("Gelb", 0)), f"Gewicht {ui.de(d.loc[d['ampel'] == 'Gelb', 'gewicht'].sum(), 2)} %"),
                ("Grün", str(n.get("Grün", 0)), f"Gewicht {ui.de(d.loc[d['ampel'] == 'Grün', 'gewicht'].sum(), 2)} %"),
                ("Titel", str(len(d)), f"Aktien {ui.de(d['gewicht'].sum(), 2)} % des Vermögens")]
    else:
        e = info["einheit"]
        w = pd.to_numeric(d["gewicht"], errors="coerce").fillna(0)
        ok = v.notna()
        vr = v * (info["richtung"] or 1)
        best = d.loc[vr.idxmax()] if ok.any() else None
        worst = d.loc[vr.idxmin()] if ok.any() else None
        if e == "bp":
            ges = float(v[ok].sum())
            mitte = ("Summe aller Titel", _f(info, ges), f"= {ui.de(ges / 100, 2, True)} % des {'Startkapitals' if info['zeitraum'] == 'Seit Kauf' else 'Vermögens'}")
        else:
            ges = float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() and w[ok].sum() else np.nan
            mitte = ("Gewichteter Durchschnitt", _f(info, ges), "der Titel")
        if modus == "Kennzahl":
            schl = KENNZAHLEN[kennzahl][6]
            ka, ks = kz.get("k_aktien") or {}, kz.get("k_spx") or {}
            kpis = [mitte, ("Aktienteil als Portfolio", _f(info, ka.get(schl)) if schl else "–",
                            f"S&P 500 {_f(info, ks.get(schl))}" if schl else "Summe = 100 % Risiko"),
                    (info["lab_gut"], str(best["ticker"]) if best is not None else "–", best["wert_txt"] if best is not None else ""),
                    (info["lab_schlecht"], str(worst["ticker"]) if worst is not None else "–", worst["wert_txt"] if worst is not None else "")]
        elif modus == "Korrelation":
            dv = diversifikation(d)
            kpis = [mitte, ("Ø Korrelation aller Paare", ui.de(dv.get("mittel"), 2) if dv else "–",
                            f"Diversifikationsquote {ui.de(dv.get('dr'), 2)}×" if dv else ""),
                    (info["lab_gut"], str(best["ticker"]) if best is not None else "–", best["wert_txt"] if best is not None else ""),
                    (info["lab_schlecht"], str(worst["ticker"]) if worst is not None else "–", worst["wert_txt"] if worst is not None else "")]
        else:
            kpis = [("Im Plus / im Minus", f"{int((v > 0).sum())} / {int((v < 0).sum())}", f"von {len(d)} Titeln"), mitte,
                    ("Bester", str(best["ticker"]) if best is not None else "–", best["wert_txt"] if best is not None else ""),
                    ("Schwächster", str(worst["ticker"]) if worst is not None else "–", worst["wert_txt"] if worst is not None else "")]
    ui.kopf_kpis([(a, html.escape(str(b)), html.escape(str(c))) for a, b, c in kpis])

    ui.zeige(figur(info))
    st.markdown(legende_html(info), unsafe_allow_html=True)
    stand = df.attrs.get("stand")
    st.caption(f"Gewichte: {info['quelle']} · Kurse: Yahoo Finance" + (f" bis {pd.Timestamp(stand):%d.%m.%Y}" if stand is not None else "")
               + " (dividendenbereinigt) · «Seit Kauf» ab dem ersten Kauf des Titels · Sektor-ETFs: SPDR. "
               + ("Beiträge «seit Kauf» exakt in USD geteilt durch das Startkapital; kürzere Zeiträume als Näherung Gewicht × Rendite. "
                  if modus == "Beitrag" else "")
               + (f"{info['erkl']} Tagesrenditen {_zeitraum_txt(kz)}, Formeln wie in der Analyse. " if modus in ("Kennzahl", "Korrelation") else ""))

    # Stärkste / schwächste
    stark, schwach = top_flop(info, 8)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("##### " + ("Grün, relativ am stärksten (1 Mt.)" if ampel else info["lab_gut"]))
        st.dataframe(_kurz(info, stark), hide_index=True, width="stretch")
    with c2:
        st.markdown("##### " + ("Rot und Gelb zuerst" if ampel else info["lab_schlecht"]))
        st.dataframe(_kurz(info, schwach), hide_index=True, width="stretch")
    with st.expander(f"Alle {len(d)} Titel als Tabelle"):
        t = tabelle(info)
        st.dataframe(t, hide_index=True, width="stretch", height=min(38 + 35 * len(t), 600))
        st.download_button("Als CSV", t.to_csv(index=False, sep=";").encode("utf-8-sig"),
                           f"Heatmap_{pd.Timestamp.today():%Y-%m-%d}.csv", "text/csv", icon=":material/download:", key=f"{key}_csv")

    # PDF
    c1, c2, _ = st.columns([1, 1, 3])
    if c1.button("Heatmap als PDF", icon=":material/picture_as_pdf:", key=f"{key}_pdf",
                 help="A4 quer: Heatmap mit der aktuellen Einstellung, stärkste/schwächste Titel, alle Titel, Kennzahlen je "
                      "Titel und Korrelation zwischen den Sektoren."):
        try:
            ss[f"{key}_pdfdata"] = sammler(info, kpis).pdf()
            ss[f"{key}_pdfname"] = f"Heatmap_{modus.split(' ')[0]}_{pd.Timestamp.today():%Y-%m-%d}.pdf"
        except Exception as e:  # noqa: BLE001
            st.error(f"PDF konnte nicht erstellt werden: {e}")
    if ss.get(f"{key}_pdfdata"):
        c2.download_button("PDF herunterladen", ss[f"{key}_pdfdata"], ss.get(f"{key}_pdfname") or "Heatmap.pdf", "application/pdf",
                           icon=":material/download:", key=f"{key}_pdfdl")
