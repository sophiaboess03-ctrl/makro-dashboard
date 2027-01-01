"""Herkunft der Zahlen (Update 42): je Seite Quelle, Formel, Prüfung, Aktualisierung. Eine Beschreibung je Zahl (ZAHLEN) und je Quelle
(QUELLEN); SEITEN ordnet sie den Seiten zu. Wird unter jedem Seitentitel gezeigt und gesammelt auf «Datenquellen & Formeln».
Ändert sich eine Rechnung im Code, hier nachführen."""
from __future__ import annotations

import html
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

from makro import config as C
from makro import ui

ZH = ZoneInfo("Europe/Zurich")
GUT, ALT, FEHLT, INFO = "aktuell", "veraltet", "fehlt", "ohne Takt"
FARBE = {GUT: "#1F4E8C", ALT: "#8A350B", FEHLT: "#8A350B", INFO: "#4C5A6E"}


# ---------------------------------------------------------------------------
# Stand je Quelle: (Datenstand, geladen, Status)
# ---------------------------------------------------------------------------
def _werktage(d) -> int | None:
    try:
        a = pd.Timestamp(d)
        a = a.tz_convert(ZH).tz_localize(None) if a.tzinfo is not None else a
        return int(np.busday_count(a.date(), pd.Timestamp.now(tz=ZH).date()))
    except Exception:  # noqa: BLE001
        return None


def _zeit(z) -> str:
    """UTC-Zeitstempel → Schweizer Zeit."""
    try:
        t = pd.Timestamp(z)
        return f"{(t.tz_localize('UTC') if t.tzinfo is None else t).tz_convert(ZH):%d.%m.%Y %H:%M}"
    except Exception:  # noqa: BLE001
        return ""


def _status(d, max_wt: int) -> str:
    w = _werktage(d)
    return FEHLT if w is None else GUT if w <= max_wt else ALT


def _fred(ctx):
    tage = [s.dropna().index[-1] for n, s in (ctx.fred or {}).items() if n in C.ZINSKURVE and len(s.dropna())]
    if not tage:
        return "keine Daten", "", FEHLT
    d = max(tage)
    f = len(ctx.fred_fehler or [])
    return f"Zinsen bis {d:%d.%m.%Y}" + (f", {f} Reihen fehlen" if f else ""), str(ctx.fred_stand).replace("FRED-Daten geladen ", ""), _status(d, 3)


def _yahoo(ctx):
    s = (ctx.kurse or {}).get("^GSPC")
    if s is None or not len(s.dropna()):
        return "keine Daten", "", FEHLT
    d = s.dropna().index[-1]
    return f"Kurse bis {d:%d.%m.%Y}", st.session_state.get("_hk_yahoo", ""), _status(d, 2)


def _hist(ctx):
    s = (ctx.hist or {}).get("SPY")
    if s is None or not len(s):
        return "keine Daten", "", FEHLT
    return f"Kurse bis {s.index[-1]:%d.%m.%Y}", "", _status(s.index[-1], 2)


def _firmen(ctx):
    import sektor_news_seite as SNS

    U = SNS.lade("unternehmen.json")[0] or {}
    z = sorted(str(f.get("stand") or "") for f in U.values() if f.get("stand"))
    if not z:
        return "noch nichts gesammelt", "", FEHLT
    return f"{len(U)} Firmen, neuste {_zeit(z[-1])}, älteste {_zeit(z[0])}", "", _status(z[-1], 2)


def _news(ctx):
    import sektor_news_seite as SNS

    s = SNS.lade("status.json")[0] or {}
    return (f"letzte Sammlung {_zeit(s['stand'])}", "", _status(s["stand"], 2)) if s.get("stand") else ("noch nichts gesammelt", "", FEHLT)


def _tab(*namen):
    def f(ctx):
        b = None
        for n in namen:
            t = ctx.tabellen.get(n)
            if t is not None and len(t) and "zeit" in t:
                r = t.sort_values("zeit").iloc[-1]
                if b is None or str(r["zeit"]) > str(b["zeit"]):
                    b = r
        return (f"letzter Eintrag {_zeit(b['zeit'])} ({b['person']})", "", INFO) if b is not None else ("noch kein Eintrag", "", INFO)
    return f


def _dozent(ctx):
    import simulation_seite as S
    import simulation_api as SA

    basis, key = S.konfiguration()
    if not key:
        return "kein API-Schlüssel", "", FEHLT
    alt = S._SPEICHER.get((basis, SA.hashlib_sig(key)))
    return (f"abgerufen {alt[1]['zeit']}", "", GUT) if alt else ("wird beim Öffnen der Seite geladen", "", INFO)


def _bench(ctx):
    import benchmark as BM

    d = BM.aktuell()
    return (BM.beschreibung(d), "", GUT if (_werktage(d.get("stand")) or 999) <= 23 else ALT) if d else ("keine Datei", "", FEHLT)


def _sekindex(ctx):
    x = ctx.sek_index or {}
    if not x.get("stichtag"):
        return "kein Stichtag", "", FEHLT
    return (f"Stichtag {pd.Timestamp(x['stichtag']):%d.%m.%Y}" + (f", fortgeschrieben bis {pd.Timestamp(x['bis']):%d.%m.%Y}" if x.get("bis") is not None else ""),
            "", GUT if (_werktage(x["stichtag"]) or 999) <= 23 else ALT)


