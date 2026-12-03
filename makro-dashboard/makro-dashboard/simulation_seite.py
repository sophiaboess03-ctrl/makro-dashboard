"""Seite «Simulationsportfolio FHGR»: offizielle Zahlen der Dozenten-App über die Lese-Schnittstelle (Update 30, neu
gestaltet in Update 31: Kennzahlen, Handlungsbedarf, Taktik-Abgleich, Startkurse übernehmen, KI-Analyse).

Einrichtung: in den Streamlit-Secrets einen eigenen Abschnitt anlegen (am Schluss, nach allen anderen Einträgen):

    [simulation]
    api_key = "psk_…"

Optional `url = "https://…"` (Standard: fhgr-portfoliosimulation.azurewebsites.net).
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import uuid

import cashzins as CZ
import dozent
import portfolio as PF
import sektoren as SK
import simulation_api as S
from makro import config as C
from makro import logic as L
from makro import ui
from storage import jetzt

NAME = "Simulationsportfolio FHGR"

CACHE_SEK = 300          # Antworten 5 Minuten zwischenspeichern (API erlaubt 60 Abrufe/Minute)
NEU_LADEN_SEK = 60       # «Neu laden» höchstens einmal pro Minute
APP_LINK = "https://share.streamlit.io"


# ---------------------------------------------------------------------------
# Konfiguration und Abruf
# ---------------------------------------------------------------------------
def konfiguration() -> tuple[str, str]:
    """(Basis-Adresse, Schlüssel) aus den Secrets: Abschnitt [simulation] oder einzelne Einträge sim_api_key/sim_api_url."""
    def lies(k, d=None):
        try:
            return st.secrets[k]
        except Exception:  # noqa: BLE001
            return d
    sek = lies("simulation", {}) or {}
    try:
        sek = dict(sek)
    except Exception:  # noqa: BLE001
        sek = {}
    key = str(sek.get("api_key") or sek.get("key") or lies("sim_api_key", "") or "").strip()
    url = str(sek.get("url") or lies("sim_api_url", "") or "").strip()
    return S.basis_url(url), key


_SPEICHER: dict = {}               # {(Adresse, Fingerabdruck): (Zeitpunkt, Ergebnis)} – für alle Sitzungen gemeinsam
_SPERRE = threading.Lock()
FEHLER_SEK = 60                   # Ergebnisse mit Fehlern nur 1 Minute behalten (dann neuer Versuch)


def _laden(basis: str, key: str, erzwingen: bool = False) -> dict:
    """Alle Antworten, zwischengespeichert: 5 Minuten, bei Fehlern 1 Minute, bei Zeitüberschreitung 3 Minuten, bei 429 bis
    «Retry-After». So entstehen auch bei vielen Klicks und mehreren Personen höchstens 8 Abrufe pro Minute.
    Schlägt ein Bereich fehl, der früher geladen war, bleiben die früheren Zahlen stehen (mit Hinweis «Stand …»)."""
    k = (basis, S.hashlib_sig(key))
    with _SPERRE:
        alt = _SPEICHER.get(k)
        if alt and not erzwingen and time.time() - alt[0] < alt[1].get("gueltig_sek", CACHE_SEK):
            return alt[1]
        if alt and erzwingen and time.time() - alt[0] < NEU_LADEN_SEK:
            return alt[1]
        with st.spinner("Lade die Zahlen der Dozenten-App … (kann bis zu 2 Minuten dauern, wenn sie langsam antwortet)"):
            ant = S.alle_abrufen(basis, key)
        if alt:                                         # fehlgeschlagene Bereiche: frühere Zahlen behalten
            for p, a in ant.items():
                vorher = alt[1]["antworten"].get(p) or {}
                if a["fehler"] and vorher.get("daten") is not None:
                    ant[p] = dict(vorher, fehler=None, veraltet=a["fehler"])
        erg = dict(antworten=ant, zeit=datetime.now().strftime("%d.%m.%Y %H:%M"), basis=basis)
        status = [a.get("status") for a in ant.values() if a["fehler"]]
        gueltig = CACHE_SEK if not status else 180 if -1 in status else FEHLER_SEK
        ra = [a.get("retry_after") for a in ant.values() if a.get("status") == 429]
        if ra:
            try:
                gueltig = max(float(ra[0] or 60), FEHLER_SEK)
            except (TypeError, ValueError):
                gueltig = FEHLER_SEK
        if any(a.get("veraltet") for a in ant.values()):
            gueltig = min(gueltig, 180)
        erg["gueltig_sek"] = gueltig
        _SPEICHER[k] = (time.time(), erg)
        return erg


def daten() -> dict | None:
    """Alle Antworten (zwischengespeichert). None, wenn kein Schlüssel eingetragen ist."""
    basis, key = konfiguration()
    if not key:
        return None
    erzwingen = st.session_state.pop("sim_erzwingen", False)
    erg = _laden(basis, key, erzwingen)
    try:                                   # Update 39: Überzeugungsstufen der Dozenten-App übernehmen
        import dozent_schema as DS

        DS.ueberzeugung_anwenden((erg["antworten"].get("erwartungen") or {}).get("daten") or {})
    except Exception:  # noqa: BLE001
        pass
    return erg


def cache_daten(teil: str):
    """Antwort eines Bereichs der Dozenten-App aus dem Zwischenspeicher (ohne Netzwerk), sonst None."""
    basis, key = konfiguration()
    if not key:
        return None
    alt = _SPEICHER.get((basis, S.hashlib_sig(key)))
    return ((alt[1]["antworten"].get(teil) or {}).get("daten")) if alt else None


def _neu_laden_knopf():
    letzte = st.session_state.get("sim_neu_zeit", 0)
    rest = int(NEU_LADEN_SEK - (time.time() - letzte))
    if st.button("Neu laden", icon=":material/refresh:", disabled=rest > 0,
                 help="Holt die Zahlen sofort neu (sonst automatisch alle 5 Minuten)." if rest <= 0
                 else f"Wieder möglich in {rest} s (höchstens 60 Abrufe pro Minute)."):
        st.session_state["sim_erzwingen"] = True
        st.session_state["sim_neu_zeit"] = time.time()
        st.rerun()


# ---------------------------------------------------------------------------
# Formatierung
# ---------------------------------------------------------------------------
def _usd(x, d: int = 0) -> str:
    return "–" if x is None or pd.isna(x) else f"{ui.de(float(x), d)} USD"


def _pct(x, d: int = 2, vz: bool = False) -> str:
    return "–" if x is None or pd.isna(x) else f"{ui.de(float(x), d, vz)} %"


def _pp(x, d: int = 2) -> str:
    return "–" if x is None or pd.isna(x) else f"{ui.de(float(x), d, True)} Pp."


ROT, GRUEN = ui.TREND_FARBE["schlechter"], ui.TREND_FARBE["besser"]


def _farbe_wert(v: str) -> str:
    s = str(v)
    if s.startswith("−"):
        return f"color: {ROT}"
    if s.startswith("+") and not s.startswith("+0,00"):
        return f"color: {GRUEN}"
    return ""


def _zahl_spalte(df: pd.DataFrame, c, art: str) -> pd.Series:
    f = {"usd": lambda x: "–" if pd.isna(x) else ui.de(x, 0), "usd2": lambda x: "–" if pd.isna(x) else ui.de(x, 2),
         "usdv": lambda x: "–" if pd.isna(x) else ui.de(x, 0, True),
         "pct": lambda x: "–" if pd.isna(x) else ui.de(x, 2), "pctv": lambda x: "–" if pd.isna(x) else ui.de(x, 2, True),
         "stk": lambda x: "–" if pd.isna(x) else ui.de(x, 0 if float(x).is_integer() else 4)}[art]
    return pd.to_numeric(df[c], errors="coerce").map(f)


def _roh_anzeige(df: pd.DataFrame) -> pd.DataFrame:
    """Rohtabelle mit lesbaren Spaltennamen; Listen/None als Text."""
    d = df.copy()
    d.columns = [S.schoen(c) for c in d.columns]
    return d


# ---------------------------------------------------------------------------
# Einrichtungshinweis
# ---------------------------------------------------------------------------
def anleitung(fehlt: bool = True):
    if fehlt:
        st.info("Noch kein API-Schlüssel eingetragen. Sobald er in den Secrets steht, erscheinen hier die offiziellen Zahlen "
                "eures Teams aus der Dozenten-App.", icon=":material/key:")
    st.markdown(f"""
**So tragt ihr den Schlüssel ein (einmalig):**
1. [{APP_LINK}]({APP_LINK}) öffnen → bei eurer App auf **⋮** → **Settings** → **Secrets**.
2. **Ganz am Schluss** (nach allen bisherigen Zeilen) einfügen und den Schlüssel einsetzen:
```toml
[simulation]
api_key = "psk_…"
```
3. **Save changes** – die App startet neu, danach diese Seite neu öffnen.

