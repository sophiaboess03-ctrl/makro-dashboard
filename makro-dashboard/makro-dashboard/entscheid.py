"""Seite «Entscheid» (Update 41): sagt zuoberst, was beim Rebalancing zu tun ist, und darunter die Massnahme je Titel.

Rechnet mit denselben Bausteinen wie die Seite «Rebalancing» (Bestand, Ziele, Diagnose, Empfehlung, Handelsplan) – die Zahlen sind
identisch. Neu ist die Titelauswahl nach Faktor-Score (faktoren.py). Gebucht wird weiterhin auf der Seite «Rebalancing».
"""
from __future__ import annotations

import html

import numpy as np
import pandas as pd
import streamlit as st

import faktoren as FK
import rebalancing as RB
from makro import config as C
from makro import ui

SEITEN: dict = {}            # {url_path: st.Page} – füllt app.py, damit Seiten aufeinander verweisen können
KAUF, VERKAUF, PRUEFEN, HALTEN = "Kaufen", "Verkaufen", "Ersatz prüfen", "Halten"
STIL = {KAUF: ("#DDE9F8", "#173F73"), VERKAUF: ("#FBE6DA", "#8A350B"), PRUEFEN: ("#FBF0CF", "#6B4E00"), HALTEN: ("#EBEFF4", "#37455A")}


def link(pfad: str, text: str, icon: str | None = None):
    """Verweis auf eine andere Seite (ohne Wirkung, wenn es sie in dieser Ansicht nicht gibt)."""
    p = SEITEN.get(pfad)
    if p is not None:
        st.page_link(p, label=text, icon=icon)


def zahlen(df: pd.DataFrame, spalten: dict):
    """Styler mit Schweizer Zahlenformat; Spalten bleiben Zahlen und lassen sich richtig sortieren. spalten = {Name: (Stellen, Vorzeichen)}."""
    return df.style.format({c: (lambda v, d=d, vz=vz: "" if v is None or pd.isna(v) else ui.de(float(v), d, vz)) for c, (d, vz) in spalten.items() if c in df})


def gehe_zu(pfad: str):
    p = SEITEN.get(pfad)
    if p is not None:
        st.switch_page(p)


# ---------------------------------------------------------------------------
# Gewichte in der Sitzung (Regler), gemeinsam für «Entscheid» und «Rebalancing»
# ---------------------------------------------------------------------------
def _gewichte_sitzung(ctx) -> tuple[dict, str, bool]:
    """(Gewichte, Quelle, verändert gegenüber den gültigen)."""
    gilt, quelle = FK.gueltig(ctx)
    w = st.session_state.get("fk_w")
    if not w or sum(w.values()) <= 0:
        return dict(gilt), quelle, False
    anders = any(abs(_anteil(w, f) - _anteil(gilt, f)) > 0.6 for f in FK.FAKTOREN)
    return dict(w), ("nicht gespeicherte Regler in deiner Sitzung" if anders else quelle), anders


def _anteil(g: dict, f: str) -> float:
    t = sum(g.values())
    return g.get(f, 0.0) / t * 100 if t else 0.0


def titelwahl(ctx, B, lade_kurse) -> dict:
    """Optionen für rebalancing.plan auf der Seite «Rebalancing»: {scores, max_anteil} oder {} (gleiches Verhältnis)."""
    c1, c2 = st.columns([2, 1])
    art = c1.radio("Welche Titel im Sektor?", ["score", "gleich"], horizontal=True, key="rb_titelwahl",
                   format_func=lambda x: "Nach Faktor-Score (tiefster zuerst verkaufen, höchster zuerst kaufen)" if x == "score"
                   else "Alle im gleichen Verhältnis (wie bisher)")
    if art != "score":
        return {}
    try:
        D = FK.lade(ctx, B, lade_kurse)
        g, quelle, _ = _gewichte_sitzung(ctx)
        sc = FK.nutzbar(FK.bewerten(ctx, D, g))
    except Exception as e:  # noqa: BLE001
        st.warning(f"Faktor-Score nicht berechenbar ({type(e).__name__}) – Titel werden im gleichen Verhältnis angepasst.")
        return {}
    if not sc:
        st.warning("Zu wenig Firmendaten für den Faktor-Score – Titel werden im gleichen Verhältnis angepasst. "
                   "Auf der Seite «Entscheid» lassen sich die Daten laden.")
        return {}
    ma = max_anteil()
    c2.caption(f"Gewichte: {quelle}. Höchstens {ma:.0%} einer Position auf einmal. Ändern auf der Seite «Entscheid».".replace("%", " %"))
    txt = ", ".join(f"{f} {_anteil(g, f):.0f} %" for f in FK.FAKTOREN if g.get(f, 0) > 0)
    return dict(scores=sc, max_anteil=ma, faktor_text=f"{txt} ({quelle})")