# id → (Name, was sie liefert, Takt, Link, Stand-Funktion)
QUELLEN = {
    "fred": ("FRED (Federal Reserve Bank of St. Louis)", "Konjunktur, Inflation, Zinskurve, Spreads, SOFR", "App: alle 6 Stunden neu. FRED selbst: Zinsen werktäglich mit 1 Tag Verzug, Konjunkturdaten je nach Veröffentlichung", "https://fred.stlouisfed.org", _fred),
    "yahoo": ("Yahoo Finance, Kurse", "Tagesschlusskurse, am laufenden Tag der letzte Kurs, ohne Dividenden", "App: alle 15 Minuten neu", "https://finance.yahoo.com", _yahoo),
    "hist": ("Yahoo Finance, lange Kursreihen", "dividendenbereinigte Tageskurse für Rendite, Risiko und Streuung", "App: alle 6 Stunden neu", "https://finance.yahoo.com", _hist),
    "firmen": ("Yahoo Finance, Firmendaten", "Bewertung, Gewinnschätzungen, Analysten, Abschlüsse", "automatischer Lauf täglich ca. 6:05, 14:05 und 22:35 (Winterzeit), Jahresabschlüsse wöchentlich", "https://finance.yahoo.com", _firmen),
    "news": ("Google News und Newsletter", "Schlagzeilen je Sektor und Titel", "automatischer Lauf täglich ca. 6:05, 14:05 und 22:35 (Winterzeit)", "https://news.google.com", _news),
    "dozent": ("Dozenten-App der FHGR", "offizielles Portfolio, Renditen, Abgaben", "höchstens alle 5 Minuten neu, sobald eine Seite sie braucht", "https://fhgr-portfoliosimulation.azurewebsites.net", _dozent),
    "bench": ("Benchmark-Datei der Dozenten-App", "Gewichte der S&P-500-Titel in der Benchmark", "von Hand, am Monatsende neu hochladen", None, _bench),
    "sekindex": ("Sektorgewichte des S&P 500", "Stichtag aus Datei oder Eingabe, dazwischen mit Sektor-ETF-Kursen fortgeschrieben", "Stichtag monatlich von Hand, Fortschreibung alle 15 Minuten", None, _sekindex),
    "tx": ("Eure Buchungen", "Käufe und Verkäufe im Tracker", "sofort nach dem Speichern, für andere nach höchstens 1 Minute", None, _tab("transaktionen")),
    "taktik": ("Eure Taktik", "Zielgewichte und Duration je Monat", "wenn ihr speichert", None, _tab("taktik")),
    "sektoren": ("Eure Sektorallokation", "geplante Abweichung je Sektor", "wenn ihr speichert", None, _tab("sektor_allokation")),
    "ips": ("Euer IPS im Dashboard", "Bänder, Grenzen, Faktoren", "wenn ihr speichert", None, _tab("ips")),
    "szen": ("Eure Szenarien", "Wahrscheinlichkeiten und Monatswerte", "wenn ihr speichert", None, _tab("szenario_beschluss", "szenario_votes", "definitionen")),
    "erw": ("Eure Erwartungen", "Antworten auf die Dozentenfragen", "wenn ihr speichert", None, _tab("erwartungen")),
    "werte": ("Eure Werte von Hand", "Indikatoren ohne automatische Quelle, z. B. ISM", "wenn ihr eintragt", None, _tab("werte")),
    "risiken": ("Eure Risiko-Einschätzungen", "Wahrscheinlichkeit und Wirkung je Risiko", "wenn ihr speichert", None, _tab("risiko_votes", "risiken_neu")),
    "einst": ("Eure Einstellungen", "Faktorgewichte, Schwellen, Startkapital", "wenn ihr speichert", None, _tab("einstellungen")),
    "faelle": ("Monitoring-Fälle", "offene und erledigte Signale", "automatischer Lauf Mo–Fr alle 2 Stunden von ca. 7:05 bis 21:05 und um 22:30 (Winterzeit)", None, _tab("faelle", "monitor_log")),
    "analysen": ("Eure Analyseportfolios", "gespeicherte Varianten", "wenn ihr speichert", None, _tab("analysen")),
    "entscheide": ("Euer Entscheidungsprotokoll", "Entscheide mit Begründung", "wenn ihr speichert", None, _tab("entscheide")),
}

