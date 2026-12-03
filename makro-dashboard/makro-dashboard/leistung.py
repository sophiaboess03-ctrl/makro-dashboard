"""Performance gegen die historische Erwartung, laufende Kennzahlen und Titel-Check (Update 32).

- `performance_bereich`: realisierte Performance seit Start (unser Tracker = mit den Kursen der Dozenten-App, sobald die
  Transaktionsliste importiert ist) gegen das, was ein Backtest der heutigen Positionen mit historischen Daten (1 und 3 Jahre)
  erwarten lässt; Erwartungskorridor (± 1 / 2 σ); Kennzahlen laufend (Tag für Tag seit Start).
- `titel_check`: jede Aktie im Bestand nach festen Regeln geprüft (relative Stärke zum Sektor-ETF, Trend, Risiko, Doppelungen,
  Kleinstpositionen, Analysten, Bilanz) → Ampel rot/gelb/grün mit Begründung und Vorschlag fürs Umschichten am Monatsende.
"""
from __future__ import annotations

import hashlib
import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import analyse as A
import portfolio as P
from makro import config as C
from makro import ui

ROT, GELB, GRUEN = "#B93A32", "#B7791F", "#2F855A"
MIN_TAGE_LAUFEND = 3


# ---------------------------------------------------------------------------
# Daten
# ---------------------------------------------------------------------------
def _realisiert(ctx, fred: dict, lade_kurse) -> dict | None:
    tab = ctx.tabellen
    kapital, _ = P._einstellungen(tab.get("einstellungen"))
    tx = P.transaktionen(tab.get("transaktionen"))
    if not len(tx):
        return None
    aktien = tuple(sorted(set(tx.loc[tx["klasse"] == "Aktie", "ticker"].str.upper())))
    kurse = lade_kurse(aktien + ("^GSPC",))[0] if aktien else {}
    d = P.performance_daten(tx, kurse, fred, kapital, ctx.alloc["neutral"])
    if d is None:
        return None
    hist, _, _ = A.lade_historie((A.RF_TICKER,), 1)
    d["rf"] = A.rf_reihe(hist, d["r_p"].index)
    d["tx"], d["kurse"], d["kapital"] = tx, kurse, kapital
    return d


def _bestand_hash(ctx) -> str:
    tx = P.transaktionen(ctx.tabellen.get("transaktionen"))
    roh = "|".join(f"{t}:{m}:{k}" for t, m, k in zip(tx["ticker"], tx["menge"], tx["kurs"])) if len(tx) else ""
    return hashlib.sha1(f"{pd.Timestamp.today():%Y-%m-%d}|{roh}".encode()).hexdigest()[:12]


def backtest(ctx, fred: dict, lade_kurse, jahre: int = 3) -> dict | None:
    """Heutige Positionen (unser Tracker) mit historischen Kursen: Kennzahlen über `jahre` und über das letzte Jahr."""
    import ki_portfolio as KP

    q = KP._portfolio_laden(ctx, KP.BESTAND, fred, lade_kurse)
    if q is None:
        return None
    ticker = sorted({str(t).strip().upper().replace(".", "-") for t in q["aktien"]["Ticker"] if str(t).strip()})
    pos0 = A.zusammenstellen(q["aktien"].iloc[0:0], q["treas"], 0, 0, False, {})[0]
    proxies = sorted({A.PROXY[str(b)][0] for b in pos0["band"] if str(b) in A.PROXY})
    etfs = sorted(set(C.SEKTOR_ETF.values()))
    hist, fehlt, zeit = A.lade_historie(tuple(sorted(set(ticker + proxies + etfs + [A.SPX, A.NEUTRAL_PROXY, A.RF_TICKER]))), jahre)
    if A.SPX not in hist:
        raise RuntimeError("Kursdaten von Yahoo Finance sind gerade nicht erreichbar – bitte später nochmals versuchen.")
    letzte = {t: float(s.iloc[-1]) for t, s in hist.items()}
    pos, cash, total, _ = A.zusammenstellen(q["aktien"], q["treas"], q["cash"], q["kapital"], q["rest"], letzte)
    if total <= 0 or not len(pos):
        return None
    sektor_von = {}
    for t in pos.loc[pos["klasse"] == "Aktie", "ticker"]:
        try:
            sektor_von[t] = P.ticker_info(t).get("sektor") or "Unbekannt"
        except Exception:  # noqa: BLE001
            sektor_von[t] = "Unbekannt"
    neutral = ctx.alloc["neutral"]
    erg_n = A.rechne(pos, cash, total, hist, neutral, None, sektor_von)
    ende = max(s.index[-1] for s in hist.values())
    hist1 = {t: s[s.index >= ende - pd.Timedelta(days=366)] for t, s in hist.items()}
    erg_1 = A.rechne(pos, cash, total, hist1, neutral)
    return dict(pos=pos, cash=cash, total=total, hist=hist, fehlt=fehlt, zeit=zeit, erg_n=erg_n, erg_1=erg_1, jahre=jahre,
                sektor_von=sektor_von)


