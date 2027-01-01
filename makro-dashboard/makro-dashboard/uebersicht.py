"""Übersichtsseiten der neuen Ansicht (Update 41): «Marktlage» und «Checkliste Abgaben». Rechnen nichts neu, sondern fassen zusammen,
was auf den Fachseiten steht, und führen dorthin."""
from __future__ import annotations

import html
from datetime import datetime

import pandas as pd
import streamlit as st

from entscheid import link
from makro import config as C
from makro import logic as L
from makro import ui, views

AMPEL = {"Handeln": ("#FBE6DA", "#8A350B"), "Prüfen": ("#FBF0CF", "#6B4E00"), "Gut": ("#DDE9F8", "#173F73"), "Neutral": ("#EBEFF4", "#37455A")}


def chip(text: str, art: str) -> str:
    bg, fg = AMPEL[art]
    return f"<span style='background:{bg};color:{fg};border-radius:6px;padding:3px 9px;font-weight:600;font-size:0.82rem;white-space:nowrap'>{html.escape(text)}</span>"


# ---------------------------------------------------------------------------
# Marktlage
# ---------------------------------------------------------------------------
def kapitel_lage(ctx, kap_id: str) -> tuple[str, str, int, int]:
    """(Text, Art, rot, bewertet) nach derselben Regel wie das Kurzfazit der Kapitelseite."""
    ids = [i["id"] for i in C.INDIKATOREN if i["kapitel"] == kap_id]
    z = views._zaehler(ctx.status, ids)
    n = z[L.ROT] + z[L.GELB] + z[L.GRUEN]
    if not n:
        return "Keine Daten", "Neutral", 0, 0
    if z[L.ROT] >= max(2, n / 3):
        return "Angespannt", "Handeln", z[L.ROT], n
    if z[L.ROT] == 0 and z[L.GELB] <= n / 3:
        return "Unauffällig", "Gut", 0, n
    return "Gemischt", "Prüfen", z[L.ROT], n


def szenario_karte(ctx) -> str:
    farben = {s: C.SZEN_FARBE[s] for s in ctx.szdef}
    teile = [(ctx.szdef[s], float(ctx.szen.loc[s, "p"]), farben[s]) for s in ctx.szdef]
    return ("<div class='karte' style='margin-bottom:18px'><div class='karte-titel'>Unsere Szenarien</div><div class='szbar'>"
                + "".join(f"<i style='width:{p}%;background:{f}'></i>" for _, p, f in teile) + "</div><div class='szleg'>"
                + "".join(f"<div><b><i style='background:{f}'></i>{html.escape(d['kurz'])} {p:.0f} %</b><span class='klein'>{html.escape(d['name'].split(': ', 1)[-1])}</span></div>"
                          for d, p, f in teile) + "</div></div>")


def markt_karte(markt_tab: pd.DataFrame) -> str:
    import markt

    namen = ["S&P 500", "Nasdaq Composite", "VIX", "US-Treasury 2 J.", "US-Treasury 10 J.", "Dollar-Index (DXY)", "Brent (USD/bbl)", "Gold (USD/oz)"]
    z = []
    for n in namen:
        r = markt_tab[markt_tab["name"] == n]
        if len(r) and "kurs" in r and pd.notna(r.iloc[0].get("kurs")):
            x = r.iloc[0]
            v = x.get("d1")
            z.append(f"<div class='karte-zeile'><span>{html.escape(n)}</span><span>{markt._fmt_kurs(n, x['kurs'])} "
                     f"<span class='klein'>{'–' if v is None or pd.isna(v) else ui.de(v, {'pct': 2, 'bp': 0}.get(x['art'], 1), True)}"
                     f"{ {'pct': ' %', 'bp': ' bp'}.get(x['art'], '')}</span></span></div>")
    return ("<div class='karte'>" + ("".join(z) or "<div class='klein'>Keine Kurse geladen.</div>") + "</div>")