# id → (Zahl, Formel/Rechenweg, Prüfung, Grenzen)
ZAHLEN = {
    # Portfolio
    "wert": ("Portfoliowert", "Σ Stück × letzter Kurs + Σ Nominal × Kurs/100 + Stückzins + Cash. Cash = Startkapital − Käufe + Verkäufe + Kupons + Zins auf Cash",
             "Qualitätskontrolle vergleicht Wert, Cash und Einstand mit der Dozenten-App", "Dividenden bucht der Tracker nicht"),
    "treasury": ("Treasury-Kurs", "Kurs = Σ Kupon/2 ÷ (1 + y/2)^(2t) + 100 ÷ (1 + y/2)^(2T) − Stückzins. y = FRED-Zinskurve für die Restlaufzeit + Abstand beim Kauf",
                 "Rechenprobe diskontiert jede Anleihe unabhängig nach", "Näherung aus der Zinskurve, kein Börsenkurs"),
    "duration": ("Duration", "D = (P(y − 0,01 %) − P(y + 0,01 %)) ÷ (2 × P × 0,0001), Portfolio = nach Wert gewichtetes Mittel", "gleiche Preisformel wie der Treasury-Kurs, dort nachgerechnet", ""),
    "marchzins": ("Stückzins und Kupons", "Nominal × Kupon/2 × Tage seit letztem Kupon ÷ Tage der Periode (Act/Act)", "Qualitätskontrolle vergleicht Zinsen und Coupons mit der Dozenten-App", ""),
    "cashzins": ("Zins auf Cash", "Cash am Tagesende × max(SOFR − 0,5 %, 0) ÷ 360, Gutschrift monatlich", "Qualitätskontrolle vergleicht mit der Dozenten-App", "genaue Gutschrift der Dozenten-App nicht bekannt"),
    "tag": ("Veränderung pro Tag", "Gewinn G = Wert + Stückzins + alle Zu- und Abflüsse der Position. Beitrag am Tag = G(heute) − G(voriger Handelstag)",
            "Rechenprobe: Summe aller Positionen + Cash-Zins muss die Veränderung des Gesamtvermögens ergeben", "Treasuries am letzten Tag oft noch ohne neue Zinskurve"),
    "chronik": ("Erklärung je Tag", "Die KI bekommt die gerechneten Beiträge, Marktdaten und Schlagzeilen des Tages und schreibt daraus Ursache und Text. Dezember 2026 ist recherchiert. Texte des Teams haben Vorrang",
                "Quellen nur aus der Trefferliste. «Gut belegt» braucht mindestens zwei Schlagzeilen. Prozentzahlen werden mit dem Material verglichen", "die KI liest Schlagzeilen, nicht ganze Artikel. Zusammenhang ist kein Beweis"),
    "newstag": ("News zum Tag", "Meldung nach 16:00 New York zählt zum nächsten Handelstag. Gezeigt werden Treffer zum Ticker und die Google-Suche für die grössten Beweger",
                "keine automatische Prüfung", "zeitlicher Zusammenhang, kein Beweis für die Ursache"),
    "bm": ("Benchmark-Rendite", "50 % × Rendite SPY + 50 % × Rendite Treasury-ETF (Standard GOVT), täglich auf 50/50 gesetzt", "Simulationsportfolio zeigt daneben die offizielle Benchmark", "ETF statt Originalindex, darum kleine Abweichungen"),
    "attribution": ("Was hat Rendite gebracht", "Brinson-Fachler: Aufteilung = (w − w_B) × (r_Klasse,B − r_B). Auswahl = w × (r − r_Klasse,B), zerlegt in Sektor und Titel. Tage verknüpft nach Carino",
                    "die Effekte ergeben zusammen die Mehrrendite, der Rest wird mitgerechnet", ""),
    "kz": ("Sharpe, Volatilität, Beta, Drawdown", "Volatilität = σ(r) × √252. Sharpe = Ø(r − rf) ÷ σ(r − rf) × √252. Beta = Cov(r, r_SPY) ÷ Var(r_SPY). Drawdown = Wert ÷ bisheriges Hoch − 1. rf = 13-Wochen-T-Bill",
           "Rechenprobe rechnet sie für SPY auf einem zweiten Weg nach", "Rückblick, keine Prognose. Sharpe über 1 Jahr ist auf etwa ±1 unsicher"),
    "te": ("Tracking Error und Information Ratio", "TE = σ(r − r_B) × √252. IR = Ø(r − r_B) × 252 ÷ TE", "gleiche Tagesreihen wie die Kennzahlen", ""),
    "var": ("VaR und CVaR", "VaR 95 % = 5-%-Quantil der Tagesrenditen mit umgekehrtem Vorzeichen. CVaR = Mittel der Tage darunter", "keine zweite Rechnung", "nimmt an, dass die Zukunft der Vergangenheit ähnelt"),
    "rb": ("Risikobeitrag je Titel", "w_i × (Σw)_i ÷ (w'Σw), Σ = Kovarianz der Tagesrenditen × 252", "Rechenprobe: Summe muss 100 % sein", ""),
    "korr": ("Korrelation und Diversifikation", "Korrelation der Tagesrenditen über 1 Jahr. Diversifikationsquote = Σ w_i σ_i ÷ σ_Aktienteil", "keine zweite Rechnung", ""),
    "as": ("Active Share", "½ × Σ |Gewicht Portfolio − Gewicht Benchmark| je Firma (Aktienklassen zusammen)", "Summe der Benchmark-Gewichte wird auf 100 % geprüft", "so aktuell wie die Benchmark-Datei"),
    "opt": ("Gewichte optimieren", "Gradientenverfahren auf das gewählte Ziel (z. B. höchste Sharpe) innerhalb eurer Grenzen, Titelrenditen standardmässig 50 % zum Durchschnitt gedämpft", "Zeile «Grenzen eingehalten»", "passt sich an die Vergangenheit an, Vorsicht bei kleinen Unterschieden"),
    # Entscheid
    "score": ("Faktor-Score", "1. Kennzahl − Median des eigenen Sektors. 2. ÷ Streuung dieser Abweichungen über alle Titel = z (höchstens ±2,5). 3. m = Σ Gewicht × z ÷ Σ Gewicht. 4. Score = 50 + 20 × (m − Ø m) ÷ σ(m)",
              "Rechenprobe rechnet jeden Score unabhängig nach. Gegenprobe vergleicht mit Faktor-ETFs (Entscheid → Ist der Score glaubwürdig?)",
              "misst Merkmale im Vergleich zu euren Titeln, keine Kursprognose"),
    "f_value": ("Faktor Value", "Mittel der z-Werte aus erwartetem EPS ÷ Kurs, Buchwert ÷ Kurs und Free Cashflow ÷ Börsenwert (Letzteres nicht bei Finanzen, Immobilien, Versorgern)", "Gegenprobe mit VLUE", ""),
    "f_size": ("Faktor Size (klein)", "− ln(Börsenwert)", "Gegenprobe mit RSP", "alle Titel sind aus dem S&P 500, «klein» ist relativ"),
    "f_mom": ("Faktor Momentum", "Kurs vor 21 Handelstagen ÷ Kurs vor 252 Handelstagen − 1", "Gegenprobe mit MTUM", "letzter Monat bewusst weggelassen"),
    "f_rev": ("Faktor Gewinnrevisionen", "Mittel der Änderung der EPS-Schätzung für dieses und nächstes Jahr über 30 und 90 Tage, je höchstens ±50 %", "keine zweite Quelle", "fehlt bei Titeln ohne Schätzungen"),
    "f_beta": ("Faktor Low Beta", "− Cov(r, r_S&P) ÷ Var(r_S&P), Tagesrenditen 1 Jahr", "Rechenprobe über eine Regression", ""),
    "f_qual": ("Weitere Faktoren", "Quality: ROE, operative Marge, − Nettoschulden ÷ EBITDA (ohne Finanzen). Low Volatility: − Volatilität. Growth: Umsatz- und Gewinnwachstum. Dividendenrendite", "Gegenprobe mit QUAL, USMV und IWF", "zählen nur, wenn ihr sie gewichtet"),
    "plan": ("Betrag je Titel", "Sektor-Abweichung = (Ist − Ziel) × Aktienteil. Zu gross: tiefster Score zuerst verkaufen. Zu klein: höchster zuerst kaufen. Höchstens der eingestellte Anteil je Position, dann ganze Stücke",
             "Entscheid und Rebalancing rechnen mit demselben Plan. Vorher/Nachher zeigt IPS und Sektoren danach", "letzter Kurs, gebucht wird zum Eröffnungskurs"),
    "sekziel": ("Sektorziel", "Indexgewicht heute + eure geplante Abweichung, auf 100 % gebracht", "Qualitätskontrolle: Abweichungen ergeben 0, Ziele 100 %", ""),
    "sekidx": ("Indexgewicht heute", "Gewicht am Stichtag × (1 + Rendite des Sektor-ETF), auf 100 % gebracht", "Seite Sektorallokation warnt ab 0,5 Pp. Abstand zur Dozenten-Datei", "Sektor-ETFs begrenzen grosse Titel, darum monatlich neuer Stichtag"),
    "diag": ("Auslöser", "|Ist − Ziel| gegen Toleranz und IPS-Grenze, für Klassen, Sektoren, Titel, Duration, Active Share", "gleiche Grenzen wie Monitoring und IPS", ""),
    "ips": ("IPS-Abgleich", "Istwert gegen Grenze, im Rückblick und vorausschauend", "Qualitätskontrolle prüft Bänder und Summen", ""),
    # Makro
    "ampel": ("Ampeln der Indikatoren", "neuster Wert gegen eure Schwellen gelb und rot. Team-Eintrag gilt vor FRED/Yahoo, diese vor dem Startwert", "jeder Wert zeigt Datum und Herkunft", "FRED revidiert Werte nachträglich"),
    "zyklus": ("Zyklusphase (Modell)", "Position = 0,30 + 0,27 × Anteil erfüllter Spätzyklus-Merkmale. Mit Rezessionsmerkmalen: 0,64 + 0,06 × Anzahl, höchstens 0,88", "Team-Einschätzung daneben", "einfache Regel, keine Schätzung"),
    "szenp": ("Szenario-Wahrscheinlichkeit", "Team-Beschluss, sonst Mittel eurer Einzelschätzungen, sonst Startwert. Immer auf 100 % gebracht", "Qualitätskontrolle: Summe 100 %", "eure Einschätzung, nicht berechnet"),
    "gew": ("Gewichtete Werte", "Σ Wahrscheinlichkeit × Monatswert je Szenario", "Qualitätskontrolle rechnet alle Werte nach", ""),
    "sim": ("Simulation", "20’000 Ziehungen: Szenario nach Wahrscheinlichkeit, dann Monatswert + 75 % der historischen Monatsstreuung (5 Jahre) × Zufall. Anleihen = Rendite/12 − Duration × Zinsänderung",
            "Rechenprobe: Mittel der Simulation gegen gewichteten Wert", "feste Zufallsreihe, darum jedes Mal gleiches Ergebnis"),
    "antw": ("Modellantwort auf die Dozentenfragen", "Anteil der 20’000 Ziehungen in jeder Antwortklasse, vorgeschlagen wird die häufigste", "Auflösung nach Monatsende mit Brier-Score", ""),
    "eingepreist": ("Was ist eingepreist", "Fed-Pfad: Forward = (y₂t₂ − y₁t₁) ÷ (t₂ − t₁) minus Fed-Satz. Taylor: r* + π + 0,5 × (π − Ziel) + 0,5 × Output Gap. Grinold-Kroner: Dividende + Inflation + reales Wachstum − Δ Aktienzahl + Δ KGV",
                    "CME FedWatch von Hand daneben", "Forwards enthalten Laufzeitprämien"),
    "risk": ("Risiko der Taktik", "Aktive Rendite = Aufteilung + Sektor-Wetten + Duration, aus der Simulation. TE = σ × √12. Budget = Cov(Teil, aktiv) ÷ Var(aktiv)", "Rechenprobe: Anteile ergeben 100 %", "ohne einzelne Titel"),
    "risiko": ("Risiko-Matrix", "Score = Wahrscheinlichkeit × Wirkung, Mittel eurer neusten Einschätzungen", "keine automatische Prüfung", "eure Einschätzung"),
    "icr": ("Renditen im IC", "(1 + Monatswert)³ − 1 je Szenario, gewichtet mit den Wahrscheinlichkeiten", "ändert sich mit den Szenarien, Team-Werte haben Vorrang", ""),
    "markt": ("Veränderungen der Märkte", "heute = letzter ÷ vorletzter Kurs − 1, Zinsen in Basispunkten", "Yahoo, sonst FRED. Quelle steht in der Tabelle", ""),
    # Firmen, News, Monitoring
    "firma": ("Kennzahlen je Firma", "direkt von Yahoo. Nettoschulden ÷ EBITDA, FCF ÷ Börsenwert, OCF ÷ Gewinn aus den Abschlüssen gerechnet", "keine zweite Quelle, bei wichtigen Titeln im Geschäftsbericht nachsehen", "Yahoo kann Lücken und Fehler haben"),
    "fscore": ("F-Score (Piotroski)", "9 Ja/Nein-Kriterien, letztes gegen vorletztes Geschäftsjahr, Punkte ÷ prüfbare", "Kriterien einzeln aufklappbar", "bei Finanzfirmen nur teilweise"),
    "relevanz": ("Relevanz der News", "Regel: 1 + Top-Quelle + Anzahl Quellen + Stichwort + eigener Titel, höchstens 5. KI bewertet die wichtigen, eure Bewertung hat Vorrang", "Quelle der Bewertung steht bei jeder Meldung", ""),
    "signal": ("Signale im Monitoring", "Messwert gegen Schwelle, mit Puffer gegen Hin und Her. Einen Fall ergeben nur die Regeln, bei denen ihr handeln müsst. Titel: Verlust seit dem letzten Rebalancing ab 25 % und zugleich 15 Pp. schwächer als der Sektor-ETF (Startwerte, änderbar). Mit jedem Rebalancing sind ältere Fälle erledigt", "Probelauf über 63 Handelstage", ""),
    "pass": ("Widersprüche", "feste Regeln vergleichen Erwartungen, Taktik, Szenarien und Sektoren", "Regeln stehen auf der Seite Qualitätskontrolle", ""),
    "check": ("Qualitätskontrolle", "zweite Rechnung und Vergleich mit der Dozenten-App, mit Toleranz je Prüfung", "ist selbst die Prüfung", ""),
    "stand": ("Stand der Abgaben", "zählt gespeicherte Einträge, die Dozenten-App gilt vor dem Dashboard", "", ""),
    "ki": ("KI-Texte", "ein Sprachmodell fasst vorhandene Zahlen und Meldungen zusammen, es rechnet keine Kennzahlen", "Ticker und Schwellen werden geprüft, den Text müsst ihr selbst prüfen", "kann sich irren"),
}

