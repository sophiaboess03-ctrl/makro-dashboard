"""Seite «Simulation (Dozent)»: offizielle Zahlen der Dozenten-App über die Lese-Schnittstelle (Update 30).

Einrichtung: in den Streamlit-Secrets einen eigenen Abschnitt anlegen (am Schluss, nach allen anderen Einträgen):

    [simulation]
    api_key = "psk_…"

Optional `url = "https://…"` (Standard: fhgr-portfoliosimulation.azurewebsites.net).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import cashzins as CZ
import dozent
import portfolio as PF
import sektoren as SK
import simulation_api as S
from makro import config as C
from makro import ui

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
    return _laden(basis, key, erzwingen)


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
def seite(ctx):
    ui.seitenkopf("Simulation (Dozent)", "Offizielle Zahlen eures Teams aus der Dozenten-App (Lese-Schnittstelle): Vermögen, "
                  "Positionen, Allokation, Performance gegenüber der Benchmark – und der Abgleich mit unserem eigenen Tracker.")
    erg = daten()
    if erg is None:
        anleitung()
        return
    ant = erg["antworten"]
    fehler = {p: a for p, a in ant.items() if a["fehler"]}
    veraltet = {p: a for p, a in ant.items() if a.get("veraltet")}
    if veraltet:
        st.info("Neu laden ging nicht für: " + " · ".join(
            f"{S.ENDPUNKTE[p]} (gezeigt: Stand {datetime.fromtimestamp(a['zeit']).strftime('%H:%M') if a.get('zeit') else 'früher'})"
            for p, a in veraltet.items()) + f". Grund: {next(iter(veraltet.values()))['veraltet']}", icon=":material/hourglass_top:")
    k1, k2 = st.columns([5, 1])
    with k1:
        ok = len(ant) - len(fehler)
        st.caption(f"Stand {erg['zeit']} · {ok}/{len(ant)} Bereiche geladen · Kurse = Schlusskurse der Simulation "
                   f"(«heute» = letzter abgeschlossener Handelstag) · automatisch neu alle {CACHE_SEK // 60} Minuten")
    with k2:
        _neu_laden_knopf()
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
        txt = " · ".join(f"{', '.join(n)}: {f}" for f, n in gruppen.items())
        if any(a.get("status") == -1 for a in fehler.values()):
            txt += (" Die Dozenten-App ist erreichbar (andere Bereiche kamen an), braucht für diese Bereiche aber zu lange – "
                    "meist ist sie kurz überlastet oder startet gerade. In ein paar Minuten «Neu laden».")
        st.warning("Nicht alle Bereiche geladen. " + txt, icon=":material/warning:")

    g = lambda p: ant.get(p, {}).get("daten")  # noqa: E731

    def sicher(f, leer):
        try:
            return f()
        except Exception:  # noqa: BLE001
            return leer
    team = sicher(lambda: S.team_info(g("team")), {})
    pi = sicher(lambda: S.portfolio_info(g("portfolio")), None) if g("portfolio") is not None else None
    perf_lang = sicher(lambda: S.renditen_lang(g("performance")), pd.DataFrame()) if g("performance") is not None else pd.DataFrame()
    perf_pf = sicher(lambda: S.renditen_breit(perf_lang, "Portfolio"), pd.DataFrame()) if len(perf_lang) else pd.DataFrame()
    sicher(lambda: _kopf(team, pi, perf_pf), None)

    reiter = st.tabs(["Übersicht", "Positionen", "Sektoren", "Performance", "Abgleich mit unserem Tracker",
                      "IPS & Erwartungen", "Benchmark", "Rohdaten"])
    inhalte = [lambda: _tab_uebersicht(ctx, team, pi, g("allokation")), lambda: _tab_positionen(pi),
               lambda: _tab_sektoren(ctx, g("sektoren"), g("allokation"), pi), lambda: _tab_performance(perf_lang, g("performance")),
               lambda: _tab_abgleich(ctx, pi, team), lambda: _tab_ips_erwartungen(ctx, g("ips"), g("erwartungen")),
               lambda: _tab_benchmark(ctx, g("benchmark")), lambda: _tab_rohdaten(erg)]
    for r, f in zip(reiter, inhalte):
        with r:
            try:
                f()
            except Exception as e:  # noqa: BLE001 – unbekanntes Antwortformat darf die Seite nicht blockieren
                st.warning(f"Dieser Bereich konnte nicht ausgewertet werden ({type(e).__name__}: {str(e)[:160]}). "
                           "Die Originalantwort steht unter «Rohdaten».", icon=":material/warning:")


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
        anz = ab.copy()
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
        sp = t.columns[0] if "Ist" not in t.columns else "Ist"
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
def kurzinfo():
    """Eine Zeile mit den offiziellen Zahlen über der Seite «Portfolio» (nur wenn ein Schlüssel eingetragen ist)."""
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
        st.info(txt + " · Details und Abgleich: Seite «Simulation (Dozent)».", icon=":material/verified:")
    except Exception:  # noqa: BLE001 – die Kurzinfo darf die Seite nie blockieren
        pass
