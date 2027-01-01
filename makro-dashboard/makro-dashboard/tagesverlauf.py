"""Seite «Überblick & Tagesverlauf» (Update 41): wie sich das Portfolio Tag für Tag verändert hat, welche Titel das verursacht haben und
welche News zeitlich dazu passen.

Rechnung: Gewinn je Position bis Tag d = Wert + Stückzins + alle Geldflüsse dieser Position (Käufe −, Verkäufe +, Kupons +). Die
Veränderung eines Tages ist die Differenz zum vorigen Handelstag. Summe aller Positionen + Zins auf Cash = Veränderung des
Gesamtvermögens wie im Tracker (portfolio.verlauf) – ohne Rest, Käufe und Verkäufe verfälschen nichts.
News: zum Handelstag d gehört, was nach dem Börsenschluss des Vortags bis zum Schluss von d (16:00 New York) erschienen ist.
"""
from __future__ import annotations

import html
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import portfolio as P
from entscheid import zahlen
from makro import config as C
from makro import ui
from storage import jetzt

BLAU, ORANGE, GRAU = "#1F4E8C", "#C4581E", "#7C8A9C"
NY = "America/New_York"
MAKRO = [("S&P 500", "^GSPC", "pct"), ("10-jährige Treasuries", "^TNX", "bp"), ("VIX", "^VIX", "pkt"), ("Öl (Brent)", "BZ=F", "pct"),
         ("Dollar-Index", "DX-Y.NYB", "pct")]


# ---------------------------------------------------------------------------
# Rechenkern
# ---------------------------------------------------------------------------
def handelstage(kurse: dict, start: pd.Timestamp) -> pd.DatetimeIndex:
    """Tage, an denen mindestens die Hälfte der Titel einen Kurs hat."""
    if not kurse:
        return pd.DatetimeIndex([])
    z = pd.concat([pd.Series(1, index=s.index[s.index >= start]) for s in kurse.values()]).groupby(level=0).sum()
    return pd.DatetimeIndex(sorted(z.index[z >= max(1, 0.5 * len(kurse))]))


def gewinn_reihen(tx: pd.DataFrame, kurse: dict, fred: dict, kapital: float, tage: pd.DatetimeIndex) -> tuple[pd.DataFrame, pd.Series]:
    """Aufgelaufener Gewinn je Position (Spalten = Ticker) und Zins auf Cash, je Handelstag."""
    import cashzins as CZ

    out = {}
    for (kl, t), g in tx.groupby(["klasse", tx["ticker"].str.upper()]):
        g = g.sort_values(["datum", "zeit"])
        if kl == "Aktie":
            vz = np.where(g["art"] == "Kauf", 1.0, -1.0)
            menge = pd.Series(vz * g["menge"].astype(float).values, index=g["datum"]).groupby(level=0).sum().cumsum()
            fluss = pd.Series(-vz * g["menge"].astype(float).values * g["kurs"].astype(float).values, index=g["datum"]).groupby(level=0).sum().cumsum()
            m = menge.reindex(menge.index.union(tage)).ffill().reindex(tage).fillna(0.0)
            f = fluss.reindex(fluss.index.union(tage)).ffill().reindex(tage).fillna(0.0)
            s = kurse.get(t)
            if s is None or not len(s):
                # kein Kurs: wie portfolio.bewerte zum Einstand → kein Gewinn, bis wieder Kurse da sind
                out[t] = pd.Series([_einstandswert(g, d) for d in tage], index=tage) + f
                continue
            k = s.reindex(s.index.union(tage)).sort_index().ffill().reindex(tage)
            ersatz = float(g["kurs"].iloc[0])
            out[t] = m * k.fillna(ersatz) + f
        else:
            werte = []
            for d in tage:
                pos, cash, _, _ = P._lauf(g, d)
                pos = {k: v for k, v in pos.items() if v["menge"] > 1e-9}
                b = P.bewerte(pos, kurse, fred, d) if pos else pd.DataFrame()
                werte.append(cash + (float(b["wert"].sum() + b["zins"].sum()) if len(b) else 0.0))
            out[t] = pd.Series(werte, index=tage)
    z = CZ.zins_reihe(tx, kapital, fred, tage[-1])["zins_total"]
    zins = pd.Series([float(z.get(d, 0.0)) for d in tage], index=tage)
    return pd.DataFrame(out), zins