def max_anteil() -> float:
    return float(st.session_state.get("_fk_max") or 50) / 100


# ---------------------------------------------------------------------------
# Lage → Urteil
# ---------------------------------------------------------------------------
def _liste(x: list[str]) -> str:
    return x[0] if len(x) == 1 else ", ".join(x[:-1]) + " und " + x[-1] if x else ""


def sektor_lage(B: dict, Z: dict, tol: float) -> list[dict]:
    aw = float(B["ak"]["wert"].sum())
    out = []
    for s in C.SEKTOREN:
        w = float(B["ak"].loc[B["ak"]["sektor"] == s, "wert"].sum())
        ist = w / aw * 100 if aw else 0.0
        d = ist - Z["sektoren"][s]
        out.append(dict(sektor=s, ist=ist, ziel=Z["sektoren"][s], diff=d, usd=d / 100 * aw, aus=abs(d) > tol + 1e-9))
    return out


def ueberschrift(emp: str, klassen: dict, Z: dict, tol: dict, sek: list[dict], diag: list[dict]) -> str:
    """Ein Satz: was los ist."""
    if emp == "keins":
        return "Kein Rebalancing nötig"
    teile = []
    namen = {"aktien": ("Aktienquote", "zu hoch", "zu tief"), "anleihen": ("Treasury-Quote", "zu hoch", "zu tief"),
             "cash": ("Cash", "zu hoch", "zu tief")}
    for k, (n, hoch, tief) in namen.items():
        d = klassen[k] - Z[k]
        if abs(d) > tol["klasse"] + 1e-9:
            teile.append(f"{n} {hoch if d > 0 else tief}")
    gross = [x["sektor"] for x in sorted(sek, key=lambda x: -x["diff"]) if x["aus"] and x["diff"] > 0]
    klein = [x["sektor"] for x in sorted(sek, key=lambda x: x["diff"]) if x["aus"] and x["diff"] < 0]
    for l, w in ((gross, "zu gross"), (klein, "zu klein")):
        if l:
            teile.append(f"{_liste(l[:2] + ['weitere'] if len(l) > 2 else l)} {w}")
    if not teile and any(d["thema"].startswith("Duration") for d in diag):
        teile.append("Duration neben dem Ziel")
    if not teile:
        p = [d["thema"] for d in diag if d["prio"] == "Pflicht (IPS)"]
        teile = [p[0]] if p else ["Bestand auf die neue Taktik bringen"]
    return "Handeln: " + ", ".join(teile[:3])


def faelle_je_titel(ctx) -> dict:
    """{Ticker: schärfster offener Monitoring-Fall}"""
    import monitoring as M

    f = M.lade_faelle(ctx.tabellen.get("faelle"))
    if not len(f):
        return {}
    f = f[f["status"].isin(M.OFFEN) & f["ticker"].astype(str).str.strip().ne("")]
    rang = {"Handeln": 0, "Prüfen": 1, "Info": 2}
    out: dict = {}
    for _, r in f.iterrows():
        t = str(r["ticker"]).upper()
        if t not in out or rang.get(r["stufe"], 3) < rang.get(out[t]["stufe"], 3):
            out[t] = dict(stufe=str(r["stufe"]), titel=str(r["titel"]))
    return out