KAP = (["ampel"], ["fred", "yahoo", "werte"])
SEITEN = {   # url_path → (Zahlen, Quellen)
    "ueberblick": (["wert", "tag", "chronik", "bm", "diag", "signal", "ampel", "szenp", "markt", "newstag", "relevanz", "stand"], ["yahoo", "fred", "tx", "taktik", "sektoren", "news", "faelle", "szen", "hist"]),
    "entscheid": (["score", "f_value", "f_size", "f_mom", "f_rev", "f_beta", "f_qual", "plan", "diag", "sekziel", "sekidx", "wert", "treasury", "duration"], ["yahoo", "firmen", "fred", "tx", "taktik", "sektoren", "sekindex", "ips", "einst"]),
    "rebalancing": (["plan", "score", "diag", "sekziel", "sekidx", "wert", "treasury", "duration", "marchzins", "as", "risk", "ips"], ["yahoo", "firmen", "fred", "tx", "taktik", "sektoren", "sekindex", "bench", "ips"]),
    "monitoring": (["signal", "wert", "sekziel", "ampel", "risk"], ["yahoo", "faelle", "firmen", "fred", "tx", "ips", "taktik"]),
    "tagesverlauf": (["tag", "chronik", "newstag", "wert", "bm", "treasury", "marchzins", "cashzins"], ["yahoo", "hist", "news", "fred", "tx"]),
    "simulation": (["wert", "kz", "te", "rb", "korr", "bm", "diag", "check"], ["dozent", "yahoo", "hist", "firmen", "tx", "taktik"]),
    "portfolio": (["wert", "treasury", "marchzins", "cashzins", "kz", "te", "as", "ips", "ki"], ["yahoo", "hist", "fred", "tx", "bench", "ips"]),
    "analyse": (["kz", "te", "var", "rb", "korr", "as", "opt", "risk", "treasury", "duration", "ips"], ["hist", "yahoo", "fred", "analysen", "bench", "szen", "ips"]),
    "unternehmen": (["firma", "fscore", "f_rev", "relevanz", "ki"], ["firmen", "yahoo", "news"]),
    "benchmark": (["attribution", "bm", "te", "as", "kz", "duration"], ["hist", "yahoo", "fred", "bench", "tx"]),
    "marktlage": (["ampel", "szenp", "markt", "relevanz"], ["fred", "yahoo", "news", "szen", "werte"]),
    "gesamtbild": (["szenp", "gew", "antw", "ampel", "zyklus", "risk", "risiko"], ["fred", "yahoo", "szen", "werte", "taktik", "risiken"]),
    "maerkte": (["markt"], ["yahoo", "fred"]),
    "news": (["relevanz", "ki", "markt"], ["news", "yahoo"]),
    "sektor-news": (["relevanz", "ki"], ["news"]),
    "szenarien": (["szenp", "gew", "sim", "ampel"], ["szen", "fred", "hist"]),
    "erwartungen": (["eingepreist", "sim"], ["fred", "yahoo", "szen", "einst"]),
    "risiken": (["risiko", "ampel"], ["risiken", "fred", "yahoo"]),
    "checkliste": (["stand", "pass"], ["dozent", "taktik", "erw", "ips", "entscheide"]),
    "taktik": (["gew", "sekziel", "sekidx", "risk", "ips"], ["taktik", "szen", "sektoren", "sekindex", "bench", "ips", "fred"]),
    "dozent": (["antw", "sim", "gew", "szenp"], ["erw", "szen", "fred", "hist"]),
    "sektoren": (["sekidx", "sekziel", "relevanz"], ["sekindex", "sektoren", "yahoo", "bench", "news", "fred"]),
    "ips": (["ips", "risk", "as"], ["ips", "szen", "fred", "bench", "taktik"]),
    "risiko": (["risk", "sim", "treasury"], ["szen", "taktik", "fred", "hist", "ips"]),
    "ic": (["icr", "szenp", "ampel", "risiko"], ["szen", "fred", "yahoo", "werte", "risiken"]),
    "entscheide": (["stand"], ["entscheide"]),
    "bericht": (["wert", "gew", "antw", "ampel", "risk"], ["fred", "yahoo", "szen", "taktik", "tx"]),
    "qualitaet": (["check", "pass", "wert"], ["dozent", "yahoo", "fred", "tx", "taktik", "erw"]),
    "eintragen": (["ampel"], ["werte"]),
    "termine": ([], ["fred"]),
    "verbindung": ([], ["fred", "yahoo", "news", "firmen", "dozent"]),
}