def _laufend(d: dict) -> pd.DataFrame:
    """Kennzahlen Tag für Tag (wachsendes Fenster seit Start) – «vorläufig», solange wenige Tage vorliegen."""
    r_p, r_b, r_s, rf = d["r_p"], d["r_b"], d["r_s"], d["rf"].reindex(d["r_p"].index).fillna(A.RF_ERSATZ / A.TAGE)
    zeilen = []
    for i in range(1, len(r_p) + 1):
        p, b, s, f = r_p.iloc[:i], r_b.iloc[:i], r_s.iloc[:i], rf.iloc[:i]
        w = (1 + p).cumprod()
        z = dict(datum=p.index[-1], tage=i, rendite=float(w.iloc[-1] - 1) * 100,
                 bench=float((1 + b).prod() - 1) * 100, sp=float((1 + s).prod() - 1) * 100,
                 mdd=float((w / w.cummax() - 1).min()) * 100)
        if i >= MIN_TAGE_LAUFEND:
            sd = p.std(ddof=1)
            ex = p - f
            akt = p - b
            z.update(vola=float(sd * math.sqrt(A.TAGE)) * 100 if sd > 0 else np.nan,
                     sharpe=float(ex.mean() / ex.std(ddof=1) * math.sqrt(A.TAGE)) if ex.std(ddof=1) > 0 else np.nan,
                     beta=float(np.cov(p, s)[0, 1] / s.var()) if s.var() > 0 else np.nan,
                     te=float(akt.std(ddof=1) * math.sqrt(A.TAGE)) * 100 if akt.std(ddof=1) > 0 else np.nan)
            z["ir"] = float(akt.mean() * A.TAGE / (z["te"] / 100)) if z.get("te") and z["te"] > 0 else np.nan
        zeilen.append(z)
    return pd.DataFrame(zeilen).set_index("datum")


# ---------------------------------------------------------------------------
# Anzeige: Performance gegen historische Erwartung
# ---------------------------------------------------------------------------
def _f(x, d=2, vz=False, e=" %"):
    return "–" if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))) else f"{ui.de(x, d, vz)}{e}"


