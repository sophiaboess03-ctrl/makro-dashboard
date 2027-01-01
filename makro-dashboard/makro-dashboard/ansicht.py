"""Neue Ansicht (Update 41): Menü oben mit wenigen Bereichen und ruhigere Optik. Die bisherige Ansicht (Menü links, 37 Seiten, alte
Farben) bleibt vollständig erhalten: Schalter «Bisherige Ansicht» in der Seitenleiste, gemerkt je Person in der Google-Tabelle."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from makro import ui
from storage import jetzt

SCHLUESSEL = "ansicht|"
# Bereich → url_path der bisherigen Seiten (Kapitel werden bei «Markt & Makro» eingesetzt)
BEREICHE = {
    "Portfolio": ["simulation", "portfolio", "analyse", "unternehmen", "benchmark"],
    "Markt & Makro": ["gesamtbild", "maerkte", "news", "sektor-news", "KAPITEL", "szenarien", "erwartungen", "risiken"],
    "Abgaben": ["taktik", "dozent", "sektoren", "ips", "risiko", "ic", "entscheide", "bericht", "qualitaet"],
    "Verwaltung": ["eintragen", "dokumente", "termine", "protokoll", "einstellungen", "verbindung"],
}


def seitenleiste() -> str:
    """Eingeklappt, wenn sich alle persönlich anmelden; sonst muss man links den Namen wählen können."""
    try:
        return "collapsed" if dict(st.secrets.get("benutzer", {}) or {}) or dict(st.secrets.get("lesezugriff", {}) or {}) else "auto"
    except Exception:  # noqa: BLE001
        return "auto"


def ist_neu(einst: pd.DataFrame | None, person: str | None) -> bool:
    w = st.session_state.get("_ansicht")
    if w is None:
        w = "neu"
        if einst is not None and not einst.empty and person:
            e = einst[einst["schluessel"].astype(str) == SCHLUESSEL + str(person)].sort_values("zeit")
            if len(e):
                w = str(e.iloc[-1]["wert"])
            st.session_state["_ansicht"] = w
    return w != "bisher"


def schalter(neu: bool):
    """In der Seitenleiste: wechselt sofort; gemerkt wird die Wahl beim nächsten Besuch über «merken»."""
    an = st.toggle("Bisherige Ansicht", value=not neu, key="_ansicht_toggle", help="Altes Menü links und alte Optik. Alle Seiten und Daten sind in beiden Ansichten gleich.")
    if an == neu:
        st.session_state["_ansicht"] = "bisher" if an else "neu"
        st.session_state["_ansicht_merken"] = True
        st.rerun()


def merken(ctx):
    """Speichert die gewählte Ansicht still für die Person (ohne Meldung, Fehler egal)."""
    if not st.session_state.pop("_ansicht_merken", False) or ctx.nur_lesen or not ctx.person or ctx.person == "Unbekannt":
        return
    try:
        ctx.store.anhaengen("einstellungen", [dict(zeit=jetzt(), person=ctx.person, schluessel=SCHLUESSEL + ctx.person, wert=st.session_state["_ansicht"])])
    except Exception:  # noqa: BLE001
        pass


def menue(alle: dict, p_ueberblick, p_entscheid, p_tage, p_markt, p_abgaben, kapitel: list[dict], p_quellen=None) -> dict:
    """Menü der neuen Ansicht. Jede bisherige Seite kommt genau einmal vor; was keinem Bereich zugeordnet ist, landet in «Verwaltung»."""
    def hole(pfade):
        out = []
        for x in pfade:
            out += [alle[k["id"]] for k in kapitel if k["id"] in alle] if x == "KAPITEL" else [alle[x]] if x in alle else []
        return out

    m = {"": [p_ueberblick, p_entscheid] + hole(["rebalancing", "monitoring"]),
         "Portfolio": [p_tage] + hole(BEREICHE["Portfolio"]),
         "Markt & Makro": [p_markt] + hole(BEREICHE["Markt & Makro"]),
         "Abgaben": [p_abgaben] + hole(BEREICHE["Abgaben"]),
         "Verwaltung": ([p_quellen] if p_quellen is not None else []) + hole(BEREICHE["Verwaltung"])}
    drin = {id(p) for l in m.values() for p in l}
    m["Verwaltung"] += [p for p in alle.values() if id(p) not in drin]
    return m


def css():
    """Optik der neuen Ansicht, wirkt auf alle Seiten (überschreibt ui.css)."""
    st.markdown(f"""<style>
      .stApp {{background:#F3F5F8;}}
      .block-container {{max-width:1320px; padding-top:4.6rem;}}
      header[data-testid="stHeader"] {{background:#14233C; height:3.6rem;}}
      header[data-testid="stHeader"] button, header[data-testid="stHeader"] a, header[data-testid="stHeader"] span,
      header[data-testid="stHeader"] p {{color:#DCE5F2 !important;}}
      header[data-testid="stHeader"] [data-testid="stTopNavLink"] {{border-radius:6px;}}
      header[data-testid="stHeader"] [data-testid="stTopNavLink"]:hover {{background:rgba(255,255,255,.10);}}
      header[data-testid="stHeader"] [aria-current="page"] {{background:rgba(255,255,255,.16);}}
      header[data-testid="stHeader"] [aria-current="page"] span, header[data-testid="stHeader"] [aria-current="page"] p {{color:#fff !important; font-weight:600;}}
      .kopf {{border-bottom:0; padding-bottom:0; margin:0 0 1.3rem;}}
      .kopf-over {{text-transform:none; letter-spacing:0; font-size:0.9rem; font-weight:500; color:#4C5A6E; margin-bottom:0.25rem;}}
      .kopf-titel {{font-family:{ui.SCHRIFT}; font-size:2.05rem; letter-spacing:-0.022em; text-wrap:balance;}}
      .kopf-sub {{font-size:1.02rem; color:#37455A; max-width:78ch;}}
      .stMarkdown h4, [data-testid="stHeading"] h4 {{text-transform:none; letter-spacing:0; font-size:1.12rem; color:#101828;}}
      .stMarkdown h3, [data-testid="stHeading"] h3 {{font-size:1.16rem;}}
      .stMarkdown h2 {{font-size:1.5rem; letter-spacing:-0.015em;}}
      .kpi-grid {{gap:0; background:#fff; border:1px solid #DCE2EA; border-radius:12px; overflow:hidden;}}
      .kpi-grid .kpi {{border:0; border-radius:0; padding:16px 20px;}}
      .kpi-name {{text-transform:none; letter-spacing:0; font-size:0.84rem; font-weight:500; color:#4C5A6E;}}
      .kpi-wert {{font-size:1.32rem;}}
      .kpi-sub, .klein {{font-size:0.84rem; color:#4C5A6E;}}
      .karte {{border-color:#DCE2EA; border-radius:12px; padding:18px 20px;}}
      .karte-zeile {{font-size:0.9rem; padding:8px 0;}}
      .karte-titel {{font-size:1.05rem;}}
      .ticker {{background:transparent; border:0; padding:0; font-size:0.8rem; margin-bottom:1.4rem; color:#37455A;}}
      [data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"]) {{background:transparent;}}
      .stMainBlockContainer [data-testid="stVerticalBlock"][class*="st-emotion-cache"][style*="border"],
      .stMainBlockContainer [data-testid="stExpander"] details {{background:#fff;}}
      .stMainBlockContainer [data-testid="stPlotlyChart"] {{background:#fff; border:1px solid #DCE2EA; border-radius:12px; overflow:hidden;}}
      .stMainBlockContainer [data-testid="stMarkdownContainer"]:has(> div:last-child) {{margin-bottom:0;}}
      .stMainBlockContainer [class*="st-key-kt_"] {{background:#fff; border-radius:12px;}}
      [data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p {{color:#4C5A6E !important; opacity:1;}}
      .stMainBlockContainer [data-testid="stDataFrame"] {{background:#fff; border-radius:10px;}}
      @media (max-width:800px) {{.fkz {{grid-template-columns:1fr 1fr;}} .kpi-grid {{grid-template-columns:repeat(2,minmax(0,1fr)) !important;}}}}
    </style>""", unsafe_allow_html=True)


def css_bausteine():
    """Bausteine der neuen Seiten (Faktorbalken, Tageskarten, Szenariobalken) – in beiden Ansichten nötig."""
    st.markdown(f"""<style>
      .fkz {{display:grid; grid-template-columns:150px minmax(120px,1fr) 88px minmax(0,1.5fr); gap:14px; align-items:center; font-size:0.9rem; padding:5px 0;}}
      .fkb {{position:relative; height:8px; background:#EBEFF4; border-radius:2px;}} .fkb i {{position:absolute; left:50%; top:-3px; width:1px; height:14px; background:#6B7889;}}
      .tchips {{display:flex; flex-wrap:wrap; gap:8px; margin:4px 0 14px;}} .tchips span {{background:#EBEFF4; border-radius:6px; padding:4px 10px; font-size:0.86rem;}}
      .tchips b {{font-weight:600; margin-right:4px;}}
      .tkarte {{padding:12px 0; border-top:1px solid #E1E6ED;}} .tkopf {{display:flex; justify-content:space-between; gap:12px; font-size:0.98rem;}}
      .tnews {{padding:7px 0 0; font-size:0.92rem; line-height:1.4;}}
      .ubz {{display:grid; grid-template-columns:118px minmax(0,1fr); gap:12px; align-items:center; padding:7px 0; border-top:1px solid #E1E6ED; font-size:0.92rem;}}
      .ubz:first-child {{border-top:0;}}
      .ubt {{display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:0 22px;}} .ubt .karte-zeile {{align-items:center;}}
      @media (max-width:800px) {{.ubt {{grid-template-columns:1fr;}}}}
      .szbar {{display:flex; height:18px; border-radius:4px; overflow:hidden;}} .szbar i {{display:block;}}
      .szleg {{display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:14px; margin-top:12px;}}
      .szleg b {{display:block; font-weight:600;}} .szleg b i {{display:inline-block; width:10px; height:10px; border-radius:2px; margin-right:8px;}}
    </style>""", unsafe_allow_html=True)