def eintrag(pfad: str) -> tuple[list, list] | None:
    if pfad in C.KAPITEL_BY_ID:
        return KAP
    return SEITEN.get(pfad)


def stand(ctx, q: str) -> tuple[str, str, str]:
    try:
        return QUELLEN[q][4](ctx)
    except Exception as e:  # noqa: BLE001
        return f"nicht lesbar ({type(e).__name__})", "", FEHLT


# ---------------------------------------------------------------------------
# Anzeige
# ---------------------------------------------------------------------------
def _quellen_html(ctx, qs: list[str]) -> str:
    z = []
    for q in qs:
        name, was, takt, url, _ = QUELLEN[q]
        d, gel, s = stand(ctx, q)
        n = f"<a href='{url}' target='_blank'>{html.escape(name)}</a>" if url else f"<b>{html.escape(name)}</b>"
        z.append(f"<div class='hk'><div>{n}<div class='klein'>{html.escape(was)}</div></div><div>{html.escape(d)}"
                 + (f"<div class='klein'>geladen {html.escape(gel)}</div>" if gel else "") + (f"<div style='color:{FARBE[s]};font-weight:600'>{s}</div>" if s in (ALT, FEHLT) else "")
                 + f"</div><div class='klein'>{html.escape(takt)}</div></div>")
    return "<div class='hk hkk'><div>Quelle</div><div>Letzte Daten</div><div>Aktualisierung</div></div>" + "".join(z)