def performance_bereich(ctx, fred: dict, lade_kurse, key: str = "lst"):
    st.markdown("Realisierte Performance seit Start (unser Tracker – mit den Kursen der Dozenten-App, sobald die Transaktionsliste "
                "importiert ist) gegen die **Erwartung aus historischen Daten**: dieselben Positionen mit den Kursen der letzten "
                "1 bzw. 3 Jahre gerechnet. Die Kennzahlen werden laufend, Tag für Tag, nachgeführt.")
    d = _realisiert(ctx, fred, lade_kurse)
    if d is None:
        st.info("Noch keine realisierte Performance: Transaktionen fehlen oder Yahoo Finance liefert gerade keine Kurse.")
        return
    lf = _laufend(d)
    jetzt = lf.iloc[-1]
    ss = st.session_state
    h = _bestand_hash(ctx)
    bt = ss.get(f"{key}_bt") if ss.get(f"{key}_bt_hash") == h else None
    c1, c2 = st.columns([3, 1])
    c1.caption(f"{int(jetzt['tage'])} Handelstage seit Start · Kennzahlen ab {MIN_TAGE_LAUFEND} Tagen, sehr unsicher unter 20 Tagen, "
               "aussagekräftig ab etwa 2–3 Monaten.")
    if c2.button("Historischen Vergleich rechnen" if bt is None else "Neu rechnen", key=f"{key}_bt_los", icon=":material/history:",
                 help="Lädt die Kursgeschichte aller Titel (3 Jahre) – dauert etwa 30–60 Sekunden."):
        try:
            with st.spinner("Rechne die heutigen Positionen mit 1 und 3 Jahren Kursgeschichte …"):
                bt = backtest(ctx, fred, lade_kurse, 3)
            ss[f"{key}_bt"], ss[f"{key}_bt_hash"] = bt, h
        except Exception as e:  # noqa: BLE001
            st.error(f"Historischer Vergleich nicht möglich: {e}")
            bt = None

    k3 = ((bt or {}).get("erg_n") or {}).get("k", {}).get("Vorauswahl", {}) if bt else {}
    k1 = ((bt or {}).get("erg_1") or {}).get("k", {}).get("Vorauswahl", {}) if bt else {}
    kb3 = ((bt or {}).get("erg_n") or {}).get("k", {}).get(A.BENCH, {}) if bt else {}

    # Kopf
    ui.kopf_kpis([
        ("Rendite seit Start", _f(jetzt["rendite"], 2, True), f"Benchmark {_f(jetzt['bench'], 2, True)} · S&P 500 {_f(jetzt['sp'], 2, True)}"),
        ("Mehrrendite vs. Benchmark", _f(jetzt["rendite"] - jetzt["bench"], 2, True, " Pp."),
         f"IPS-Ziel {ui.de(ctx.ips.get('rendite_rel'), 1, True)} Pp. p.a."),
        ("Volatilität p.a. (laufend)", _f(jetzt.get("vola"), 1), f"historisch erwartet {_f(k3.get('vola'), 1)}" if k3 else "Erwartung: «Historischen Vergleich rechnen»"),
        ("Sharpe Ratio (laufend)", _f(jetzt.get("sharpe"), 2, e=""), f"historisch {_f(k3.get('sharpe'), 2, e='')}" if k3 else "vorläufig"),
    ])

    # Vergleichstabelle
    st.markdown("##### Realisiert gegen historische Erwartung")
    zeilen = [
        ("Rendite p.a.", k3.get("rendite"), k1.get("rendite"), None, "%", "Realisiert: Rendite seit Start (nicht annualisiert – nach wenigen Tagen nicht vergleichbar)."),
        ("Rendite seit Start", None, None, jetzt["rendite"], "%", ""),
        ("Volatilität p.a.", k3.get("vola"), k1.get("vola"), jetzt.get("vola"), "%", "Schwankung; liegt die realisierte weit über der Erwartung, ist das Portfolio riskanter als gedacht."),
        ("Sharpe Ratio", k3.get("sharpe"), k1.get("sharpe"), jetzt.get("sharpe"), "", "Rendite über dem risikolosen Zins je Einheit Risiko."),
        ("Beta zum S&P 500", k3.get("beta"), k1.get("beta"), jetzt.get("beta"), "", "Marktempfindlichkeit."),
        ("Tracking Error vs. Benchmark", k3.get("te_bench") or k3.get("te"), k1.get("te_bench") or k1.get("te"), jetzt.get("te"), "%",
         f"IPS höchstens {ui.de(ctx.ips.get('te_max'), 1)} %."),
        ("Information Ratio", k3.get("ir_bench") or k3.get("ir"), k1.get("ir_bench") or k1.get("ir"), jetzt.get("ir"), "", "Mehrrendite je Einheit Tracking Error."),
        ("Max. Drawdown", k3.get("mdd"), k1.get("mdd"), jetzt["mdd"], "%", "Grösster Rückgang vom Höchststand."),
    ]

    def einordnung(name, hist_, real):
        if hist_ is None or real is None or (isinstance(real, float) and math.isnan(real)) or (isinstance(hist_, float) and math.isnan(hist_)):
            return ""
        if int(jetzt["tage"]) < 10:
            return "zu wenige Tage"
        if name == "Volatilität p.a.":
            q = real / hist_ if hist_ else None
            return "höher als erwartet" if q and q > 1.3 else "tiefer als erwartet" if q and q < 0.7 else "im Rahmen"
        if name == "Tracking Error vs. Benchmark":
            return "über IPS-Grenze" if real > (ctx.ips.get("te_max") or 99) else ("höher als erwartet" if real > hist_ * 1.3 else "im Rahmen")
        if name == "Beta zum S&P 500":
            return "abweichend" if abs(real - hist_) > 0.25 else "im Rahmen"
        if name == "Max. Drawdown":
            return "tiefer als je im Backtest" if real < hist_ else "im Rahmen"
        return ""
    df = pd.DataFrame([{"Kennzahl": n, f"Historisch {bt['jahre'] if bt else 3} J.": _f(a, 2, e=e) if bt else "–",
                        "Historisch 1 J.": _f(b, 2, e=e) if bt else "–", "Realisiert seit Start": _f(r, 2, n in ("Rendite seit Start",), e=e),
                        "Einordnung": einordnung(n, a, r), "Erklärung": x} for n, a, b, r, e, x in zeilen])
    st.dataframe(df.style.map(lambda v: f"color:{ROT};font-weight:600" if v in ("höher als erwartet", "über IPS-Grenze", "tiefer als je im Backtest", "abweichend")
                              else f"color:{GRUEN}" if v == "im Rahmen" else "", subset=["Einordnung"]),
                 hide_index=True, width="stretch", column_config={"Erklärung": st.column_config.TextColumn(width="large")})
    if bt is None:
        st.caption("Die Spalten «Historisch» erscheinen nach «Historischen Vergleich rechnen» (heutige Positionen mit den Kursen der "
                   "letzten 3 Jahre bzw. des letzten Jahres; Treasuries über Laufzeit-ETFs).")
    elif bt.get("fehlt"):
        st.caption("Ohne Kursgeschichte (im Backtest nicht enthalten): " + ", ".join(sorted(bt["fehlt"]))[:400])

    # Erwartungskorridor
    st.markdown("##### Erwartungskorridor: liegt die Entwicklung im historisch Üblichen?")
    t = np.arange(0, len(lf) + 1)
    fig = go.Figure()
    x = [d["r_p"].index[0] - pd.offsets.BDay(1)] + list(lf.index)
    if k3:
        mu, sig = (k3.get("rendite") or 0) / 100, (k3.get("vola") or 0) / 100
        erw = (1 + mu) ** (t / A.TAGE) - 1
        for z_, alpha in ((2, 0.10), (1, 0.18)):
            hi = (erw + z_ * sig * np.sqrt(t / A.TAGE)) * 100
            lo = (erw - z_ * sig * np.sqrt(t / A.TAGE)) * 100
            fig.add_trace(go.Scatter(x=x + x[::-1], y=list(hi) + list(lo[::-1]), fill="toself", fillcolor=f"rgba(20,50,92,{alpha})",
                                     line=dict(width=0), name=f"Erwartung ± {z_} σ", hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=x, y=erw * 100, name="Erwartung (Mittel)", line=dict(color="#7A9CC6", dash="dot")))
    fig.add_trace(go.Scatter(x=x, y=[0.0] + list(lf["bench"]), name="Benchmark 50/50", line=dict(color=ROT, width=1.6)))
    fig.add_trace(go.Scatter(x=x, y=[0.0] + list(lf["rendite"]), name="Unser Portfolio", line=dict(color="#14325C", width=2.6)))
    fig.update_layout(height=340, margin=dict(l=8, r=8, t=10, b=8), yaxis_title="Rendite seit Start in %", hovermode="x unified",
                      legend=dict(orientation="h", y=-0.18))
    ui.zeige(fig)
    if k3:
        sig_t = (k3.get("vola") or 0) * math.sqrt(len(lf) / A.TAGE)
        z = (jetzt["rendite"] - ((1 + (k3.get("rendite") or 0) / 100) ** (len(lf) / A.TAGE) - 1) * 100) / sig_t if sig_t else 0
        st.caption(f"Nach {len(lf)} Tagen liegt das Portfolio {ui.de(z, 1, True)} Standardabweichungen von der historischen Erwartung "
                   f"entfernt – {'im üblichen Bereich' if abs(z) <= 1 else 'ungewöhnlich, aber noch plausibel' if abs(z) <= 2 else 'ausserhalb des historisch Üblichen'}.")

    # Laufende Kennzahlen
    st.markdown("##### Kennzahlen laufend (seit Start, Tag für Tag)")
    wahl = st.segmented_control("Kennzahl", ["Volatilität", "Sharpe Ratio", "Beta", "Tracking Error", "Information Ratio", "Drawdown"],
                                default="Volatilität", key=f"{key}_lf_wahl") or "Volatilität"
    spalte, ref_k, einheit = {"Volatilität": ("vola", "vola", "%"), "Sharpe Ratio": ("sharpe", "sharpe", ""), "Beta": ("beta", "beta", ""),
                              "Tracking Error": ("te", "te_bench", "%"), "Information Ratio": ("ir", "ir_bench", ""),
                              "Drawdown": ("mdd", "mdd", "%")}[wahl]
    fig = go.Figure(go.Scatter(x=lf.index, y=lf[spalte] if spalte in lf else None, mode="lines+markers", name="realisiert",
                               line=dict(color="#14325C", width=2.2)))
    if k3 and k3.get(ref_k) is not None:
        fig.add_hline(y=k3[ref_k], line=dict(color="#7A9CC6", dash="dot"), annotation_text=f"historisch {bt['jahre']} J.")
    if k1 and k1.get(ref_k) is not None:
        fig.add_hline(y=k1[ref_k], line=dict(color=GELB, dash="dash"), annotation_text="historisch 1 J.", annotation_position="bottom right")
    if wahl == "Tracking Error" and ctx.ips.get("te_max"):
        fig.add_hline(y=ctx.ips["te_max"], line=dict(color=ROT, width=1), annotation_text="IPS-Grenze")
    fig.update_layout(height=280, margin=dict(l=8, r=8, t=10, b=8), yaxis_title=einheit or None, showlegend=False)
    ui.zeige(fig)
    with st.expander("Tabelle: Kennzahlen je Tag"):
        t_ = lf.copy()
        t_.index = [f"{i:%d.%m.%Y}" for i in t_.index]
        st.dataframe(t_.rename(columns={"tage": "Tage", "rendite": "Rendite %", "bench": "Benchmark %", "sp": "S&P 500 %", "mdd": "Drawdown %",
                                        "vola": "Vola % p.a.", "sharpe": "Sharpe", "beta": "Beta", "te": "TE %", "ir": "IR"}).round(3),
                     width="stretch")