def _einstandswert(g: pd.DataFrame, d: pd.Timestamp) -> float:
    pos, _, _, _ = P._lauf(g, d)
    return float(sum(p["einstand"] for p in pos.values()))


@st.cache_data(ttl=15 * 60, show_spinner="Rechne den Tagesverlauf …")
def _rechnen(_tx, _kurse, _fred, kapital: float, sig: str):
    start = _tx["datum"].min().normalize()
    tage = handelstage(_kurse, start)
    if not len(tage):
        return None
    G, zins = gewinn_reihen(_tx, _kurse, _fred, kapital, tage)
    D = G.diff()
    D.iloc[0] = G.iloc[0]
    dz = zins.diff()
    dz.iloc[0] = zins.iloc[0]
    wert = kapital + G.sum(axis=1) + zins
    return dict(tage=tage, G=G, D=D, zins=dz, wert=wert, kapital=kapital)


def berechne(ctx, fred: dict, lade_kurse) -> dict | None:
    """Tägliche Beiträge je Position + Benchmark (50/50) je Tag."""
    tx = P.transaktionen(ctx.tabellen.get("transaktionen"))
    if not len(tx):
        return None
    kapital, _ = P._einstellungen(ctx.tabellen.get("einstellungen"))
    aktien = tuple(sorted(set(tx.loc[tx["klasse"] == "Aktie", "ticker"].str.upper())))
    kurse, fehlt, zeit = lade_kurse(aktien) if aktien else ({}, [], "")
    sig = f"{zeit}|{len(tx)}|{tx['zeit'].max()}|{max((s.index[-1] for s in fred.values() if len(s)), default='')}|{len(fred)}"
    R = _rechnen(tx, kurse, fred, kapital, sig)
    if R is None:
        return None
    R = dict(R, kurse=kurse, fehlt=[t for t in aktien if t not in kurse], tx=tx, zeit=zeit)
    info = {}
    for _, r in tx.iterrows():
        t = str(r["ticker"]).upper()
        info[t] = dict(name=str(r["name"] or ""), klasse=r["klasse"], sektor=str(r["sektor"] or "") if r["klasse"] == "Aktie" else "Treasuries")
    sp = None
    for t, x in info.items():
        if x["klasse"] == "Aktie" and (x["sektor"] not in C.SEKTOREN or x["name"] in ("", "nan")):
            sp = sp or P.sp500_liste()
            x["name"] = sp.get(t, (x["name"], ""))[0]
            x["sektor"] = x["sektor"] if x["sektor"] in C.SEKTOREN else sp.get(t, ("", "Unbekannt"))[1]
    R["info"] = info
    R["bench"] = _benchmark(R["tage"])
    return R


def _benchmark(tage: pd.DatetimeIndex) -> pd.Series:
    """Tagesrendite der Benchmark (50 % S&P 500 / 50 % Treasury-ETF) in %, leer ohne Kurse."""
    try:
        import analyse as A

        h, _, _ = A.lade_historie((A.SPX, A.NEUTRAL_PROXY), 1)
        px = pd.concat({t: h[t] for t in (A.SPX, A.NEUTRAL_PROXY)}, axis=1).sort_index().ffill()
        r = px.pct_change() * 100
        b = C.BENCHMARK
        return (r[A.SPX] * b["aktien"] / 100 + r[A.NEUTRAL_PROXY] * b["anleihen"] / 100).reindex(tage)
    except Exception:  # noqa: BLE001
        return pd.Series(np.nan, index=tage)