def massnahmen(ctx, B: dict, Z: dict, tol: dict, emp: str, D: dict, gewichte: dict, opt: dict) -> tuple[pd.DataFrame, dict]:
    """Eine Zeile je Position: Massnahme, Betrag, Grund, Score, Stabilität. Dazu der Handelsplan."""
    S = FK.bewerten(ctx, D, gewichte)
    faelle = faelle_je_titel(ctx)
    total = B["total"]

    def rechne(spalte: str) -> dict:
        sc = FK.nutzbar(S, spalte)
        if emp == "keins":
            return dict(trades=pd.DataFrame(), info=[]), sc
        return RB.plan(ctx, B, Z, emp, tol, dict(opt, scores=sc, max_anteil=max_anteil())), sc

    def einstufen(pl: dict, sc: dict) -> dict:
        tr = pl["trades"]
        delta = dict(zip(tr["ticker"], tr["delta_wert"])) if len(tr) else {}
        out = {}
        for t in list(B["ak"]["ticker"]) + list(B["tr"]["ticker"]) + [x for x in delta if x not in set(B["ak"]["ticker"]) | set(B["tr"]["ticker"])]:
            d = float(delta.get(t, 0.0))
            schwach = t in sc and sc[t] < FK.SCHWACH
            out[t] = KAUF if d > 0.5 else VERKAUF if d < -0.5 else PRUEFEN if schwach or faelle.get(t, {}).get("stufe") == "Handeln" else HALTEN
        return out

    pl, sc = rechne("score")
    jetzt_ = einstufen(pl, sc)
    andere = {n[2:]: einstufen(*rechne(n)) for n in S.columns if n.startswith("v|")}
    tr = pl["trades"]
    T = tr.set_index("ticker") if len(tr) else pd.DataFrame()
    zeilen = []
    for t, a in jetzt_.items():
        p = T.loc[t] if len(T) and t in T.index else None
        anleihe = t in set(B["tr"]["ticker"])
        r = (B["tr"] if anleihe else B["ak"])
        r = r[r["ticker"] == t].iloc[0] if (r["ticker"] == t).any() else None
        usd = float(p["delta_wert"]) if p is not None else 0.0
        g = str(p["grund"]) if p is not None and a in (KAUF, VERKAUF) else ""
        fall = faelle.get(t)
        if a == PRUEFEN:
            g = (f"schwacher Faktor-Score ({S.loc[t, 'score']:.0f})" if t in sc and sc[t] < FK.SCHWACH else "")
        if fall and fall["stufe"] in ("Handeln", "Prüfen"):
            g += (" · " if g else "") + f"Monitoring: {fall['titel']}"
        kippt = [n for n, e in andere.items() if e.get(t, HALTEN) != a]
        zeilen.append(dict(
            ticker=t, name=str((r.get("name") if r is not None else p["name"]) or ""), sektor="Treasuries" if anleihe else
            str(r["sektor"] if r is not None else p["sektor"]), klasse="Treasury" if anleihe else "Aktie",
            score=float(S.loc[t, "score"]) if t in S.index and pd.notna(S.loc[t, "score"]) else np.nan,
            abdeckung=float(S.loc[t, "abdeckung"]) if t in S.index else np.nan, massnahme=a, usd=usd,
            stueck=float(p["delta_menge"]) if p is not None else 0.0, gewicht=(float(r["wert"]) if r is not None else 0.0) / total * 100,
            grund=g or "kein Auslöser", kippt="" if anleihe else ("stabil" if not kippt else "kippt: " + ", ".join(kippt))))
    df = pd.DataFrame(zeilen)
    rang = {VERKAUF: 0, KAUF: 1, PRUEFEN: 2, HALTEN: 3}
    df["_r"] = df["massnahme"].map(rang)
    df = df.sort_values(["_r", "usd", "score"], key=lambda x: -x.abs() if x.name == "usd" else x).drop(columns="_r").reset_index(drop=True)
    return df, pl