Der Schlüssel gehört **nur** in die Secrets: nicht ins GitHub-Repo (es ist öffentlich), nicht in Dokumente oder Chats.
Er läuft am Ablaufdatum ab und kann vom Dozenten widerrufen werden – dann hier einen neuen eintragen.
""")


# ---------------------------------------------------------------------------
# Seite
# ---------------------------------------------------------------------------
def sim_bestand(abrufen: bool = False) -> dict | None:
    """Simulationsportfolio als Bestand: dict(pi, b, total, cash, datum, team). abrufen=False: nur aus dem Zwischenspeicher
    (kein Netzwerk), abrufen=True: notfalls laden. None ohne Schlüssel oder ohne Portfolio-Daten."""
    basis, key = konfiguration()
    if not key:
        return None
    if abrufen:
        try:
            erg = daten()
        except Exception:  # noqa: BLE001
            erg = None
    else:
        alt = _SPEICHER.get((basis, S.hashlib_sig(key)))
        erg = alt[1] if alt else None
    if not erg:
        return None
    return _sim_aus(erg)


def _sim_aus(erg: dict) -> dict | None:
    ant = erg["antworten"]
    p = (ant.get("portfolio") or {}).get("daten")
    if p is None:
        return None
    merk = erg.setdefault("_sim", {})
    sek_e, tr_e = st.session_state.get("_sim_tx_sektoren") or {}, st.session_state.get("_sim_tx_treasury") or {}
    mk = f"wert{len(sek_e)}_{len(tr_e)}"
    if mk in merk:
        return merk[mk]
    try:
        pi = S.portfolio_info(p)
        tab = st.session_state.get("_sim_tx_sektoren") or {}
        b = S.bestand_df(pi, None, sektor_ersatz=tab, treasury_ersatz=st.session_state.get("_sim_tx_treasury") or {})
        team = S.team_info((ant.get("team") or {}).get("daten"))
        total = pi.get("total")
        wert = dict(pi=pi, b=b, total=total, cash=pi.get("cash"), datum=pi.get("datum"), team=team) if total else None
    except Exception:  # noqa: BLE001
        wert = None
    merk[mk] = wert
    return wert


def seite(ctx, fred: dict | None = None, lade_kurse=None):
    ui.seitenkopf(NAME, "Unser offizielles Portfolio in der Simulation der FHGR (Dozenten-App): die wichtigsten Zahlen, wo "
                  "Handlungsbedarf besteht und wie es zu unserer Taktik, Sektorallokation und dem IPS passt.")
    try:                                   # Sektoren aus unseren Buchungen als Ersatz, falls die Dozenten-App keine liefert
        tx = PF.transaktionen(ctx.tabellen.get("transaktionen"))
        st.session_state["_sim_tx_sektoren"] = {str(t).upper().replace(".", "-"): s_ for t, s_ in zip(tx["ticker"], tx["sektor"]) if s_}
        st.session_state["_sim_tx_treasury"] = S.treasury_ersatz_aus_tx(tx)
    except Exception:  # noqa: BLE001
        pass
    try:
        _rueckgaengig_bereich(ctx, oben=True)          # Update 31.1: falsch gesetzte Kaufkurse sofort sichtbar und reparierbar
    except Exception:  # noqa: BLE001
        pass
    erg = daten()
    if erg is None:
        anleitung()
        return
    ant = erg["antworten"]
    fehler = {p: a for p, a in ant.items() if a["fehler"]}
    veraltet = {p: a for p, a in ant.items() if a.get("veraltet")}
    k1, k2 = st.columns([5, 1])
    with k1:
        ok = len(ant) - len(fehler)
        st.caption(f"Stand {erg['zeit']} · {ok}/{len(ant)} Bereiche geladen · Kurse = Schlusskurse der Simulation "
                   f"(«heute» = letzter abgeschlossener Handelstag) · automatisch neu alle {CACHE_SEK // 60} Minuten")
    with k2:
        _neu_laden_knopf()
    if veraltet:
        st.caption("Neu laden ging nicht für " + ", ".join(S.ENDPUNKTE[p] for p in veraltet) + " – gezeigt wird der letzte Stand.")
    if fehler:
        erste = next(iter(fehler.values()))
        if len(fehler) == len(ant):
            st.error(f"Die Dozenten-App hat nicht geantwortet: {erste['fehler']}", icon=":material/error:")
            if erste.get("status") == 401:
                anleitung(fehlt=False)
            return
        gruppen = {}
        for p, a in fehler.items():
            gruppen.setdefault(a["fehler"], []).append(S.ENDPUNKTE[p])
        st.warning("Nicht alle Bereiche geladen. " + " · ".join(f"{', '.join(n)}: {f}" for f, n in gruppen.items()),
                   icon=":material/warning:")

    g = lambda p: ant.get(p, {}).get("daten")  # noqa: E731

    def sicher(f, leer):
        try:
            return f()
        except Exception:  # noqa: BLE001
            return leer
    team = sicher(lambda: S.team_info(g("team")), {})
    pi = sicher(lambda: S.portfolio_info(g("portfolio")), None) if g("portfolio") is not None else None
    sim = sicher(lambda: _sim_aus(erg), None)
    perf_lang = sicher(lambda: S.renditen_lang(g("performance")), pd.DataFrame()) if g("performance") is not None else pd.DataFrame()
    perf_pf = sicher(lambda: S.renditen_breit(perf_lang, "Portfolio"), pd.DataFrame()) if len(perf_lang) else pd.DataFrame()
    try:
        _kopf_dozent(ctx, ant, team, pi, perf_pf, fred, lade_kurse)
    except Exception as e:  # noqa: BLE001
        st.caption(f"Kennzahlen nicht vollständig auswertbar ({type(e).__name__}).")
        sicher(lambda: _kopf(team, pi, perf_pf), None)

    hb = sicher(lambda: handlungsbedarf(ctx, sim, g("allokation")), {"liste": [], "fehler": "nicht auswertbar"})
    _zeige_handlungsbedarf(hb)
    if sim is not None:
        sicher(lambda: _auf_einen_blick(ctx, sim), None)

    namen = ["Positionen", "Heatmap", "Titel-Check", "Performance & Kennzahlen", "Taktik-Abgleich", "Sektoren", "Abgleich & Kurse",
             "KI-Analyse", "IPS & Erwartungen", "Benchmark", "Rohdaten"]
    try:        # Update 40: nur der gewählte Reiter wird gerechnet (Streamlit ≥ 1.51) → Heatmap und Titel-Check laden automatisch
        reiter, lazy = st.tabs(namen, key="sim_reiter", on_change="rerun"), True
    except TypeError:
        reiter, lazy = st.tabs(namen), False
    inhalte = [lambda: _tab_positionen(pi), lambda: _tab_heatmap(ctx, fred, lade_kurse, sim, lazy),
               lambda: _tab_titel(ctx, fred, lade_kurse, lazy),
               lambda: _tab_leistung(ctx, fred, lade_kurse, perf_lang, g("performance")),
               lambda: _tab_taktik(ctx, sim, team, g("allokation")),
               lambda: _tab_sektoren_neu(ctx, sim, g("sektoren"), g("allokation"), pi),
               lambda: _tab_abgleich_start(ctx, pi, team, g("performance")),
               lambda: _tab_ki(ctx, fred, lade_kurse), lambda: _tab_ips_erwartungen(ctx, g("ips"), g("erwartungen")),
               lambda: _tab_benchmark(ctx, g("benchmark")), lambda: _tab_rohdaten(erg)]
    for r, f in zip(reiter, inhalte):
        if lazy and getattr(r, "open", True) is False:
            continue
        with r:
            try:
                f()
            except Exception as e:  # noqa: BLE001 – unbekanntes Antwortformat darf die Seite nicht blockieren
                st.warning(f"Dieser Bereich konnte nicht ausgewertet werden ({type(e).__name__}: {str(e)[:160]}). "
                           "Die Originalantwort steht unter «Rohdaten».", icon=":material/warning:")


# ---------------------------------------------------------------------------
# Handlungsbedarf (gleiche Regeln wie das Monitoring → gleiche Fälle und E-Mails)
# ---------------------------------------------------------------------------
def _lage_sim(ctx, sim: dict) -> dict:
    return dict(tabellen=ctx.tabellen, fred=ctx.fred, kurse={}, ips=ctx.ips, alloc=ctx.alloc, sek_index=ctx.sek_index,
                sp500={}, b=sim["b"], total=float(sim["total"]), cash=float(sim["cash"] or 0.0), hat_tx=True, fehler=[])


def handlungsbedarf(ctx, sim: dict | None, allok) -> dict:
    """Alle Punkte mit Handlungsbedarf: Einhaltungsregeln des Monitorings auf das Simulationsportfolio angewendet
    (IPS-Bänder, Taktik, Duration, Titel-Maximum, Sektoren …), dazu Taktik in der Dozenten-App ≠ Dashboard und
    Abweichungen unseres Trackers."""
    import monitoring as M

    liste = []
    if sim is not None:
        s = M.schwellen(ctx.tabellen.get("einstellungen"))
        for x in M.signale_einhaltung(_lage_sim(ctx, sim), s, set()):
            liste.append(dict(stufe=x["stufe"], titel=x["titel"], text=x["text"], bereich=x["bereich"], hinweis=x.get("hinweis", "")))
    # Taktik in der Dozenten-App gegen die Taktik im Dashboard
    if allok is not None:
        kl = S.gewichte_breit(S.gewichte_lang(allok), "klasse")
        for k, key in (("Aktien", "aktien"), ("Treasuries", "anleihen"), ("Cash", "cash")):
            if "Ziel" in kl.columns and k in kl.index and pd.notna(kl.loc[k, "Ziel"]) and (ctx.alloc or {}).get(key) is not None:
                d = float(kl.loc[k, "Ziel"]) - float(ctx.alloc[key])
                if abs(d) >= 0.05:
                    liste.append(dict(stufe="Prüfen", titel=f"Taktik in der Dozenten-App: {k} {_pct(kl.loc[k, 'Ziel'])} statt "
                                      f"{_pct(ctx.alloc[key])}", text=f"Abweichung {_pp(d)} gegenüber der Taktik im Dashboard.",
                                      bereich="Allokation", hinweis="Prüfen, ob die Abgabe in der Dozenten-App dem Team-Beschluss "
                                      "entspricht, und eine der beiden Seiten anpassen."))
    # unser Tracker
    if sim is not None:
        try:
            eb = eigener_bestand(ctx)
            if eb["n_tx"]:
                ab = S.abgleich(sim["pi"]["positionen"], eb["positionen"])
                n = int(ab["Status"].isin(["Abweichung", "Nur Dozenten-App", "Nur unser Tracker"]).sum()) if len(ab) else 0
                if n:
                    liste.append(dict(stufe="Prüfen", titel=f"Unser Tracker weicht bei {n} Titel{'n' if n > 1 else ''} ab",
                                      text="Stückzahlen auf der Seite «Portfolio» stimmen nicht mit der Dozenten-App überein.",
                                      bereich="Allokation", hinweis="Reiter «Abgleich & Startkurse»."))
        except Exception:  # noqa: BLE001
            pass
    rang = {"Handeln": 0, "Prüfen": 1, "Info": 2}
    liste.sort(key=lambda x: (rang.get(x["stufe"], 3), x["bereich"], x["titel"]))
    return dict(liste=liste, fehler=None if sim is not None else "Portfolio-Daten fehlen")


FARBE_STUFE = {"Handeln": "#B93A32", "Prüfen": "#B7791F", "Info": "#1F4E8C"}


def _zeige_handlungsbedarf(hb: dict):
    import html as _h

    liste = hb["liste"]
    n = {k: sum(x["stufe"] == k for x in liste) for k in ("Handeln", "Prüfen", "Info")}
    kopf = " · ".join(f"<span style='color:{FARBE_STUFE[k]};font-weight:700'>{v} × {k}</span>" for k, v in n.items() if v)
    st.markdown(f"#### Handlungsbedarf {('&nbsp;&nbsp;' + kopf) if kopf else ''}", unsafe_allow_html=True)
    if hb.get("fehler") and not liste:
        st.info("Handlungsbedarf kann erst geprüft werden, wenn das Portfolio der Dozenten-App geladen ist.", icon=":material/info:")
        return
    if not liste:
        st.success("Kein Handlungsbedarf: Anlageklassen, Sektoren, Titel-Maximum und IPS-Grenzen sind eingehalten, und unser "
                   "Tracker stimmt mit der Dozenten-App überein.", icon=":material/check_circle:")
        return
    zeigen = [x for x in liste if x["stufe"] != "Info"]
    karten = []
    for x in zeigen[:12]:
        f = FARBE_STUFE.get(x["stufe"], "#556070")
        karten.append(
            f"<div style='border-left:4px solid {f};background:{f}0F;border-radius:6px;padding:8px 12px;margin:0 0 8px 0'>"
            f"<div style='display:flex;justify-content:space-between;gap:8px'><b>{_h.escape(x['titel'])}</b>"
            f"<span style='color:{f};font-weight:700;font-size:12px;white-space:nowrap'>{x['stufe']} · {_h.escape(x['bereich'])}</span></div>"
            f"<div style='font-size:13px;color:#3d4757;margin-top:2px'>{_h.escape(x['text'])}</div>"
            + (f"<div style='font-size:12px;color:#6B7685;margin-top:2px'>→ {_h.escape(x['hinweis'])}</div>" if x.get("hinweis") else "")
            + "</div>")
    c1, c2 = st.columns(2)
    mitte = (len(karten) + 1) // 2
    c1.markdown("".join(karten[:mitte]), unsafe_allow_html=True)
    c2.markdown("".join(karten[mitte:]), unsafe_allow_html=True)
    rest = len(zeigen) - 12
    if rest > 0 or n["Info"]:
        with st.expander(f"Alle Punkte ({len(liste)})"):
            st.dataframe(pd.DataFrame([{"Stufe": x["stufe"], "Bereich": x["bereich"], "Punkt": x["titel"], "Details": x["text"]}
                                       for x in liste]), hide_index=True, width="stretch")
    st.caption("Gleiche Regeln und Schwellen wie das Monitoring (Seite «Monitoring» → Schwellen). Mit dem GitHub-Secret "
               "«SIM_API_KEY» kommen diese Punkte auch per E-Mail: «Handeln» sofort, «Prüfen» im Tagesreport.")


def _ist_klassen(sim: dict) -> dict:
    b, t = sim["b"], float(sim["total"])
    return {"aktien": float(b.loc[b["klasse"] == "Aktie", "wert"].sum()) / t * 100,
            "anleihen": float(b.loc[b["klasse"] == "Treasury", "wert"].sum()) / t * 100,
            "cash": float(sim["cash"] or 0.0) / t * 100}


def _duration(sim: dict) -> float | None:
    t = sim["b"][(sim["b"]["klasse"] == "Treasury") & sim["b"]["duration"].notna()]
    return float((t["duration"] * t["wert"]).sum() / t["wert"].sum()) if len(t) and t["wert"].sum() else None


def _auf_einen_blick(ctx, sim: dict):
    ist, ips, alloc = _ist_klassen(sim), ctx.ips, ctx.alloc
    c1, c2 = st.columns([1, 1.25])
    with c1:
        st.markdown("##### Anlageklassen: Ist, Taktik, IPS-Band")
        namen = [("aktien", "Aktien"), ("anleihen", "Treasuries"), ("cash", "Cash")]
        y = [n for _, n in namen][::-1]
        fig = go.Figure()
        lo = [ips.get(f"{k}_min", 0) for k, _ in namen][::-1]
        hi = [ips.get(f"{k}_max", 100) for k, _ in namen][::-1]
        fig.add_trace(go.Bar(y=y, x=[h - l for l, h in zip(lo, hi)], base=lo, orientation="h", name="IPS-Band",
                             marker=dict(color="#C9D6E8"), width=0.7, hovertemplate="IPS %{base:.0f}–%{x:.0f} %<extra></extra>"))
        werte = [ist[k] for k, _ in namen][::-1]
        fig.add_trace(go.Bar(y=y, x=werte, orientation="h", name="Ist", marker=dict(color="#14325C"), width=0.32,
                             text=[f"{ui.de(v, 1)} %" for v in werte], textposition="outside",
                             hovertemplate="Ist %{x:.2f} %<extra></extra>"))
        tak = [float(alloc.get(k) or 0) for k, _ in namen][::-1]
        fig.add_trace(go.Scatter(y=y, x=tak, mode="markers", name="Taktik", marker=dict(symbol="line-ns", size=26,
                                 line=dict(width=3, color="#B7791F")), hovertemplate="Taktik %{x:.2f} %<extra></extra>"))
        fig.update_layout(barmode="overlay", height=230, margin=dict(l=8, r=30, t=8, b=8), xaxis=dict(range=[0, 100], ticksuffix=" %"),
                          legend=dict(orientation="h", y=-0.2), bargap=0.25)
        ui.zeige(fig)
        dur, d_t = _duration(sim), alloc.get("duration")
        st.caption(f"Duration der Treasuries {ui.de(dur, 2) + ' J.' if dur is not None else '– (Kupon/Fälligkeit nicht erkannt)'}"
                   f" · Taktik {ui.de(d_t, 1) if d_t is not None else '–'} J. · IPS {ui.de(ips.get('duration_min'), 0)}–"
                   f"{ui.de(ips.get('duration_max'), 0)} J.")
    with c2:
        st.markdown("##### Sektoren: Ist − Ziel (Pp. des Aktienteils)")
        a = sim["b"][sim["b"]["klasse"] == "Aktie"]
        sa = SK.lade_allokation(ctx.tabellen.get("sektor_allokation"))["sektoren"]
        p = SK.pruefe_portfolio(a[["ticker", "name", "sektor", "wert"]], float(sim["total"]), sa, ctx.sek_index["gewichte"],
                                float(alloc["aktien"]))
        d = p["sektoren"]
        x = [z["_diff"] if z["_diff"] is not None and not pd.isna(z["_diff"]) else z["_ist"] - z["_index"] for _, z in d.iterrows()]
        farben = [ui.FARBE.get(z["_stufe"], "#6B7685") for _, z in d.iterrows()]
        fig = go.Figure(go.Bar(y=d["Sektor"][::-1], x=x[::-1], orientation="h", marker=dict(color=farben[::-1]),
                               text=[f"{ui.de(v, 2, True)}" for v in x][::-1], textposition="outside",
                               customdata=list(zip(d["Ist"], d["Ziel"], d["Index"]))[::-1],
                               hovertemplate="%{y}: Ist %{customdata[0]} · Ziel %{customdata[1]} · Index %{customdata[2]}<extra></extra>"))
        m = max([abs(v) for v in x] + [1.2])
        fig.add_vrect(x0=-0.5, x1=0.5, fillcolor="#2F855A", opacity=0.08, line_width=0)
        fig.update_layout(height=330, margin=dict(l=8, r=30, t=8, b=8), xaxis=dict(range=[-m * 1.3, m * 1.3], ticksuffix=" Pp.",
                          zeroline=True, zerolinecolor="#556070"), showlegend=False)
        ui.zeige(fig)
        st.caption(f"Grün = innerhalb ±0,5 Pp., gelb bis ±1 Pp., rot darüber · {p['n'][L.GRUEN]}/11 Sektoren eingehalten · "
                   f"Aktienquote {ui.de(p['quote'], 2)} % (Taktik {ui.de(alloc['aktien'], 2)} %)")


def _farbig(x, txt: str) -> str:
    if x is None or pd.isna(x) or abs(float(x)) < 1e-9:
        return txt
    return f"<span style='color:{GRUEN if x > 0 else ROT}'>{txt}</span>"


def _usd_v(x, d: int = 2) -> str:
    return "–" if x is None or pd.isna(x) else ui.de(float(x), d, True)


def kennzahlen_dozent(ctx, ant: dict, team: dict, pi: dict | None, perf: pd.DataFrame) -> dict:
    """Kennzahlen wie in der Dozenten-App («Portfolio»-Kachel). Felder der App haben Vorrang; was die Schnittstelle nicht
    liefert, wird aus den Positionen bzw. unserem Tracker gerechnet (Schlüssel «quelle_tracker» nennt diese Felder)."""
    if pi is not None and pi.get("schema") == "v1":          # Update 39: alle Kacheln direkt aus der Dozenten-App
        import dozent_schema as DS

        return DS.kennzahlen(pi, team)
    p = (ant.get("portfolio") or {}).get("daten")
    alle = {k: (ant.get(k) or {}).get("daten") for k in ("portfolio", "performance", "team", "allokation")}

    def feld(*namen):
        for k in ("portfolio", "performance", "team", "allokation"):
            v = S.finde_tief(alle[k], [S.norm(n) for n in namen])
            if v is not None:
                return v
        return None
    tracker = set()
    total = pi.get("total") if pi else None
    pos = pi["positionen"] if pi else pd.DataFrame(columns=["klasse", "wert", "tag_usd"])
    aktien = float(pos.loc[pos["klasse"] == "Aktie", "wert"].sum()) if len(pos) else 0.0
    anleihen = float(pos.loc[pos["klasse"] == "Treasury", "wert"].sum()) if len(pos) else 0.0
    cash = pi.get("cash") if pi else None
    einz = S.zahl(feld("einzahlungen", "einzahlung", "eingezahlt", "deposits", "einlagen")) or team.get("startkapital")
    if einz is None:
        einz, _ = PF._einstellungen(ctx.tabellen.get("einstellungen"))
        tracker.add("einz")
    heute = S.zahl(feld("tagesgewinn", "tagesgewinnusd", "gewinnheute", "heuteusd", "tagesveraenderung", "daypnl"))
    if heute is None and pi is not None and pi.get("tag_usd") is not None:
        heute = pi["tag_usd"]
    heute_pct = S.zahl(feld("tagesgewinnprozent", "tagesgewinnpct", "tagesrendite", "renditeheute"))
    if heute_pct is not None and abs(heute_pct) < 0.5:
        heute_pct *= 100
    if heute_pct is None and heute is not None and total:
        heute_pct = heute / (total - heute) * 100 if total - heute else None
    gewinn = total - einz if total is not None and einz else None
    rang = S.zahl(feld("rang", "rank", "platz", "ranking", "rangteam"))
    teams = S.zahl(feld("anzahlteams", "teams", "teamsgesamt", "vonteams"))
    reserv = S.zahl(feld("reserviert", "davonreserviert", "reserved", "cashreserviert"))
    real = S.zahl(feld("realisiert", "realisiertergewinn", "realisiertusd", "realized"))
    zinsen = S.zahl(feld("zinsenundcoupons", "zinsenundkupons", "zinsen", "coupons", "kupons"))
    wg_a = S.zahl(feld("wertgewinnaktienoffen", "wertgewinnaktien", "unrealisiertaktien"))
    wg_t = S.zahl(feld("wertgewinnanleihenoffen", "wertgewinnanleihen", "unrealisiertanleihen"))
    twr = S.zahl(feld("twr", "twrgesamtportfolio", "timeweightedreturn"))
    mwr = S.zahl(feld("mwr", "mwrgesamtportfolio", "moneyweightedreturn", "irr"))
    if None in (real, zinsen, wg_a, wg_t):
        try:                                       # aus unserem Tracker (Einstand gleitend inkl. Marchzins)
            tx = PF.transaktionen(ctx.tabellen.get("transaktionen"))
            tpos, _, tr_real = PF.positionen(tx)
            if real is None:
                real, _ = tr_real, tracker.add("real")
            if zinsen is None:
                b = PF.bewerte(tpos, {}, ctx.fred, pd.Timestamp.today().normalize())
                zinsen = float(b["kupons_erhalten"].sum()) if "kupons_erhalten" in b else 0.0
                tracker.add("zinsen")
            ein = {S.titel_schluessel(q["klasse"], q["ticker"], q["name"]): float(q["einstand"]) for q in tpos.values()}
            for kl, name in (("Aktie", "wg_a"), ("Treasury", "wg_t")):
                if (wg_a if name == "wg_a" else wg_t) is not None or not len(pos):
                    continue
                teil = pos[pos["klasse"] == kl]
                w, e_ = 0.0, 0.0
                for _, r in teil.iterrows():
                    k = S.titel_schluessel(kl, r["ticker"], r["name"], r.get("isin"))
                    if k in ein and pd.notna(r["wert"]):
                        w += float(r["wert"])
                        e_ += ein[k]
                if e_:
                    if name == "wg_a":
                        wg_a = w - e_
                    else:
                        wg_t = w - e_
                    tracker.add(name)
        except Exception:  # noqa: BLE001
            pass

    def r_(seite, per):
        try:
            v = perf.loc["Gesamtportfolio", (seite, per)]
            return None if pd.isna(v) else float(v)
        except (KeyError, TypeError, AttributeError):
            return None
    if twr is not None and abs(twr) < 0.5:
        twr *= 100
    if mwr is not None and abs(mwr) < 0.5:
        mwr *= 100
    if twr is None:
        twr = r_("Composite", "Seit Start") if r_("Composite", "Seit Start") is not None else (gewinn / einz * 100 if gewinn is not None and einz else None)
        tracker.add("twr")
    if mwr is None:
        mwr = gewinn / einz * 100 if gewinn is not None and einz else None
        tracker.add("mwr")
    return dict(total=total, einz=einz, heute=heute, heute_pct=heute_pct, gewinn=gewinn,
                gewinn_pct=gewinn / einz * 100 if gewinn is not None and einz else None, rang=rang, teams=teams,
                aktien=aktien, anleihen=anleihen, cash=cash, reserviert=reserv,
                wertschriften=(total - cash) if total is not None and cash is not None else aktien + anleihen,
                wg_a=wg_a, wg_t=wg_t, real=real, zinsen=zinsen, twr=twr, mwr=mwr, quelle_tracker=tracker,
                datum=pi.get("datum") if pi else None)


def _benchmark_vergleich(ctx, perf: pd.DataFrame, k: dict, fred, lade_kurse) -> dict:
    """Rendite unseres Portfolios gegen die Benchmark (50 % S&P 500 / 50 % Treasuries): seit Start, Monat, heute.
    Zuerst aus der Dozenten-App, sonst aus unserem Tracker (gleiche Benchmark wie im Dashboard)."""
    out = {}
    for per in ("Seit Start", "Monat", "Heute"):
        try:
            c, b = perf.loc["Gesamtportfolio", ("Composite", per)], perf.loc["Gesamtportfolio", ("Benchmark", per)]
            if pd.notna(c) and pd.notna(b):
                out[per] = (float(c), float(b), "Dozenten-App")
        except (KeyError, TypeError, AttributeError):
            pass
    if "Seit Start" not in out and lade_kurse is not None:
        ss = st.session_state
        merk = ss.get("sim_bm_tracker")
        heute = f"{pd.Timestamp.today():%Y-%m-%d}"
        if not merk or merk[0] != heute:
            try:
                import leistung as LS

                d = LS._realisiert(ctx, fred if fred is not None else ctx.fred, lade_kurse)
                merk = (heute, d)
                ss["sim_bm_tracker"] = merk
            except Exception:  # noqa: BLE001
                merk = (heute, None)
        d = merk[1]
        if d is not None and len(d["r_p"]):
            rp, rb = d["r_p"], d["r_b"]
            out.setdefault("Seit Start", (float((1 + rp).prod() - 1) * 100, float((1 + rb).prod() - 1) * 100, "unser Tracker"))
            m0 = pd.Timestamp.today().normalize().replace(day=1)
            pm, bm = rp[rp.index >= m0], rb[rb.index >= m0]
            if len(pm):
                out.setdefault("Monat", (float((1 + pm).prod() - 1) * 100, float((1 + bm).prod() - 1) * 100, "unser Tracker"))
            out.setdefault("Heute", (float(rp.iloc[-1]) * 100, float(rb.iloc[-1]) * 100, "unser Tracker"))
    return out


def _kopf_dozent(ctx, ant: dict, team: dict, pi: dict | None, perf: pd.DataFrame, fred=None, lade_kurse=None):
    """Kopf wie die Portfolio-Kachel der Dozenten-App, darunter der Vergleich mit der Benchmark."""
    import html as _h

    k = kennzahlen_dozent(ctx, ant, team, pi, perf)
    stern = lambda n: "*" if n in k["quelle_tracker"] else ""  # noqa: E731
    chip = lambda x, txt: (f"<span style='display:inline-block;padding:3px 10px;border-radius:999px;font-size:0.85rem;"  # noqa: E731
                           f"font-weight:600;background:{(GRUEN if (x or 0) >= 0 else ROT)}1A;color:{GRUEN if (x or 0) >= 0 else ROT};"
                           f"margin-right:6px'>{txt}</span>")
    seit_chip = chip(k["gewinn_pct"], (ui.de(k["gewinn_pct"], 2, True) + " % seit Start") if k["gewinn_pct"] is not None else "– seit Start")
    gross = (f"<div style='font-size:0.85rem;color:#556070'>Gesamtvermögen</div>"
             f"<div style='font-size:2.5rem;font-weight:700;letter-spacing:-0.5px;line-height:1.15'>"
             f"<span style='font-size:1rem;color:#6B7685;margin-right:6px'>USD</span>{ui.de(k['total'], 2) if k['total'] is not None else '–'}</div>"
             f"<div style='margin-top:8px'>{seit_chip}"
             + (chip(k['heute'], f"Heute {_usd_v(k['heute'])} USD ({ui.de(k['heute_pct'], 2, True)} %)") if k['heute'] is not None else "")
             + "</div>")
    karte = "background:#fff;border:1px solid #E3E8EF;border-radius:12px;padding:16px 20px"
    if k["rang"] is not None:
        c1, c2 = st.columns([3, 1])
        c1.markdown(f"<div style='{karte}'>{gross}</div>", unsafe_allow_html=True)
        c2.markdown(f"<div style='{karte};height:100%'><div style='font-size:0.85rem;color:#556070'>Rang</div>"
                    f"<div style='font-size:2.5rem;font-weight:700'>{int(k['rang'])}.<span style='font-size:1rem;font-weight:400;color:#556070'>"
                    f"{' von ' + str(int(k['teams'])) + ' Teams' if k['teams'] else ''}</span></div></div>", unsafe_allow_html=True)
    else:
        st.markdown(f"<div style='{karte}'>{gross}</div>", unsafe_allow_html=True)
    # Aufteilung
    t = k["total"] or (k["aktien"] + k["anleihen"] + (k["cash"] or 0))
    if t:
        a_, b_, c_ = k["aktien"] / t * 100, k["anleihen"] / t * 100, (k["cash"] or 0) / t * 100
        st.markdown(
            f"<div style='{karte};margin-top:12px'><div style='font-size:0.9rem;color:#3d4757;margin-bottom:8px'>Aufteilung: Aktien "
            f"{ui.de(k['aktien'], 2)}, Anleihen {ui.de(k['anleihen'], 2)}, Cash {ui.de(k['cash'] or 0, 2)} (USD)</div>"
            f"<div style='display:flex;height:12px;border-radius:6px;overflow:hidden;gap:2px'>"
            f"<div style='width:{a_}%;background:#14325C'></div><div style='width:{b_}%;background:#7A9CC6'></div>"
            f"<div style='width:{c_}%;background:#C9D6E8'></div></div>"
            f"<div style='font-size:0.85rem;color:#556070;margin-top:8px'><span style='color:#14325C'>■</span> Aktien {ui.de(a_, 1)} % &nbsp; "
            f"<span style='color:#7A9CC6'>■</span> Anleihen {ui.de(b_, 1)} % &nbsp; <span style='color:#C9D6E8'>■</span> Cash {ui.de(c_, 1)} %</div></div>",
            unsafe_allow_html=True)
        st.write("")
    ui.kopf_kpis([("Cash (USD)", ui.de(k["cash"], 2) if k["cash"] is not None else "–", ""),
                  ("Davon reserviert (USD)", ui.de(k["reserviert"], 2) if k["reserviert"] is not None else "–", ""),
                  ("Wertschriften (USD)", ui.de(k["wertschriften"], 2), ""),
                  ("Einzahlungen (USD)", ui.de(k["einz"], 2) + stern("einz") if k["einz"] else "–", "")])
    ui.kopf_kpis([("Tagesgewinn (USD)", _farbig(k["heute"], _usd_v(k["heute"])), ""),
                  ("Tagesgewinn (%)", _farbig(k["heute_pct"], _pct(k["heute_pct"], 2, True)), ""),
                  ("Total Gewinn (USD)", _farbig(k["gewinn"], _usd_v(k["gewinn"])), ""),
                  ("Total Gewinn (%)", _farbig(k["gewinn_pct"], _pct(k["gewinn_pct"], 2, True)), ""),
                  ("Wertgewinn Aktien, offen (USD)", _farbig(k["wg_a"], _usd_v(k["wg_a"]) + stern("wg_a")), "")])
    ui.kopf_kpis([("Wertgewinn Anleihen, offen (USD)", _farbig(k["wg_t"], _usd_v(k["wg_t"]) + stern("wg_t")), ""),
                  ("Realisiert (USD)", _farbig(k["real"], _usd_v(k["real"]) + stern("real")), ""),
                  ("Zinsen und Coupons (USD)", _farbig(k["zinsen"], (ui.de(k["zinsen"], 2) if k["zinsen"] is not None else "–") + stern("zinsen")), ""),
                  ("TWR Gesamtportfolio", _farbig(k["twr"], _pct(k["twr"], 2, True) + stern("twr")), ""),
                  ("MWR Gesamtportfolio", _farbig(k["mwr"], _pct(k["mwr"], 2, True) + stern("mwr")), "")])
    if k.get("schema") == "v1":
        st.caption(f"Alle Werte direkt aus der Dozenten-App (Stand {_stand_txt(k.get('datum'))}; Kurse = letzte Kurse der Simulation, "
                   "die Webseite der App kann wenige Minuten neuer sein). TWR und MWR = Total Gewinn in %, solange ausser dem "
                   "Startkapital keine Ein- oder Auszahlungen erfolgen. Den Rang liefert die Schnittstelle nicht (andere Teams "
                   "sind ausgeschlossen)." + (f" Ohne Tageskurs: {', '.join(map(str, k['unvollstaendig']))}." if k.get("unvollstaendig") else ""))
    elif k["quelle_tracker"]:
        st.caption("* Liefert die Schnittstelle der Dozenten-App nicht direkt – gerechnet aus den Positionen der Dozenten-App und unserem "
                   "Tracker (Einstand gleitend inkl. Marchzins). Stimmt der Tracker mit der Transaktionsliste überein (Reiter «Abgleich & "
                   "Kurse»), sind die Werte gleich wie in der Dozenten-App." + ("" if k["rang"] is not None else " Rang: nicht über die Schnittstelle verfügbar."))

    # Benchmark-Vergleich
    bv = _benchmark_vergleich(ctx, perf, k, fred, lade_kurse)
    if not bv:
        return
    st.markdown("#### Wir gegen die Benchmark")
    quelle = {q for _, _, q in bv.values()}
    karten = []
    for per, titel in (("Seit Start", "Seit Start"), ("Monat", "Diesen Monat"), ("Heute", "Heute")):
        if per not in bv:
            continue
        c, b, _ = bv[per]
        d = c - b
        f = GRUEN if d >= 0 else ROT
        satz = (f"Wir liegen <b style='color:{f}'>{ui.de(abs(d), 2)} Pp. {'vor' if d >= 0 else 'hinter'}</b> der Benchmark."
                if abs(d) >= 0.005 else "Gleichauf mit der Benchmark.")
        m = max(abs(c), abs(b), 0.01)
        balken = lambda v, farbe: (f"<div style='display:flex;align-items:center;gap:8px;margin:3px 0'>"  # noqa: E731
                                   f"<div style='flex:1;background:#F1F4F8;height:10px;border-radius:5px;position:relative'>"
                                   f"<div style='position:absolute;left:50%;top:0;bottom:0;width:1px;background:#9AA5B5'></div>"
                                   f"<div style='position:absolute;{'left:50%' if v >= 0 else f'right:50%'};width:{abs(v) / m * 50:.1f}%;"
                                   f"top:0;bottom:0;background:{farbe};border-radius:5px'></div></div></div>")
        karten.append(
            f"<div style='{karte}'><div style='font-size:0.8rem;color:#556070;text-transform:uppercase;letter-spacing:0.4px'>{titel}</div>"
            f"<div style='display:flex;justify-content:space-between;margin-top:8px'><span>Unser Portfolio</span>"
            f"<b style='color:{GRUEN if c >= 0 else ROT}'>{ui.de(c, 2, True)} %</b></div>{balken(c, '#14325C')}"
            f"<div style='display:flex;justify-content:space-between'><span>Benchmark</span><b>{ui.de(b, 2, True)} %</b></div>{balken(b, '#9AA5B5')}"
            f"<div style='margin-top:8px;font-size:0.92rem'>{satz}</div></div>")
    st.markdown(f"<div style='display:grid;grid-template-columns:repeat({len(karten)},minmax(0,1fr));gap:14px'>{''.join(karten)}</div>",
                unsafe_allow_html=True)
    st.caption("Benchmark = Strategie des Dozenten: 50 % S&P 500 und 50 % US-Treasuries. «Vor der Benchmark» heisst: unser Portfolio "
               "hat im Zeitraum mehr Rendite gebracht als diese Mischung. Quelle: " + " / ".join(sorted(quelle)) + ".")
    st.write("")


def _stand_txt(x) -> str:
    """ISO-Zeit der App (UTC) → «03.12.2026 17:30» Schweizer Zeit."""
    try:
        t = pd.Timestamp(str(x))
        if t.tzinfo is not None:
            t = t.tz_convert("Europe/Zurich")
        return f"{t:%d.%m.%Y %H:%M}"
    except Exception:  # noqa: BLE001
        return str(x or "–")


def _kopf(team: dict, pi: dict | None, perf: pd.DataFrame):
    def r(seite, per):
        try:
            return perf.loc["Gesamtportfolio", (seite, per)]
        except (KeyError, TypeError):
            return None
    items = []
    if pi:
        sk = team.get("startkapital")
        sub = f"Stand {pi['datum']}" if pi.get("datum") else ""
        if sk and pi.get("total"):
            sub += (" · " if sub else "") + f"seit Start {_usd(pi['total'] - sk)}"
        items.append(("Gesamtvermögen", _usd(pi.get("total")), sub))
    for per, titel in (("Seit Start", "Rendite seit Start"), ("Monat", "Rendite im Monat"), ("Heute", "Rendite heute")):
        c, b = r("Composite", per), r("Benchmark", per)
        if c is not None or b is not None:
            d = r("Differenz", per)
            items.append((titel, _pct(c, 2, True), f"Benchmark {_pct(b, 2, True)} · Differenz {_pp(d)}"))
    if pi:
        anteil = pi["cash"] / pi["total"] * 100 if pi.get("cash") is not None and pi.get("total") else None
        items.append(("Cash", _usd(pi.get("cash")), f"{_pct(anteil)} des Vermögens" if anteil is not None else ""))
        items.append(("Positionen", str(pi["anzahl"]), f"Tagesänderung {_usd(pi['tag_usd'])}" if pi.get("tag_usd") is not None else ""))
    if items:
        ui.kopf_kpis(items[:6])


# ---------------------------------------------------------------------------
# Reiter: Taktik-Abgleich, Sektoren, Abgleich & Startkurse, KI-Analyse
# ---------------------------------------------------------------------------
def _ampel(stufe: str) -> str:
    return f"● {stufe}"


def _tab_taktik(ctx, sim: dict | None, team: dict, allok):
    if sim is None:
        st.info("Erst mit den Portfolio-Daten der Dozenten-App verfügbar.")
        return
    import monitoring as M

    s = M.schwellen(ctx.tabellen.get("einstellungen"))
    ist, ips, alloc, total = _ist_klassen(sim), ctx.ips, ctx.alloc, float(sim["total"])
    tol_ips = ips.get("rebal_toleranz", 5.0)
    kl_app = pd.DataFrame()
    if allok is not None:
        kl_app = S.gewichte_breit(S.gewichte_lang(allok), "klasse")
    st.markdown("##### Anlageklassen")
    if alloc.get("quelle") != "Team":
        st.caption("Hinweis: Die Taktik im Dashboard ist noch nicht vom Team beschlossen (Seite «Taktik») – verglichen wird mit dem "
                   "aktuellen Entwurf; das Monitoring meldet Taktik-Abweichungen erst nach dem Beschluss.")
    zeilen = []
    for k, name, k_app in (("aktien", "Aktien", "Aktien"), ("anleihen", "Treasuries", "Treasuries"), ("cash", "Cash", "Cash")):
        soll, w = float(alloc.get(k) or 0), ist[k]
        lo, hi = ips.get(f"{k}_min"), ips.get(f"{k}_max")
        d = w - soll
        if lo is not None and hi is not None and not lo - 1e-6 <= w <= hi + 1e-6:
            stufe, txt = L.ROT, "ausserhalb IPS"
        elif abs(d) >= tol_ips:
            stufe, txt = L.ROT, "Rebalancing laut IPS"
        elif abs(d) >= s["taktik_tol"]:
            stufe, txt = L.GELB, "prüfen"
        else:
            stufe, txt = L.GRUEN, "ok"
        app_z = kl_app.loc[k_app, "Ziel"] if "Ziel" in kl_app.columns and k_app in kl_app.index else None
        zeilen.append({"Klasse": name, "Ist": _pct(w), "Taktik (Dashboard)": _pct(soll), "Ist − Taktik": _pp(d),
                       "Betrag bis zur Taktik": f"{ui.de(-d / 100 * total, 0, True)} USD",
                       "IPS-Band": f"{ui.de(lo, 0)}–{ui.de(hi, 0)} %" if lo is not None else "–",
                       "Taktik in der Dozenten-App": _pct(app_z) if app_z is not None and pd.notna(app_z) else "–",
                       "Prüfung": f"{_ampel(stufe)} {txt}"})
    df = pd.DataFrame(zeilen)
    st.dataframe(df.style.map(lambda v: f"color:{ui.FARBE[L.ROT]};font-weight:600" if L.ROT in str(v) else
                              f"color:{ui.FARBE[L.GELB]};font-weight:600" if L.GELB in str(v) else
                              f"color:{ui.FARBE[L.GRUEN]}" if L.GRUEN in str(v) else "", subset=["Prüfung"])
                 .map(_farbe_wert, subset=["Ist − Taktik"]), hide_index=True, width="stretch")
    st.caption(f"Prüfen ab ±{ui.de(s['taktik_tol'], 1)} Pp. Abweichung, Rebalancing laut IPS ab ±{ui.de(tol_ips, 1)} Pp. "
               "«Betrag bis zur Taktik»: + kaufen, − verkaufen.")
    c1, c2, c3 = st.columns(3)
    dur = _duration(sim)
    c1.metric("Duration Treasuries", f"{ui.de(dur, 2)} J." if dur is not None else "–",
              f"Taktik {ui.de(alloc.get('duration'), 1)} J. · IPS {ui.de(ips.get('duration_min'), 0)}–{ui.de(ips.get('duration_max'), 0)} J.",
              delta_color="off")
    a = sim["b"][sim["b"]["klasse"] == "Aktie"]
    nmin = ips.get("aktien_anzahl_min")
    c2.metric("Anzahl Aktien", len(a), f"IPS mindestens {ui.de(nmin, 0)}" if nmin else None, delta_color="off")
    tmax = ips.get("titel_max")
    gr = (a["wert"] / total * 100).max() if len(a) else None
    c3.metric("Grösster Titel", f"{ui.de(gr, 2)} %" if gr is not None else "–",
              (a.loc[a["wert"].idxmax(), "ticker"] + (f" · IPS-Maximum {ui.de(tmax, 1)} %" if tmax else " · IPS-Maximum noch offen"))
              if len(a) else None, delta_color="off")
    if len(a):
        with st.expander("Grösste Titel (Anteil am Gesamtvermögen)"):
            top = a.assign(g=a["wert"] / total * 100).sort_values("g", ascending=False).head(15)
            st.dataframe(pd.DataFrame({"Ticker": top["ticker"], "Name": top["name"], "Sektor": top["sektor"],
                                       "% Gesamt": top["g"].map(lambda x: ui.de(x, 3)),
                                       "Über Maximum": ["ja" if tmax and g > tmax else "" for g in top["g"]]}),
                         hide_index=True, width="stretch")
    st.markdown("##### Sektoren gegen unsere Sektorallokation")
    st.caption("Ausführlich im Reiter «Sektoren». Die Taktik-Seite zeigt die Ziele, die hier geprüft werden.")


def taktik_box(ctx, taktik: dict, monat: str, gespeichert: bool = True):
    """Auf der Seite «Taktik»: Ist des Simulationsportfolios gegen die Taktik (Klassen und Sektoren in % des Vermögens) und
    gegen die in der Dozenten-App hinterlegte Taktik. Lädt nichts neu (nur Zwischenspeicher)."""
    sim = sim_bestand(abrufen=False)
    if sim is None:
        if konfiguration()[1]:
            st.caption(f"Abgleich mit dem {NAME}: erst nach dem Öffnen der Seite «{NAME}» verfügbar.")
        return
    basis, key = konfiguration()
    alt = _SPEICHER.get((basis, S.hashlib_sig(key)))
    allok = (alt[1]["antworten"].get("allokation") or {}).get("daten") if alt else None
    lang = S.gewichte_lang(allok) if allok is not None else pd.DataFrame(columns=["art"])
    app_k = S.gewichte_breit(lang, "klasse") if len(lang) else pd.DataFrame()
    app_s = S.gewichte_breit(lang, "sektor") if len(lang) else pd.DataFrame()
    ist, total = _ist_klassen(sim), float(sim["total"])
    a = sim["b"][sim["b"]["klasse"] == "Aktie"]
    ist_s = (a.groupby("sektor")["wert"].sum() / total * 100).to_dict() if len(a) else {}
    zeilen = []
    for k, name in (("aktien", "Aktien"), ("anleihen", "Treasuries"), ("cash", "Cash")):
        z = taktik.get(k)
        app = app_k.loc[name, "Ziel"] if "Ziel" in app_k.columns and name in app_k.index else None
        zeilen.append(dict(Bereich=name, Taktik=z, App=app, Ist=ist[k]))
    for s_ in C.SEKTOREN:
        z = (taktik.get("sektoren") or {}).get(s_)
        app = app_s.loc[s_, "Ziel"] if "Ziel" in app_s.columns and s_ in app_s.index else None
        zeilen.append(dict(Bereich=f"  {s_}", Taktik=z, App=app, Ist=ist_s.get(s_, 0.0)))
    d = pd.DataFrame(zeilen)
    with st.expander(f"Abgleich mit dem {NAME} (Ist laut Dozenten-App, Stand {sim.get('datum') or '–'})",
                     icon=":material/verified:", expanded=True):
        if not gespeichert:
            st.caption(f"Für {monat} ist noch keine Taktik gespeichert – verglichen wird mit den Eingaben oben (Sektoren erst nach dem Speichern).")
        anz = pd.DataFrame({"Klasse / Sektor": d["Bereich"],
                            f"Taktik {monat} (Dashboard)": d["Taktik"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 3)),
                            "Taktik in der Dozenten-App": d["App"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 3)),
                            f"Ist {NAME}": d["Ist"].map(lambda x: ui.de(x, 3)),
                            "Ist − Taktik": [_pp(i - t_) if t_ is not None and pd.notna(t_) else "–" for i, t_ in zip(d["Ist"], d["Taktik"])]})
        st.dataframe(anz.style.map(_farbe_wert, subset=["Ist − Taktik"]), hide_index=True, width="stretch", height=38 + 35 * len(anz))
        st.caption("Alle Werte in % des Gesamtvermögens (wie in der Dozenten-App). Details, Handlungsbedarf und E-Mails: Seite "
                   f"«{NAME}».")


def _tab_sektoren_neu(ctx, sim: dict | None, sek, allok, pi):
    if sim is not None:
        a = sim["b"][sim["b"]["klasse"] == "Aktie"]
        SK.zeige_pruefung(ctx, a[["ticker", "name", "sektor", "wert"]], float(sim["total"]),
                          titel=f"Sektoren: {NAME} gegen unsere Sektorallokation", key="sim")
    else:
        st.info("Erst mit den Portfolio-Daten der Dozenten-App verfügbar.")
    with st.expander("Angaben der Dozenten-App je Sektor (Ist/Ziel, Benchmark, Titel)"):
        _tab_sektoren(ctx, sek, allok, pi)


def _tab_titel(ctx, fred, lade_kurse, auto: bool = False):
    import leistung as LS

    if lade_kurse is None:
        st.info("Titel-Check ist hier nicht verfügbar.")
        return
    LS.titel_check(ctx, fred if fred is not None else ctx.fred, lade_kurse, key="simtc", auto=auto)


def _tab_heatmap(ctx, fred, lade_kurse, sim, auto: bool = True):
    import heatmap as HM

    HM.bereich(ctx, fred if fred is not None else ctx.fred, lade_kurse, key="simhm", tc_key="simtc", sim=sim, auto=auto)


def _tab_leistung(ctx, fred, lade_kurse, perf_lang, perf):
    import leistung as LS

    if lade_kurse is not None:
        LS.performance_bereich(ctx, fred if fred is not None else ctx.fred, lade_kurse, key="simperf")
    with st.expander("Renditen laut Dozenten-App (Gesamtportfolio, Klassen, Sektoren, Titel)"):
        _tab_performance(perf_lang, perf)


def _tab_ki(ctx, fred, lade_kurse):
    import ki_portfolio as KP

    if lade_kurse is None:
        st.info("KI-Analyse ist hier nicht verfügbar.")
        return
    KP.bereich_portfolio(ctx, fred if fred is not None else ctx.fred, lade_kurse, fest=KP.SIM)


def _tab_abgleich_start(ctx, pi, team, perf):
    _tab_abgleich(ctx, pi, team)
    st.divider()
    st.markdown("#### Kurse und Trades aus der Transaktionsliste der Dozenten-App übernehmen")
    import_bereich(ctx, key="sim_imp")
    st.divider()
    _rueckgaengig_bereich(ctx)


def _roh_tx(ctx) -> pd.DataFrame:
    roh = ctx.tabellen.get("transaktionen")
    if roh is None or roh.empty:
        return pd.DataFrame()
    return roh.sort_values("zeit").drop_duplicates("id", keep="last").set_index("id", drop=False)


def _leer(v):
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) or str(v) in ("nan", "NaT", "None") else v


MARKE_KURS = f" · Kurs an {NAME} angeglichen (vorher "
MARKE_KURS_ALT = f"Kurs an {NAME} angeglichen (vorher "
MARKE_BUCHUNG = f"Nachgebucht aus dem {NAME}"


MARKE_STUECK = f"Stück an {NAME} angeglichen (vorher "
MARKE_TAG = f"Handelstag laut {NAME} (vorher "
MARKE_STORNO = f"Storniert beim Abgleich mit dem {NAME}"


def _erstes(notiz: str, marke: str) -> str | None:
    m = re.search(re.escape(marke) + r"([^)]*)\)", notiz)          # erste Änderung = ursprünglicher Wert
    return m.group(1).strip() if m else None


def _notiz_vorher(notiz: str) -> str:
    """Notiz ohne die Zusätze aus der Dozenten-App (alles ab dem ersten Zusatz, Trade-IDs entfernt)."""
    pos = [notiz.find(m) for m in (MARKE_KURS_ALT, MARKE_STUECK, MARKE_TAG, MARKE_STORNO) if m in notiz]
    n = notiz[:min(pos)] if pos else notiz
    return re.sub(r"\s*\[TR-[A-Za-z0-9-]+\]", "", n).strip(" ·")


def rueckgaengig_liste(tabellen: dict) -> pd.DataFrame:
    """Alle Änderungen aus der Dozenten-App (Startkurse übernehmen, Buchen, Import der Transaktionsliste), mit dem Zustand
    davor. Spalten: id, aktion, ticker, klasse, menge, kurs_jetzt, kurs_vorher, menge_vorher, datum_vorher, betrag_jetzt,
    betrag_vorher, auffaellig."""
    roh = tabellen.get("transaktionen")
    spalten = ["id", "aktion", "ticker", "klasse", "menge", "kurs_jetzt", "kurs_vorher", "menge_vorher", "datum_vorher",
               "betrag_jetzt", "betrag_vorher", "auffaellig"]
    if roh is None or roh.empty:
        return pd.DataFrame(columns=spalten)
    d = roh.sort_values("zeit").drop_duplicates("id", keep="last")
    zeilen = []
    for _, r in d.iterrows():
        notiz = str(r.get("notiz") or "")
        storno = str(r.get("storniert")).strip() in ("1", "1.0", "True")
        menge, kurs = S.zahl(r["menge"]) or 0.0, S.zahl(r["kurs"]) or 0.0
        f = 100 if str(r["klasse"]) == "Treasury" else 1
        basis = dict(id=r["id"], ticker=r["ticker"], klasse=r["klasse"], menge=menge, kurs_jetzt=kurs, kurs_vorher=None,
                     menge_vorher=None, datum_vorher=None, betrag_jetzt=menge * kurs / f, auffaellig=False)
        if storno:
            if MARKE_STORNO in notiz:
                zeilen.append(dict(basis, aktion="Storno aufheben", betrag_vorher=menge * kurs / f, betrag_jetzt=0.0))
            continue
        kv = S.zahl(_erstes(notiz, MARKE_KURS_ALT)) if MARKE_KURS_ALT in notiz else None
        mv = S.zahl(_erstes(notiz, MARKE_STUECK)) if MARKE_STUECK in notiz else None
        dv = _erstes(notiz, MARKE_TAG) if MARKE_TAG in notiz else None
        if kv is not None or mv is not None or dv:
            k0, m0 = kv if kv is not None else kurs, mv if mv is not None else menge
            if abs(k0 - kurs) < 1e-9 and abs(m0 - menge) < 1e-9 and not dv:
                continue
            zeilen.append(dict(basis, aktion="Zurücksetzen", kurs_vorher=kv, menge_vorher=mv, datum_vorher=dv,
                               betrag_vorher=m0 * k0 / f, auffaellig=bool(kv) and not (0.6 <= (kurs / kv) <= 1.6)))
        elif notiz.startswith(MARKE_BUCHUNG):
            zeilen.append(dict(basis, aktion="Buchung stornieren", betrag_vorher=0.0))
    return pd.DataFrame(zeilen, columns=spalten)


def rueckgaengig_zeilen(tabellen: dict, ids: list, person: str) -> list[dict]:
    roh = tabellen.get("transaktionen")
    d = roh.sort_values("zeit").drop_duplicates("id", keep="last").set_index("id", drop=False)
    liste = rueckgaengig_liste(tabellen).set_index("id", drop=False)
    out = []
    for i in ids:
        if i not in d.index or i not in liste.index:
            continue
        z = {c: _leer(v) for c, v in d.loc[i].to_dict().items()}
        a = liste.loc[i]
        notiz = str(z.get("notiz") or "")
        if a["aktion"] == "Zurücksetzen":
            if a["kurs_vorher"] is not None and pd.notna(a["kurs_vorher"]):
                z["kurs"] = a["kurs_vorher"]
            if a["menge_vorher"] is not None and pd.notna(a["menge_vorher"]):
                z["menge"] = a["menge_vorher"]
            if a["datum_vorher"]:
                z["datum"] = pd.to_datetime(a["datum_vorher"], dayfirst=True).date().isoformat()
            z.update(zeit=jetzt(), person=person, notiz=_notiz_vorher(notiz), storniert="")
        elif a["aktion"] == "Storno aufheben":
            z.update(zeit=jetzt(), person=person, notiz=_notiz_vorher(notiz), storniert="")
        else:
            z.update(zeit=jetzt(), person=person, storniert="1")
        out.append(z)
    return out


def _rueckgaengig_bereich(ctx, oben: bool = False):
    """Rückgängig für alle Änderungen aus «Startkurse übernehmen» / «Buchen». oben=True: nur bei auffälligen Änderungen,
    als Warnung oben auf der Seite."""
    liste = rueckgaengig_liste(ctx.tabellen)
    if not len(liste):
        if not oben:
            st.caption("Keine Änderungen aus der Dozenten-App aktiv.")
        return
    auff = liste[liste["auffaellig"]]
    if oben and not len(auff):
        return
    wirkung = float((liste["betrag_jetzt"] - liste["betrag_vorher"]).sum())
    if oben:
        st.error(f"**Die Übernahme aus der Dozenten-App hat {len(auff)} Kaufkurs(e) falsch gesetzt** (Kurs weicht um mehr als "
                 f"60 % vom vorherigen ab). Dadurch stimmen Cash und Portfoliowert nicht. Mit dem Knopf werden alle "
                 f"{len(liste)} Änderungen aus der Dozenten-App zurückgesetzt (Kurse auf den Wert davor, nachgebuchte Positionen "
                 f"storniert) – nichts wird gelöscht.", icon=":material/error:")
    else:
        st.markdown("##### Änderungen aus der Dozenten-App rückgängig machen")
        st.caption("Setzt angeglichene Kurse, Stückzahlen und Handelstage auf den Wert davor zurück, storniert nachgebuchte "
                   "Positionen und hebt Stornos aus dem Abgleich auf (neue Version, nichts wird gelöscht).")
    anz = pd.DataFrame({"Aktion": liste["aktion"], "Titel": liste["ticker"], "Klasse": liste["klasse"],
                        "Stück/Nominal": liste["menge"].map(lambda x: ui.de(x, 0)),
                        "Kurs jetzt": liste["kurs_jetzt"].map(lambda x: ui.de(x, 4)),
                        "Kurs davor": liste["kurs_vorher"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 4)),
                        "Stück davor": liste["menge_vorher"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 0)),
                        "Betrag jetzt USD": liste["betrag_jetzt"].map(lambda x: ui.de(x, 0)),
                        "Betrag davor USD": liste["betrag_vorher"].map(lambda x: ui.de(x, 0)),
                        "Auffällig": liste["auffaellig"].map(lambda x: "ja" if x else "")})
    with st.expander(f"Betroffene Transaktionen ({len(liste)}) · Wirkung auf das Cash beim Zurücksetzen: "
                     f"{ui.de(wirkung, 0, True)} USD", expanded=not oben):
        st.dataframe(anz.style.map(lambda v: f"color:{ROT};font-weight:600" if v == "ja" else "", subset=["Auffällig"]),
                     hide_index=True, width="stretch", height=min(38 + 35 * len(anz), 480))
    if st.button(f"Alle {len(liste)} Änderungen rückgängig machen", type="primary", icon=":material/undo:",
                 disabled=ctx.nur_lesen, key="sim_undo_oben" if oben else "sim_undo"):
        zeilen = rueckgaengig_zeilen(ctx.tabellen, liste["id"].tolist(), ctx.person)
        if zeilen:
            ctx.speichern("transaktionen", zeilen, f"{len(zeilen)} Änderung(en) aus der Dozenten-App rückgängig gemacht.")


def import_bereich(ctx, key: str = "imp"):
    """Transaktionsliste der Dozenten-App (CSV) hochladen → Kurse, Stückzahlen und Handelstage in unserem Tracker angleichen,
    fehlende Trades nachbuchen (Update 31.2). Auf der Seite Portfolio (Reiter Transaktionen) und hier."""
    import dozent_import as DI

    st.markdown("Die Dozenten-App exportiert alle Trades mit dem **tatsächlichen Ausführungskurs** (Datei "
                "«transaktionen-T3-….csv»). Damit rechnet unser Tracker mit genau denselben Kursen und Stückzahlen.")
    datei = st.file_uploader("Transaktionsliste der Dozenten-App (CSV)", type=["csv", "txt"], key=f"{key}_datei")
    if datei is None:
        return
    try:
        dz, hinweise = DI.lesen(datei.getvalue())
    except Exception as e:  # noqa: BLE001
        st.error(f"Datei nicht lesbar: {e}")
        return
    for h in hinweise:
        st.caption(h)
    roh = ctx.tabellen.get("transaktionen")
    roh = roh if roh is not None else pd.DataFrame()
    tx = PF.transaktionen(roh)
    plan = DI.abgleich(dz, tx)
    n = plan["aktion"].value_counts().to_dict()
    c = st.columns(4)
    c[0].metric("Trades in der Liste", len(dz), f"{dz['datum'].min():%d.%m.} – {dz['datum'].max():%d.%m.%Y}" if len(dz) else None,
                delta_color="off")
    c[1].metric("Stimmen schon", n.get("gleich", 0))
    c[2].metric("Anpassen", n.get("anpassen", 0), "Kurs, Stück oder Tag anders", delta_color="off")
    c[3].metric("Neu buchen", n.get("neu", 0), f"{n.get('nur bei uns', 0)} nur bei uns" if n.get("nur bei uns") else None,
                delta_color="off")
    if not len(plan) or set(plan["aktion"]) <= {"gleich"}:
        st.success("Unser Tracker stimmt mit der Transaktionsliste überein.", icon=":material/check_circle:")
        return
    sektoren_sim = {}
    sim = sim_bestand(abrufen=False)
    if sim is not None:
        sektoren_sim = {str(t).upper(): s_ for t, s_ in zip(sim["b"]["ticker"], sim["b"]["sektor"]) if s_}
    sektor_tx = {str(t).upper(): s_ for t, s_ in zip(tx["ticker"], tx["sektor"]) if s_} if len(tx) else {}
    zeige = plan[plan["aktion"] != "gleich"].copy()
    zeige["Sektor"] = [("" if k == "Treasury" else sektor_tx.get(str(t).upper()) or sektoren_sim.get(str(t).upper(), ""))
                       for k, t in zip(zeige["klasse"], zeige["titel"])]
    ed_df = pd.DataFrame({
        "übernehmen": zeige["aktion"].isin(["anpassen", "neu"]),
        "Aktion": zeige["aktion"].map({"anpassen": "Anpassen", "neu": "Neu buchen", "nur bei uns": "Nur bei uns (stornieren?)"}),
        "Titel": zeige["titel"], "Klasse": zeige["klasse"], "Art": zeige["art"],
        "Tag Dozent": zeige["datum"].map(lambda x: f"{x:%d.%m.%Y}" if pd.notna(x) else ""),
        "Tag bei uns": zeige["datum_uns"].map(lambda x: f"{x:%d.%m.%Y}" if x is not None and pd.notna(x) else ""),
        "Stück Dozent": zeige["stueck"], "Stück bei uns": zeige["stueck_uns"],
        "Kurs Dozent": zeige["preis"], "Kurs bei uns": zeige["preis_uns"],
        "Abweichung Kurs %": [((u / d_ - 1) * 100) if d_ and u is not None and pd.notna(u) else None
                              for d_, u in zip(zeige["preis"], zeige["preis_uns"])],
        "Sektor": zeige["Sektor"],
    })
    ed_df.loc[zeige["aktion"].values == "nur bei uns", "übernehmen"] = False
    st.caption("«Anpassen» setzt Kurs, Stück und Handelstag unserer Buchung auf die Werte der Dozenten-App (neue Version, der alte "
               "Wert steht in der Notiz). «Neu buchen» erfasst Trades, die bei uns fehlen. «Nur bei uns» sind Buchungen im gleichen "
               "Zeitraum ohne Gegenstück in der Liste – nur stornieren, wenn sie wirklich nicht stattgefunden haben. Alles lässt sich "
               "unten mit «rückgängig machen» zurücknehmen.")
    ed = st.data_editor(ed_df, hide_index=True, width="stretch", key=f"{key}_ed", height=min(38 + 35 * len(ed_df), 560),
                        disabled=[c_ for c_ in ed_df.columns if c_ not in ("übernehmen", "Sektor")],
                        column_config={"Sektor": st.column_config.SelectboxColumn(options=[""] + C.SEKTOREN),
                                       "Kurs Dozent": st.column_config.NumberColumn(format="%.4f"),
                                       "Kurs bei uns": st.column_config.NumberColumn(format="%.4f"),
                                       "Abweichung Kurs %": st.column_config.NumberColumn(format="%.3f"),
                                       "Stück Dozent": st.column_config.NumberColumn(format="%.0f"),
                                       "Stück bei uns": st.column_config.NumberColumn(format="%.0f")})
    o1, o2 = st.columns(2)
    mit_stueck = o1.checkbox("Stückzahlen ebenfalls angleichen", value=True, key=f"{key}_stk")
    mit_datum = o2.checkbox("Handelstag ebenfalls angleichen", value=True, key=f"{key}_tag")
    wahl = [i for i in range(len(ed_df)) if bool(ed.iloc[i]["übernehmen"])]
    fehlt_sektor = [ed.iloc[i]["Titel"] for i in wahl if zeige.iloc[i]["aktion"] == "neu" and zeige.iloc[i]["klasse"] == "Aktie"
                    and not ed.iloc[i]["Sektor"]]
    if fehlt_sektor:
        st.warning("Sektor fehlt bei: " + ", ".join(map(str, fehlt_sektor)) + " – bitte in der Tabelle wählen (sonst «Sektor unbekannt» "
                   "im Monitoring).", icon=":material/warning:")
    if st.button(f"In unser Portfolio übernehmen ({len(wahl)})", type="primary", icon=":material/sync:", key=f"{key}_los",
                 disabled=ctx.nur_lesen or not wahl):
        sel = zeige.iloc[wahl]
        sektor_von = {str(ed.iloc[i]["Titel"]): ed.iloc[i]["Sektor"] for i in wahl if ed.iloc[i]["Sektor"]}
        storno = set(sel.loc[sel["aktion"] == "nur bei uns", "id"])
        zeilen = DI.zeilen_bauen(sel, roh, tx, ctx.person, jetzt(), (uuid.uuid4().hex[:10] for _ in range(len(sel) + 1)),
                                 sektor_von=sektor_von, mit_stueck=mit_stueck, mit_datum=mit_datum, storno_ids=storno)
        ohne_kupon = [z["ticker"] for z in zeilen if z.get("klasse") == "Treasury" and not z.get("kupon") and "Nachgebucht" in str(z.get("notiz"))]
        if ohne_kupon:
            st.info("Hinweis: Für " + ", ".join(ohne_kupon) + " fehlen Kupon und Fälligkeit – auf der Seite Portfolio → Transaktionen "
                    "nachtragen, sonst kann der Tracker die Treasury nicht bewerten.")
        if zeilen:
            ctx.speichern("transaktionen", zeilen, f"{len(zeilen)} Transaktion(en) aus der Liste der Dozenten-App übernommen.")


def _startkurse(ctx, pi: dict, team: dict, perf):
    st.markdown("#### Startkurse und Bestand aus der Dozenten-App übernehmen")
    st.caption("Damit unser Tracker (Seite «Portfolio») mit denselben Zahlen rechnet wie die Simulation: die Kaufkurse unserer "
               "Startkäufe werden auf die Startkurse der Dozenten-App gesetzt, fehlende Positionen und abweichende Stückzahlen "
               "lassen sich nachbuchen. Jede Änderung ist eine neue Version der Transaktion (der alte Kurs steht in der Notiz).")
    sk = S.startkurse(pi, perf)
    if not sk["startkurs"].notna().any():
        st.warning("Die Dozenten-App liefert keinen Einstandskurs, und aus «Performance» liess sich keiner zurückrechnen. "
                   "Bitte unter «Rohdaten» die JSON herunterladen und an Claude geben – dann wird das Feld zugeordnet.",
                   icon=":material/warning:")
        return
    quellen = sorted(set(sk.loc[sk["startkurs"].notna(), "quelle"]))
    st.caption("Herkunft der Startkurse: " + " · ".join(quellen))
    api = {S.titel_schluessel(r["klasse"], r["ticker"], r["name"], r["isin"]): r for _, r in sk.iterrows()}
    tx = PF.transaktionen(ctx.tabellen.get("transaktionen"))
    start = pd.Timestamp(str(team.get("start"))[:10]) if team.get("start") else (tx["datum"].min() if len(tx) else None)

    # 1) Kaufkurse angleichen
    st.markdown("##### 1 · Kaufkurse auf die Startkurse setzen")
    if not len(tx):
        st.info("Noch keine Transaktionen in unserem Tracker – zuerst den Bestand buchen (Abschnitt 2).")
    else:
        nur_start = st.toggle(f"Nur Käufe bis {start:%d.%m.%Y} + 3 Tage (Startkäufe)" if start is not None else "Nur Startkäufe",
                              value=True, key="sim_nur_start")
        k = tx[tx["art"].astype(str) == "Kauf"]
        if nur_start and start is not None:
            k = k[k["datum"] <= start + pd.Timedelta(days=3)]
        zeilen = []
        for _, t in k.iterrows():
            a = api.get(S.titel_schluessel(t["klasse"], t["ticker"], t["name"]))
            neu = float(a["startkurs"]) if a is not None and pd.notna(a["startkurs"]) else None
            alt = S.zahl(t["kurs"])
            diff = (alt / neu - 1) * 100 if neu and alt else None
            zeilen.append({"übernehmen": bool(neu is not None and diff is not None and 0.001 <= abs(diff) <= 10), "_id": t["id"],
                           "Klasse": t["klasse"], "Titel": t["ticker"], "Datum": f"{t['datum']:%d.%m.%Y}" if pd.notna(t["datum"]) else "",
                           "Stück/Nominal": ui.de(S.zahl(t["menge"]), 0), "Unser Kurs": alt, "Startkurs App": neu,
                           "Abweichung %": round(diff, 3) if diff is not None else None,
                           "Quelle": a["quelle"] if a is not None else "Titel nicht in der Dozenten-App"})
        df = pd.DataFrame(zeilen)
        if not len(df):
            st.caption("Keine passenden Käufe.")
        else:
            n_abw = int(df["übernehmen"].sum())
            st.caption(f"{n_abw} von {len(df)} Käufen haben einen anderen Kurs als die Dozenten-App. Vorgewählt sind nur "
                       "Abweichungen bis 10 %; grössere bitte einzeln prüfen.")
            ed = st.data_editor(df.drop(columns=["_id"]), hide_index=True, width="stretch", key="sim_sk_ed",
                                disabled=[c for c in df.columns if c not in ("übernehmen", "_id")],
                                column_config={"Unser Kurs": st.column_config.NumberColumn(format="%.4f"),
                                               "Startkurs App": st.column_config.NumberColumn(format="%.4f"),
                                               "Abweichung %": st.column_config.NumberColumn(format="%.3f")},
                                height=min(38 + 35 * len(df), 520))
            wahl = [i for i in range(len(df)) if bool(ed.iloc[i]["übernehmen"]) and pd.notna(df.iloc[i]["Startkurs App"])
                    and S.plausibel(df.iloc[i]["Startkurs App"], df.iloc[i]["Unser Kurs"])]
            if st.button(f"Startkurse übernehmen ({len(wahl)})", type="primary", disabled=ctx.nur_lesen or not wahl,
                         icon=":material/sync:", key="sim_sk_los"):
                roh = _roh_tx(ctx)
                neu_z = []
                for i in wahl:
                    tid = df.iloc[i]["_id"]
                    if tid not in roh.index:
                        continue
                    z = {c: _leer(v) for c, v in roh.loc[tid].to_dict().items()}
                    alt = z.get("kurs")
                    if not S.plausibel(float(df.iloc[i]["Startkurs App"]), S.zahl(alt)):
                        continue
                    z.update(zeit=jetzt(), person=ctx.person, kurs=round(float(df.iloc[i]["Startkurs App"]), 4), storniert="",
                             notiz=(f"{z.get('notiz') or ''} · Kurs an {NAME} angeglichen (vorher {alt})").strip(" ·"))
                    neu_z.append(z)
                if neu_z:
                    ctx.speichern("transaktionen", neu_z, f"{len(neu_z)} Kaufkurs(e) auf die Startkurse der Dozenten-App gesetzt.")

    # 2) Bestand angleichen
    st.markdown("##### 2 · Fehlende Positionen und Stückzahlen nachbuchen")
    try:
        eb = eigener_bestand(ctx)
        ab = S.abgleich(pi["positionen"], eb["positionen"])
    except Exception as e:  # noqa: BLE001
        st.caption(f"Abgleich nicht möglich: {e}")
        return
    pos = {S.titel_schluessel(r["klasse"], r["ticker"], r["name"], r["isin"]): r for _, r in pi["positionen"].iterrows()
           if r["klasse"] in ("Aktie", "Treasury")}
    zeilen = []
    for _, z in ab.iterrows():
        if z["Status"] not in ("Nur Dozenten-App", "Abweichung"):
            continue
        k = z["_k"]
        r = pos.get(k)
        if r is None:
            continue
        def _n(v):
            return 0.0 if v is None or pd.isna(v) else float(v)
        diff = _n(z["Stück Dozenten-App"]) - _n(z["Stück unser Tracker"])
        if abs(diff) < 1e-9 or pd.isna(diff):
            continue
        a = api.get(k)
        kurs = float(a["startkurs"]) if a is not None and pd.notna(a["startkurs"]) else None
        if r["klasse"] == "Treasury" and S.treasury_kurs_prozent(r) is None:
            kurs = None
        # Update 31.1: Stück × Kurs muss den Marktwert der Dozenten-App ergeben (sonst falsche Einheit → nicht buchen)
        w, q_, k_ = r.get("wert"), r.get("stueck"), r.get("kurs")
        if kurs is not None and w and q_ and k_ and not any(pd.isna(x) for x in (w, q_, k_)):
            f_ = 100 if r["klasse"] == "Treasury" else 1
            kp = S.treasury_kurs_prozent(r) if r["klasse"] == "Treasury" else k_
            if not kp or not 0.8 <= (q_ * kp / f_) / w <= 1.25:
                kurs = None
        zeilen.append({"buchen": kurs is not None, "_k": k, "Klasse": r["klasse"], "Titel": z["Titel"],
                       "Art": "Kauf" if diff > 0 else "Verkauf", "Stück/Nominal": abs(diff), "Kurs (Startkurs)": kurs,
                       "Sektor": r.get("sektor_app") or "", "Grund": z["Status"]})
    if not zeilen:
        st.success("Alle Positionen der Dozenten-App sind in unserem Tracker mit derselben Stückzahl gebucht.",
                   icon=":material/check_circle:")
        return
    df2 = pd.DataFrame(zeilen)
    datum = st.date_input("Buchungsdatum", value=(start or pd.Timestamp.today()).date(), key="sim_bu_datum",
                          help="Standard: Simulationsstart – dann rechnet unser Tracker ab dem gleichen Tag.")
    ed2 = st.data_editor(df2.drop(columns=["_k"]), hide_index=True, width="stretch", key="sim_bu_ed",
                         disabled=["Klasse", "Titel", "Art", "Grund"],
                         column_config={"Sektor": st.column_config.SelectboxColumn(options=[""] + C.SEKTOREN),
                                        "Kurs (Startkurs)": st.column_config.NumberColumn(format="%.4f")})
    wahl = [i for i in range(len(df2)) if bool(ed2.iloc[i]["buchen"]) and pd.notna(ed2.iloc[i]["Kurs (Startkurs)"])]
    st.caption("Treasuries: Nominal in USD, Kurs in % des Nominals; Kupon und Fälligkeit kommen aus der Bezeichnung der Dozenten-App.")
    if st.button(f"Buchen ({len(wahl)})", type="primary", disabled=ctx.nur_lesen or not wahl, icon=":material/add_task:",
                 key="sim_bu_los"):
        neu_z = []
        for i in wahl:
            e, r = ed2.iloc[i], pos[df2.iloc[i]["_k"]]
            if not (S.zahl(e["Stück/Nominal"]) or 0) > 0:
                continue
            tr = r["klasse"] == "Treasury"
            faell = r.get("faelligkeit")
            neu_z.append(dict(zeit=jetzt(), person=ctx.person, id=uuid.uuid4().hex[:10], datum=pd.Timestamp(datum).date().isoformat(),
                              art=e["Art"], klasse=r["klasse"],
                              ticker=(r["name"] or r["ticker"]) if tr else str(r["ticker"]).upper().replace(".", "-"),
                              name=(f"{r['name']} – {r['isin']}" if tr and r.get("isin") else (r["name"] or "")),
                              sektor="" if tr else (e["Sektor"] or ""), menge=float(e["Stück/Nominal"]),
                              kurs=round(float(e["Kurs (Startkurs)"]), 4),
                              kupon=r.get("kupon") if tr and r.get("kupon") is not None else "",
                              faelligkeit=pd.Timestamp(faell).date().isoformat() if tr and faell is not None and pd.notna(faell) else "",
                              notiz=f"Nachgebucht aus dem {NAME} (Dozenten-App)", storniert=""))
        ctx.speichern("transaktionen", neu_z, f"{len(neu_z)} Buchung(en) aus dem {NAME} erfasst.")


def _klassen_aus_positionen(pi: dict | None) -> dict:
    if not pi or not pi.get("total"):
        return {}
    p = pi["positionen"]
    tot = pi["total"]
    ak = float(p.loc[p["klasse"] == "Aktie", "wert"].sum()) if len(p) else 0.0
    tr = float(p.loc[p["klasse"] == "Treasury", "wert"].sum()) if len(p) else 0.0
    return {"Aktien": ak / tot * 100, "Treasuries": tr / tot * 100, "Cash": (pi.get("cash") or 0.0) / tot * 100}


def _tab_uebersicht(ctx, team: dict, pi: dict | None, allok):
    if any(team.values()):
        teile = [f"**{team['name']}**" if team.get("name") else None, f"Saison {team['saison']}" if team.get("saison") else None,
                 f"{team['start']} bis {team['ende']}" if team.get("start") else None,
                 f"Startkapital {_usd(team['startkapital'])}" if team.get("startkapital") else None]
        st.markdown(" · ".join(t for t in teile if t))
    st.markdown("##### Anlageklassen: Dozenten-App gegen unsere Taktik")
    lang = S.gewichte_lang(allok) if allok is not None else pd.DataFrame(columns=["art"])
    kl = S.gewichte_breit(lang, "klasse") if len(lang) else pd.DataFrame()
    aus_pos = _klassen_aus_positionen(pi)
    zeilen = []
    for k, key in (("Aktien", "aktien"), ("Treasuries", "anleihen"), ("Cash", "cash")):
        z_api = kl.loc[k, "Ziel"] if "Ziel" in kl.columns and k in kl.index else None
        i_api = kl.loc[k, "Ist"] if "Ist" in kl.columns and k in kl.index else None
        if i_api is None or pd.isna(i_api):
            i_api = aus_pos.get(k)
        unsere = (ctx.alloc or {}).get(key)
        zeilen.append({"Klasse": k, "Ist (Dozenten-App) %": i_api, "Taktik in der Dozenten-App %": z_api,
                       "Unsere Taktik (Dashboard) %": unsere,
                       "Ist − unsere Taktik": (i_api - unsere) if i_api is not None and unsere is not None and pd.notna(i_api) else None,
                       "Taktik App − Dashboard": (z_api - unsere) if z_api is not None and unsere is not None and pd.notna(z_api) else None})
    t = pd.DataFrame(zeilen)
    anz = t[["Klasse"]].copy()
    for c in t.columns[1:4]:
        anz[c.replace(" %", "")] = t[c].map(lambda x: _pct(x))
    for c in t.columns[4:]:
        anz[c] = t[c].map(_pp)
    st.dataframe(anz.style.map(_farbe_wert, subset=list(t.columns[4:])), hide_index=True, width="stretch")
    abw = [z for z in zeilen if z["Taktik App − Dashboard"] is not None and abs(z["Taktik App − Dashboard"]) >= 0.05]
    if abw:
        st.warning("Die in der Dozenten-App hinterlegte Taktik weicht von der Taktik im Dashboard ab: " +
                   ", ".join(f"{z['Klasse']} {_pp(z['Taktik App − Dashboard'])}" for z in abw) +
                   ". Prüfen, ob die Abgabe in der Dozenten-App dem Team-Beschluss entspricht.", icon=":material/rule:")
    if not len(kl):
        st.caption("Die Allokation der Dozenten-App konnte nicht nach Klassen gelesen werden – Ist-Werte aus den Positionen gerechnet. "
                   "Die Originalantwort steht unter «Rohdaten».")
    elif "Ist" not in kl.columns:
        st.caption("Ist-Gewichte aus den Positionen gerechnet.")
    weitere = [c for c in kl.columns if c not in ("Ziel", "Ist")]
    if weitere:
        with st.expander("Weitere Angaben der Dozenten-App zu den Klassen"):
            st.dataframe(kl[weitere].round(4), width="stretch")
    if aus_pos and pi:
        fig = go.Figure(go.Pie(labels=list(aus_pos), values=[max(v, 0) for v in aus_pos.values()], hole=0.55, sort=False,
                               marker=dict(colors=["#14325C", "#7A9CC6", "#C9D6E8"]), textinfo="label+percent"))
        fig.update_layout(height=260, margin=dict(l=8, r=8, t=8, b=8), showlegend=False)
        st.markdown("##### Aufteilung laut Positionen")
        ui.zeige(fig)


def _tab_positionen(pi: dict | None):
    if not pi or not len(pi["positionen"]):
        st.info("Keine Positionen gefunden. Wenn ihr schon gehandelt habt, steht die Originalantwort unter «Rohdaten».")
        return
    p = pi["positionen"].copy()
    tot = pi.get("total")
    p["anteil"] = p["wert"] / tot * 100 if tot else None
    klassen = ["Alle"] + [k for k in ("Aktie", "Treasury", "Cash") if (p["klasse"] == k).any()]
    wahl = st.segmented_control("Klasse", klassen, default="Alle", key="sim_pos_klasse") or "Alle"
    if wahl != "Alle":
        p = p[p["klasse"] == wahl]
    sk = st.columns(3)
    for i, k in enumerate(("Aktie", "Treasury")):
        teil = pi["positionen"][pi["positionen"]["klasse"] == k]
        if len(teil):
            sk[i].metric(f"{'Aktien' if k == 'Aktie' else 'Treasuries'} ({len(teil)})", _usd(teil["wert"].sum()),
                         f"{_pct(teil['wert'].sum() / tot * 100)} des Vermögens" if tot else None, delta_color="off")
    if pi.get("cash") is not None:
        sk[2].metric("Cash", _usd(pi["cash"]), f"{_pct(pi['cash'] / tot * 100)} des Vermögens" if tot else None, delta_color="off")
    anz = pd.DataFrame({"Klasse": p["klasse"], "Ticker": p["ticker"], "Name": p["name"], "ISIN": p["isin"],
                        "Sektor": p["sektor_app"].fillna(p["sektor"]),
                        "Stück": _zahl_spalte(p, "stueck", "stk"), "Kurs": _zahl_spalte(p, "kurs", "usd2"),
                        "Marktwert USD": _zahl_spalte(p, "wert", "usd"), "Anteil %": _zahl_spalte(p, "anteil", "pct")})
    if p["tag_usd"].notna().any():
        anz["Tagesänderung USD"] = _zahl_spalte(p, "tag_usd", "usdv")
    if p["tag_pct"].notna().any():
        anz["Tagesänderung %"] = _zahl_spalte(p, "tag_pct", "pctv")
    anz = anz.loc[:, [c for c in anz.columns if not anz[c].isna().all() and not (anz[c] == "–").all()]]
    farbig = [c for c in anz.columns if c.startswith("Tagesänderung")]
    st.dataframe(anz.style.map(_farbe_wert, subset=farbig), hide_index=True, width="stretch",
                 height=min(38 + 35 * len(anz), 720))
    st.caption(f"Quelle: Dozenten-App, Bereich «{pi['pfad'] or 'Portfolio'}». Summe der Positionen {_usd(pi.get('wert_pos'))}"
               + (f", Gesamtvermögen {_usd(tot)}." if tot else "."))
    if pi.get("roh") is not None:
        with st.expander("Alle Felder der Dozenten-App zu den Positionen"):
            st.dataframe(_roh_anzeige(pi["roh"]), hide_index=True, width="stretch")
        st.download_button("Positionen als CSV", pi["roh"].to_csv(index=False).encode("utf-8-sig"),
                           f"Positionen_Dozenten-App_{datetime.now():%Y-%m-%d}.csv", "text/csv", icon=":material/download:")


def _unsere_sektorziele(ctx) -> dict:
    try:
        idx = (ctx.sek_index or {}).get("gewichte") or C.SP500_GEWICHT
        sa = SK.lade_allokation(ctx.tabellen.get("sektor_allokation"))["sektoren"]
        return {"ziel": SK.ziele(sa, idx), "index": idx}
    except Exception:  # noqa: BLE001
        return {"ziel": {}, "index": (ctx.sek_index or {}).get("gewichte") or C.SP500_GEWICHT}


def _sektoren_aus_positionen(pi: dict | None) -> dict:
    if not pi:
        return {}
    a = pi["positionen"][pi["positionen"]["klasse"] == "Aktie"]
    summe = a["wert"].sum()
    if not len(a) or not summe:
        return {}
    return (a.groupby(a["sektor_app"].fillna("Unbekannt"))["wert"].sum() / summe * 100).to_dict()


def _tab_sektoren(ctx, sek, allok, pi):
    teile = [S.gewichte_lang(x) for x in (sek, allok) if x is not None]
    teile = [x for x in teile if len(x)]
    lang = pd.concat(teile, ignore_index=True) if teile else pd.DataFrame(columns=["art", "name", "mass", "wert", "pfad"])
    t = S.gewichte_breit(lang.drop_duplicates(["art", "name", "mass"]), "sektor") if len(lang) else pd.DataFrame()
    uz = _unsere_sektorziele(ctx)
    ist_pos = _sektoren_aus_positionen(pi)
    zeilen = []
    for s in C.SEKTOREN:
        api_ist = t.loc[s, "Ist"] if "Ist" in t.columns and s in t.index else None
        api_ziel = t.loc[s, "Ziel"] if "Ziel" in t.columns and s in t.index else None
        uns = uz["ziel"].get(s)
        zeilen.append({"Sektor": s, "Ist (Dozenten-App)": api_ist, "Ziel (Dozenten-App)": api_ziel,
                       "Ist aus Positionen (% Aktienteil)": ist_pos.get(s), "Unser Ziel (Sektorallokation)": uns,
                       "Index (S&P 500)": uz["index"].get(s)})
    d = pd.DataFrame(zeilen)
    if sek is not None and "Ist (Dozenten-App)" in d.columns and d["Ist (Dozenten-App)"].notna().any():
        # Update 39: die Dozenten-App rechnet Ist/Ziel in % des Gesamtvermögens → auf den Aktienteil umrechnen
        for alt_, neu_ in (("Ist (Dozenten-App)", "Ist Dozenten-App (% Aktien)"), ("Ziel (Dozenten-App)", "Ziel Dozenten-App (% Aktien)")):
            v = pd.to_numeric(d[alt_], errors="coerce")
            d[neu_] = v / v.sum() * 100 if v.sum() else None
        d = d.rename(columns={"Ist (Dozenten-App)": "Ist Dozenten-App (% Vermögen)", "Ziel (Dozenten-App)": "Ziel Dozenten-App (% Vermögen)"})
        d = d[["Sektor", "Ist Dozenten-App (% Vermögen)", "Ziel Dozenten-App (% Vermögen)", "Ist Dozenten-App (% Aktien)",
               "Ziel Dozenten-App (% Aktien)", "Ist aus Positionen (% Aktienteil)", "Unser Ziel (Sektorallokation)", "Index (S&P 500)"]]
    d = d.loc[:, [c for c in d.columns if c == "Sektor" or d[c].notna().any()]]
    st.markdown("##### Sektoren: Dozenten-App gegen unsere Sektorallokation")
    st.caption("Alle Werte in %. «Ist aus Positionen» und «Unser Ziel» beziehen sich auf den Aktienteil. Ob die Dozenten-App "
               "ihre Ist- und Zielgewichte auf den Aktienteil oder aufs Gesamtvermögen bezieht, zeigt der Vergleich der beiden "
               "Ist-Spalten (stimmen sie überein → Aktienteil).")
    anz = d[["Sektor"]].copy()
    for c in d.columns[1:]:
        anz[c] = d[c].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 2))
    if "Ist aus Positionen (% Aktienteil)" in d.columns and "Unser Ziel (Sektorallokation)" in d.columns:
        diff = d["Ist aus Positionen (% Aktienteil)"] - d["Unser Ziel (Sektorallokation)"]
        anz["Ist − unser Ziel"] = diff.map(_pp)
        st.dataframe(anz.style.map(_farbe_wert, subset=["Ist − unser Ziel"]), hide_index=True, width="stretch")
    else:
        st.dataframe(anz, hide_index=True, width="stretch")
    weitere = [c for c in t.columns if c not in ("Ziel", "Ist")]
    if weitere:
        st.markdown("##### Weitere Angaben der Dozenten-App je Sektor")
        w = t[weitere].copy()
        st.dataframe(w.map(lambda x: "–" if pd.isna(x) else ui.de(x, 2)), width="stretch")
    if sek is not None:
        titel = [(pf, df) for pf, df in S.tabellen(sek) if len(pf) >= 2]
        if titel:
            with st.expander("Titel je Sektor (Dozenten-App)"):
                for pf, df in titel:
                    if len(df):
                        st.markdown(f"**{S.sektor_name(pf[-2]) or pf[-2]}**")
                        st.dataframe(_roh_anzeige(df), hide_index=True, width="stretch")
    if not len(t):
        st.caption("Die Sektor-Antwort der Dozenten-App konnte nicht automatisch zugeordnet werden – siehe «Rohdaten».")


def _tab_performance(lang: pd.DataFrame, perf):
    if perf is None:
        st.info("Keine Performance-Daten geladen.")
        return
    if len(lang):
        for ebene, titel in (("Portfolio", "Gesamtportfolio"), ("Klasse", "Anlageklassen"), ("Sektor", "Sektoren"), ("Titel", "Titel")):
            t = S.renditen_breit(lang, ebene)
            if not len(t):
                continue
            st.markdown(f"##### {titel}")
            anz = t.copy()
            anz.columns = [f"{s} · {p}" for s, p in t.columns]
            anz = anz.map(lambda x: "–" if pd.isna(x) else ui.de(x, 2, True) + " %")
            anz.index.name = "" if ebene == "Portfolio" else ebene
            kw = dict(height=min(38 + 35 * len(anz), 600)) if ebene == "Titel" else {}
            st.dataframe(anz.style.map(_farbe_wert, subset=[c for c in anz.columns if c.startswith("Differenz")]),
                         width="stretch", **kw)
        st.caption("Renditen in %, Differenz = Composite − Benchmark in Prozentpunkten (falls die Dozenten-App sie nicht selbst liefert).")
    else:
        st.caption("Die Renditen konnten nicht automatisch zugeordnet werden – siehe «Rohdaten».")
    rh = S.reihen(perf)
    if rh:
        st.markdown("##### Verlauf")
        optionen = []
        for lab, df in rh:
            for c in df.columns:
                optionen.append((f"{lab} · {S.schoen(c)}" if lab != "Reihe" else S.schoen(c), df[c]))
        namen = [n for n, _ in optionen]
        vor = [n for n in namen if any(w in S.norm(n) for w in ("composite", "benchmark", "portfolio"))][:4] or namen[:2]
        wahl = st.multiselect("Reihen", namen, default=vor, key="sim_reihen")
        fig = go.Figure()
        alle_klein = all(pd.to_numeric(s, errors="coerce").abs().max() <= 3 for n, s in optionen if n in wahl)
        for n, s in optionen:
            if n in wahl:
                y = pd.to_numeric(s, errors="coerce") * (100 if alle_klein else 1)
                fig.add_trace(go.Scatter(x=s.index, y=y, name=n, mode="lines"))
        fig.update_layout(height=340, margin=dict(l=8, r=8, t=20, b=8), hovermode="x unified",
                          yaxis_title="%" if alle_klein else None)
        ui.zeige(fig)
        if alle_klein:
            st.caption("Werte als Dezimalzahl geliefert und in % dargestellt.")


def eigener_bestand(ctx) -> dict:
    """Stückzahlen und Cash laut unseren Transaktionen (Seite Portfolio), ohne Kursabruf."""
    tab = ctx.tabellen
    kapital, _ = PF._einstellungen(tab.get("einstellungen"))
    tx = PF.transaktionen(tab.get("transaktionen"))
    pos, cash_delta, _ = PF.positionen(tx)
    try:
        zins = CZ.zins_bis(tx, kapital, ctx.fred) if len(tx) else 0.0
    except Exception:  # noqa: BLE001
        zins = 0.0
    df = pd.DataFrame([dict(klasse=p["klasse"], ticker=p["ticker"], name=p["name"], menge=p["menge"]) for p in pos.values()],
                      columns=["klasse", "ticker", "name", "menge"])
    return dict(positionen=df, cash=kapital + cash_delta + zins, zins=zins, kapital=kapital, n_tx=len(tx))


def _tab_abgleich(ctx, pi, team):
    st.markdown("Vergleicht den Bestand der Dozenten-App mit unserem eigenen Tracker (Transaktionen auf der Seite «Portfolio»). "
                "So fällt sofort auf, wenn eine Buchung fehlt oder doppelt ist.")
    if not pi:
        st.info("Keine Portfolio-Daten der Dozenten-App geladen.")
        return
    try:
        eb = eigener_bestand(ctx)
    except Exception as e:  # noqa: BLE001
        st.error(f"Unser Tracker konnte nicht gelesen werden: {e}")
        return
    sk = team.get("startkapital")
    if sk and abs(sk - eb["kapital"]) > 0.5:
        st.warning(f"Startkapital unterschiedlich: Dozenten-App {_usd(sk)}, Dashboard {_usd(eb['kapital'])} "
                   "(Einstellungen → Startkapital).", icon=":material/warning:")
    ab = S.abgleich(pi["positionen"], eb["positionen"])
    n_abw = int((ab["Status"].isin(["Abweichung", "Nur Dozenten-App", "Nur unser Tracker"])).sum()) if len(ab) else 0
    c = st.columns(4)
    c[0].metric("Titel verglichen", len(ab))
    c[1].metric("Abweichungen", n_abw, delta_color="off")
    diff_cash = (pi["cash"] - eb["cash"]) if pi.get("cash") is not None else None
    c[2].metric("Cash Dozenten-App", _usd(pi.get("cash")))
    c[3].metric("Cash unser Tracker", _usd(eb["cash"]), f"Differenz {_usd(diff_cash)}" if diff_cash is not None else None,
                delta_color="off")
    if not eb["n_tx"]:
        st.info("In unserem Tracker sind noch keine Transaktionen erfasst (Seite «Portfolio» → Transaktion erfassen bzw. "
                "Analyse → Übernahme ins Portfolio).")
    elif n_abw == 0 and (diff_cash is None or abs(diff_cash) < 1):
        st.success("Bestand und Cash stimmen mit der Dozenten-App überein.", icon=":material/check_circle:")
    else:
        teile = []
        if n_abw:
            teile.append(f"{n_abw} Titel weichen ab")
        if diff_cash is not None and abs(diff_cash) >= 1:
            teile.append(f"Cash weicht um {_usd(diff_cash)} ab")
        st.warning(" · ".join(teile) + ". Mögliche Gründe: fehlende/doppelte Buchung, anderer Ausführungskurs, Zins auf Cash "
                   "(wir rechnen SOFR − 0,5 %), Marchzins oder Kupons der Treasuries anders verbucht.", icon=":material/rule:")
    if len(ab):
        anz = ab.drop(columns=[c for c in ab.columns if str(c).startswith("_")])
        for col in ("Stück Dozenten-App", "Stück unser Tracker", "Differenz"):
            anz[col] = _zahl_spalte(ab, col, "stk")
        anz["Kurs Dozenten-App"] = _zahl_spalte(ab, "Kurs Dozenten-App", "usd2")
        anz["Marktwert Dozenten-App"] = _zahl_spalte(ab, "Marktwert Dozenten-App", "usd")

        def f(v):
            gelb = ui.FARBE[ui.L.GELB] if hasattr(ui, "L") else "#B7791F"
            return {"Abweichung": f"color:{ROT};font-weight:600", "Nur Dozenten-App": f"color:{gelb};font-weight:600",
                    "Nur unser Tracker": f"color:{gelb};font-weight:600"}.get(v, f"color:{GRUEN}" if str(v).startswith("Gleich") else "")
        st.dataframe(anz.style.map(f, subset=["Status"]), hide_index=True, width="stretch", height=min(38 + 35 * len(anz), 640))
    st.caption(f"Cash unser Tracker = Startkapital {_usd(eb['kapital'])} + Käufe/Verkäufe inkl. Marchzins, Kupons und "
               f"Rückzahlungen + Zins auf Cash {_usd(eb['zins'])}. Aktien werden über den Ticker verglichen (BRK.B = BRK-B), "
               "Treasuries über die ISIN. Weist die Dozenten-App Treasuries in Stück statt Nominal aus, steht «andere Einheit».")


def _tab_ips_erwartungen(ctx, ips, erw):
    l, r = st.columns(2)
    with l:
        st.markdown("##### IPS in der Dozenten-App")
        if ips is None:
            st.info("Kein IPS geladen.")
        else:
            kv = S.kv_tabelle(ips)
            if len(kv):
                st.dataframe(kv, hide_index=True, width="stretch", height=min(38 + 35 * len(kv), 640))
            for pf, df in S.tabellen(ips):
                st.markdown(f"**{' › '.join(S.schoen(x) for x in pf) or 'Tabelle'}**")
                st.dataframe(_roh_anzeige(df), hide_index=True, width="stretch")
    with r:
        st.markdown("##### Unser IPS (Dashboard, Kernzahlen)")
        try:
            import ips as IPS
            zeilen = []
            for k, fdef in IPS.FELDER.items():
                if fdef.get("typ") != "zahl":
                    continue
                v = (ctx.ips or {}).get(k)
                zeilen.append({"Feld": fdef.get("titel", k), "Wert": "–" if v is None else ui.de(v, 2),
                               "Einheit": fdef.get("einheit", "")})
            st.dataframe(pd.DataFrame(zeilen), hide_index=True, width="stretch", height=min(38 + 35 * len(zeilen), 640))
        except Exception as e:  # noqa: BLE001
            st.caption(f"Unser IPS konnte nicht gelesen werden: {e}")
    st.divider()
    st.markdown("##### Kapitalmarkterwartungen je Monat")
    l, r = st.columns(2)
    with l:
        st.markdown("**Dozenten-App**")
        if erw is None:
            st.info("Keine Erwartungen geladen.")
        else:
            tabs = S.tabellen(erw)
            if tabs:
                for pf, df in tabs:
                    if pf:
                        st.markdown(f"*{' › '.join(S.schoen(x) for x in pf)}*")
                    st.dataframe(_roh_anzeige(df), hide_index=True, width="stretch")
            else:
                st.dataframe(S.kv_tabelle(erw), hide_index=True, width="stretch")
    with r:
        st.markdown("**Unsere Antworten (Seite «Erwartungen (Dozent)»)**")
        zeilen = []
        for m in C.MONATE:
            a = dozent.antworten(ctx.tabellen.get("erwartungen"), m["id"])
            for k, v in sorted(a.items(), key=lambda kv: (str(type(kv[0])), kv[0])):
                zeilen.append({"Monat": m["name"], "Frage": "Haupt" if k == "haupt" else k, "Antwort": str(v.get("antwort", ""))[:120],
                               "Überzeugung": v.get("ueberzeugung", "")})
        if zeilen:
            st.dataframe(pd.DataFrame(zeilen), hide_index=True, width="stretch")
        else:
            st.caption("Noch keine Antworten gespeichert.")


def _tab_benchmark(ctx, bm):
    if bm is None:
        st.info("Keine Benchmark-Daten geladen.")
        return
    lang = S.gewichte_lang(bm)
    t = S.gewichte_breit(lang, "sektor") if len(lang) else pd.DataFrame()
    idx = (ctx.sek_index or {}).get("gewichte") or C.SP500_GEWICHT
    if len(t):
        sp = "Wirksam (% Aktien)" if "Wirksam (% Aktien)" in t.columns else (t.columns[0] if "Ist" not in t.columns else "Ist")
        zeilen = []
        for s in C.SEKTOREN:
            v = t.loc[s, sp] if s in t.index else None
            zeilen.append({"Sektor": s, "Dozenten-App %": v, "Unser Indexgewicht %": idx.get(s),
                           "Differenz": (v - idx[s]) if v is not None and pd.notna(v) and idx.get(s) is not None else None})
        d = pd.DataFrame(zeilen)
        summe = pd.to_numeric(d["Dozenten-App %"], errors="coerce").sum()
        st.markdown("##### Sektorgewichte der Benchmark")
        if summe and 40 <= summe <= 60 and d["Dozenten-App %"].notna().sum() >= 10:
            st.caption(f"Summe {ui.de(summe, 1)} % → die Dozenten-App bezieht die Gewichte offenbar aufs Gesamtportfolio "
                       "(50 % Aktien). Zum Vergleich mit dem S&P 500 × 2 gerechnet.")
            d["Dozenten-App %"] = d["Dozenten-App %"] * 2
            d["Differenz"] = d["Dozenten-App %"] - d["Unser Indexgewicht %"]
        anz = d[["Sektor"]].copy()
        anz["Dozenten-App %"] = d["Dozenten-App %"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 2))
        anz["Unser Indexgewicht %"] = d["Unser Indexgewicht %"].map(lambda x: "–" if x is None or pd.isna(x) else ui.de(x, 2))
        anz["Differenz"] = d["Differenz"].map(_pp)
        st.dataframe(anz.style.map(_farbe_wert, subset=["Differenz"]), hide_index=True, width="stretch")
        gross = d[pd.to_numeric(d["Differenz"], errors="coerce").abs() >= 0.5]
        if len(gross):
            st.info("Unsere Indexgewichte (Seite «Sektorallokation») weichen um ≥ 0,5 Pp. ab: " +
                    ", ".join(f"{r.Sektor} {_pp(r.Differenz)}" for r in gross.itertuples()) +
                    ". Die Zahlen der Dozenten-App als neuen Stichtag auf der Seite «Sektorallokation» eintragen.",
                    icon=":material/info:")
    r = S.renditen_lang(bm)
    tr = S.renditen_breit(r, "Portfolio") if len(r) else pd.DataFrame()
    if len(tr):
        st.markdown("##### Rendite der Benchmark")
        anz = tr.copy()
        anz.columns = [p for _, p in tr.columns]
        st.dataframe(anz.map(lambda x: "–" if pd.isna(x) else ui.de(x, 2, True) + " %"), width="stretch")
    if not len(t) and not len(tr):
        st.dataframe(S.kv_tabelle(bm), hide_index=True, width="stretch")


def _tab_rohdaten(erg: dict):
    st.markdown("Die Antworten der Dozenten-App, wie sie ankommen. Der Schlüssel ist darin **nicht** enthalten – die Datei kann "
                "gefahrlos weitergegeben werden (z. B. damit die Auswertung an die echten Feldnamen angepasst wird).")
    st.download_button("Alle Antworten als JSON herunterladen", S.json_text(erg["antworten"]).encode("utf-8"),
                       f"Dozenten-App_Antworten_{datetime.now():%Y-%m-%d_%H%M}.json", "application/json",
                       icon=":material/download:")
    for p, a in erg["antworten"].items():
        with st.expander(f"{S.ENDPUNKTE[p]} – /extern/v1/{p}" + (f" · {a['fehler']}" if a["fehler"] else "")):
            if a["daten"] is not None:
                st.json(a["daten"], expanded=1)
            else:
                st.caption(a["fehler"])
    st.caption(f"Adresse: {erg.get('basis', S.BASIS_STANDARD)}{S.PRAEFIX} · Beschreibung der Schnittstelle: "
               f"[openapi.json]({erg.get('basis', S.BASIS_STANDARD)}{S.PRAEFIX}/openapi.json)")


# ---------------------------------------------------------------------------
# Kurzinfo für die Seite «Portfolio»
# ---------------------------------------------------------------------------
def kurzinfo(ctx=None):
    """Eine Zeile mit den offiziellen Zahlen über der Seite «Portfolio» (nur wenn ein Schlüssel eingetragen ist).
    Mit ctx (Update 31.1): zeigt falsch übernommene Kaufkurse samt Knopf zum Rückgängigmachen."""
    if ctx is not None:
        try:
            _rueckgaengig_bereich(ctx, oben=True)
        except Exception:  # noqa: BLE001
            pass
    try:
        erg = daten()
        if erg is None:
            return
        ant = erg["antworten"]
        p = ant.get("portfolio", {}).get("daten")
        if p is None:
            st.caption(f"Dozenten-App: {ant.get('portfolio', {}).get('fehler') or 'keine Daten'}")
            return
        pi = S.portfolio_info(p)
        perf = S.renditen_breit(S.renditen_lang(ant.get("performance", {}).get("daten")), "Portfolio") \
            if ant.get("performance", {}).get("daten") is not None else pd.DataFrame()
        r = None
        try:
            r = perf.loc["Gesamtportfolio", ("Composite", "Seit Start")]
            b = perf.loc["Gesamtportfolio", ("Benchmark", "Seit Start")]
        except (KeyError, TypeError):
            b = None
        txt = f"**Offiziell (Dozenten-App, {pi.get('datum') or erg['zeit']}):** Gesamtvermögen {_usd(pi.get('total'))} · Cash {_usd(pi.get('cash'))}"
        if r is not None:
            txt += f" · seit Start {_pct(r, 2, True)} (Benchmark {_pct(b, 2, True)})"
        st.info(txt + f" · Details, Handlungsbedarf und Abgleich: Seite «{NAME}».", icon=":material/verified:")
    except Exception:  # noqa: BLE001 – die Kurzinfo darf die Seite nie blockieren
        pass