def tagestabelle(R: dict) -> pd.DataFrame:
    """Je Handelstag: Veränderung USD und %, Benchmark, Aktien, Treasuries, grösster Treiber je Seite."""
    vor = R["wert"].shift(1)
    vor.iloc[0] = R["kapital"]
    ak = [t for t in R["D"].columns if R["info"][t]["klasse"] == "Aktie"]
    tr = [t for t in R["D"].columns if t not in ak]
    d = pd.DataFrame(index=R["tage"])
    d["usd"] = R["wert"] - vor
    d["pct"] = d["usd"] / vor * 100
    d["bench"] = R["bench"]
    d["diff"] = d["pct"] - d["bench"]
    d["aktien"] = R["D"][ak].sum(axis=1)
    d["treasuries"] = R["D"][tr].sum(axis=1) if tr else 0.0
    d["zins"] = R["zins"]
    A_ = R["D"][ak]
    d["plus"] = A_.idxmax(axis=1) if len(ak) else ""
    d["minus"] = A_.idxmin(axis=1) if len(ak) else ""
    d["wert"] = R["wert"]
    return d


def sektor_beitraege(R: dict, tag: pd.Timestamp) -> pd.Series:
    s = R["D"].loc[tag].groupby(lambda t: R["info"][t]["sektor"]).sum()
    s["Zins auf Cash"] = float(R["zins"].loc[tag])
    return s.sort_values()


# ---------------------------------------------------------------------------
# News je Handelstag
# ---------------------------------------------------------------------------
def handelstag_von(zeit, tage: pd.DatetimeIndex) -> pd.Timestamp | None:
    """Handelstag, auf den eine Meldung wirken konnte (nach 16:00 New York → nächster Handelstag)."""
    try:
        t = pd.Timestamp(zeit)
        t = (t.tz_localize("UTC") if t.tzinfo is None else t).tz_convert(NY)
    except Exception:  # noqa: BLE001
        return None
    d = t.normalize().tz_localize(None)
    if t.hour >= 16:
        d += pd.Timedelta(days=1)
    i = tage.searchsorted(d)
    return tage[i] if i < len(tage) else None


def gesammelte_news(ctx, tage: pd.DatetimeIndex) -> dict:
    """{Handelstag: [Meldungen]} aus der eigenen Sammlung (Sektor- und Firmen-News, Newsletter, eigene Einträge)."""
    import sektor_news_seite as SNS

    out: dict = {}
    for m in sorted({f"{d:%Y-%m}" for d in tage} | {f"{tage[0] - pd.Timedelta(days=4):%Y-%m}"}):
        try:
            ms, _, _ = SNS.monatsdaten(ctx, m)
        except Exception:  # noqa: BLE001
            continue
        for x in ms:
            if x["eff"]["ausgeblendet"]:
                continue
            d = handelstag_von(x["zeit"], tage)
            if d is not None:
                out.setdefault(d, []).append(x)
    return out