# ---------------------------------------------------------------------------
# Seite
# ---------------------------------------------------------------------------
def _regler(ctx, D: dict):
    """Gewichte der Faktoren: Vorlagen, Regler, Speichern mit Begründung."""
    ss = st.session_state
    gilt, quelle = FK.gueltig(ctx)
    if ss.pop("_fk_reset", False):
        for i in range(len(FK.FAKTOREN)):
            ss.pop(f"fk_r{i}", None)
    w = ss.get("fk_w") or dict(gilt)
    vor = FK.vorlagen(ctx.ips)

    def setze(g):
        ss["fk_w"] = dict(g)
        for i, f in enumerate(FK.FAKTOREN):
            ss[f"fk_r{i}"] = int(round(_anteil(g, f)))

    for i, f in enumerate(FK.FAKTOREN):
        ss.setdefault(f"fk_r{i}", int(round(_anteil(w, f))))
    st.markdown("### Gewicht der Faktoren")
    for n, g in vor.items():
        an = all(abs(_anteil(w, f) - _anteil(g, f)) < 1.1 for f in FK.FAKTOREN)
        if st.button(n, key=f"fk_v_{n}", width="stretch", type="primary" if an else "secondary"):
            setze(g)
            st.rerun()
    haupt = [f for f in FK.FAKTOREN if FK.standard(ctx.ips)[0][f] > 0 or w.get(f, 0) > 0]
    neben = [f for f in FK.FAKTOREN if f not in haupt]

    def zeile(f):
        i = FK.FAKTOREN.index(f)
        ss.setdefault(f"fk_r{i}", int(round(_anteil(w, f))))
        da = D["Z"][f].notna().mean() * 100 if f in D["Z"] and len(D["Z"]) else 0
        st.slider(f, 0, 100, step=1, key=f"fk_r{i}",
                  help="Gemessen mit: " + ", ".join(FK.ROH_TEXT[k][0] for k, _, _ in FK.GROESSEN[f]) + f". Daten für {da:.0f} % der Titel.")

    for f in haupt:
        zeile(f)
    with st.expander("Weitere Faktoren (im IPS neutral oder schlechter)"):
        st.caption("Im IPS nehmt ihr «schlechter» in Kauf, es ist kein Ziel. Darum zählen diese Faktoren im Standard nicht. Für ESG fehlen Daten.")
        for f in neben:
            zeile(f)
    neu = {f: float(ss.get(f"fk_r{i}", 0)) for i, f in enumerate(FK.FAKTOREN)}
    if sum(neu.values()) <= 0:
        st.warning("Mindestens einen Faktor gewichten.")
        neu = dict(gilt)
    if any(abs(neu[f] - w.get(f, 0)) > 0.51 for f in FK.FAKTOREN):
        ss["fk_w"] = neu
        st.rerun()
    st.caption("Anteile: " + " · ".join(f"{f} {_anteil(neu, f):.0f} %" for f in FK.FAKTOREN if neu[f] > 0))
    ss.setdefault("fk_max", int(ss.get("_fk_max") or 50))
    st.slider("Höchstens so viel einer Position auf einmal handeln", 10, 100, step=10, key="fk_max", format="%d %%",
              help="Verhindert, dass ein einzelner Titel wegen seines Scores ganz verschwindet oder sich verdoppelt.")
    if ss["fk_max"] != (ss.get("_fk_max") or 50):
        ss["_fk_max"] = ss["fk_max"]
        st.rerun()
    _, q, anders = _gewichte_sitzung(ctx)
    st.caption(f"Es gilt: {quelle}." + (" Deine Regler weichen ab und gelten nur für dich, bis ihr sie speichert." if anders else ""))
    if anders and not ctx.nur_lesen:
        with st.form("fk_speichern", border=False):
            grund = st.text_input("Warum diese Gewichte? (Pflicht)", placeholder="z. B. Momentum trägt im Januar, weil …")
            if st.form_submit_button("Für das Team speichern", icon=":material/save:"):
                if len(grund.strip()) < 10:
                    st.error("Bitte in einem Satz begründen.")
                else:
                    ss.pop("fk_w", None)
                    ss["_fk_reset"] = True                  # Regler nach dem Speichern auf die gültigen Anteile stellen
                    ctx.speichern("einstellungen", [FK.speicher_zeile(ctx.person, neu, grund.strip())], "Faktorgewichte gespeichert.")
    alt = FK.gespeichert(ctx.tabellen.get("einstellungen"))
    if alt:
        with st.expander(f"Bisherige Änderungen ({len(alt)})"):
            for a in alt[:10]:
                st.markdown(f"**{a['zeit'][:10]}, {a['person']}:** {html.escape(a['grund'])}  \n"
                            + " · ".join(f"{f} {v:.0f} %" for f, v in a["gewichte"].items() if v > 0))