def seite_markt(ctx, markt_tab: pd.DataFrame):
    haupt = ctx.szen["p"].idxmax()
    lagen = {k["id"]: kapitel_lage(ctx, k["id"]) for k in C.KAPITEL}
    rot = [k["name"] for k in C.KAPITEL if lagen[k["id"]][1] == "Handeln"]
    fav = ctx.lage.get("_favorit")
    sub = f"Hauptszenario {ctx.szdef[haupt]['kurz']} mit {ctx.szen.loc[haupt, 'p']:.0f} %."
    if fav:
        sub += f" Die Daten stützen {ctx.szdef[fav]['kurz']} am stärksten ({ctx.lage[fav]['erfuellt']} von {ctx.lage[fav]['n']} Indizien)."
    ui.seitenkopf("Angespannt: " + ", ".join(rot) if rot else "Kein Kapitel ist angespannt", sub, over=f"Marktlage USA · {ctx.fred_stand}")
    st.markdown(szenario_karte(ctx), unsafe_allow_html=True)
    c1, c2 = st.columns([2.2, 1], gap="large")
    with c1:
        st.markdown("### Acht Themen auf einen Blick")
        for k in sorted(C.KAPITEL, key=lambda k: {"Handeln": 0, "Prüfen": 1, "Gut": 2, "Neutral": 3}[lagen[k["id"]][1]]):
            txt, art, r, n = lagen[k["id"]]
            sig = views._signale(ctx, k["id"])
            _, saetze = views.kurzfazit(ctx, k["id"])
            kern = next((s for s in saetze if s.startswith("Kern:")), "")[6:]
            with st.container(border=True, key=f"kt_{k['id']}"):
                a, b, c = st.columns([1.25, 3, 0.75], vertical_alignment="center")
                a.markdown(f"**{k['name']}**<br>{chip(txt, art)}", unsafe_allow_html=True)
                b.markdown(f"<div>{html.escape(kern)}</div>" + (f"<div class='klein'><b>Unsere Regel:</b> {html.escape(sig[0]['text'])}</div>" if sig else ""),
                           unsafe_allow_html=True)
                with c:
                    link(k["id"], "Öffnen")
    with c2:
        st.markdown("### Märkte heute")
        st.markdown(markt_karte(markt_tab), unsafe_allow_html=True)
        link("maerkte", "Alle Märkte", ":material/candlestick_chart:")
        st.markdown("### Wichtige News")
        try:
            import newsdaten as N
            import sektor_news_seite as SNS

            m_ = pd.Timestamp(SNS.monat_aktuell() + "-01")
            t = []
            for m in (m_, m_ - pd.DateOffset(months=1)):          # am Monatsanfang noch die Meldungen des Vormonats
                t = t or N.top(SNS.monatsdaten(ctx, f"{m:%Y-%m}")[0], n=5, min_rel=3)
            st.markdown("".join(SNS.meldung_html(m) for m in t) or "<div class='klein'>Noch keine wichtigen Meldungen gesammelt.</div>", unsafe_allow_html=True)
        except Exception as e:  # noqa: BLE001
            st.caption(f"News nicht verfügbar ({type(e).__name__}).")
        link("sektor-news", "Alle Sektor-News", ":material/feed:")


# ---------------------------------------------------------------------------
# Checkliste Abgaben
# ---------------------------------------------------------------------------
def checkliste(ctx, monat: dict) -> list[dict]:
    """Stand je Abgabe des Monats: {name, stand, art, status, pfad}."""
    import rebalancing as RB
    import taktik as TK
    import widerspruch as WI

    out = []

    def add(name, stand, status, art, pfad):
        out.append(dict(name=name, stand=stand, status=status, art=art, pfad=pfad))

    t, t_app = TK.lese(ctx.tabellen.get("taktik"), monat["id"]), WI.taktik_app(monat["id"])
    if t_app:
        gl = t and all(abs(t[k] - t_app[k]) < 0.01 for k in ("aktien", "anleihen", "cash"))
        add("Taktik", f"{ui.de(t_app['aktien'], 1)} / {ui.de(t_app['anleihen'], 1)} / {ui.de(t_app['cash'], 1)} % in der Dozenten-App erfasst"
            + ("" if gl else ", im Dashboard steht etwas anderes" if t else ", im Dashboard noch nicht gespeichert"), "Erledigt" if gl else "Abgleichen", "Gut" if gl else "Prüfen", "taktik")
    elif t:
        add("Taktik", f"{ui.de(t['aktien'], 1)} / {ui.de(t['anleihen'], 1)} / {ui.de(t['cash'], 1)} % gespeichert von {t['person']}. In der Dozenten-App erfassen",
            "Übertragen", "Prüfen", "taktik")
    else:
        add("Taktik", "Noch nicht festgelegt", "Offen", "Handeln", "taktik")
    fragen = [f for f in C.FRAGEN if not (f["art"] == "fed" and not monat["fed_sitzung"])]
    a_app = WI.antworten_app(monat["id"])
    a = a_app if a_app is not None else WI.antworten(ctx.tabellen.get("erwartungen"), monat["id"])
    n = sum(1 for f in fragen if f["nr"] in a and str(a[f["nr"]].get("antwort") or "").strip())
    ort = "in der Dozenten-App" if a_app is not None else "im Dashboard"
    voll = n >= len(fragen)
    add("Erwartungsfragen", f"{n} von {len(fragen)} {ort} beantwortet" + (". In der Dozenten-App erfassen" if voll and a_app is None else ""),
        "Erledigt" if voll and a_app is not None else "Übertragen" if voll else "In Arbeit" if n else "Offen",
        "Gut" if voll and a_app is not None else "Prüfen" if n else "Handeln", "dozent")
    rb = [x for x in RB.letzte_rebalancings(ctx.tabellen) if x.get("monat") == monat["id"] and x.get("aktiv")]
    if monat["id"] == C.MONATE[0]["id"]:
        add("Kauf des Portfolios", "Siehe Transaktionen", "Erledigt" if len(ctx.tabellen.get("transaktionen", [])) else "Offen",
            "Gut" if len(ctx.tabellen.get("transaktionen", [])) else "Handeln", "portfolio")
    elif rb:
        add("Rebalancing", f"Gebucht am {rb[0]['zeit'][:10]}, {rb[0]['aktiv']} Trades", "Erledigt", "Gut", "rebalancing")
    else:
        add("Rebalancing", "Noch nichts gebucht. Vorschlag ansehen und begründen", "Offen", "Handeln", "entscheid")
    leer = [k for k in ("zweck", "ansatz", "begr_faehigkeit", "liquiditaet") if not str(ctx.ips.get(k, "")).strip()]
    add("IPS", f"Im Dashboard sind {len(leer)} Kernfelder leer. Abgegeben war es am {pd.Timestamp(C.IPS_FRIST):%d.%m.%Y}" if leer else "Kernfelder ausgefüllt",
        "Nachtragen" if leer else "Erledigt", "Prüfen" if leer else "Gut", "ips")
    return out


