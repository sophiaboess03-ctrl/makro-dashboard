"""Heatmap der Aktien im Portfolio (Update 36, Wunsch Sophy 03.12.2026).

Treemap nach Sektoren gruppiert:
- **Fläche**: Gewicht im Portfolio (Standard) oder aktives Gewicht gegen die Benchmark (|unser Gewicht − 50 % × S&P-500-Gewicht|),
  im aktiven Modus optional mit den grössten nicht gehaltenen Indextiteln (= unsere grössten Untergewichte).
- **Farbe**: Rendite · Rendite gegen den Sektor-ETF · Beitrag (zur Rendite bzw. zur Mehrrendite durch die Titelauswahl) ·
  Ampel des Titel-Checks. Zeiträume: letzter Handelstag, 5 Tage, 1 Monat, seit Kauf.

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

MODI = ["Rendite", "Rendite vs. Sektor-ETF", "Beitrag", "Titel-Check (Ampel)"]
MODUS_HILFE = {
    "Rendite": "Kursveränderung der Aktie im gewählten Zeitraum.",
    "Rendite vs. Sektor-ETF": "Rendite der Aktie minus Rendite des SPDR-Sektor-ETFs ihres Sektors – zeigt, ob die Titelauswahl "
                              "innerhalb des Sektors etwas bringt (unabhängig davon, ob der Sektor selbst gut lief).",
    "Beitrag": "Wie viel die Aktie zur Rendite bzw. zur Mehrrendite (Titelauswahl gegen den Sektor-ETF) beigetragen hat, in "
               "Basispunkten (1 bp = 0,01 %). Berücksichtigt das Gewicht: grosse Positionen zählen mehr.",
    "Titel-Check (Ampel)": "Ampel des Titel-Checks (rot = umschichten prüfen, gelb = beobachten, grün = unauffällig); "
                           "Begründung im Tooltip.",
}
ZEITRAEUME = {"Letzter Handelstag": "1", "5 Tage": "5", "1 Monat": "20", "Seit Kauf": "kauf"}
BEITRAG = ["zur Rendite", "zur Mehrrendite (Titelauswahl)"]
FLAECHEN = ["Gewicht im Portfolio", "Aktives Gewicht vs. Benchmark"]
AMPEL_FARBE = {"Rot": ROT, "Gelb": GELB, "Grün": GRUEN}
STUFEN = [0.1, 0.2, 0.25, 0.5, 1, 1.5, 2, 3, 4, 5, 8, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 2000]


# ---------------------------------------------------------------------------
# Rechnen
# ---------------------------------------------------------------------------
def _ok(x) -> bool:
    return x is not None and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))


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


def farbwerte(df: pd.DataFrame, modus: str, zeitraum: str, beitrag: str, kapital: float) -> pd.Series:
    """Wert je Zeile (Index wie df) für die Farbe; NaN, wo nicht berechenbar."""
    z = ZEITRAEUME[zeitraum]
    num = lambda c: pd.to_numeric(df[c], errors="coerce") if c in df.columns else pd.Series(np.nan, index=df.index)  # noqa: E731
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


def grenze(werte: pd.Series, einheit: str) -> float:
    """Farbskala symmetrisch ± Grenze: 90 %-Quantil der Beträge, auf eine runde Stufe aufgerundet."""
    v = werte.dropna().abs()
    boden = 1.0 if einheit == "bp" else 0.5
    q = float(v.quantile(0.9)) if len(v) else boden
    q = max(q, boden)
    return next((s for s in STUFEN if s >= q), STUFEN[-1])


def _mischen(a: str, b: str, t: float) -> str:
    ra, rb = SP.rgb(a), SP.rgb(b)
    c = [round(x + (y - x) * t) for x, y in zip(ra, rb)]
    return "#{:02X}{:02X}{:02X}".format(*c)


def farbe(v, g: float) -> str:
    """Rot (−g) – Grau (0) – Grün (+g); Werte darüber hinaus in der vollen Farbe."""
    if not _ok(v):
        return NICHT_GEHALTEN
    t = max(-1.0, min(1.0, float(v) / g)) if g else 0.0
    t = math.copysign(abs(t) ** 0.8, t)          # kleine Werte etwas kräftiger, damit sie sichtbar werden
    return _mischen(MITTE, GRUEN if t > 0 else ROT, abs(t))


def text_farbe(f: str) -> str:
    return "#101828" if SP._hell(SP.rgb(f)) else "#FFFFFF"


def fmt(v, einheit: str) -> str:
    if not _ok(v):
        return "–"
    if einheit == "bp":
        return f"{ui.de(v, 1 if abs(v) < 10 else 0, True)} bp"
    return f"{ui.de(v, 2, True)} {einheit}"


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
                nicht_gehalten: bool = False) -> dict:
    """Alles, was Grafik, Tabellen und PDF brauchen."""
    d = df.copy()
    d["ticker"] = d["ticker"].astype(str).str.upper()
    kapital = float(df.attrs.get("kapital") or 0) or float(df.attrs.get("total") or 0)
    quelle = "unser Tracker"
    og, ow = offizielle_gewichte(sim)
    if og:
        treffer = d["ticker"].isin(list(og))
        if treffer.mean() >= 0.8:                     # nur, wenn die Bestände zusammenpassen
            d.loc[treffer, "gewicht"] = d.loc[treffer, "ticker"].map(og)
            d.loc[treffer, "wert"] = d.loc[treffer, "ticker"].map(ow)
            quelle = "Dozenten-App"
    bw, bname, bsek = benchmark_gewichte()
    d["bench"] = d["ticker"].map(lambda t: float(bw.get(t, 0.0)) if len(bw) else np.nan)
    d["aktiv"] = d["gewicht"] - d["bench"]
    d["wert_farbe"] = farbwerte(d, modus, zeitraum, beitrag, kapital)
    beschr, einheit = spalte_fuer(modus, zeitraum, beitrag)
    ampel = modus.startswith("Titel-Check")
    g = grenze(d["wert_farbe"], einheit) if not ampel else 1.0
    d["farbe"] = d["ampel"].map(AMPEL_FARBE).fillna(NICHT_GEHALTEN) if ampel else d["wert_farbe"].map(lambda v: farbe(v, g))
    d["wert_txt"] = d["ampel"].astype(str) if ampel else d["wert_farbe"].map(lambda v: fmt(v, einheit))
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
    return dict(d=d, alle=alle, beschr=beschr, einheit=einheit, grenze=g, ampel=ampel, aktiv_modus=aktiv_modus, quelle=quelle,
                kapital=kapital, modus=modus, zeitraum=zeitraum)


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
        f = SEKTOR_GRAU if info["ampel"] or not _ok(sv) else farbe(sv, info["grenze"])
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
                teil.append(("Summe " if info["einheit"] == "bp" else "gewichtet ") + fmt(sv, info["einheit"]))
        txt.append("" if info["ampel"] or not _ok(sv) else fmt(sv, info["einheit"]))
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
    g, e = info["grenze"], info["einheit"]
    stops = ", ".join(farbe(v, g) for v in np.linspace(-g, g, 11))
    return (f"<div style='font-size:12px;color:#556070;display:flex;align-items:center;gap:8px;flex-wrap:wrap'>"
            f"<span>{html.escape(info['beschr'])}:</span><span>{fmt(-g, e)}</span>"
            f"<span style='display:inline-block;width:220px;height:10px;border-radius:5px;background:linear-gradient(90deg,{stops})'></span>"
            f"<span>{fmt(g, e)}</span><span>· 0 = grau · Werte jenseits der Grenze in voller Farbe</span></div>")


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
        v = pd.to_numeric(d["wert_farbe"], errors="coerce")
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
        gruppen.append((s + ("" if info["ampel"] or not _ok(sv) else f"  {fmt(sv, info['einheit'])}"), kach))
    R.treemap(gruppen, h=118)
    if info["ampel"]:
        R.text("Farbe = Ampel des Titel-Checks: rot = umschichten prüfen, gelb = beobachten, grün = unauffällig.", klein=True)
    else:
        R.text(f"Farbe: {info['beschr']} – rot bis {fmt(-info['grenze'], info['einheit'])}, grau = 0, grün ab "
               f"{fmt(info['grenze'], info['einheit'])}. Sektor-Kopfzeile: " +
               ("Summe der Beiträge." if info["einheit"] == "bp" else "gewichteter Durchschnitt der Titel."), klein=True)
    if info["aktiv_modus"]:
        R.text("Fläche = |unser Gewicht − Gewicht in der Benchmark (50 % × S&P-500-Gewicht)|; + = Übergewicht, - = Untergewicht"
               + (", grau = nicht gehaltene Indextitel." if (info["alle"]["art"] != "gehalten").any() else "."), klein=True)
    stark, schwach = top_flop(info, 10)
    R.neue_seite()
    R.h("Stärkste und schwächste Titel")
    a_, b_ = _kurz(info, stark).reset_index(drop=True), _kurz(info, schwach).reset_index(drop=True)
    links = "Grün, relativ am stärksten" if info["ampel"] else "Am stärksten"
    rechts = "Rot und Gelb zuerst" if info["ampel"] else "Am schwächsten"
    n_ = max(len(a_), len(b_))
    a_, b_ = a_.reindex(range(n_)).fillna(""), b_.reindex(range(n_)).fillna("")
    a_.columns = [f"{links}: {c}" if i == 0 else c for i, c in enumerate(a_.columns)]
    b_.columns = [f"{rechts}: {c}" if i == 0 else f"{c} " for i, c in enumerate(b_.columns)]
    R.tabelle(pd.concat([a_, b_], axis=1), breiten=(9, 11, 7, 6, 27) * 2 if info["ampel"] else (14, 16, 10, 14) * 2)
    R.h("Alle Titel")
    d = info["d"].copy()
    if not info["ampel"]:
        d = d.assign(_v=pd.to_numeric(d["wert_farbe"], errors="coerce")).sort_values("_v", ascending=False)
    else:
        d = d.sort_values(["punkte", "gewicht"], ascending=[False, False])
    R.tabelle(tabelle(info, d), max_zeilen=200, breiten=(8, 20, 12, 8, 8, 7, 8, 8, 9, 34) if info["ampel"]
              else (8, 22, 12, 9, 9, 16, 8, 8, 9, 9))
    return R


# ---------------------------------------------------------------------------
# Anzeige
# ---------------------------------------------------------------------------
def _daten(ctx, fred, lade_kurse, tc_key: str) -> pd.DataFrame | None:
    ss = st.session_state
    h = LS._bestand_hash(ctx)
    df = ss.get(f"{tc_key}_df") if ss.get(f"{tc_key}_hash") == h else None
    if df is not None and "r1" not in df.columns:       # Titel-Check von vor Update 36 → neu laden
        df = None
    return df


def bereich(ctx, fred, lade_kurse, key: str = "hm", tc_key: str = "tc", sim: dict | None = None):
    """Reiter «Heatmap». tc_key = Schlüssel des Titel-Checks derselben Seite (gemeinsame Daten)."""
    ss = st.session_state
    st.markdown("Alle Aktien auf einen Blick, nach Sektoren gruppiert. **Fläche** = Gewicht (oder aktives Gewicht gegen die "
                "Benchmark), **Farbe** = Rendite, relative Stärke zum Sektor, Beitrag oder Ampel des Titel-Checks. "
                "Details beim Darüberfahren; Klick auf einen Sektor zoomt hinein.")
    if lade_kurse is None:
        st.info("Die Heatmap ist hier nicht verfügbar.")
        return
    df = _daten(ctx, fred, lade_kurse, tc_key)
    if df is None:
        c1, c2 = st.columns([1, 3])
        los = c1.button("Heatmap laden", type="primary", icon=":material/grid_view:", key=f"{key}_los",
                        help="Lädt ein Jahr Kursgeschichte aller Titel und der Sektor-ETFs (etwa 30 Sekunden). Die Daten gelten "
                             "danach auch für den Reiter «Titel-Check».")
        c2.caption("Die Heatmap nutzt dieselben Daten wie der Titel-Check – ist dieser schon gerechnet, erscheint sie sofort.")
        if not los:
            return
        try:
            bt = None
            h = LS._bestand_hash(ctx)
            for k_ in ("lst_bt", "simperf_bt"):
                if ss.get(k_ + "_hash") == h and ss.get(k_):
                    bt = ss[k_]
            with st.spinner("Lade Kurse und prüfe alle Titel …"):
                df = LS.titel_daten(ctx, fred if fred is not None else ctx.fred, lade_kurse, hist=(bt or {}).get("hist"),
                                    beitrag=((bt or {}).get("erg_1") or {}).get("beitrag"))
            ss[f"{tc_key}_df"], ss[f"{tc_key}_hash"] = df, h
        except Exception as e:  # noqa: BLE001
            st.error(f"Heatmap nicht möglich: {e}")
            return
    if not len(df):
        st.info("Keine Aktien im Bestand.")
        return

    c1, c2, c3 = st.columns([2.2, 1.8, 1.6])
    modus = c1.segmented_control("Farbe", MODI, default=MODI[0], key=f"{key}_modus",
                                 help="\n\n".join(f"**{k}:** {v}" for k, v in MODUS_HILFE.items())) or MODI[0]
    ampel = modus.startswith("Titel-Check")
    zeitraum = c2.segmented_control("Zeitraum", list(ZEITRAEUME), default="Letzter Handelstag", key=f"{key}_zeit",
                                    disabled=ampel) or "Letzter Handelstag"
    flaeche = c3.segmented_control("Fläche", FLAECHEN, default=FLAECHEN[0], key=f"{key}_flaeche",
                                   help="Aktives Gewicht = unser Gewicht − Gewicht in der Benchmark (50 % × S&P-500-Gewicht). "
                                        "▲ Übergewicht, ▼ Untergewicht.") or FLAECHEN[0]
    beitrag = BEITRAG[0]
    nicht = False
    if modus == "Beitrag" or flaeche == FLAECHEN[1]:
        c4, c5 = st.columns([2.2, 3.4])
        if modus == "Beitrag":
            beitrag = c4.radio("Beitrag", BEITRAG, horizontal=True, key=f"{key}_beitrag",
                               help="Zur Rendite: Gewinn/Verlust der Position. Zur Mehrrendite: nur der Teil, der über den "
                                    "Sektor-ETF hinausgeht – das ist der Beitrag der Titelauswahl (wie in der Brinson-Zerlegung "
                                    "auf der Seite «Benchmark-Vergleich»).")
        if flaeche == FLAECHEN[1]:
            nicht = c5.checkbox(f"Grösste nicht gehaltene Indextitel zeigen (Top {TOP_NICHT}, grau)", value=True, key=f"{key}_nicht",
                                help="Auch Titel, die wir nicht halten, sind eine Wette: ihr ganzes Benchmark-Gewicht ist unser "
                                     "Untergewicht.")
    info = aufbereiten(df, modus, zeitraum, beitrag, flaeche, sim, nicht)
    d = info["d"]

    # Kopf
    v = pd.to_numeric(d["wert_farbe"], errors="coerce")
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
        if e == "bp":
            ges = float(v[ok].sum())
            mitte = ("Summe aller Titel", fmt(ges, e), f"= {ui.de(ges / 100, 2, True)} % des {'Startkapitals' if info['zeitraum'] == 'Seit Kauf' else 'Vermögens'}")
        else:
            ges = float((v[ok] * w[ok]).sum() / w[ok].sum()) if ok.any() and w[ok].sum() else np.nan
            mitte = ("Gewichteter Durchschnitt", fmt(ges, e), "Aktienteil")
        best = d.loc[v.idxmax()] if ok.any() else None
        worst = d.loc[v.idxmin()] if ok.any() else None
        kpis = [("Im Plus / im Minus", f"{int((v > 0).sum())} / {int((v < 0).sum())}", f"von {len(d)} Titeln"), mitte,
                ("Bester", str(best["ticker"]) if best is not None else "–", best["wert_txt"] if best is not None else ""),
                ("Schwächster", str(worst["ticker"]) if worst is not None else "–", worst["wert_txt"] if worst is not None else "")]
    ui.kopf_kpis([(a, html.escape(b), html.escape(c)) for a, b, c in kpis])

    ui.zeige(figur(info))
    st.markdown(legende_html(info), unsafe_allow_html=True)
    stand = df.attrs.get("stand")
    st.caption(f"Gewichte: {info['quelle']} · Kurse: Yahoo Finance" + (f" bis {pd.Timestamp(stand):%d.%m.%Y}" if stand is not None else "")
               + " (dividendenbereinigt) · «Seit Kauf» ab dem ersten Kauf des Titels · Sektor-ETFs: SPDR. "
               + ("Beiträge «seit Kauf» exakt in USD geteilt durch das Startkapital; kürzere Zeiträume als Näherung Gewicht × Rendite. "
                  if modus == "Beitrag" else "")
               + "Die Daten gelten bis zum nächsten «Neu prüfen» im Titel-Check.")

    # Stärkste / schwächste
    stark, schwach = top_flop(info, 8)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("##### " + ("Grün, relativ am stärksten (1 Mt.)" if ampel else "Am stärksten"))
        st.dataframe(_kurz(info, stark), hide_index=True, width="stretch")
    with c2:
        st.markdown("##### " + ("Rot und Gelb zuerst" if ampel else "Am schwächsten"))
        st.dataframe(_kurz(info, schwach), hide_index=True, width="stretch")
    with st.expander(f"Alle {len(d)} Titel als Tabelle"):
        t = tabelle(info)
        st.dataframe(t, hide_index=True, width="stretch", height=min(38 + 35 * len(t), 600))
        st.download_button("Als CSV", t.to_csv(index=False, sep=";").encode("utf-8-sig"),
                           f"Heatmap_{pd.Timestamp.today():%Y-%m-%d}.csv", "text/csv", icon=":material/download:", key=f"{key}_csv")

    # PDF
    c1, c2, _ = st.columns([1, 1, 3])
    if c1.button("Heatmap als PDF", icon=":material/picture_as_pdf:", key=f"{key}_pdf",
                 help="A4 quer: Heatmap mit der aktuellen Einstellung, stärkste/schwächste Titel und alle Titel als Tabelle."):
        try:
            ss[f"{key}_pdfdata"] = sammler(info, kpis).pdf()
            ss[f"{key}_pdfname"] = f"Heatmap_{modus.split(' ')[0]}_{pd.Timestamp.today():%Y-%m-%d}.pdf"
        except Exception as e:  # noqa: BLE001
            st.error(f"PDF konnte nicht erstellt werden: {e}")
    if ss.get(f"{key}_pdfdata"):
        c2.download_button("PDF herunterladen", ss[f"{key}_pdfdata"], ss.get(f"{key}_pdfname") or "Heatmap.pdf", "application/pdf",
                           icon=":material/download:", key=f"{key}_pdfdl")