# ---------------------------------------------------------------------------
# Titel-Check
# ---------------------------------------------------------------------------
def _r(s: pd.Series | None, tage: int) -> float | None:
    if s is None or len(s) <= tage:
        return None
    return float(s.iloc[-1] / s.iloc[-1 - tage] - 1) * 100


def _seit(s: pd.Series | None, datum) -> float | None:
    if s is None or not len(s) or datum is None:
        return None
    a = s[s.index <= pd.Timestamp(datum)]
    base = float(a.iloc[-1]) if len(a) else float(s.iloc[0])
    return float(s.iloc[-1] / base - 1) * 100


def titel_regeln(z: dict) -> tuple[int, list[str], str]:
    """Punkte, Begründungen, Vorschlag für einen Titel (z = Kennzahlen). 2 Punkte = schwerer Befund, 1 Punkt = leichter."""
    p, gr = 0, []

    def add(punkte, text):
        nonlocal p
        p += punkte
        gr.append(text)
    rel20, relk = z.get("rel20"), z.get("rel_kauf")
    if rel20 is not None and rel20 < -8:
        add(2, f"1 Monat {ui.de(rel20, 1, True)} Pp. schlechter als der Sektor-ETF {z['etf']}")
    elif rel20 is not None and rel20 < -4:
        add(1, f"1 Monat {ui.de(rel20, 1, True)} Pp. hinter dem Sektor-ETF {z['etf']}")
    if relk is not None and z.get("tage_kauf", 0) >= 5:
        if relk < -8:
            add(2, f"seit Kauf {ui.de(relk, 1, True)} Pp. hinter dem Sektor")
        elif relk < -4:
            add(1, f"seit Kauf {ui.de(relk, 1, True)} Pp. hinter dem Sektor")
    if z.get("unter200") and z.get("ma50_unter_200"):
        add(2, "Abwärtstrend: Kurs unter der 200-Tage-Linie und 50- unter 200-Tage-Linie")
    elif z.get("unter200"):
        add(1, "Kurs unter der 200-Tage-Linie")
    if z.get("beitrag_q") is not None and z["beitrag_q"] > 2 and (z.get("gewicht") or 0) >= 0.3:
        add(1, f"trägt {ui.de(z['beitrag_q'], 1)}× so viel Risiko wie Gewicht")
    if z.get("vola") is not None and z["vola"] > 55:
        add(1, f"sehr volatil ({ui.de(z['vola'], 0)} % p.a.)")
    if z.get("doppel"):
        add(1, f"verhält sich fast wie {z['doppel'][0]} (Korrelation {ui.de(z['doppel'][1], 2)}) – Doppelung")
    if z.get("gewicht") is not None and z["gewicht"] < 0.1:
        add(1, f"Kleinstposition ({ui.de(z['gewicht'], 2)} % des Vermögens) – wirkt kaum")
    k = str(z.get("konsens") or "")
    if k in ("sell", "strong_sell", "underperform"):
        add(2, f"Analysten-Konsens «{z.get('konsens_de') or k}»")
    if (z.get("down") or 0) >= 2:
        add(1, f"{z['down']} Herabstufungen in 30 Tagen")
    if z.get("ueber_ziel") is not None and z["ueber_ziel"] > 0:
        add(1, f"Kurs {ui.de(z['ueber_ziel'], 1)} % über dem mittleren Kursziel")
    if z.get("rev30") is not None:
        if z["rev30"] < -5:
            add(2, f"Gewinnschätzungen in 30 Tagen {ui.de(z['rev30'], 1, True)} % gesenkt")
        elif z["rev30"] < -2:
            add(1, f"Gewinnschätzungen in 30 Tagen {ui.de(z['rev30'], 1, True)} % gesenkt")
    if z.get("f_score") is not None and z["f_score"] <= 3:
        add(2 if z["f_score"] <= 2 else 1, f"schwache Bilanzqualität (Piotroski F-Score {z['f_score']})")
    if z.get("nd_ebitda") is not None and z["nd_ebitda"] > 4:
        add(1, f"hohe Verschuldung (Nettoverschuldung / EBITDA {ui.de(z['nd_ebitda'], 1)})")
    if p >= 3:
        v = "Verkaufen bzw. deutlich abbauen prüfen" + (f" – Ersatz im Sektor: {z['ersatz']}" if z.get("ersatz") else "")
    elif p >= 1:
        v = "Beobachten; bei der Umschichtung am Monatsende zuerst hier ansetzen"
        if z.get("gewicht") is not None and z["gewicht"] < 0.1 and p == 1:
            v = "Aufstocken auf ein wirksames Gewicht oder verkaufen und im Sektor bündeln"
    else:
        v = "Halten"
    return p, gr, v