def seite_abgaben(ctx):
    import entscheide as EN
    import widerspruch as WI

    import rebalancing as RB

    std = RB.rebalancing_monat(ctx.tabellen)
    namen = [m["name"] for m in C.MONATE]
    monat = next(m for m in C.MONATE if m["name"] == (st.session_state.get("ab_monat") or std["name"]))
    L_ = checkliste(ctx, monat)
    offen = [x for x in L_ if x["art"] != "Gut"]
    frist = pd.Timestamp(monat["frist"])
    rest = frist - pd.Timestamp(datetime.now())
    std_ = int(rest.total_seconds() // 3600)
    zeit = "Frist vorbei" if rest.total_seconds() < 0 else f"noch {std_} Stunden" if std_ < 72 else f"noch {rest.days} Tage"
    ui.seitenkopf(f"Für {monat['name']} {'ist alles erledigt' if not offen else 'ist noch ein Punkt offen' if len(offen) == 1 else f'sind noch {len(offen)} Punkte offen'}",
                  "Zuerst die Taktik, darauf bauen Erwartungsfragen und Rebalancing auf.", over=f"Frist {frist:%d.%m.%Y %H:%M} · {zeit}")
    st.segmented_control("Monat", namen, default=std["name"], key="ab_monat", label_visibility="collapsed")
    st.markdown("### Checkliste")
    with st.container(border=True, key="kt_check"):
        for i, x in enumerate(L_):
            a, b, c, d = st.columns([1.2, 3.4, 0.9, 0.9], vertical_alignment="center")
            a.markdown(f"**{x['name']}**")
            b.markdown(html.escape(x["stand"]))
            c.markdown(chip(x["status"], x["art"]), unsafe_allow_html=True)
            with d:
                link(x["pfad"], "Öffnen")
    c1, c2 = st.columns(2, gap="large")
    with c1:
        st.markdown("### Passt alles zusammen?")
        try:
            res, _ = WI.alle(ctx, monat)
            n = WI._zaehlen(res)
            st.markdown(f"{chip(f'{n[WI.WID]} Widersprüche', 'Handeln' if n[WI.WID] else 'Gut')} {chip(f'{n[WI.SPA]} Spannungen', 'Prüfen' if n[WI.SPA] else 'Gut')} "
                        f"{chip(f'{n[WI.FEHLT]} Angaben fehlen', 'Prüfen' if n[WI.FEHLT] else 'Gut')}", unsafe_allow_html=True)
            for r in [r for r in res if r["status"] == WI.WID][:4] + [r for r in res if r["status"] == WI.SPA][:3]:
                st.markdown(f"<div class='karte-zeile' style='display:block'><b>{html.escape(r['name'])}</b><div class='klein'>{html.escape(r['ergebnis'])}</div></div>",
                            unsafe_allow_html=True)
        except Exception as e:  # noqa: BLE001
            st.caption(f"Prüfung nicht möglich ({type(e).__name__}).")
        link("qualitaet", "Ganze Prüfung ansehen", ":material/verified_user:")
    with c2:
        st.markdown("### Letzte Entscheide")
        d = EN.liste(ctx.tabellen.get("entscheide"))
        for _, r in d.head(5).iterrows():
            st.markdown(f"<div class='karte-zeile' style='display:block'><b>{html.escape(str(r['titel']))}</b><div class='klein'>{html.escape(str(r['datum'])[:10])} · "
                        f"{html.escape(str(r['person']))} · {html.escape(str(r['status']))}</div></div>", unsafe_allow_html=True)
        if not len(d):
            st.caption("Noch keine Entscheide erfasst.")
        link("entscheide", "Alle Entscheide", ":material/fact_check:")
