"""Seite «Überblick» (Update 43): erste Seite des Dashboards. Fasst zusammen, was auf den Fachseiten steht – was zu tun ist, Portfolio,
Marktlage, News, Termine – und führt von jedem Block zu den Details. Rechnet nichts Eigenes: gleiche Funktionen wie die Fachseiten."""
from __future__ import annotations

import html
from datetime import datetime

import pandas as pd
import streamlit as st

import rebalancing as RB
import uebersicht as UE
from entscheid import link, sektor_lage, ueberschrift
from makro import config as C
from makro import ui

ROT, BLAU = "#A8420F", "#1F4E8C"


def _titelzeile(text: str, pfad: str, verweis: str):
    a, b = st.columns([2.1, 1], gap="large", vertical_alignment="center")
    a.markdown(f"## {text}")
    with b:
        link(pfad, verweis, ":material/arrow_forward:")


def _rebal_lage(ctx, fred, lade_kurse) -> dict | None:
    """Empfehlung wie auf «Entscheid» (ohne Titelauswahl, darum schnell)."""
    import monitoring as M

    B = RB.bestand(ctx, fred, lade_kurse)
    if B is None or not len(B["ak"]):
        return None
    ss = st.session_state
    monat = RB.rebalancing_monat(ctx.tabellen)
    Z = RB.ziele(ctx, monat["id"])
    s = M.schwellen(ctx.tabellen.get("einstellungen"))
    tol = dict(klasse=ss.get("rb_tk", float(s["taktik_tol"])), sektor=ss.get("rb_ts", float(s["sektor_tol"])), duration=ss.get("rb_td", float(s["duration_tol"])))
    diag = RB.diagnose(ctx, B, Z, tol)
    emp, _ = RB.empfehlung(diag, Z, monat["id"], RB.letzte_rebalancings(ctx.tabellen))
    t = B["total"]
    kl = {"aktien": float(B["ak"]["wert"].sum()) / t * 100, "anleihen": float(B["tr"]["wert"].sum()) / t * 100, "cash": B["cash"] / t * 100}
    sek = sektor_lage(B, Z, tol["sektor"])
    return dict(monat=monat, Z=Z, tol=tol, emp=emp, kl=kl, sek=sek, titel=ueberschrift(emp, kl, Z, tol, sek, diag),
                pflicht=[d for d in diag if d["prio"] == "Pflicht (IPS)"])


def _aufgaben(ctx, L: dict | None) -> tuple[list[dict], pd.Timestamp, dict]:
    """(Was zu tun ist, dringendes zuerst: {text, sub, status, art, pfad}; Frist; Monat)."""
    import monitoring as M

    out = []
    monat = L["monat"] if L else RB.rebalancing_monat(ctx.tabellen)
    abg = UE.checkliste(ctx, monat)
    frist = pd.Timestamp(monat["frist"])
    for x in abg:
        if x["art"] == "Gut":
            continue
        if x["name"] == "Rebalancing" and L:
            if L["emp"] == "keins":
                continue
            out.append(dict(text=f"Rebalancing {monat['name']}", sub=L["titel"].removeprefix("Handeln: ") + ("" if L["Z"]["hat_taktik"] else ". Vorläufig, die Taktik fehlt noch"),
                            status="Offen", art="Handeln", pfad="entscheid"))
        else:
            out.append(dict(text=f"{x['name']} {monat['name']}" if x["name"] != "IPS" else "IPS", sub=x["stand"], status=x["status"], art=x["art"], pfad=x["pfad"]))
    f, _ = M.bereinigt(ctx.tabellen)
    f = f[f["status"].isin(M.OFFEN)] if len(f) else f
    if len(f):
        f = f.assign(_r=f["stufe"].map(M.RANG)).sort_values(["_r", "erstmals"], ascending=[False, True])
        for _, r in f.head(3).iterrows():
            out.append(dict(text=str(r["titel"]), sub=str(r.get("hinweis") or r["text"]), status=str(r["stufe"]), art="Handeln" if r["stufe"] == "Handeln" else "Prüfen",
                            pfad="monitoring"))
        if len(f) > 3:
            out.append(dict(text=f"{len(f) - 3} weitere Monitoring-Fälle", sub="", status="Offen", art="Prüfen", pfad="monitoring"))
    out.sort(key=lambda x: 0 if x["art"] == "Handeln" else 1)
    return out, frist, monat