def titel_daten(ctx, fred: dict, lade_kurse, hist: dict | None = None, beitrag: pd.Series | None = None) -> pd.DataFrame:
    """Kennzahlen und Befunde je Aktie im Bestand (unser Tracker)."""
    tab = ctx.tabellen
    kapital, _ = P._einstellungen(tab.get("einstellungen"))
    tx = P.transaktionen(tab.get("transaktionen"))
    if not len(tx):
        return pd.DataFrame()
    pos, cash_delta, _ = P.positionen(tx)
    aktien = [p for p in pos.values() if p["klasse"] == "Aktie" and p["menge"] > 0]
    if not aktien:
        return pd.DataFrame()
    ticker = sorted({p["ticker"].upper() for p in aktien})
    etfs = sorted(set(C.SEKTOR_ETF.values()))
    if hist is None or not all(t in hist for t in ticker[:5]):
        hist, _, _ = A.lade_historie(tuple(sorted(set(ticker + etfs + [A.SPX, A.RF_TICKER, A.NEUTRAL_PROXY]))), 1)
    if A.SPX not in hist:
        raise RuntimeError("Kursdaten von Yahoo Finance sind gerade nicht erreichbar – bitte später nochmals versuchen.")
    heute = pd.Timestamp.today().normalize()
    kurse = {t: s for t, s in hist.items()}
    b = P.bewerte(pos, kurse, fred, heute)
    total = float(b["wert"].sum()) + kapital + cash_delta
    erste = tx[tx["art"] == "Kauf"].groupby(tx["ticker"].str.upper())["datum"].min().to_dict()
    # Risikobeiträge und Korrelationen der Aktien (1 Jahr)
    gew = {r["ticker"].upper(): float(r["wert"]) / total for _, r in b[b["klasse"] == "Aktie"].iterrows() if r["wert"] > 0}
    R, _ = A.renditen(hist, sorted(t for t in gew if t in hist))
    if beitrag is None or not len(beitrag):
        beitrag = A.risikobeitraege(R, gew) if len(R) else pd.Series(dtype=float)
    korr = R.corr() if len(R.columns) > 1 else pd.DataFrame()
    # Update 40: Kennzahlen je Titel wie in der Analyse (analyse.kennzahlen gegen den S&P 500, risikoloser Zins wie dort) und
    # Korrelation zum Rest des Portfolios (Treasuries über den Treasury-ETF der Benchmark, Cash verzinst wie in der Simulation)
    kz, kz_info = {}, {}
    try:
        w_tr = float(b.loc[b["klasse"] == "Treasury", "wert"].sum()) / total if total else 0.0
        mit = sorted(t for t in gew if t in hist) + [A.SPX] + ([A.NEUTRAL_PROXY] if A.NEUTRAL_PROXY in hist and w_tr > 0 else [])
        Rk, _ = A.renditen(hist, sorted(set(mit)))
        if len(Rk) >= 20 and A.SPX in Rk.columns:
            rf = A.rf_reihe(hist, Rk.index)
            g_all = {t: w_ for t, w_ in gew.items() if t in Rk.columns}
            if A.NEUTRAL_PROXY in Rk.columns:
                g_all[A.NEUTRAL_PROXY] = g_all.get(A.NEUTRAL_PROXY, 0.0) + w_tr
            c_ = max(0.0, 1 - sum(g_all.values()))
            r_p = A.portfolio_reihe(Rk, rf, g_all, c_)
            for t in gew:
                if t not in Rk.columns:
                    continue
                ke = A.kennzahlen(Rk[t], rf, Rk[A.SPX])
                rest = r_p - Rk[t] * gew[t]
                kz[t] = dict(k_rendite=ke.get("rendite"), k_vola=ke.get("vola"), k_sharpe=ke.get("sharpe"), k_sortino=ke.get("sortino"),
                             k_beta=ke.get("beta"), k_alpha=ke.get("alpha"), k_mdd=ke.get("mdd"), k_var95=ke.get("var95"),
                             k_korr=ke.get("korr"), korr_rest=float(np.corrcoef(Rk[t], rest)[0, 1]) if rest.std() > 0 else None)
            kz_info = dict(R=Rk[[t for t in gew if t in Rk.columns]], von=Rk.index[0], bis=Rk.index[-1], tage=len(Rk),
                           k_port=A.kennzahlen(r_p, rf, Rk[A.SPX]),
                           k_aktien=A.kennzahlen(A.portfolio_reihe(Rk, rf, {t: w_ / sum(gew.values()) for t, w_ in gew.items()
                                                                            if t in Rk.columns}, 0.0), rf, Rk[A.SPX]),
                           k_spx=A.kennzahlen(Rk[A.SPX], rf, Rk[A.SPX]))
    except Exception:  # noqa: BLE001 – Kennzahlen sind Zusatz, der Titel-Check läuft auch ohne
        kz, kz_info = {}, {}
    try:
        import newsdaten as N
        import sektor_news_seite as SNS

        U = SNS.lade("unternehmen.json")[0] or {}
    except Exception:  # noqa: BLE001
        U, N = {}, None
    zeilen = []
    for _, r in b[b["klasse"] == "Aktie"].iterrows():
        t = r["ticker"].upper()
        s = hist.get(t)
        sek = r.get("sektor") or ""
        etf = C.SEKTOR_ETF.get(sek, A.SPX)
        se = hist.get(etf)
        w = float(r["wert"]) / total * 100 if total else None
        z = dict(ticker=t, name=r.get("name") or "", sektor=sek, etf=etf, gewicht=w, wert=float(r["wert"]),
                 kurs=float(r["kurs"]) if pd.notna(r.get("kurs")) else None)
        ein = r["einstand"] / r["menge"] if r.get("menge") else None
        z["r_kauf"] = (z["kurs"] / ein - 1) * 100 if ein and z["kurs"] else None
        kd = erste.get(t)
        z["tage_kauf"] = int(np.busday_count(pd.Timestamp(kd).date(), heute.date())) if kd is not None else 0
        e_kauf = _seit(se, kd)
        z["rel_kauf"] = z["r_kauf"] - e_kauf if z["r_kauf"] is not None and e_kauf is not None else None
        r20, e20 = _r(s, 21), _r(se, 21)
        z["r20"], z["rel20"] = r20, (r20 - e20 if r20 is not None and e20 is not None else None)
        # Update 36 (Heatmap): letzter Handelstag und 5 Tage, absolut und gegen den Sektor-ETF; Beiträge seit Kauf in USD
        for n_, tg in (("1", 1), ("5", 5)):
            ri, ei = _r(s, tg), _r(se, tg)
            z[f"r{n_}"], z[f"rel{n_}"] = ri, (ri - ei if ri is not None and ei is not None else None)
        z["e_kauf"] = e_kauf
        z["menge"] = float(r["menge"]) if pd.notna(r.get("menge")) else None
        z["einstand"] = float(r["einstand"]) if pd.notna(r.get("einstand")) else None
        z["gv_usd"] = z["wert"] - z["einstand"] if z["einstand"] is not None else None
        z["auswahl_usd"] = z["einstand"] * z["rel_kauf"] / 100 if z["einstand"] is not None and z["rel_kauf"] is not None else None
        z["kaufdatum"] = kd
        z.update(kz.get(t, {}))
        if s is not None and len(s) >= 200:
            ma50, ma200 = float(s.iloc[-50:].mean()), float(s.iloc[-200:].mean())
            z["unter200"], z["ma50_unter_200"] = float(s.iloc[-1]) < ma200, ma50 < ma200
        if t in R.columns:
            z["vola"] = float(R[t].std(ddof=1) * math.sqrt(A.TAGE) * 100)
            if t in beitrag.index and w:
                z["beitrag"] = float(beitrag[t])
                z["beitrag_q"] = float(beitrag[t]) / w if w > 0 else None
            if len(korr) and t in korr.columns:
                c = korr[t].drop(t, errors="ignore")
                grosse = [x for x in c.index if gew.get(x, 0) > gew.get(t, 0)]
                if grosse:
                    x = c[grosse].idxmax()
                    if c[x] >= 0.85:
                        z["doppel"] = (x, float(c[x]))
        f = U.get(t) if U else None
        if f and N is not None:
            try:
                ak = N.analysten_kennzahlen(f, kurs=z["kurs"])
                z.update(konsens=ak.get("konsens"), konsens_de=N.KONSENS_DE.get(str(ak.get("konsens")), ""), down=len(ak.get("down") or []),
                         ueber_ziel=(z["kurs"] / ak["ziel"] - 1) * 100 if ak.get("ziel") and z["kurs"] else None)
                bk = N.bilanz_kennzahlen(f, sek)
                z.update(f_score=(bk.get("f_score") or {}).get("punkte") if isinstance(bk.get("f_score"), dict) else bk.get("f_score"),
                         nd_ebitda=bk.get("nd_ebitda"), rev30=bk.get("rev30_jahr"))
            except Exception:  # noqa: BLE001
                pass
        zeilen.append(z)
    df = pd.DataFrame(zeilen)
    df.attrs.update(kz=kz_info, total=total, kapital=kapital, stand=max((s.index[-1] for s in hist.values()), default=None),
                    etf_r={e: {"1": _r(hist.get(e), 1), "5": _r(hist.get(e), 5), "20": _r(hist.get(e), 21)} for e in etfs + [A.SPX]})
    # Ersatz im Sektor: stärkster Titel desselben Sektors (1 Monat relativ), der selbst grün ist
    vorlauf = [titel_regeln(z)[0] for z in zeilen]
    df["_p0"] = vorlauf
    for i, z in enumerate(zeilen):
        same = df[(df["sektor"] == z["sektor"]) & (df["ticker"] != z["ticker"]) & (df["_p0"] == 0)]
        if len(same) and same["rel20"].notna().any():
            z["ersatz"] = str(same.sort_values("rel20", ascending=False).iloc[0]["ticker"])
    out = []
    for z in zeilen:
        p, gr, v = titel_regeln(z)
        out.append(dict(z, punkte=p, ampel="Rot" if p >= 3 else "Gelb" if p >= 1 else "Grün", begruendung="; ".join(gr) or "keine Auffälligkeiten",
                        vorschlag=v))
    erg = pd.DataFrame(out)
    erg.attrs.update(df.attrs)
    return erg