@st.cache_data(ttl=12 * 3600, show_spinner=False)
def suche_news(anfrage: str, von: str, bis: str) -> list[dict]:
    """Google News für einen vergangenen Zeitraum [von, bis) – Schlagzeile, Quelle, Zeit, Link."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    from urllib.parse import quote_plus

    import newsdaten as N
    import requests

    url = f"https://news.google.com/rss/search?q={quote_plus(f'{anfrage} after:{von} before:{bis}')}&hl=en-US&gl=US&ceid=US:en"
    r = requests.get(url, timeout=12, headers=N.UA)
    r.raise_for_status()
    out = []
    for it in ET.fromstring(r.content).iter("item"):
        titel, quelle = (it.findtext("title") or "").strip(), (it.findtext("source") or "").strip()
        if quelle and titel.endswith(" - " + quelle):
            titel = titel[: -len(quelle) - 3].strip()
        try:
            zeit = N.iso(parsedate_to_datetime(it.findtext("pubDate")))
        except Exception:  # noqa: BLE001
            continue
        if titel and not N.ist_rauschen(titel, quelle):
            out.append(dict(titel=titel, quelle=quelle, zeit=zeit, link=it.findtext("link") or ""))
    return out


def news_suchen(anfragen: dict, tag: pd.Timestamp, tage: pd.DatetimeIndex) -> tuple[dict, int]:
    """{Schlüssel: Meldungen dieses Handelstags} für mehrere Suchen gleichzeitig; zweite Zahl = fehlgeschlagene Suchen."""
    i = tage.get_loc(tag)
    vor = tage[i - 1] if i else tag - pd.Timedelta(days=3)
    von, bis = f"{vor:%Y-%m-%d}", f"{tag + pd.Timedelta(days=1):%Y-%m-%d}"
    out, fehler = {}, 0
    with ThreadPoolExecutor(max_workers=6) as ex:
        fut = {k: ex.submit(suche_news, q, von, bis) for k, q in anfragen.items()}
        for k, f in fut.items():
            try:
                out[k] = [m for m in f.result(timeout=30) if handelstag_von(m["zeit"], tage) == tag or
                          (tag == tage[-1] and handelstag_von(m["zeit"], tage) is None)]
            except Exception:  # noqa: BLE001
                out[k], fehler = [], fehler + 1
    return out, fehler


def _eindeutig(ms: list[dict], n: int) -> list[dict]:
    import newsdaten as N

    out: list[dict] = []
    for m in ms:
        if not any(N.aehnlich(m["titel"], x["titel"]) for x in out):
            out.append(m)
        if len(out) >= n:
            break
    return out


def _news_html(ms: list[dict], leer: str = "") -> str:
    if not ms:
        return f"<div class='klein'>{leer}</div>" if leer else ""
    z = []
    for m in ms:
        t = html.escape(m["titel"])
        lk = str(m.get("link") or "")
        kopf = f"<a href='{html.escape(lk, quote=True)}' target='_blank'>{t}</a>" if lk.startswith("http") else t
        w = (m.get("eff") or {}).get("wirkung")
        zus = {"+": " · wirkt eher positiv", "-": " · wirkt eher negativ"}.get(w, "")
        try:
            zeit = pd.Timestamp(m["zeit"])
            zeit = f"{(zeit.tz_localize('UTC') if zeit.tzinfo is None else zeit).tz_convert('Europe/Zurich'):%d.%m. %H:%M}"
        except Exception:  # noqa: BLE001
            zeit = ""
        z.append(f"<div class='tnews'>{kopf}<div class='klein'>{html.escape(m.get('quelle') or '')} · {zeit}{zus}</div></div>")
    return "".join(z)


# ---------------------------------------------------------------------------
# Seite
# ---------------------------------------------------------------------------
def _usd(x, vz=True) -> str:
    return "–" if x is None or pd.isna(x) else f"{ui.de(float(x), 0, vz)} USD"


def _pct(x, vz=True, e=" %") -> str:
    return "–" if x is None or pd.isna(x) else ui.de(float(x), 2, vz) + e


def _treiber_satz(R: dict, d: pd.Series, tag: pd.Timestamp) -> str:
    s = sektor_beitraege(R, tag)
    richtung = s.iloc[::-1] if d["usd"] >= 0 else s
    gr = [f"{k} ({_usd(v)})" for k, v in richtung.head(2).items() if (v > 0) == (d["usd"] >= 0) and abs(v) > 1]
    t = d["plus"] if d["usd"] >= 0 else d["minus"]
    b = R["D"].loc[tag, t] if t else 0
    satz = ("Vor allem " + " und ".join(gr) + ". ") if gr else ""
    if t:
        satz += f"Grösster Einzeltitel in diese Richtung: {R['info'][t]['name'] or t} ({_usd(b)})."
    return satz


def _kopf(ctx, R: dict, T: pd.DataFrame, sek_ziel: bool = True):
    ges = (R["wert"].iloc[-1] / R["kapital"] - 1) * 100
    b = T["bench"].dropna()
    gb = (float((1 + b / 100).prod()) - 1) * 100 if len(b) else None
    letzt = T.iloc[-1]
    if gb is None:
        titel = f"Unser Portfolio steht bei {_pct(ges)} seit Start"
    else:
        d = ges - gb
        titel = f"Wir liegen {ui.de(abs(d), 2)} Pp. {'vor' if d >= 0 else 'hinter'} der Benchmark"
    ui.seitenkopf(titel, "Jeder Tag zeigt, welche Titel das Portfolio bewegt haben und welche News zeitlich dazu passen. Das erklärt mögliche "
                  "Ursachen, es beweist sie nicht.", over=f"Portfolio · Stand {R['tage'][-1]:%d.%m.%Y}")
    ui.kopf_kpis([("Gesamtvermögen", f"{ui.de(R['wert'].iloc[-1], 0)} USD", f"Start {ui.de(R['kapital'], 0)} USD"),
                  ("Rendite seit Start", _pct(ges), f"Benchmark {_pct(gb)}" if gb is not None else "Benchmark: keine Kurse"),
                  (f"Letzter Tag ({R['tage'][-1]:%d.%m.})", _pct(letzt["pct"]), f"{_usd(letzt['usd'])} · Benchmark {_pct(letzt['bench'])}"),
                  ("Tage im Plus", f"{int((T['usd'] > 0).sum())} von {len(T)}", f"bester {_pct(T['pct'].max())}, schlechtester {_pct(T['pct'].min())}")])


def _tagesgrafik(T: pd.DataFrame, tag: pd.Timestamp):
    f = go.Figure()
    x = [f"{d:%d.%m.}" for d in T.index]
    f.add_bar(x=x, y=T["usd"], marker_color=[BLAU if v >= 0 else ORANGE for v in T["usd"]], marker_line_width=[2.5 if d == tag else 0 for d in T.index],
              marker_line_color="#101828", customdata=np.stack([T["pct"], T["bench"].fillna(0)], axis=1),
              hovertemplate="%{x}<br>%{y:+,.0f} USD<br>%{customdata[0]:+.2f} % (Benchmark %{customdata[1]:+.2f} %)<extra></extra>", name="")
    f.update_layout(height=270, margin=dict(l=12, r=26, t=14, b=12), separators=",'", showlegend=False, plot_bgcolor="white", paper_bgcolor="white",
                    font=dict(family=ui.SCHRIFT, size=13), yaxis=dict(title="USD", gridcolor="#E8ECF1", zerolinecolor="#9AA7B8", tickformat=",.0f"),
                    xaxis=dict(type="category", tickangle=0, nticks=16), bargap=0.25)
    return f


def _verlaufsgrafik(R: dict, T: pd.DataFrame):
    f = go.Figure()
    x = [R["tage"][0] - pd.offsets.BDay(1)] + list(T.index)
    p = [0.0] + list((R["wert"] / R["kapital"] - 1) * 100)
    f.add_scatter(x=x, y=p, name="Wir", line=dict(color=BLAU, width=3), hovertemplate="%{x|%d.%m.}: %{y:+.2f} %<extra>Wir</extra>")
    if T["bench"].notna().any():
        b = [0.0] + list(((1 + T["bench"].fillna(0) / 100).cumprod() - 1) * 100)
        f.add_scatter(x=x, y=b, name="Benchmark", line=dict(color=GRAU, width=2, dash="dash"), hovertemplate="%{x|%d.%m.}: %{y:+.2f} %<extra>Benchmark</extra>")
    f.update_layout(height=270, margin=dict(l=12, r=26, t=14, b=12), separators=",'", plot_bgcolor="white", paper_bgcolor="white", hovermode="x unified",
                    font=dict(family=ui.SCHRIFT, size=13), yaxis=dict(title="% seit Start", gridcolor="#E8ECF1", zerolinecolor="#9AA7B8"),
                    xaxis=dict(tickformat="%d.%m."), legend=dict(orientation="h", y=1.12, x=0))
    return f


def _makro_am(ctx, tag: pd.Timestamp) -> list[tuple[str, str]]:
    out = []
    for name, t, art in MAKRO:
        s = (ctx.kurse or {}).get(t)
        if s is None:
            continue
        s = s.dropna()
        if t == "^TNX" and len(s) and s.iloc[-1] > 20:
            s = s / 10
        a, b = s[s.index < tag], s[s.index == tag]
        if not len(a) or not len(b):
            continue
        v, n = float(a.iloc[-1]), float(b.iloc[-1])
        out.append((name, f"{ui.de((n / v - 1) * 100, 2, True)} %" if art == "pct" else f"{ui.de((n - v) * 100, 0, True)} bp" if art == "bp"
                    else f"{ui.de(n - v, 1, True)} Pkt."))
    return out


def _termine_am(tag: pd.Timestamp) -> list[str]:
    from makro import views

    d = views.TERMINE_DF if views.TERMINE_DF is not None else pd.DataFrame(C.TERMINE, columns=["sort", "Datum", "Ereignis", "Betrifft"])
    d = d[pd.to_datetime(d["sort"]).dt.normalize() == tag]
    return [str(x) for x in d["Ereignis"]]


def _notiz_schluessel(tag: pd.Timestamp) -> str:
    return f"tag|{tag:%Y-%m-%d}"


def _tag_detail(ctx, R: dict, T: pd.DataFrame, N_: dict, tag: pd.Timestamp):
    import newsdaten as N

    d = T.loc[tag]
    wt = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"][tag.weekday()]
    st.markdown(f"## {wt}, {tag:%d.%m.%Y}: {_usd(d['usd'])} ({_pct(d['pct'])})")
    vgl = f" Benchmark {_pct(d['bench'])}, also {ui.de(abs(d['diff']), 2)} Pp. {'besser' if d['diff'] >= 0 else 'schlechter'}." if pd.notna(d["bench"]) else ""
    st.markdown(_treiber_satz(R, d, tag) + vgl)
    mk, te = _makro_am(ctx, tag), _termine_am(tag)
    if mk or te:
        st.markdown("<div class='tchips'>" + "".join(f"<span><b>{html.escape(n)}</b> {v}</span>" for n, v in mk)
                    + "".join(f"<span><b>Termin</b> {html.escape(x)}</span>" for x in te) + "</div>", unsafe_allow_html=True)
    x = R["D"].loc[tag]
    ak = x[[t for t in x.index if R["info"][t]["klasse"] == "Aktie"]].sort_values()
    unten = [t for t in ak.index[:4] if ak[t] < -1]
    oben = [t for t in ak.index[::-1][:4] if ak[t] > 1]
    tages = N_.get(tag, [])
    tages = sorted(tages, key=lambda m: (-round(m["eff"]["rel"], 1), m["zeit"]))

    such = st.toggle("Zusätzlich bei Google News suchen", value=True, key="tv_suche",
                     help="Eure Sammlung deckt nur die wichtigsten Meldungen ab. Die Suche holt für diesen Tag Schlagzeilen zu den grössten Bewegern und zum Markt.")
    gefunden, fehl = {}, 0
    if such:
        anf = {t: f'"{N.kurzname(R["info"][t]["name"]) or t}" stock' for t in unten + oben}
        anf["_markt"] = "stock market S&P 500"
        anf["_zins"] = "Treasury yields"
        with st.spinner("Suche passende News …"):
            gefunden, fehl = news_suchen(anf, tag, R["tage"])
        if fehl:
            st.caption(f"{fehl} von {len(anf)} Suchen ohne Antwort. Gezeigt wird, was vorliegt.")

    def rendite(t):
        s = R["kurse"].get(t)
        if s is None:
            return None
        a, b = s[s.index < tag], s[s.index == tag]
        return (float(b.iloc[-1]) / float(a.iloc[-1]) - 1) * 100 if len(a) and len(b) else None

    def block(t):
        eigene = [m for m in tages if t in (m.get("ticker") or [])]
        ms = _eindeutig(eigene + gefunden.get(t, []), 3)
        i = R["info"][t]
        return (f"<div class='tkarte'><div class='tkopf'><span><b>{html.escape(t)}</b> {html.escape(i['name'])}</span>"
                f"<span style='color:{BLAU if x[t] >= 0 else ORANGE};font-weight:600'>{_usd(x[t])}</span></div>"
                f"<div class='klein'>{html.escape(i['sektor'])} · Kurs {_pct(rendite(t))}</div>"
                + _news_html(ms, "Keine Meldung zu diesem Titel gefunden. Eher Markt oder Sektor.") + "</div>")

    c1, c2 = st.columns(2, gap="large")
    for c, tit, l in ((c1, "Hat uns geholfen", oben), (c2, "Hat uns gekostet", unten)):
        with c:
            st.markdown(f"### {tit}")
            st.markdown("".join(block(t) for t in l) or "<div class='klein'>Kein Titel mit nennenswertem Beitrag.</div>", unsafe_allow_html=True)
    c1, c2 = st.columns([1, 1], gap="large")
    with c1:
        st.markdown("### Nach Sektor")
        s = sektor_beitraege(R, tag)
        s = s[s.abs() > 0.5]
        f = go.Figure(go.Bar(x=s.values, y=list(s.index), orientation="h", marker_color=[BLAU if v >= 0 else ORANGE for v in s.values],
                             text=[ui.de(v, 0, True) for v in s.values], textposition="auto", hovertemplate="%{y}: %{x:+,.0f} USD<extra></extra>"))
        f.update_layout(height=70 + 30 * len(s), margin=dict(l=12, r=26, t=12, b=12), separators=",'", plot_bgcolor="white", paper_bgcolor="white",
                        font=dict(family=ui.SCHRIFT, size=13), xaxis=dict(gridcolor="#E8ECF1", zerolinecolor="#9AA7B8", tickformat=",.0f", title="USD"))
        st.plotly_chart(f, width="stretch", config=ui.PLOT_CFG, key=f"tv_sek_{tag:%Y%m%d}")
    with c2:
        st.markdown("### Markt und Zinsen an diesem Tag")
        markt = [m for m in tages if not m.get("ticker")]
        st.markdown(_news_html(_eindeutig(gefunden.get("_markt", []), 3) + _eindeutig(gefunden.get("_zins", []), 2) + _eindeutig(markt, 4),
                               "Keine Meldungen für diesen Tag vorhanden."), unsafe_allow_html=True)
    with st.expander(f"Alle {len(x)} Positionen an diesem Tag"):
        st.dataframe(zahlen(pd.DataFrame([{"Titel": t, "Name": R["info"][t]["name"], "Sektor": R["info"][t]["sektor"], "Beitrag USD": float(v),
                                    "Beitrag Pp.": float(v) / (d["wert"] - d["usd"]) * 100, "Kurs %": rendite(t)}
                                   for t, v in x.sort_values(key=abs, ascending=False).items() if abs(v) > 0.005]),
                            {"Beitrag USD": (0, True), "Beitrag Pp.": (3, True), "Kurs %": (2, True)}), hide_index=True, width="stretch")
    # Erklärung des Teams
    nt = ctx.tabellen.get("notizen")
    key = _notiz_schluessel(tag)
    alt = nt[nt["kapitel"].astype(str) == key].sort_values("zeit") if nt is not None and len(nt) else pd.DataFrame()
    st.markdown("### Unsere Erklärung")
    for _, r in alt.iterrows():
        st.markdown(f"**{html.escape(str(r['person']))}** ({str(r['zeit'])[:10]}): {html.escape(str(r['text']))}")
    if not ctx.nur_lesen:
        with st.form(f"tv_notiz_{key}", border=False, clear_on_submit=True):
            txt = st.text_area("Was hat diesen Tag bewegt?", height=70, placeholder="In ein, zwei Sätzen festhalten, das hilft später beim Report.")
            if st.form_submit_button("Erklärung speichern", icon=":material/save:"):
                if len(txt.strip()) < 5:
                    st.error("Bitte zuerst etwas eintragen.")
                else:
                    ctx.speichern("notizen", [dict(zeit=jetzt(), person=ctx.person, kapitel=key, typ="Tag", text=txt.strip())], "Erklärung gespeichert.")


def seite(ctx, fred: dict, lade_kurse):
    R = berechne(ctx, fred, lade_kurse)
    if R is None:
        ui.seitenkopf("Portfolio Tag für Tag", "Noch kein Bestand oder keine Kurse. Sobald Käufe gebucht sind, erscheint hier jeder Handelstag.")
        return
    T = tagestabelle(R)
    _kopf(ctx, R, T)
    if R["fehlt"]:
        st.warning("Keine Kurse für " + ", ".join(R["fehlt"]) + ". Diese Titel zählen zum Einstandswert, ihr Beitrag fehlt.", icon=":material/warning:")
    try:
        N_ = gesammelte_news(ctx, R["tage"])
    except Exception:  # noqa: BLE001
        N_ = {}
    ss = st.session_state
    opt = list(R["tage"][::-1])
    if ss.get("tv_tag") not in opt:
        ss["tv_tag"] = opt[0]
    c1, c2 = st.columns([1.35, 1], gap="large")
    with c1:
        st.markdown("### Veränderung pro Tag")
        ev = st.plotly_chart(_tagesgrafik(T, ss["tv_tag"]), width="stretch", config=ui.PLOT_CFG, key="tv_balken", on_select="rerun", selection_mode="points")
        try:
            p = ev.selection.points[0]["point_index"] if ev and ev.selection.points else None
        except Exception:  # noqa: BLE001
            p = None
        if p is not None and ss.get("tv_klick") != p:
            ss["tv_klick"] = p
            ss["tv_tag"] = R["tage"][int(p)]
            st.rerun()
        st.caption("Balken anklicken oder unten einen Tag wählen.")
    with c2:
        st.markdown("### Rendite seit Start")
        st.plotly_chart(_verlaufsgrafik(R, T), width="stretch", config=ui.PLOT_CFG, key="tv_linie")
    tag = st.selectbox("Tag", opt, key="tv_tag", format_func=lambda d: f"{d:%d.%m.%Y} · {_usd(T.loc[d, 'usd'])} · {_pct(T.loc[d, 'pct'])}")
    with st.container(border=True, key="kt_tag"):
        _tag_detail(ctx, R, T, N_, tag)
    st.markdown("### Alle Tage")
    zeilen = []
    for d, r in T.iloc[::-1].iterrows():
        t = r["plus"] if r["usd"] >= 0 else r["minus"]
        nl = sorted(N_.get(d, []), key=lambda m: -m["eff"]["rel"] - (2 if t in (m.get("ticker") or []) else 0))
        zeilen.append({"Tag": f"{d:%d.%m.%Y}", "USD": r["usd"], "Portfolio %": r["pct"], "Benchmark %": r["bench"], "Differenz Pp.": r["diff"],
                       "Aktien USD": r["aktien"], "Treasuries USD": r["treasuries"], "Grösster Treiber": f"{t} ({ui.de(R['D'].loc[d, t], 0, True)})" if t else "",
                       "Wichtigste gesammelte Meldung": nl[0]["titel"] if nl else ""})
    tab = pd.DataFrame(zeilen)
    zf = {c: (0, True) for c in ("USD", "Aktien USD", "Treasuries USD")} | {c: (2, True) for c in ("Portfolio %", "Benchmark %", "Differenz Pp.")}
    st.dataframe(zahlen(tab, zf), hide_index=True, width="stretch", height=min(38 + 35 * len(tab), 520), column_config={"Wichtigste gesammelte Meldung": st.column_config.TextColumn(width="large")})
    st.download_button("Tabelle als CSV", tab.to_csv(index=False, sep=";").encode("utf-8-sig"), "Tagesverlauf.csv", "text/csv", icon=":material/download:")
    st.caption(f"Aktien mit Yahoo-Schlusskursen ({R['zeit']}), am laufenden Tag mit dem letzten Kurs. Treasuries rechnen mit der FRED-Zinskurve: Sie erscheint "
               "meist einen Tag später, darum kann ihr Beitrag am letzten Tag noch fehlen. Benchmark: 50 % S&P 500, 50 % Treasury-ETF. "
               "Die offiziellen Zahlen stehen unter «Simulationsportfolio FHGR».")