def _news(ctx, R: dict | None) -> tuple[list[dict], list[dict]]:
    """(zu unseren Titeln aus den letzten 5 Handelstagen, zu Markt und Sektoren) aus der eigenen Sammlung."""
    import newsdaten as N
    import sektor_news_seite as SNS
    import tagesverlauf as TV

    jetzt_ = pd.Timestamp.now()
    ms: list = []
    for m in sorted({f"{jetzt_:%Y-%m}", f"{jetzt_ - pd.Timedelta(days=10):%Y-%m}"}):
        ms += SNS.monatsdaten(ctx, m)[0]
    ab = f"{jetzt_ - pd.Timedelta(days=10):%Y-%m-%d}"
    frisch = [m for m in ms if str(m["zeit"]) >= ab] or ms
    halten = set(R["G"].columns) if R else set()
    eig = TV._eindeutig([m for m in N.top(frisch, n=80) if halten & set(m.get("ticker") or [])], 5)
    ids = {m["id"] for m in eig}
    markt = TV._eindeutig([m for m in N.top(frisch, n=60, min_rel=3) if m["id"] not in ids and not halten & set(m.get("ticker") or [])], 5)
    return eig, markt


def _bewegung_html(R: dict, T: pd.DataFrame) -> str:
    """Grösste Beiträge am letzten Tag."""
    import tagesverlauf as TV

    x = R["D"].iloc[-1]
    x = x[[t for t in x.index if R["info"][t]["klasse"] == "Aktie"]].sort_values()
    gew = [t for t in x.index[::-1][:3] if x[t] > 1]
    ver = [t for t in x.index[:3] if x[t] < -1]

    def z(t):
        return (f"<div class='karte-zeile'><span><b>{html.escape(t)}</b> <span class='klein'>{html.escape(R['info'][t]['name'] if len(R['info'][t]['name']) < 28 else R['info'][t]['name'][:25] + '…')}</span></span>"
                f"<span style='color:{BLAU if x[t] >= 0 else ROT};font-weight:600;white-space:nowrap'>{TV._usd(x[t])}</span></div>")
    return ("<div class='karte'>" + ("<div class='klein'><b>Hat geholfen</b></div>" + "".join(z(t) for t in gew) if gew else "")
            + ("<div class='klein' style='margin-top:12px'><b>Hat gekostet</b></div>" + "".join(z(t) for t in ver) if ver else "")
            + ("" if gew or ver else "<div class='klein'>Keine nennenswerte Bewegung.</div>") + "</div>")


def _termine_html(n: int = 5) -> str:
    from makro import views

    d = views.TERMINE_DF if views.TERMINE_DF is not None else pd.DataFrame(C.TERMINE, columns=["sort", "Datum", "Ereignis", "Betrifft"])
    d = d.assign(sort=pd.to_datetime(d["sort"]))
    heute = pd.Timestamp.today().normalize()
    d = d[d["sort"] >= heute].sort_values("sort").head(n)
    z = []
    for _, r in d.iterrows():
        t = (r["sort"].normalize() - heute).days
        wann = "heute" if t == 0 else "morgen" if t == 1 else f"in {t} Tagen"
        z.append(f"<div class='ubz'><span>{r['sort']:%d.%m.}<div class='klein'>{wann}</div></span><span>{html.escape(str(r['Ereignis']))}</span></div>")
    return "<div class='karte'>" + ("".join(z) or "<div class='klein'>Keine Termine eingetragen.</div>") + "</div>"