def _detail(D: dict, df: pd.DataFrame, t: str):
    """Ein Titel: z-Wert je Faktor gegen den eigenen Sektor + Rohwerte."""
    if t not in D["Z"].index:
        st.caption("Für Treasuries gibt es keinen Faktor-Score – sie folgen der Taktik (Quote und Duration).")
        return
    r, z = D["roh"].loc[t], D["Z"].loc[t]
    n = D["n_sektor"].get(r["sektor"], 0)
    st.markdown(f"### {t} im Detail")
    st.caption(f"{r['name'] or t} · verglichen mit dem Median der {n} Titel im Sektor {r['sektor']}"
               + (" – wenige Titel, der Vergleich ist unsicher" if n < FK.MIN_SEKTOR else ""))
    teile = []
    for f in FK.FAKTOREN:
        v = z.get(f)
        roh = []
        for k, _, _ in FK.GROESSEN[f]:
            x = r.get(k)
            if x is not None and pd.notna(x):
                nm, e = FK.ROH_TEXT[k]
                roh.append(f"{nm} {ui.de(x / 1e9 if k == 'mcap' else x, 2 if k == 'beta' else 1)}{' ' + e if e else ''}")
        if pd.isna(v):
            bar, txt = "", "keine Daten"
        else:
            b = min(50, abs(v) / 2.5 * 50)
            farbe = "#C4581E" if v < 0 else "#1F4E8C"
            bar = f"<span style='position:absolute;top:0;height:8px;border-radius:2px;left:{50 - b if v < 0 else 50}%;width:{b}%;background:{farbe}'></span>"
            txt = "besser" if v > 0.3 else "schlechter" if v < -0.3 else "ähnlich"
        teile.append(f"<div class='fkz'><span>{f}</span><span class='fkb'>{bar}<i></i></span><span>{txt}</span>"
                     f"<span class='klein'>{html.escape(', '.join(roh))}</span></div>")
    st.markdown("<div class='karte'>" + "".join(teile) + "</div>", unsafe_allow_html=True)


def _chip(txt: str, art: str) -> str:
    bg, fg = STIL[art]
    return f"<span style='background:{bg};color:{fg};border-radius:6px;padding:3px 9px;font-weight:600;font-size:0.82rem;white-space:nowrap'>{txt}</span>"