def _zahlen_html(zs: list[str]) -> str:
    z = []
    for k in zs:
        n, f, p, g = ZAHLEN[k]
        z.append(f"<div class='hk'><div><b>{html.escape(n)}</b></div><div>{html.escape(f)}</div><div class='klein'>{html.escape(p) or '–'}"
                 + (f"<div style='margin-top:4px'>Grenze: {html.escape(g)}</div>" if g else "") + "</div></div>")
    return "<div class='hk hkk'><div>Zahl</div><div>So rechnet das Dashboard</div><div>Prüfung und Grenzen</div></div>" + "".join(z)


def indikatoren_tabelle(ctx, kapitel: str | None = None) -> pd.DataFrame:
    """Je Indikator: Quelle, Umrechnung, Datenstand, Herkunft, Takt, Schwelle."""
    TR = {"level": "Wert direkt", "yoy": "Wert ÷ Vorjahreswert − 1", "mom": "Wert ÷ Vormonat − 1", "diff": "Wert − Vorwert",
          "ann_qoq": "(Wert ÷ Vorquartal)⁴ − 1", "drawdown": "Wert ÷ bisheriges Hoch − 1", "avg30": "Mittel der letzten 30 Tage"}
    BER = {"outputgap": "reales BIP ÷ Potenzial-BIP − 1", "erp": "erwartetes EPS ÷ S&P 500 − Rendite 10 J."}
    z = []
    for i in C.INDIKATOREN:
        if kapitel and i["kapitel"] != kapitel:
            continue
        r = ctx.status.loc[i["id"]]
        q = {"fred": f"FRED {i.get('series')}", "markt": f"Yahoo {i.get('series')}", "manuell": f"{i['quelle1']} (von Hand)"}.get(i["quelle"], i["quelle1"])
        z.append({"Indikator": i["name"], "Wert": r["anzeige"], "Daten vom": ui.datum_txt(r["datum"]), "Aktuell aus": r["herkunft"] + (f" ({r['person']})" if r["person"] else ""),
                  "Quelle": q, "Rechnung": BER.get(i["id"], TR.get(i["transform"], i["transform"])), "Erscheint": i["rhythmus"], "Schwellen": i["schwelle"]})
    return pd.DataFrame(z)


def zeile(ctx, pfad: str):
    """Kurze Zeile unter dem Seitentitel: Datenstand + aufklappbare Herkunft."""
    e = eintrag(pfad)
    if e is None:
        return
    zs, qs = e
    alt = [QUELLEN[q][0].split(" (")[0] for q in qs if stand(ctx, q)[2] in (ALT, FEHLT)]
    titel = "Woher kommen die Zahlen?" + (f" Achtung, nicht aktuell: {', '.join(alt[:3])}" if alt else " Alle Quellen aktuell")
    with st.expander(titel, icon=":material/warning:" if alt else ":material/info:"):
        st.markdown(_quellen_html(ctx, qs), unsafe_allow_html=True)
        if zs:
            st.markdown(_zahlen_html(zs), unsafe_allow_html=True)
        if pfad in C.KAPITEL_BY_ID:
            st.dataframe(indikatoren_tabelle(ctx, pfad), hide_index=True, width="stretch")


CSS = """<style>
  .hk {display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.9fr) minmax(0,1.3fr); gap:18px; padding:9px 0; border-top:1px solid #E1E6ED; font-size:0.88rem; line-height:1.45;}
  .hkk {border-top:0; color:#4C5A6E; padding:10px 0 6px; font-weight:500;}
  @media (max-width:800px) {.hk {grid-template-columns:1fr; gap:4px;} .hkk {display:none;}}
</style>"""


def _seitenkopf_erweitern():
    """ui.seitenkopf zeigt zusätzlich die Herkunft (hier eingehängt statt in makro/ui.py, damit alle Dateien im gleichen Ordner liegen)."""
    alt = ui.seitenkopf
    if getattr(alt, "_mit_herkunft", False):
        return

    def neu(*a, **k):
        alt(*a, **k)
        f = st.session_state.get("_nach_kopf")
        if callable(f) and not st.session_state.get("_ohne_herkunft"):
            f()
    neu._mit_herkunft = True
    ui.seitenkopf = neu