def seite(ctx, fred: dict, lade_kurse, markt_tab: pd.DataFrame):
    import tagesverlauf as TV

    try:
        R = TV.berechne(ctx, fred, lade_kurse)
    except Exception:  # noqa: BLE001
        R = None
    T = TV.tagestabelle(R) if R else None
    L = _rebal_lage(ctx, fred, lade_kurse)
    auf, frist, monat = _aufgaben(ctx, L)
    lagen = {k["id"]: UE.kapitel_lage(ctx, k["id"]) for k in C.KAPITEL}
    rot = [k["name"] for k in C.KAPITEL if lagen[k["id"]][1] == "Handeln"]
    haupt = ctx.szen["p"].idxmax()

    # Kopf: je ein Satz zu Aufgaben, Portfolio und Markt
    n_h = sum(1 for x in auf if x["art"] == "Handeln")
    titel = "Zurzeit nichts Dringendes" if not n_h else f"{n_h} {'Sache braucht' if n_h == 1 else 'Sachen brauchen'} jetzt einen Entscheid"
    satz, ges, gb = [], None, None
    if R:
        ges = (R["wert"].iloc[-1] / R["kapital"] - 1) * 100
        b = T["bench"].dropna()
        gb = (float((1 + b / 100).prod()) - 1) * 100 if len(b) else None
        satz.append(f"Das Portfolio steht bei {TV._pct(ges)} seit Start" + (f", {ui.de(abs(ges - gb), 2)} Pp. {'vor' if ges >= gb else 'hinter'} der Benchmark." if gb is not None else "."))
    satz.append(("Angespannt am Markt: " + ", ".join(rot) + "." if rot else "Kein Marktthema ist angespannt.")
                + f" Hauptszenario {ctx.szdef[haupt]['kurz']} ({ctx.szen.loc[haupt, 'p']:.0f} %).")
    ui.seitenkopf(titel, " ".join(satz), over=f"Überblick · {datetime.now():%d.%m.%Y}")

    rest = frist - pd.Timestamp(datetime.now())
    std = rest.total_seconds() / 3600
    zeit = "vorbei" if std < 0 else f"in {int(std)} Stunden" if std < 72 else f"in {rest.days} Tagen"
    k = []
    if R:
        l_ = T.iloc[-1]
        k += [("Gesamtvermögen", f"{ui.de(R['wert'].iloc[-1], 0)} USD", f"Start {ui.de(R['kapital'], 0)} USD"),
              ("Rendite seit Start", TV._pct(ges), f"Benchmark {TV._pct(gb)}" if gb is not None else "Benchmark: keine Kurse"),
              (f"Letzter Handelstag ({R['tage'][-1]:%d.%m.})", TV._pct(l_["pct"]), f"{TV._usd(l_['usd'])}, Benchmark {TV._pct(l_['bench'])}".replace(" %", "\u00a0%"))]
    if L:
        aus = any(abs(L["kl"][c] - L["Z"][c]) > L["tol"]["klasse"] for c in L["kl"])
        k.append(("Aktien / Treasuries / Cash", f"<span style='color:{ROT if aus else 'inherit'}'>" + " / ".join(ui.de(L["kl"][c], 0) for c in ("aktien", "anleihen", "cash")) + " %</span>",
                  "Ziel " + " / ".join(ui.de(L["Z"][c], 0) for c in ("aktien", "anleihen", "cash")) + " %"))
    k.append((f"Frist {monat['name']}", zeit, f"{frist:%d.%m.%Y, %H:%M} Uhr"))
    ui.kopf_kpis(k)

    # 1 Aufgaben + Termine
    c1, c2 = st.columns([2.1, 1], gap="large")
    with c1:
        st.markdown("## Was ist zu tun?")
        if not auf:
            st.success("Alles erledigt. Keine offenen Abgaben, kein Rebalancing nötig, keine Monitoring-Fälle.", icon=":material/check_circle:")
        else:
            with st.container(border=True, key="kt_ub_auf"):
                for i, x in enumerate(auf):
                    a, b, c = st.columns([0.8, 4, 0.75], vertical_alignment="center")
                    a.markdown(UE.chip(x["status"], x["art"]), unsafe_allow_html=True)
                    b.markdown(f"<div><b>{html.escape(x['text'])}</b><div class='klein'>{html.escape(x['sub'])}</div></div>", unsafe_allow_html=True)
                    with c:
                        link(x["pfad"], "Öffnen")
    with c2:
        st.markdown("## Nächste Termine")
        st.markdown(_termine_html(), unsafe_allow_html=True)
        link("termine", "Alle Termine", ":material/arrow_forward:")

    # 2 Portfolio
    _titelzeile("Portfolio", "tagesverlauf", "Tag für Tag mit News")
    if R:
        c1, c2 = st.columns([2.1, 1], gap="large")
        with c1:
            st.markdown("### Rendite seit Start gegen die Benchmark")
            st.plotly_chart(TV._verlaufsgrafik(R, T), width="stretch", config=ui.PLOT_CFG, key="ub_linie")
        with c2:
            st.markdown(f"### Am {R['tage'][-1]:%d.%m.%Y}")
            import chronik as CH

            e = CH.eintrag(R["tage"][-1], ctx.tabellen.get("notizen"), TV.chronik_datei())
            st.markdown(f"<div style='margin-bottom:10px'><b>Grund:</b> {html.escape(e['kurz'])} <span class='klein'>({html.escape(CH.BELEG.get(e['beleg'], 'vom Team'))})</span></div>",
                        unsafe_allow_html=True)
            st.markdown(_bewegung_html(R, T), unsafe_allow_html=True)
        if L:
            n_i = len(L["pflicht"])
            ips_txt = "alle Grenzen eingehalten" if not n_i else "1 Grenze verletzt" if n_i == 1 else f"{n_i} Grenzen verletzt"
            gr = [x for x in sorted(L["sek"], key=lambda x: -abs(x["diff"])) if x["aus"]]
            st.markdown("<div class='tchips'>" + ("".join(f"<span><b>{html.escape(x['sektor'])}</b> {ui.de(x['diff'], 1, True)} Pp. neben dem Ziel</span>" for x in gr[:4])
                                                  or "<span>Alle Sektoren nahe am Ziel</span>")
                        + f"<span><b>IPS</b> {ips_txt}</span></div>", unsafe_allow_html=True)
    else:
        st.info("Noch kein Bestand oder keine Kurse.", icon=":material/info:")

    # 3 Marktlage
    _titelzeile("Marktlage", "marktlage", "Ganze Marktlage")
    c1, c2 = st.columns([2.1, 1], gap="large")
    with c1:
        st.markdown(UE.szenario_karte(ctx), unsafe_allow_html=True)
        rang = {"Handeln": 0, "Prüfen": 1, "Gut": 2, "Neutral": 3}
        st.markdown("<div class='karte'><div class='karte-titel'>Acht Themen</div><div class='ubt'>" + "".join(
            f"<div class='karte-zeile'><span>{html.escape(x['name'])}</span>{UE.chip(lagen[x['id']][0], lagen[x['id']][1])}</div>"
            for x in sorted(C.KAPITEL, key=lambda x: rang[lagen[x["id"]][1]])) + "</div></div>", unsafe_allow_html=True)
    with c2:
        st.markdown(UE.markt_karte(markt_tab), unsafe_allow_html=True)
        link("maerkte", "Alle Märkte", ":material/arrow_forward:")

    # 4 News
    _titelzeile("News", "sektor-news", "Alle News")
    try:
        eig, markt = _news(ctx, R)
    except Exception as e:  # noqa: BLE001
        eig, markt = [], []
        st.caption(f"News nicht verfügbar ({type(e).__name__}).")
    c1, c2 = st.columns(2, gap="large")
    for c, t_, ms, leer in ((c1, "Zu unseren Titeln", eig, "Keine neuen Meldungen zu unseren Titeln gesammelt."),
                            (c2, "Zu Markt und Sektoren", markt, "Keine wichtigen Meldungen gesammelt.")):
        with c:
            st.markdown(f"### {t_}")
            st.markdown("<div class='karte'>" + TV._news_html(ms, leer) + "</div>", unsafe_allow_html=True)