def seite(ctx, fred: dict, lade_kurse):
    import monitoring as M
    import taktik as TK

    ss = st.session_state
    B = RB.bestand(ctx, fred, lade_kurse)
    monat = RB.rebalancing_monat(ctx.tabellen)
    frist, vorbei = TK.frist_text(monat)
    if B is None or not len(B["ak"]):
        ui.seitenkopf("Entscheid", "Noch kein Bestand – zuerst in der Analyse ein Portfolio übernehmen.")
        link("analyse", "Zur Analyse", ":material/analytics:")
        return
    Z = RB.ziele(ctx, monat["id"])
    s = M.schwellen(ctx.tabellen.get("einstellungen"))
    tol = dict(klasse=ss.get("rb_tk", float(s.get("taktik_tol", 2.0))), sektor=ss.get("rb_ts", float(s.get("sektor_tol", 1.0))),
               duration=ss.get("rb_td", float(s.get("duration_tol", 1.0))))
    opt = dict(min_trade=ss.get("rb_min", 0.02), neue_titel=True, duration=True)
    letzte = RB.letzte_rebalancings(ctx.tabellen)
    diag = RB.diagnose(ctx, B, Z, tol)
    emp, emp_txt = RB.empfehlung(diag, Z, monat["id"], letzte)
    total = B["total"]
    kl = {"aktien": float(B["ak"]["wert"].sum()) / total * 100, "anleihen": float(B["tr"]["wert"].sum()) / total * 100,
          "cash": B["cash"] / total * 100}
    sek = sektor_lage(B, Z, tol["sektor"])
    D = FK.lade(ctx, B, lade_kurse)
    gew, quelle, _ = _gewichte_sitzung(ctx)
    df, pl = massnahmen(ctx, B, Z, tol, emp, D, gew, opt)
    vk, kf, pr = (df[df["massnahme"] == x] for x in (VERKAUF, KAUF, PRUEFEN))

    satz = []
    if len(vk) or len(kf):
        satz.append(f"{len(vk)} {'Verkauf' if len(vk) == 1 else 'Verkäufe'} ({ui.de(-vk['usd'].sum(), 0)} USD) und {len(kf)} "
                    f"{'Kauf' if len(kf) == 1 else 'Käufe'} ({ui.de(kf['usd'].sum(), 0)} USD)."
                    + (f" Grösster Verkauf: {vk.iloc[0]['ticker']}." if len(vk) else "") + (f" Grösster Kauf: {kf.iloc[0]['ticker']}." if len(kf) else ""))
    else:
        satz.append("Anlageklassen, Sektoren und Duration liegen in der Toleranz.")
    if len(pr):
        satz.append(f"Bei {len(pr)} Titel{'n' if len(pr) != 1 else ''} lohnt es sich, einen Ersatz zu prüfen.")
    k1, k2 = st.columns([4, 1.15], vertical_alignment="bottom")
    with k1:
        ss["_ohne_herkunft"] = True                 # Herkunft kommt unten über die ganze Breite
        ui.seitenkopf(ueberschrift(emp, kl, Z, tol, sek, diag), " ".join(satz), over=f"Rebalancing {monat['name']} · {frist}")
    with k2:
        if st.button("Begründen und buchen", type="primary", icon=":material/arrow_forward:", width="stretch", disabled=emp == "keins",
                     help="Öffnet die Seite Rebalancing mit demselben Plan: Trades ändern, begründen, Report, buchen."):
            ss["rb_monat"] = monat["id"]
            ss["rb_methode"] = emp
            ss["rb_titelwahl"] = "score"
            ss["rb_sq"] = "sektorallokation"
            gehe_zu("rebalancing")
    ss.pop("_ohne_herkunft", None)
    if callable(ss.get("_nach_kopf")):
        ss["_nach_kopf"]()
    if not Z["hat_taktik"]:
        a1, a2 = st.columns([4, 1.15], vertical_alignment="center")
        a1.warning(f"Für {monat['name']} ist noch keine Taktik gespeichert. Die Massnahmen rechnen mit {ctx.alloc.get('quelle_txt', 'der aktuellen Taktik')} "
                   "und ändern sich, sobald ihr die neue speichert.", icon=":material/flag:")
        with a2:
            link("taktik", "Taktik festlegen", ":material/donut_large:")
    aus = sorted([x for x in sek if x["aus"]], key=lambda x: -abs(x["diff"]))
    n_p = sum(1 for d in diag if d["prio"] == "Pflicht (IPS)")
    dur = RB.duration(B["tr"])
    rot = "#A8420F"
    gr = aus[0] if aus else max(sek, key=lambda x: abs(x["diff"]))
    dv = dur is not None and abs(dur - Z["duration"]) > tol["duration"]
    kl_aus = any(abs(kl[k] - Z[k]) > tol["klasse"] for k in kl)
    ui.kopf_kpis([
        ("Aktien / Treasuries / Cash", f"<span style='color:{rot if kl_aus else 'inherit'}'>{ui.de(kl['aktien'], 1)} / {ui.de(kl['anleihen'], 1)} / {ui.de(kl['cash'], 1)} %</span>",
         f"Ziel {ui.de(Z['aktien'], 1)} / {ui.de(Z['anleihen'], 1)} / {ui.de(Z['cash'], 1)} %, " + ("ausserhalb der Toleranz" if kl_aus else "in der Toleranz")),
        (f"Grösste Abweichung: {gr['sektor']}", f"<span style='color:{rot if gr['aus'] else 'inherit'}'>{ui.de(gr['diff'], 2, True)} Pp.</span>",
         f"{len(aus)} Sektor{'en' if len(aus) != 1 else ''} über {ui.de(tol['sektor'], 1)} Pp. Toleranz"),
        ("Duration", f"<span style='color:{rot if dv else 'inherit'}'>{ui.de(dur, 2)} J.</span>", f"Ziel {ui.de(Z['duration'], 1)} J. ± {ui.de(tol['duration'], 1)}"),
        ("IPS-Grenzen", f"<span style='color:{rot}'>{n_p} verletzt</span>" if n_p else "alle eingehalten",
         html.escape(next((d["thema"] for d in diag if d["prio"] == "Pflicht (IPS)"), "Bänder, Sektoren, Titel, Duration"))),
    ])
    try:                                                           # passt unser Tracker zur Dozenten-App?
        import simulation_seite as SIMS

        sim = SIMS.sim_bestand(abrufen=False)
        if sim and sim.get("total") and abs(sim["total"] / total - 1) > 0.002:
            st.warning(f"Unser Bestand ({ui.de(total, 0)} USD) weicht {ui.de((total / sim['total'] - 1) * 100, 2, True)} % von der Dozenten-App "
                       f"({ui.de(sim['total'], 0)} USD) ab. Zuerst die Qualitätskontrolle ansehen.", icon=":material/rule:")
    except Exception:  # noqa: BLE001
        pass

    links, rechts = st.columns([2.45, 1], gap="large")
    with rechts:
        with st.container(border=True, key="kt_regler"):
            _regler(ctx, D)
    with links:
        st.markdown("### Was tun wir mit welchem Titel?")
        wahl = st.segmented_control("Zeigen", ["Nur Handlungsbedarf", "Alle Titel"], default="Nur Handlungsbedarf", key="ent_zeigen",
                                    label_visibility="collapsed") or "Nur Handlungsbedarf"
        z = df if wahl == "Alle Titel" else df[df["massnahme"] != HALTEN]
        if not len(z):
            st.success("Nichts zu tun – alle Titel halten.", icon=":material/check_circle:")
            auswahl = None
        else:
            z = z.reset_index(drop=True)
            handel = z["massnahme"].isin([KAUF, VERKAUF])
            an = pd.DataFrame({"Massnahme": z["massnahme"], "Titel": z["ticker"], "Sektor": z["sektor"], "Betrag USD": z["usd"].where(handel),
                               "Score": z["score"], "Andere Gewichte": z["kippt"], "Grund": z["grund"], "Name": z["name"],
                               "Stück / Nominal": z["stueck"].where(handel), "Gewicht %": z["gewicht"]})
            stil = zahlen(an, {"Betrag USD": (0, True), "Stück / Nominal": (0, True), "Gewicht %": (2, False)}).map(lambda v: f"background-color:{STIL[v][0]};color:{STIL[v][1]};font-weight:600" if v in STIL else "", subset=["Massnahme"])
            ev = st.dataframe(stil, hide_index=True, width="stretch", height=min(38 + 35 * len(an), 640), on_select="rerun",
                              selection_mode="single-row", key="ent_tab",
                              column_config={"Massnahme": st.column_config.TextColumn(width=105), "Titel": st.column_config.TextColumn(width=70),
                                             "Score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f", width=120,
                                                                                     help="50 = Durchschnitt unserer Titel, verglichen innerhalb des Sektors"),
                                             "Andere Gewichte": st.column_config.TextColumn(help="Bleibt die Massnahme bei allen drei Vorlagen gleich?"),
                                             "Grund": st.column_config.TextColumn(width="large")})
            idx = ev.selection.rows[0] if ev and ev.selection.rows else None
            auswahl = z.iloc[idx]["ticker"] if idx is not None and idx < len(z) else next((x for x in z["ticker"] if x in D["Z"].index), None)
            st.caption("Zeile anklicken, um den Titel unten im Detail zu sehen. Die Beträge rechnen mit dem letzten Kurs, gebucht wird zum Eröffnungskurs.")
        for i_ in pl.get("info", []):
            st.caption(i_)
        schlecht = [t for t in D["ticker"] if t in D["ohne"]]
        if schlecht or len(D["ohne_rev"]) > 0.2 * len(D["ticker"]):
            n_f = len(set(schlecht) | set(D["ohne_rev"]))
            q1, q2 = st.columns([3, 1], vertical_alignment="center")
            q1.info(f"Für {n_f} von {len(D['ticker'])} Titeln fehlen Firmendaten ganz oder teilweise. Ihr Score stützt sich nur auf die vorhandenen "
                    f"Faktoren, unter {FK.MIN_ABDECKUNG} % Abdeckung zählt er nicht.", icon=":material/database:")
            if q2.button("Fehlende Daten laden", key="fk_direkt", width="stretch", help="Fragt Yahoo direkt ab, das dauert bei vielen Titeln einige Minuten."):
                FK.lade(ctx, B, lade_kurse, direkt=True)
                st.rerun()
        if auswahl:
            _detail(D, df, auswahl)

    t1, t2, t3, t4 = st.tabs(["Warum handeln? Alle Auslöser", "Sektoren Ist gegen Ziel", "So rechnet die Seite", "Ist der Score glaubwürdig?"])
    with t1:
        st.markdown(f"**{RB.METHODEN.get(emp, 'Kein Rebalancing')}:** {emp_txt}")
        if diag:
            st.dataframe(pd.DataFrame([{"Priorität": d["prio"], "Thema": d["thema"], "Ist": d["ist"], "Ziel / Grenze": d["ziel"],
                                        "Befund": d["text"], "Massnahme": d["massnahme"]} for d in diag]), hide_index=True, width="stretch")
    with t2:
        sd = pd.DataFrame([{"Sektor": x["sektor"], "Ist %": x["ist"], "Ziel %": x["ziel"], "Abweichung Pp.": x["diff"], "Abweichung USD": x["usd"]}
                           for x in sorted(sek, key=lambda x: -abs(x["diff"]))])
        st.dataframe(zahlen(sd, {"Ist %": (2, False), "Ziel %": (2, False), "Abweichung Pp.": (2, True), "Abweichung USD": (0, True)}).map(lambda v: f"color:{rot};font-weight:600" if abs(v) > tol["sektor"] else "", subset=["Abweichung Pp."]),
                     hide_index=True, width="stretch")
        st.caption(f"Anteile am Aktienteil. {Z['sek_quelle']}.")
    with t3:
        st.markdown(f"""
- **Ob** gehandelt wird, entscheiden Taktik, Sektorziele, Duration und IPS – genau wie auf der Seite «Rebalancing». Der Score löst nie einen Trade aus.
- **Welcher Titel** im Sektor drankommt, entscheidet der Faktor-Score: Verkauft wird zuerst der tiefste, gekauft zuerst der höchste.
- **Score:** Jede Kennzahl wird mit dem Median des eigenen Sektors verglichen und nach euren Gewichten zusammengezählt. 50 ist der Durchschnitt eurer Titel,
  20 Punkte sind eine Standardabweichung. Verglichen wird nur innerhalb eures Bestands, nicht mit dem ganzen S&P 500.
- **Ersatz prüfen:** Score unter {FK.SCHWACH} oder ein offener Monitoring-Fall «Handeln». Das ist ein Prüfauftrag, keine Verkaufsempfehlung.
- **Andere Gewichte:** «stabil» heisst, die Massnahme bleibt bei IPS-Standard, Mehr Momentum und Mehr Value gleich. «kippt» braucht eine bessere Begründung.
- **Gewichte** zuerst begründen und speichern, dann das Ergebnis ansehen. Sonst sieht es aus, als wären sie passend gemacht.
- **Aktuelle Gewichte:** {quelle}.
""")
    with t4:
        st.markdown("Der Score misst Merkmale der Firmen. Diese Gegenprobe fragt die Kurse: Haben sich Titel mit hohem Faktorwert im letzten Jahr auch "
                    "ähnlicher zum passenden Faktor-ETF bewegt als andere Titel im gleichen Sektor?")
        if st.toggle("Gegenprobe rechnen", key="ent_gegen"):
            import analyse as A

            h, _, _ = A.lade_historie(tuple(sorted({"SPY", *(e for e, _ in FK.FAKTOR_ETF.values())})), 1)
            g = FK.gegenprobe(D, B["kurse"], h)
            st.dataframe(zahlen(g.rename(columns={"rho": "Rangkorrelation"}), {"Rangkorrelation": (2, True)}), hide_index=True, width="stretch")
            st.caption("Rangkorrelation von −1 bis +1: ab 0,30 bestätigt, ab 0,10 schwach. Perfekt ist sie nie, denn ETFs mischen Faktoren und ein Jahr ist kurz. "
                       "Gewinnrevisionen und Low Beta haben keinen passenden ETF. Auch ein bestätigter Faktor sagt keine künftige Rendite voraus.")