def einhaengen(ctx, pfad: str):
    """Merkt sich die Seite; der Seitenkopf zeigt danach die Zeile genau einmal."""
    _seitenkopf_erweitern()
    offen = {"ja": True}

    def nach_kopf():
        if offen["ja"]:
            offen["ja"] = False
            try:
                zeile(ctx, pfad)
            except Exception as e:  # noqa: BLE001 – Herkunft ist Zusatz, die Seite läuft auch ohne
                st.caption(f"Herkunft der Zahlen nicht anzeigbar ({type(e).__name__}).")
    st.session_state["_nach_kopf"] = nach_kopf
    st.markdown(CSS, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Rechenproben: wichtige Zahlen auf einem zweiten Weg
# ---------------------------------------------------------------------------
def rechenproben(ctx, fred: dict, lade_kurse) -> list[dict]:
    """[{zahl, probe, abweichung, ok}] – jede Probe rechnet unabhängig von der Funktion, die das Dashboard nutzt."""
    import analyse as A
    import faktoren as FK
    import portfolio as P
    import rebalancing as RB
    import risiko as RI
    import tagesverlauf as TV
    from makro import szenarien as SZ

    out = []

    def probe(zahl: str, wie: str, fn, grenze: float, einheit: str = ""):
        try:
            n, d = fn()
            out.append(dict(zahl=zahl, probe=f"{wie} ({n} geprüft)", abweichung=f"{ui.de(d, 4)}{' ' + einheit if einheit else ''}", ok=d <= grenze,
                            soll="höchstens " + f"{grenze:g}".replace(".", ",").replace("1e-06", "0,000001") + (f" {einheit}" if einheit else "")))
        except Exception as e:  # noqa: BLE001
            out.append(dict(zahl=zahl, probe=wie, abweichung=f"nicht prüfbar ({type(e).__name__})", ok=None, soll=""))

    B = RB.bestand(ctx, fred, lade_kurse)

    def tag():
        R = TV.berechne(ctx, fred, lade_kurse)
        v = P.verlauf(R["tx"], R["kurse"], fred, R["kapital"]).reindex(R["tage"])
        return len(v), float((v - R["wert"]).abs().max())
    probe("Veränderung pro Tag", "Summe aller Positionen gegen das Gesamtvermögen des Trackers, jeder Handelstag", tag, 0.01, "USD")

    def scores():
        D = FK.lade(ctx, B, lade_kurse)
        g, _ = FK.gueltig(ctx)
        S = FK.score(D["Z"], g)["score"]
        roh, sek = D["roh"], D["roh"]["sektor"].to_dict()
        zf: dict = {}
        for f, teile in FK.GROESSEN.items():
            sammel: dict = {t: [] for t in roh.index}
            for k, vz, fn in teile:
                if k not in roh:
                    continue
                w = {t: float(x) for t, x in roh[k].items() if pd.notna(x)}
                if fn is not None:
                    w = {t: fn(x) for t, x in w.items() if x > 0}
                if len(w) < 3:
                    continue
                lo, hi = np.percentile(list(w.values()), [2, 98])
                w = {t: min(max(x, lo), hi) for t, x in w.items()}
                med = {s: np.median([x for t, x in w.items() if sek[t] == s]) for s in {sek[t] for t in w}}
                ab = {t: x - med[sek[t]] for t, x in w.items()}
                mi = sum(ab.values()) / len(ab)
                sd = math.sqrt(sum((x - mi) ** 2 for x in ab.values()) / (len(ab) - 1))
                for t, x in ab.items():
                    sammel[t].append(vz * max(-2.5, min(2.5, x / sd if sd else 0.0)))
            zf[f] = {t: sum(l) / len(l) for t, l in sammel.items() if l}
        m = {}
        for t in roh.index:
            gs = sum(g[f] for f in zf if t in zf[f])
            if gs > 0:
                m[t] = sum(g[f] * zf[f][t] for f in zf if t in zf[f]) / gs
        mi = sum(m.values()) / len(m)
        sd = math.sqrt(sum((x - mi) ** 2 for x in m.values()) / (len(m) - 1))
        d = [abs(max(0, min(100, 50 + 20 * (x - mi) / sd)) - float(S[t])) for t, x in m.items()]
        return len(d), max(d)
    probe("Faktor-Score", "ganze Rechnung von den Rohdaten bis zum Score noch einmal einzeln", scores, 0.001, "Punkte")

    def betas():
        D = FK.lade(ctx, B, lade_kurse)
        spx = (lade_kurse(("^GSPC",))[0] or {}).get("^GSPC")
        m = 0.0
        n = 0
        for t, r in D["roh"].iterrows():
            if pd.isna(r.get("beta")) or t not in B["kurse"]:
                continue
            x = pd.concat([B["kurse"][t].dropna().pct_change().dropna().iloc[-252:], spx.pct_change()], axis=1, join="inner").dropna().to_numpy()
            m, n = max(m, abs(float(np.polyfit(x[:, 1], x[:, 0], 1)[0]) - float(r["beta"]))), n + 1
        return n, m
    probe("Beta je Titel", "Steigung einer Regression statt Kovarianz ÷ Varianz", betas, 1e-6)

    def anleihen():
        m = 0.0
        for _, r in B["tr"].iterrows():
            T, y, c = float(r["restlaufzeit"]), float(r["rendite"]) / 100, float(r["kupon"])
            t, zeiten = T, []
            while t > 1e-9:
                zeiten.append(t)
                t -= 0.5
            bar = sum(c / 2 / (1 + y / 2) ** (2 * x) for x in zeiten) + 100 / (1 + y / 2) ** (2 * T)
            m = max(m, abs(bar - c / 2 * (1 - zeiten[-1] / 0.5) - float(r["kurs"])))
        return len(B["tr"]), m
    probe("Treasury-Kurs", "alle Zahlungen einzeln diskontiert", anleihen, 0.0001, "Punkte")

    def kz():
        h, _, _ = A.lade_historie((A.SPX, A.RF_TICKER), 1)
        r = h[A.SPX].pct_change().dropna()
        rf = A.rf_reihe(h, r.index)
        k = A.kennzahlen(r, rf, r)
        x, e = r.to_numpy(), (r - rf).to_numpy()
        vola = math.sqrt(sum((v - x.mean()) ** 2 for v in x) / (len(x) - 1)) * math.sqrt(252) * 100
        sh = e.mean() / math.sqrt(sum((v - e.mean()) ** 2 for v in e) / (len(e) - 1)) * math.sqrt(252)
        hoch, w, dd = 0.0, 1.0, 0.0
        for v in x:
            w *= 1 + v
            hoch = max(hoch, w)
            dd = min(dd, w / hoch - 1)
        return 4, max(abs(vola - k["vola"]), abs(sh - k["sharpe"]), abs(dd * 100 - k["mdd"]), abs(k["beta"] - 1))
    probe("Volatilität, Sharpe, Drawdown, Beta", "für SPY Schritt für Schritt, Beta gegen sich selbst muss 1 sein", kz, 1e-6)

    def rb():
        h, _, _ = A.lade_historie(tuple(sorted(B["ak"]["ticker"])), 1)
        g = {t: float(w) / B["total"] for t, w in zip(B["ak"]["ticker"], B["ak"]["wert"]) if t in h}
        return len(g), abs(float(A.risikobeitraege(A.renditen(h, sorted(g))[0], g).sum()) - 100)
    probe("Risikobeiträge", "Summe muss 100 % sein", rb, 1e-6, "%")

    def sim():
        s = SZ.simuliere(ctx.szdef, ctx.szen, ctx.sig, None, ctx.bond)
        par = [p for p in ("sp500", "dgs10", "dgs2") if p in s]
        return len(par), max(abs(float(s[p].mean()) - float(ctx.gew["param"][p])) / (float(s[p].std()) / math.sqrt(len(s))) for p in par)
    probe("Simulation", "Mittel der 20’000 Ziehungen gegen den gewichteten Wert, in Standardfehlern", sim, 4.0)

    def budget():
        r = RI.berechne(ctx)
        return 3, abs(sum(r["beitrag"].values()) - 1) * 100
    probe("Risikobudget", "Anteile am Tracking Error ergeben 100 %", budget, 1e-6, "%")
    return out


def seite(ctx, fred: dict, lade_kurse):
    alle = {q: stand(ctx, q) for q in QUELLEN}
    n = [QUELLEN[q][0].split(" (")[0] for q, s in alle.items() if s[2] in (ALT, FEHLT)]
    ui.seitenkopf("Alle Quellen sind aktuell" if not n else f"{len(n)} {'Quelle ist' if len(n) == 1 else 'Quellen sind'} nicht aktuell",
                  "Woher jede Zahl kommt, wie sie gerechnet wird und wann sie zuletzt aktualisiert wurde." + (f" Betroffen: {', '.join(n)}." if n else ""), over="Datenquellen & Formeln")
    t1, t2, t3, t4 = st.tabs(["Quellen und Stand", "Formeln", "Makro-Indikatoren", "Rechenproben"])
    with t1:
        st.markdown(_quellen_html(ctx, list(QUELLEN)), unsafe_allow_html=True)
        st.caption("«Veraltet» heisst: älter als für diese Quelle üblich. Nach Feiertagen kann das normal sein. Zeiten der automatischen Läufe sind Richtwerte, GitHub startet sie oft etwas später.")
    with t2:
        s = st.text_input("Suchen", placeholder="z. B. Sharpe, Momentum, Duration", key="hk_suche").strip().lower()
        t = [k for k, v in ZAHLEN.items() if not s or s in " ".join(v).lower()]
        st.markdown(_zahlen_html(t) if t else "Nichts gefunden.", unsafe_allow_html=True)
    with t3:
        st.dataframe(indikatoren_tabelle(ctx), hide_index=True, width="stretch", height=640)
    with t4:
        st.markdown("Rechnet wichtige Zahlen auf einem zweiten Weg nach. Das findet Rechenfehler, aber keine falschen Ausgangsdaten. "
                    "Den Vergleich mit der Dozenten-App macht die Qualitätskontrolle.")
        if st.button("Rechenproben starten", type="primary", icon=":material/calculate:", key="hk_start"):
            with st.spinner("Rechne nach …"):
                st.session_state["hk_proben"] = (pd.Timestamp.now(tz=ZH).strftime("%d.%m.%Y %H:%M"), rechenproben(ctx, fred, lade_kurse))
        if x := st.session_state.get("hk_proben"):
            p = x[1]
            f = sum(1 for r in p if r["ok"] is False)
            o = sum(1 for r in p if r["ok"] is None)
            (st.error if f else st.success)(f"{sum(1 for r in p if r['ok'])} von {len(p)} Proben stimmen" + (f", {f} weichen ab" if f else "") + (f", {o} nicht prüfbar" if o else "") + f". Stand {x[0]}.")
            st.dataframe(pd.DataFrame([{"Ergebnis": "stimmt" if r["ok"] else "nicht prüfbar" if r["ok"] is None else "weicht ab", "Zahl": r["zahl"], "Probe": r["probe"],
                                        "Grösste Abweichung": r["abweichung"], "Erlaubt": r["soll"]} for r in p]), hide_index=True, width="stretch")