def titel_check(ctx, fred: dict, lade_kurse, key: str = "tc", auto: bool = False):
    st.markdown("Jede Aktie im Bestand nach festen Regeln geprüft – **rot** = mehrere oder schwere Befunde, **gelb** = ein Befund, "
                "**grün** = unauffällig. Grundlage fürs Umschichten am Monatsende.")
    with st.expander("Welche Regeln?"):
        st.markdown("""
- **Relative Stärke** gegen den Sektor-ETF: 1 Monat und seit Kauf (schwer ab −8 Pp., leicht ab −4 Pp.)
- **Trend**: unter der 200-Tage-Linie (leicht), zusätzlich 50- unter 200-Tage-Linie (schwer)
- **Risiko**: Risikobeitrag über 2× dem Gewicht, Volatilität über 55 % p.a., Korrelation ≥ 0,85 mit einem grösseren Titel (Doppelung)
- **Kleinstposition**: unter 0,1 % des Vermögens
- **Analysten** (Seite «Unternehmen»): Konsens Verkaufen/Untergewichten (schwer), ≥ 2 Herabstufungen in 30 Tagen, Kurs über dem Kursziel,
  Gewinnschätzungen gesenkt (schwer ab −5 %)
- **Bilanz**: Piotroski F-Score ≤ 3, Nettoverschuldung / EBITDA über 4
- Schwerer Befund = 2 Punkte, leichter = 1 Punkt · **Rot ab 3 Punkten**, Gelb 1–2, Grün 0
""")
    ss = st.session_state
    h = _bestand_hash(ctx)
    df = ss.get(f"{key}_df") if ss.get(f"{key}_hash") == h else None
    if df is not None and "k_sharpe" not in df.columns and "r1" in df.columns and auto:
        df = None                                    # Daten von vor Update 40 → mit Kennzahlen neu laden
    knopf = st.button("Titel prüfen" if df is None else "Neu prüfen", type="primary" if df is None else "secondary",
                      key=f"{key}_los", icon=":material/fact_check:", help="Lädt ein Jahr Kursgeschichte aller Titel (etwa 30 Sekunden).")
    if knopf or (auto and df is None):
        try:
            bt = None
            for k_ in ("lst_bt", "simperf_bt"):
                if ss.get(k_ + "_hash") == h and ss.get(k_):
                    bt = ss[k_]
            with st.spinner("Prüfe alle Titel …"):
                df = titel_daten(ctx, fred, lade_kurse, hist=(bt or {}).get("hist"),
                                 beitrag=((bt or {}).get("erg_1") or {}).get("beitrag"))
            ss[f"{key}_df"], ss[f"{key}_hash"] = df, h
        except Exception as e:  # noqa: BLE001
            st.error(f"Titel-Check nicht möglich: {e}")
            return
    if df is None:
        return
    if not len(df):
        st.info("Keine Aktien im Bestand.")
        return
    n = df["ampel"].value_counts().to_dict()
    ui.kopf_kpis([("Rot", str(n.get("Rot", 0)), "umschichten prüfen"), ("Gelb", str(n.get("Gelb", 0)), "beobachten"),
                  ("Grün", str(n.get("Grün", 0)), "unauffällig"),
                  ("Betroffenes Gewicht", _f(df.loc[df["ampel"] == "Rot", "gewicht"].sum(), 2), "Summe der roten Titel")])
    c1, c2 = st.columns(2)
    amp = c1.multiselect("Ampel", ["Rot", "Gelb", "Grün"], default=["Rot", "Gelb"], key=f"{key}_amp")
    sek = c2.multiselect("Sektor", sorted(df["sektor"].dropna().unique()), key=f"{key}_sek")
    d = df[df["ampel"].isin(amp or ["Rot", "Gelb", "Grün"])]
    if sek:
        d = d[d["sektor"].isin(sek)]
    d = d.sort_values(["punkte", "gewicht"], ascending=[False, False])
    anz = pd.DataFrame({"Ampel": d["ampel"].map(lambda a: f"● {a}"), "Titel": d["ticker"], "Name": d["name"], "Sektor": d["sektor"],
                        "Gewicht %": d["gewicht"].map(lambda x: _f(x, 2, e="")),
                        "seit Kauf %": d["r_kauf"].map(lambda x: _f(x, 1, True, "")),
                        "vs. Sektor seit Kauf": d["rel_kauf"].map(lambda x: _f(x, 1, True, " Pp.")),
                        "vs. Sektor 1 Mt.": d["rel20"].map(lambda x: _f(x, 1, True, " Pp.")),
                        "Punkte": d["punkte"], "Begründung": d["begruendung"], "Vorschlag": d["vorschlag"]})
    farbe = {"● Rot": f"color:{ROT};font-weight:700", "● Gelb": f"color:{GELB};font-weight:700", "● Grün": f"color:{GRUEN}"}
    st.dataframe(anz.style.map(lambda v: farbe.get(v, ""), subset=["Ampel"]), hide_index=True, width="stretch",
                 height=min(38 + 35 * len(anz), 700),
                 column_config={"Begründung": st.column_config.TextColumn(width="large"),
                                "Vorschlag": st.column_config.TextColumn(width="medium")})
    st.download_button("Titel-Check als CSV", anz.to_csv(index=False, sep=";").encode("utf-8-sig"),
                       f"Titel-Check_{pd.Timestamp.today():%Y-%m-%d}.csv", "text/csv", icon=":material/download:", key=f"{key}_dl")
    gruen = df[df["ampel"] == "Grün"].sort_values("rel20", ascending=False).head(10)
    if len(gruen):
        with st.expander("Stärkste unauffällige Titel (Kandidaten zum Aufstocken)"):
            st.dataframe(pd.DataFrame({"Titel": gruen["ticker"], "Sektor": gruen["sektor"], "Gewicht %": gruen["gewicht"].map(lambda x: _f(x, 2, e="")),
                                       "vs. Sektor 1 Mt.": gruen["rel20"].map(lambda x: _f(x, 1, True, " Pp."))}),
                         hide_index=True, width="stretch")
    if not any(c in df.columns for c in ("konsens", "f_score")) or df.get("konsens", pd.Series(dtype=object)).isna().all():
        st.caption("Analysten- und Bilanzdaten fehlen noch (Seite «Unternehmen»: Bestand wird vom Sammel-Lauf erfasst) – geprüft "
                   "wurden Kurs, Trend und Risiko.")
