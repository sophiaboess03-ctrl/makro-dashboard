"""Lese-Schnittstelle der FHGR-Portfoliosimulation (Dozenten-App) – Abruf und Auswertung, ohne Streamlit.

Die API liefert JSON (GET, Bearer-Schlüssel «psk_…»). Weil die Feldnamen der Antworten vorab nicht bekannt waren, ist die
Auswertung bewusst tolerant: Felder werden über Namenslisten (deutsch/englisch, camelCase/snake_case) erkannt, Gewichte und
Renditen als Dezimalzahl oder in % akzeptiert, und alles, was nicht zugeordnet werden kann, bleibt in den Rohdaten sichtbar.
Sobald die echten Antworten bekannt sind, lassen sich die Namenslisten (ALIAS, PERIODEN, SEITEN, MASSE) gezielt ergänzen.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass

import pandas as pd
import requests

from makro import config as C

BASIS_STANDARD = "https://fhgr-portfoliosimulation.azurewebsites.net"
PRAEFIX = "/extern/v1"
ENDPUNKTE = {  # Pfad → Anzeigename (Reihenfolge = Abrufreihenfolge)
    "team": "Team", "portfolio": "Portfolio", "allokation": "Allokation", "sektoren": "Sektoren",
    "performance": "Performance", "ips": "IPS", "erwartungen": "Erwartungen", "benchmark": "Benchmark",
}
FEHLERTEXT = {
    -1: "Zeitüberschreitung – die Dozenten-App hat zu lange nicht geantwortet.",
    0: "Keine Verbindung zur Dozenten-App.",
    401: "Schlüssel fehlt, ist ungültig, abgelaufen oder wurde widerrufen (401).",
    403: "Zugriff verweigert (403).",
    404: "Adresse nicht gefunden (404) – stimmt die Adresse der Dozenten-App?",
    429: "Zu viele Abrufe (429) – höchstens 60 pro Minute.",
    503: "Der Handel ist in der Dozenten-App noch nicht eingerichtet (503).",
}


class ApiFehler(Exception):
    def __init__(self, status: int, text: str, retry_after: str | None = None):
        super().__init__(text)
        self.status, self.text, self.retry_after = status, text, retry_after


def hashlib_sig(schluessel: str) -> str:
    """Kurzer Fingerabdruck des Schlüssels (für den Zwischenspeicher, damit der Schlüssel selbst nie als Cache-Schlüssel dient)."""
    return hashlib.sha256(str(schluessel).encode("utf-8")).hexdigest()[:16]


def basis_url(url: str | None) -> str:
    """«https://…azurewebsites.net/#/», «…/extern/v1/» oder leer → Basis ohne Schrägstrich am Ende."""
    u = str(url or "").strip() or BASIS_STANDARD
    u = u.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if u.endswith(PRAEFIX):
        u = u[: -len(PRAEFIX)]
    if not u.startswith("http"):
        u = "https://" + u
    return u.rstrip("/")


LESE_TIMEOUT = 60        # Sekunden, die auf eine Antwort gewartet wird (die Dozenten-App rechnet z. T. länger)
VERBINDUNG_TIMEOUT = 10


def abrufen(basis: str, schluessel: str, pfad: str, timeout: float | None = None, ohne_schluessel: bool = False):
    """Ein GET-Abruf. Gibt das JSON zurück oder wirft ApiFehler (der Schlüssel erscheint nie in einer Meldung).
    Status -1 = Zeitüberschreitung (App erreichbar, aber zu langsam), 0 = keine Verbindung."""
    url = f"{basis_url(basis)}{PRAEFIX}/{pfad.lstrip('/')}"
    kopf = {"Accept": "application/json"}
    if not ohne_schluessel:
        kopf["Authorization"] = f"Bearer {schluessel}"
    lese = timeout or LESE_TIMEOUT
    try:
        r = requests.get(url, headers=kopf, timeout=(VERBINDUNG_TIMEOUT, lese))
    except requests.ReadTimeout:
        raise ApiFehler(-1, f"Die Dozenten-App hat nicht innert {int(lese)} s geantwortet (Zeitüberschreitung).") from None
    except requests.RequestException as e:
        raise ApiFehler(0, f"{FEHLERTEXT[0]} ({type(e).__name__})") from None
    if r.status_code != 200:
        detail = ""
        try:
            j = r.json()
            detail = str(j.get("detail") or j.get("fehler") or j.get("error") or j.get("message") or "") if isinstance(j, dict) else ""
        except ValueError:
            detail = ""
        if schluessel:
            detail = detail.replace(schluessel, "psk_…")
        text = FEHLERTEXT.get(r.status_code, f"Fehler {r.status_code}.")
        raise ApiFehler(r.status_code, text + (f" Meldung der App: {detail[:200]}" if detail else ""),
                        r.headers.get("Retry-After"))
    try:
        return r.json()
    except ValueError:
        raise ApiFehler(r.status_code, "Die Antwort ist kein JSON – stimmt die Adresse der Dozenten-App?") from None


def alle_abrufen(basis: str, schluessel: str, abruf=abrufen, pause: float = 0.0, parallel: int = 3,
                 wiederholen: bool = True) -> dict:
    """Ruft alle Endpunkte ab: zuerst «team» (prüft Schlüssel und Verbindung), dann die übrigen parallel (höchstens 3
    gleichzeitig). Bei 401/429 oder fehlender Verbindung wird abgebrochen. Eine Zeitüberschreitung betrifft nur den
    jeweiligen Bereich und wird einmal wiederholt. Gibt {pfad: {"daten", "fehler", "status", "zeit"}} zurück."""
    from concurrent.futures import ThreadPoolExecutor

    def eins(p):
        versuche = 2 if wiederholen else 1
        for i in range(versuche):
            try:
                return dict(daten=abruf(basis, schluessel, p), fehler=None, status=200, zeit=time.time())
            except ApiFehler as e:
                if e.status == -1 and i + 1 < versuche:
                    continue
                return dict(daten=None, fehler=e.text, status=e.status, retry_after=e.retry_after, zeit=time.time())

    out = {"team": eins("team")}
    erster = out["team"]
    if erster["status"] in (0, 401, 429):
        for p in ENDPUNKTE:
            if p != "team":
                out[p] = dict(daten=None, fehler=erster["fehler"], status=erster["status"], retry_after=erster.get("retry_after"),
                              zeit=time.time(), nicht_versucht=True)
        return out
    rest = [p for p in ENDPUNKTE if p != "team"]
    if parallel > 1:
        with ThreadPoolExecutor(max_workers=parallel) as ex:
            for p, a in zip(rest, ex.map(eins, rest)):
                out[p] = a
    else:
        for p in rest:
            out[p] = eins(p)
            if pause:
                time.sleep(pause)
    return {p: out[p] for p in ENDPUNKTE}


# ---------------------------------------------------------------------------
# Namen erkennen
# ---------------------------------------------------------------------------
_UML = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"})


def norm(k) -> str:
    """«seitStart», «seit_start», «Seit Start» → «seitstart»."""
    return re.sub(r"[^a-z0-9]", "", str(k).translate(_UML).lower())


def zahl(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and math.isnan(v)) else float(v)
    s = str(v).strip().replace("'", "").replace("’", "").replace("−", "-").replace(" ", "")
    if not s:
        return None
    if s.endswith("%"):
        z = zahl(s[:-1])
        return z / 100 if z is not None else None
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", s):
        s = s.replace(",", "")
    elif re.fullmatch(r"-?\d+,\d+", s):
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


ALIAS = {
    "ticker": ["ticker", "symbol", "kuerzel", "tickersymbol", "titelid", "code"],
    "isin": ["isin", "cusip"],
    "name": ["name", "bezeichnung", "titelname", "titel", "beschreibung", "wertpapier", "security", "instrument"],
    "klasse": ["assetklasse", "anlageklasse", "klasse", "assetclass", "kategorie", "typ", "type", "art"],
    "sektor": ["sektor", "sector", "branche", "gicssektor", "gics"],
    "stueck": ["stueck", "stuck", "stueckzahl", "anzahl", "menge", "quantity", "shares", "nominal", "bestand", "units"],
    "kurs": ["aktuellerkurs", "kurs", "schlusskurs", "letzterkurs", "preis", "price", "lastprice", "last"],
    "wert": ["marktwert", "marketvalue", "positionswert", "wert", "value", "betrag", "amount"],
    "gewicht": ["istgewicht", "gewicht", "anteil", "weight", "portfoliogewicht"],
    "einstand": ["einstandskurs", "startkurs", "anfangskurs", "kaufkurs", "einstiegskurs", "einstandspreis", "kaufpreis",
                 "einstand", "avgprice", "averageprice", "avgcost", "durchschnittskurs", "buyprice", "purchaseprice", "entryprice",
                 "kursstart", "kursbeikauf", "kurskauf"],
    "einstandswert": ["einstandswert", "kaufwert", "investiert", "kostenbasis", "costbasis", "einstandsbetrag", "anschaffungswert"],
    "kupon": ["kupon", "coupon", "couponrate", "nominalzins", "zinssatz", "zins"],
    "faelligkeit": ["faelligkeit", "maturity", "maturitydate", "verfall", "verfalldatum", "laufzeitende", "faelligkeitsdatum",
                    "rueckzahlung", "endfaelligkeit"],
    "total": ["gesamtvermoegen", "gesamtwert", "totalvermoegen", "vermoegen", "portfoliowert", "nav", "total", "totalvalue",
              "gesamt", "wertportfolio"],
    "cash": ["cash", "liquiditaet", "kasse", "barbestand", "geld", "cashbestand", "kontostand"],
    "datum": ["datum", "stand", "stichtag", "asof", "date", "handelstag", "tag", "zeit", "timestamp"],
}
TAG_SPALTE = ["tagesaenderung", "tagesveraenderung", "aenderungheute", "veraenderungheute", "tagesrendite", "tagesperformance",
              "daychange", "changetoday", "heute", "change"]


def spalte(cols, art: str | list[str], ausser: tuple = ()) -> str | None:
    """Erste passende Spalte: zuerst exakte Namen, dann (bei Namen ab 5 Zeichen) Teil-Treffer."""
    namen = ALIAS[art] if isinstance(art, str) else art
    nc = {c: norm(c) for c in cols if c not in ausser}
    for n in namen:
        for c, k in nc.items():
            if k == n:
                return c
    for n in namen:
        if len(n) < 5:
            continue
        for c, k in nc.items():
            if n in k:
                return c
    return None


def finde(obj, art: str | list[str], tiefe: int = 2):
    """Skalarer Wert zu einem Begriff in einem dict (auch eine bzw. zwei Ebenen tiefer)."""
    if not isinstance(obj, dict):
        return None
    skal = [k for k, v in obj.items() if _skalar(v)]
    k = spalte(skal, art)
    if k is not None:
        return obj[k]
    if tiefe > 0:
        for v in obj.values():
            if isinstance(v, dict):
                w = finde(v, art, tiefe - 1)
                if w is not None:
                    return w
    return None


def _skalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


SEKTOR_NAMEN = {norm(k): k for k in C.SEKTOREN}
SEKTOR_NAMEN.update({norm(v): k for k, v in C.SEKTOR_DOZENT.items()})
SEKTOR_NAMEN.update({norm(k): v for k, v in {
    "Information Technology": "IT", "Informationstechnologie": "IT", "Technology": "IT", "Tech": "IT",
    "Health Care": "Gesundheit", "Healthcare": "Gesundheit", "Gesundheitswesen": "Gesundheit",
    "Financials": "Finanzen", "Finanzwesen": "Finanzen", "Financial Services": "Finanzen", "Finanzdienstleistungen": "Finanzen",
    "Consumer Discretionary": "Zykl. Konsum", "Zyklischer Konsum": "Zykl. Konsum", "Nicht-Basiskonsumgüter": "Zykl. Konsum",
    "Consumer Cyclical": "Zykl. Konsum", "Zyklische Konsumgüter": "Zykl. Konsum",
    "Consumer Staples": "Basiskonsum", "Basiskonsumgüter": "Basiskonsum", "Consumer Defensive": "Basiskonsum",
    "Nichtzyklischer Konsum": "Basiskonsum", "Communication Services": "Kommunikation", "Kommunikationsdienste": "Kommunikation",
    "Telekommunikation": "Kommunikation", "Industrials": "Industrie", "Energy": "Energie", "Utilities": "Versorger",
    "Versorgungsbetriebe": "Versorger", "Real Estate": "Immobilien", "Materials": "Grundstoffe", "Basic Materials": "Grundstoffe",
    "Rohstoffe": "Grundstoffe", "Roh-, Hilfs- und Betriebsstoffe": "Grundstoffe", "Werkstoffe": "Grundstoffe",
}.items()})
KLASSEN_NAMEN = {"aktien": "Aktien", "aktie": "Aktien", "equity": "Aktien", "equities": "Aktien", "stocks": "Aktien",
                 "stock": "Aktien", "aktienanteil": "Aktien", "anleihen": "Treasuries", "anleihe": "Treasuries",
                 "treasuries": "Treasuries", "treasury": "Treasuries", "ustreasuries": "Treasuries", "bonds": "Treasuries",
                 "bond": "Treasuries", "obligationen": "Treasuries", "staatsanleihen": "Treasuries", "fixedincome": "Treasuries",
                 "renten": "Treasuries", "festverzinsliche": "Treasuries", "cash": "Cash", "liquiditaet": "Cash",
                 "geldmarkt": "Cash", "kasse": "Cash", "barmittel": "Cash"}


def sektor_name(x) -> str | None:
    n = norm(x)
    if n in SEKTOR_NAMEN:
        return SEKTOR_NAMEN[n]
    for k, v in SEKTOR_NAMEN.items():
        if len(k) >= 6 and (n.startswith(k) or k.startswith(n) and len(n) >= 6):
            return v
    return None


def klasse_name(x) -> str | None:
    n = norm(x)
    if n in KLASSEN_NAMEN:
        return KLASSEN_NAMEN[n]
    if "treas" in n or "anleih" in n or "bond" in n or "oblig" in n:
        return "Treasuries"
    if "aktie" in n or "equit" in n:
        return "Aktien"
    if n.startswith("cash") or "liquid" in n:
        return "Cash"
    return None


ISIN_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b")
DATUM_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def schoen(k) -> str:
    """Feldname lesbar machen: «seitStart» → «Seit Start», «cash_im_sektor» → «Cash im Sektor»."""
    s = str(k)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s).replace("_", " ").replace("-", " ").strip()
    s = re.sub(r"\s+", " ", s)
    ersatz = {"ae": "ä", "oe": "ö", "ue": "ü"}
    woerter = []
    for w in s.split(" "):
        lw = w.lower()
        if lw in ("aenderung", "veraenderung", "tagesaenderung", "vermoegen", "gesamtvermoegen", "stueck", "liquiditaet",
                  "fuer", "laeuft", "kuerzel", "groesse", "uebergewicht", "untergewicht", "gueltig"):
            for a, b in ersatz.items():
                w = w.replace(a, b)
        woerter.append(w)
    s = " ".join(woerter)
    return s[:1].upper() + s[1:] if s else s


# ---------------------------------------------------------------------------
# Tabellen und Reihen aus beliebigem JSON
# ---------------------------------------------------------------------------
def _flach(d: dict, pre: str = "") -> dict:
    """Verschachtelte skalare Felder eines dict flach («kurs.aktuell»); Listen werden ausgelassen."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flach(v, f"{pre}{k}."))
        elif _skalar(v):
            out[f"{pre}{k}"] = v
    return out


def _ist_datum(v) -> bool:
    return isinstance(v, str) and bool(DATUM_RE.match(v.strip()))


def label(d: dict) -> str | None:
    """Name eines Listeneintrags (Ticker, Sektor, Klasse, Name …)."""
    for art in ("ticker", "sektor", "klasse", "name", "isin"):
        k = spalte([k for k, v in d.items() if isinstance(v, str) and v.strip()], art)
        if k:
            return str(d[k]).strip()
    for k, v in d.items():
        if isinstance(v, str) and v.strip() and not _ist_datum(v):
            return v.strip()
    return None


def tabellen(obj, pfad: tuple = ()) -> list[tuple[tuple, pd.DataFrame]]:
    """Alle Listen von Objekten (ausser Zeitreihen) als DataFrame, mit Pfad."""
    out = []
    if isinstance(obj, list):
        dicts = [x for x in obj if isinstance(x, dict)]
        if dicts and len(dicts) == len(obj):
            df = pd.DataFrame([_flach(x) for x in dicts])
            if not _ist_reihe(df):
                out.append((pfad, df))
            for i, x in enumerate(dicts):
                for k, v in x.items():
                    if isinstance(v, (list, dict)) and not (isinstance(v, dict) and all(_skalar(w) for w in v.values())):
                        out += tabellen(v, pfad + (label(x) or str(i), k))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (list, dict)):
                out += tabellen(v, pfad + (k,))
    return out


def _ist_reihe(df: pd.DataFrame) -> bool:
    if df.empty or len(df) < 3:
        return False
    for c in df.columns:
        s = df[c].dropna()
        if len(s) and s.map(_ist_datum).mean() > 0.8 and df[c].nunique() > 0.8 * len(df):
            return True
    return False


def reihen(obj, pfad: tuple = ()) -> list[tuple[str, pd.DataFrame]]:
    """Zeitreihen: Listen von {datum, wert…}, dicts {datum: wert} oder parallele Listen (Daten + Werte)."""
    if not pfad:
        import dozent_schema as DS

        if DS.ist_performance(obj):              # Update 39: Verlauf seit Start (Dezimal) aus `zeilen[P].reihe`
            return DS.reihen(obj)
    out = []
    if isinstance(obj, list):
        dicts = [x for x in obj if isinstance(x, dict)]
        if dicts and len(dicts) == len(obj):
            df = pd.DataFrame([_flach(x) for x in dicts])
            dcol = next((c for c in df.columns if df[c].dropna().map(_ist_datum).mean() > 0.8), None) if len(df) >= 2 else None
            if dcol is not None:
                idx = pd.to_datetime(df[dcol].astype(str).str[:10], errors="coerce")
                num = pd.DataFrame({c: df[c].map(zahl) for c in df.columns if c != dcol})
                num = num.loc[:, num.notna().mean() > 0.5]
                if len(num.columns):
                    num.index = idx
                    num = num[num.index.notna()].sort_index()
                    out.append((" › ".join(schoen(p) for p in pfad) or "Reihe", num))
                return out
            for i, x in enumerate(dicts):
                for k, v in x.items():
                    if isinstance(v, (list, dict)):
                        out += reihen(v, pfad + (label(x) or str(i), k))
        elif obj and len(obj) >= 2 and all(isinstance(x, list) and len(x) == 2 and _ist_datum(x[0]) for x in obj):
            s = pd.Series([zahl(x[1]) for x in obj], index=pd.to_datetime([x[0][:10] for x in obj], errors="coerce"))
            out.append((" › ".join(schoen(p) for p in pfad) or "Reihe", s.sort_index().to_frame("Wert")))
    elif isinstance(obj, dict):
        keys = list(obj.keys())
        if len(keys) >= 3 and sum(_ist_datum(k) for k in keys) >= 0.8 * len(keys):
            s = pd.Series({pd.Timestamp(k[:10]): zahl(v) for k, v in obj.items() if _ist_datum(k) and _skalar(v)}).sort_index()
            if s.notna().any():
                out.append((" › ".join(schoen(p) for p in pfad) or "Reihe", s.to_frame("Wert")))
            return out
        listen = {k: v for k, v in obj.items() if isinstance(v, list) and len(v) >= 3 and all(_skalar(x) for x in v)}
        dk = next((k for k, v in listen.items() if sum(_ist_datum(x) for x in v) >= 0.8 * len(v)), None)
        if dk is not None:
            n = len(listen[dk])
            num = {k: [zahl(x) for x in v] for k, v in listen.items() if k != dk and len(v) == n}
            num = {k: v for k, v in num.items() if sum(x is not None for x in v) > 0.5 * n}
            if num:
                df = pd.DataFrame(num, index=pd.to_datetime([str(x)[:10] for x in listen[dk]], errors="coerce")).sort_index()
                out.append((" › ".join(schoen(p) for p in pfad) or "Reihe", df))
        for k, v in obj.items():
            if isinstance(v, (list, dict)) and k not in listen:
                out += reihen(v, pfad + (k,))
    return out


@dataclass
class Item:
    """Listeneintrag im Pfad (z. B. ein Sektor in einer Liste), damit er vom Feldnamen unterschieden wird."""
    name: str


def blaetter(obj, pfad: tuple = ()) -> list[tuple[tuple, object]]:
    """Alle skalaren Werte mit Pfad. Listeneinträge erscheinen als Item(Name); Zeitreihen werden übersprungen."""
    out = []
    if isinstance(obj, dict):
        keys = list(obj.keys())
        if len(keys) >= 3 and sum(_ist_datum(k) for k in keys) >= 0.8 * len(keys):
            return out
        for k, v in obj.items():
            if _skalar(v):
                out.append((pfad + (k,), v))
            else:
                out += blaetter(v, pfad + (k,))
    elif isinstance(obj, list):
        for i, x in enumerate(obj):
            if isinstance(x, dict):
                if any(_ist_datum(v) for k, v in x.items() if norm(k) in ALIAS["datum"]):
                    continue                                     # Punkt einer Zeitreihe
                out += blaetter(x, pfad + (Item(label(x) or str(i)),))
            elif _skalar(x):
                out.append((pfad + (Item(str(i)),), x))
    return out


def _als_prozent(werte: pd.Series) -> pd.Series:
    """Gewichte/Renditen: Dezimalzahl (0.45) → 45; schon in % (45) bleibt."""
    w = pd.to_numeric(werte, errors="coerce")
    if w.notna().any() and w.abs().max() <= 1.5:
        return w * 100
    return w


# ---------------------------------------------------------------------------
# Auswertung je Endpunkt
# ---------------------------------------------------------------------------
def team_info(t) -> dict:
    t = t if isinstance(t, dict) else {}
    return dict(name=finde(t, ["teamname", "name", "team", "bezeichnung"]), saison=finde(t, ["saison", "season", "semester"]),
                start=finde(t, ["start", "startdatum", "beginn", "von"]), ende=finde(t, ["ende", "enddatum", "bis", "schluss"]),
                startkapital=zahl(finde(t, ["startkapital", "anfangskapital", "kapital", "initialcapital"])))


def _klasse_raten(row) -> str:
    for c in ("klasse", "name", "ticker", "isin", "sektor"):
        v = row.get(c)
        if v is None or (isinstance(v, float) and math.isnan(v)):
            continue
        k = klasse_name(v) if c == "klasse" else None
        if k:
            return {"Aktien": "Aktie", "Treasuries": "Treasury"}.get(k, k)
    txt = " ".join(str(row.get(c) or "") for c in ("name", "ticker", "isin"))
    if re.search(r"US912[0-9A-Z]{6}\d|treasury|t-note|t-bond|t-bill|\bnote\b|\bbond\b|\d+(\.\d+)?\s?%\s", txt, re.I):
        return "Treasury"
    return "Aktie"


def _text(v) -> str | None:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    t = str(v).strip()
    return t or None


def positionen_df(p) -> tuple[pd.DataFrame, pd.DataFrame | None, str]:
    """(einheitliche Positionstabelle, Rohtabelle, Pfad). Spalten: ticker, isin, name, klasse, sektor, stueck, kurs, wert,
    gewicht, tag_usd, tag_pct."""
    leer = pd.DataFrame(columns=["ticker", "isin", "name", "klasse", "sektor", "stueck", "kurs", "wert", "gewicht", "tag_usd",
                                 "tag_pct"])
    kand = tabellen(p)
    if not kand:
        return leer, None, ""

    def punkte(pt):
        pf, df = pt
        s = sum(spalte(df.columns, a) is not None for a in ("stueck", "kurs", "wert")) * 2
        s += 3 if any(w in norm(" ".join(map(str, pf))) for w in ("position", "holding", "bestand", "titel")) else 0
        return s + min(len(df), 50) / 100
    pf, roh = max(kand, key=punkte)
    cols = list(roh.columns)
    m = {a: spalte(cols, a) for a in ("ticker", "isin", "name", "klasse", "sektor", "stueck", "kurs", "wert", "gewicht")}
    if m["name"] == m["ticker"]:
        m["name"] = None
    belegt = {c for c in m.values() if c}
    tag = [c for c in cols if c not in belegt and any(t in norm(c) for t in TAG_SPALTE) and "datum" not in norm(c)]
    tag_pct = next((c for c in tag if any(w in norm(c) for w in ("pct", "prozent", "rendite", "percent", "proz"))), None)
    tag_usd = next((c for c in tag if c != tag_pct), None)
    if tag_usd and tag_pct is None:
        w = roh[tag_usd].map(zahl).dropna()
        if len(w) and w.abs().max() <= 1:
            tag_pct, tag_usd = tag_usd, None
    d = pd.DataFrame(index=roh.index)
    for a in ("einstand", "einstandswert", "kupon", "faelligkeit"):
        m[a] = spalte([c for c in cols if c not in {v for v in m.values() if v}], a)
    for a in ("ticker", "isin", "name", "klasse", "sektor"):
        d[a] = roh[m[a]].map(_text) if m[a] else None
    for a in ("stueck", "kurs", "wert"):
        d[a] = roh[m[a]].map(zahl) if m[a] else None
    d["gewicht"] = _als_prozent(roh[m["gewicht"]].map(zahl)) if m["gewicht"] else None
    d["einstand"] = roh[m["einstand"]].map(zahl) if m["einstand"] else None
    if m["einstand"] is None and m["einstandswert"]:
        ew = roh[m["einstandswert"]].map(zahl)
        d["einstand"] = [w / q if w is not None and q else None for w, q in zip(ew, d["stueck"])]
    d["kupon_roh"] = roh[m["kupon"]].map(zahl) if m["kupon"] else None
    d["faellig_roh"] = roh[m["faelligkeit"]].map(_text) if m["faelligkeit"] else None
    d["tag_usd"] = roh[tag_usd].map(zahl) if tag_usd else None
    d["tag_pct"] = roh[tag_pct].map(zahl) * 100 if tag_pct else None
    if d["isin"].isna().all():
        txt = roh.apply(lambda r: " ".join(str(x) for x in r.values), axis=1)
        d["isin"] = txt.map(lambda s: ISIN_RE.search(s).group(1) if ISIN_RE.search(s) else None)
    if m["wert"] is None and m["stueck"] and m["kurs"]:
        d["wert"] = d["stueck"] * d["kurs"]
    d["klasse"] = d.apply(lambda r: _klasse_raten(r.to_dict()), axis=1)
    d["sektor_app"] = d["sektor"].map(lambda s: sektor_name(s) if s else None)
    det = [treasury_details(r) if r["klasse"] == "Treasury" else (None, None) for _, r in d.iterrows()]
    d["kupon"] = [k for k, _ in det]
    d["faelligkeit"] = [f for _, f in det]
    return d, roh, " › ".join(schoen(x) for x in pf)


_MONATE_EN = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _datum_lesen(t) -> pd.Timestamp | None:
    """«2029-11-15», «15.11.2029», «11/15/2029», «11/15/29», «Nov 15 2029», «15-Nov-2029» → Timestamp."""
    if t is None:
        return None
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        return None
    s = str(t).strip()
    for rx, f in ((r"(\d{4})-(\d{2})-(\d{2})", lambda m: (int(m[1]), int(m[2]), int(m[3]))),
                  (r"(\d{1,2})\.(\d{1,2})\.(\d{4})", lambda m: (int(m[3]), int(m[2]), int(m[1]))),
                  (r"(\d{1,2})/(\d{1,2})/(\d{4})", lambda m: (int(m[3]), int(m[1]), int(m[2]))),
                  (r"(\d{1,2})/(\d{1,2})/(\d{2})\b", lambda m: (2000 + int(m[3]), int(m[1]), int(m[2]))),
                  (r"([A-Za-z]{3})[a-z]*\.? (\d{1,2}),? (\d{4})", lambda m: (int(m[3]), _MONATE_EN.get(m[1].lower()), int(m[2]))),
                  (r"(\d{1,2})[- ]([A-Za-z]{3})[a-z]*[- ](\d{4})", lambda m: (int(m[3]), _MONATE_EN.get(m[2].lower()), int(m[1])))):
        m = re.search(rx, s)
        if m:
            try:
                j, mo, ta = f(m)
                return pd.Timestamp(year=j, month=mo, day=ta) if mo else None
            except (ValueError, TypeError):
                continue
    return None


def treasury_details(r) -> tuple[float | None, pd.Timestamp | None]:
    """(Kupon in %, Fälligkeit) einer Treasury – aus eigenen Feldern oder aus dem Namen
    («US Treasury 4.25% 15.11.2029», «T 4 1/4 11/15/29», «T 4.25 11/15/29»)."""
    kupon = r.get("kupon_roh") if hasattr(r, "get") else None
    kupon = None if kupon is None or (isinstance(kupon, float) and math.isnan(kupon)) else float(kupon)
    if kupon is not None and kupon < 0.2:
        kupon *= 100                                    # 0.0425 → 4.25
    faellig = _datum_lesen(r.get("faellig_roh")) if hasattr(r, "get") else None
    name = " ".join(str(r.get(c) or "") for c in ("name", "ticker")) if hasattr(r, "get") else ""
    if kupon is None:
        m = re.search(r"(\d{1,2}(?:[.,]\d+)?)\s?%", name) or re.search(r"\bT\s+(\d{1,2}(?:\.\d+)?)(?:\s+(\d)/(\d))?\s", name + " ")
        if m:
            kupon = float(m.group(1).replace(",", "."))
            if m.lastindex and m.lastindex >= 3 and m.group(2):
                kupon += int(m.group(2)) / int(m.group(3))
    if faellig is None:
        faellig = _datum_lesen(name)
    return kupon, faellig


def portfolio_info(p) -> dict:
    import dozent_schema as DS

    if DS.ist_portfolio(p):                      # Update 39: bekanntes Format der Dozenten-App → feste Zuordnung
        return DS.portfolio_info(p)
    pos, roh, pfad = positionen_df(p)
    top = p if isinstance(p, dict) else {}
    skal = {k: v for k, v in top.items() if _skalar(v)}
    total = zahl(finde(skal, "total", 0) if skal else None)
    if total is None:
        total = zahl(finde(top, "total"))
    cash = zahl(finde(top, "cash"))
    datum = finde(top, "datum")
    wert_pos = float(pos["wert"].sum()) if len(pos) and pos["wert"].notna().any() else None
    if total is None and wert_pos is not None and cash is not None:
        total = wert_pos + cash
    if cash is None and total is not None and wert_pos is not None:
        cash = total - wert_pos
    tag = float(pos["tag_usd"].sum()) if len(pos) and pos["tag_usd"].notna().any() else zahl(finde(top, TAG_SPALTE))
    return dict(total=total, cash=cash, datum=datum, positionen=pos, roh=roh, pfad=pfad, wert_pos=wert_pos, tag_usd=tag,
                anzahl=len(pos))


def treasury_ersatz_aus_tx(tx: pd.DataFrame) -> dict:
    """{ISIN: (Kupon, Fälligkeit)} aus unseren Transaktionen – für Treasuries, die die Dozenten-App nur per CUSIP bezeichnet."""
    out = {}
    if tx is None or not len(tx):
        return out
    for _, t in tx[tx["klasse"] == "Treasury"].iterrows():
        m = ISIN_RE.search(f"{t['ticker']} {t['name']}")
        if m and pd.notna(t.get("kupon")) and pd.notna(t.get("faelligkeit")):
            out[m.group(1)] = (float(t["kupon"]), pd.Timestamp(t["faelligkeit"]))
    return out


def isin_aus_symbol(t: str) -> str | None:
    """«T912810FB9» oder «912810FB9» (CUSIP) → ISIN."""
    m = re.fullmatch(r"T?([0-9]{3}[0-9A-Z]{5}[0-9])", str(t or "").strip().upper())
    if not m:
        return None
    from analyse import isin_aus_cusip

    return isin_aus_cusip(m.group(1)) or None


def bestand_df(pi: dict, sp500: dict | None = None, heute: pd.Timestamp | None = None, sektor_ersatz: dict | None = None,
               treasury_ersatz: dict | None = None) -> pd.DataFrame:
    """Positionen des Simulationsportfolios im Format von portfolio.bewerte (für Monitoring-Regeln und Sektorprüfung):
    klasse ('Aktie'/'Treasury'), ticker (BRK-B statt BRK.B), name, sektor (Namen des Dashboards), menge, kurs, wert,
    restlaufzeit, duration, kupon, faelligkeit."""
    import portfolio as P

    heute = heute or pd.Timestamp.today().normalize()
    zeilen = []
    for _, r in pi["positionen"].iterrows():
        kl = r["klasse"]
        if kl not in ("Aktie", "Treasury"):
            continue
        t = str(r["ticker"] or r["name"] or r["isin"] or "").strip()
        if kl == "Aktie":
            t = t.upper().replace(".", "-").replace("/", "-")
        sek = _text(r.get("sektor_app"))
        if kl == "Aktie" and not sek:
            sek = (sektor_ersatz or {}).get(t) or ((sp500 or {}).get(t) or ("", ""))[1] or ""
        wert = r["wert"] if r["wert"] is not None and not pd.isna(r["wert"]) else None
        if wert is None and r["stueck"] is not None and r["kurs"] is not None:
            wert = r["stueck"] * r["kurs"] / (100 if kl == "Treasury" else 1)
        T = dur = float("nan")
        isin = _text(r.get("isin"))
        kupon, faellig = r.get("kupon"), r.get("faelligkeit")
        if kl == "Treasury":
            isin = isin if isin and ISIN_RE.fullmatch(isin) else (isin_aus_symbol(r["ticker"]) or isin_aus_symbol(r["name"]) or isin)
            if (kupon is None or pd.isna(kupon) or faellig is None or pd.isna(faellig)) and isin and isin in (treasury_ersatz or {}):
                kupon, faellig = treasury_ersatz[isin]
        if kl == "Treasury" and faellig is not None and not pd.isna(faellig):
            T = max(0.0, (pd.Timestamp(faellig) - heute).days / 365.25)
            kp = treasury_kurs_prozent(r)
            if T > 0 and kp and kupon is not None and not pd.isna(kupon):
                try:
                    y = P.rendite(float(kupon), T, kp)
                    dur = float(P.mod_duration(float(kupon), T, y))
                except Exception:  # noqa: BLE001
                    dur = float("nan")
        name = r["name"] or t
        if kl == "Treasury" and isin and str(isin) not in str(name):
            name = f"{name} – {isin}"
        zeilen.append(dict(klasse=kl, ticker=t, name=name, sektor=sek or "", menge=r["stueck"], kurs=r["kurs"],
                           wert=float(wert or 0.0), restlaufzeit=T, duration=dur, kupon=kupon,
                           faelligkeit=faellig, isin=isin))
    return pd.DataFrame(zeilen, columns=["klasse", "ticker", "name", "sektor", "menge", "kurs", "wert", "restlaufzeit", "duration",
                                         "kupon", "faelligkeit", "isin"])


def treasury_kurs_prozent(r) -> float | None:
    """Kurs einer Treasury in % des Nominals – aus dem Kurs (falls zwischen 50 und 200) oder aus Marktwert / Stück."""
    k = r.get("kurs")
    if k is not None and not pd.isna(k) and 50 <= k <= 200:
        return float(k)
    w, q = r.get("wert"), r.get("stueck")
    if w and q and not pd.isna(w) and not pd.isna(q):
        for f in (100, 0.1, 0.01):                       # Nominal in USD, Stück à 1'000, Stück à 100
            kp = w / q * f
            if 50 <= kp <= 200:
                return kp
    return None


PLAUSIBEL = (0.6, 1.6)          # Startkurs / heutiger Kurs muss in diesem Bereich liegen


def plausibel(startkurs, kurs) -> bool:
    """Startkurs passt zum heutigen Kurs (Faktor 0,6–1,6). Ohne heutigen Kurs: nur positive Werte."""
    if startkurs is None or pd.isna(startkurs) or startkurs <= 0:
        return False
    if kurs is None or pd.isna(kurs) or kurs <= 0:
        return True
    return PLAUSIBEL[0] <= startkurs / kurs <= PLAUSIBEL[1]


def startkurse(pi: dict, perf=None) -> pd.DataFrame:
    """Startkurse je Position: Einstandskurs aus «Portfolio» oder – falls nicht geliefert – zurückgerechnet aus dem
    aktuellen Kurs und der Rendite seit Start je Titel («Performance»). Spalten: klasse, ticker, isin, name, stueck, kurs,
    startkurs, quelle."""
    rl = renditen_lang(perf) if perf is not None else pd.DataFrame(columns=["ebene", "name", "seite", "periode", "wert"])
    seit = {}
    if len(rl):
        t = rl[(rl["ebene"] == "Titel") & (rl["seite"] == "Composite") & (rl["periode"] == "Seit Start")]
        seit = {_ticker_norm(n): w for n, w in zip(t["name"], t["wert"])}
    zeilen = []
    for _, r in pi["positionen"].iterrows():
        if r["klasse"] not in ("Aktie", "Treasury"):
            continue
        sk, q = None, ""
        kurs = r["kurs"] if r["kurs"] is not None and not pd.isna(r["kurs"]) else None
        ein = r.get("einstand")
        ein = None if ein is None or pd.isna(ein) else float(ein)
        q_ = r.get("stueck")
        # Update 31.1: Einstand nur übernehmen, wenn er zum heutigen Kurs passt (die Simulation läuft erst seit Tagen).
        # Liefert die App den Gesamtbetrag der Position statt des Kurses, wird durch die Stückzahl geteilt.
        je_stueck = ein / q_ if ein and q_ and not pd.isna(q_) else None
        for kand, txt in ((ein, "Einstandskurs der Dozenten-App"), (je_stueck, "Einstand der Dozenten-App ÷ Stück"),
                          (je_stueck * 100 if je_stueck and r["klasse"] == "Treasury" else None,
                           "Einstand der Dozenten-App ÷ Nominal, in %")):
            if kand is not None and plausibel(kand, kurs):
                sk, q = kand, txt
                break
        if sk is None:
            rs = seit.get(_ticker_norm(r["ticker"])) if r["ticker"] else None
            if rs is not None and kurs is not None and -0.5 < rs < 1.0:
                kand = kurs / (1 + rs)
                if plausibel(kand, kurs):
                    sk, q = kand, "aus Kurs und Rendite seit Start zurückgerechnet"
        if r["klasse"] == "Treasury" and sk is not None:
            kp_heute = treasury_kurs_prozent(r)
            if not 50 <= sk <= 200:
                sk = sk * kp_heute / kurs if kp_heute and kurs else None    # gleiche Einheit wie heute, in %
            if sk is not None and not 50 <= sk <= 200:
                sk = None
        zeilen.append(dict(klasse=r["klasse"], ticker=r["ticker"], isin=r.get("isin"), name=r["name"], stueck=r["stueck"],
                           kurs=r["kurs"], startkurs=sk, quelle=q if sk is not None else "nicht verfügbar"))
    return pd.DataFrame(zeilen, columns=["klasse", "ticker", "isin", "name", "stueck", "kurs", "startkurs", "quelle"])


ZIEL = ["ziel", "zielgewicht", "taktik", "taktisch", "soll", "sollgewicht", "target", "targetweight", "vorgabe"]
IST = ["ist", "istgewicht", "aktuell", "actual", "current", "effektiv", "gewicht", "weight", "anteil"]
NEBEN = {"klassen", "assetklassen", "anlageklassen", "sektoren", "sectors", "nachsektor", "nachklasse", "allokation", "gewichte",
         "weights", "daten", "data", "werte", "liste", "items", "classes", "assetclasses", "nachassetklasse", "nachsektoren",
         "nachklassen", "zielgewichte", "istgewichte"}


def _mass(teile: list[str]) -> str:
    """Masszahl eines Werts aus den Pfadteilen (ohne den Namen): Ziel / Ist / sonstiges Feld."""
    for t in reversed(teile):
        n = norm(t)
        if n in ZIEL or any(n.startswith(z) for z in ("ziel", "taktik", "soll", "target")):
            return "Ziel"
        if n in IST or n.startswith(("ist", "aktuell", "actual", "current", "effektiv")):
            return "Ist"
    rest = [t for t in teile if norm(t) not in NEBEN]
    return schoen(rest[-1]) if rest else "Wert"


def _einheit(t) -> tuple[str, str] | None:
    """(«sektor»|«klasse», Name) für einen Pfadteil. Listeneinträge werden grosszügig erkannt («US Treasuries»),
    Feldnamen nur exakt (sonst würde z. B. «cashImSektor» als Klasse Cash gelten)."""
    if isinstance(t, Item):
        n = norm(t.name)
        if n in KLASSEN_NAMEN:
            return "klasse", KLASSEN_NAMEN[n]
        if sektor_name(t.name):
            return "sektor", sektor_name(t.name)
        if klasse_name(t.name):
            return "klasse", klasse_name(t.name)
        return None
    n = norm(t)
    if n in KLASSEN_NAMEN:
        return "klasse", KLASSEN_NAMEN[n]
    if n in SEKTOR_NAMEN:
        return "sektor", SEKTOR_NAMEN[n]
    return None


def gewichte_lang(obj) -> pd.DataFrame:
    """Lange Tabelle (art, name, mass, wert) für Klassen und Sektoren aus beliebig verschachteltem JSON."""
    import dozent_schema as DS

    if DS.ist_allokation(obj):                   # Update 39: feste Zuordnung (Sektorcodes GICS, Monate, «Ziel» = gültiger Monat)
        return DS.allokation_lang(obj)
    if DS.ist_sektoren(obj):
        return DS.sektoren_lang(obj)
    if DS.ist_benchmark(obj):
        return DS.benchmark_lang(obj)
    zeilen = []
    for pfad, v in blaetter(obj):
        w = zahl(v)
        if w is None or isinstance(v, str) and not re.search(r"\d", v):
            continue
        # Name = letzter Pfadteil, der eine Klasse oder ein Sektor ist (Listeneintrag oder Feldname)
        pos = None
        for i in range(len(pfad) - 1, -1, -1):
            if _einheit(pfad[i]):
                pos = i
                break
        if pos is None:
            continue
        if any(isinstance(t, Item) for t in pfad[pos + 1:]):
            continue                                         # gehört zu einer tieferen Ebene (z. B. Titel im Sektor)
        art, name = _einheit(pfad[pos])
        teile = [x.name if isinstance(x, Item) else str(x) for x in pfad[:pos] + pfad[pos + 1:]]
        zeilen.append(dict(art=art, name=name, mass=_mass(teile), wert=w,
                           pfad=" › ".join(schoen(x.name if isinstance(x, Item) else x) for x in pfad)))
    return pd.DataFrame(zeilen, columns=["art", "name", "mass", "wert", "pfad"])


PROZENT_MASSE = ("ziel", "ist", "gewicht", "anteil", "weight", "rendite", "return", "abweichung", "differenz")


def gewichte_breit(lang: pd.DataFrame, art: str) -> pd.DataFrame:
    """Breite Tabelle je Klasse bzw. Sektor; Ziel/Ist/Gewichte in %, Beträge unverändert."""
    d = lang[lang["art"] == art]
    if d.empty:
        return pd.DataFrame()
    t = d.pivot_table(index="name", columns="mass", values="wert", aggfunc="first")
    for c in t.columns:
        if any(w in norm(c) for w in PROZENT_MASSE):
            t[c] = _als_prozent(t[c])
    vorne = [c for c in ("Ziel", "Ist") if c in t.columns]
    t = t[vorne + [c for c in t.columns if c not in vorne]]
    reihenfolge = C.SEKTOREN if art == "sektor" else ["Aktien", "Treasuries", "Cash"]
    t = t.reindex([n for n in reihenfolge if n in t.index] + [n for n in t.index if n not in reihenfolge])
    return t


PERIODEN = {  # Reihenfolge = Anzeige
    "Heute": ["heute", "tag", "today", "daily", "1d", "tages", "day"],
    "Monat": ["monat", "mtd", "month", "monats"],
    "Seit Start": ["seitstart", "start", "itd", "inception", "kumuliert", "gesamt", "total", "sincestart", "simulation", "seitbeginn"],
}
SEITEN = {"Composite": ["composite", "portfolio", "team", "unser", "fonds", "fund"],
          "Benchmark": ["benchmark", "bench", "bm", "vergleichsindex", "index"],
          "Differenz": ["differenz", "aktiv", "active", "excess", "relativ", "mehrrendite", "outperformance", "diff"]}
EBENEN = {"klassen": "Klasse", "assetklassen": "Klasse", "anlageklassen": "Klasse", "sektoren": "Sektor", "sectors": "Sektor",
          "titel": "Titel", "positionen": "Titel", "aktien": "Titel", "holdings": "Titel", "securities": "Titel"}


def _treffer(n: str, worte: list[str]) -> bool:
    return any(n == w or (len(w) >= 3 and w in n) for w in worte)


def renditen_lang(obj) -> pd.DataFrame:
    """Renditen (ebene, name, seite, periode, wert) aus beliebig verschachteltem JSON."""
    import dozent_schema as DS

    if DS.ist_performance(obj):                  # Update 39: feste Zuordnung (Seit Start = hpr, Bm/Comp getrennt)
        return DS.renditen_lang(obj)
    if DS.ist_benchmark(obj):
        return DS.benchmark_renditen(obj)
    zeilen = []
    for pfad, v in blaetter(obj):
        w = zahl(v)
        if w is None or isinstance(v, bool):
            continue
        teile = [x.name if isinstance(x, Item) else str(x) for x in pfad]
        felder = [norm(x) for x in pfad if not isinstance(x, Item)]          # Feldnamen (ohne Ticker usw.)
        per = None
        for p, worte in PERIODEN.items():
            if any(_treffer(n, worte) for n in felder if n):
                per = p
                break
        if per is None:                                                     # z. B. [{"periode": "Monat", …}]
            for x in pfad:
                if isinstance(x, Item):
                    per = next((p for p, worte in PERIODEN.items() if norm(x.name) in worte or norm(x.name) == norm(p)), per)
        if per is None:
            continue
        seite_item = None                                                    # z. B. [{"name": "Benchmark", "monat": …}]
        for x in pfad:
            if isinstance(x, Item):
                seite_item = next((s for s, worte in SEITEN.items() if norm(x.name) in worte), seite_item)
        seite = seite_item or next((s for s, worte in SEITEN.items() if any(_treffer(n, worte) for n in felder)), None)
        items = [i for i, x in enumerate(pfad) if isinstance(x, Item)
                 and not any(norm(x.name) in worte for worte in list(SEITEN.values()) + list(PERIODEN.values()))
                 and norm(x.name) not in {norm(p) for p in PERIODEN}]
        name, ebene = "Gesamtportfolio", "Portfolio"
        if items:
            name = pfad[items[-1]].name
            vorher = [norm(x) for x in pfad[:items[-1]] if not isinstance(x, Item)]
            ebene = next((EBENEN[n] for n in reversed(vorher) if n in EBENEN), None) or (
                "Sektor" if sektor_name(name) else "Klasse" if klasse_name(name) else "Titel")
        else:
            for t in pfad[:-1]:
                e = _einheit(t)
                if e:
                    ebene, name = ("Sektor" if e[0] == "sektor" else "Klasse"), e[1]
        if ebene == "Sektor":
            name = sektor_name(name) or name
        elif ebene == "Klasse":
            name = klasse_name(name) or name
        zeilen.append(dict(ebene=ebene, name=name, seite=seite or "Composite", periode=per, wert=w,
                           pfad=" › ".join(schoen(t) for t in teile)))
    return pd.DataFrame(zeilen, columns=["ebene", "name", "seite", "periode", "wert", "pfad"])


def renditen_breit(lang: pd.DataFrame, ebene: str) -> pd.DataFrame:
    """Je Name: Composite/Benchmark/Differenz × Heute/Monat/Seit Start, in % (Dezimalzahl × 100).
    Fehlt die Differenz, wird sie aus Composite − Benchmark gerechnet."""
    d = lang[lang["ebene"] == ebene]
    if d.empty:
        return pd.DataFrame()
    t = d.pivot_table(index="name", columns=["seite", "periode"], values="wert", aggfunc="first") * 100
    for per in PERIODEN:
        if ("Composite", per) in t.columns and ("Benchmark", per) in t.columns and ("Differenz", per) not in t.columns:
            t[("Differenz", per)] = t[("Composite", per)] - t[("Benchmark", per)]
    spalten = [(s, p) for s in SEITEN for p in PERIODEN if (s, p) in t.columns]
    t = t[spalten]
    if ebene == "Sektor":
        t = t.reindex([n for n in C.SEKTOREN if n in t.index] + [n for n in t.index if n not in C.SEKTOREN])
    return t


def finde_tief(obj, namen: list[str]):
    """Erster skalarer Wert irgendwo im JSON, dessen Feldname (normalisiert) einem der Namen entspricht – in der Reihenfolge
    der Namen. Werte in Listen von Positionen werden übersprungen (nur Felder auf Objekt-Ebene)."""
    if obj is None:
        return None
    treffer = {}
    for pfad, v in blaetter(obj):
        if any(isinstance(x, Item) for x in pfad):
            continue
        n = norm(pfad[-1])
        if n in namen and n not in treffer and v is not None and v != "":
            treffer[n] = v
    for n in namen:
        if n in treffer:
            return treffer[n]
    return None


def kv_tabelle(obj) -> pd.DataFrame:
    """Alle skalaren Werte als Tabelle Feld | Wert (für IPS, Team, Rohdaten)."""
    zeilen = []
    for pfad, v in blaetter(obj):
        teile = [x.name if isinstance(x, Item) else schoen(x) for x in pfad]
        zeilen.append(dict(Feld=" › ".join(teile), Wert="" if v is None else str(v)))
    return pd.DataFrame(zeilen, columns=["Feld", "Wert"])


# ---------------------------------------------------------------------------
# Abgleich mit dem eigenen Tracker (Transaktionen in der Google-Tabelle)
# ---------------------------------------------------------------------------
def _ticker_norm(t) -> str:
    s = str(t or "").strip().upper()
    return re.sub(r"[.\-/ ]", "", s)


def titel_schluessel(klasse, ticker, name, isin=None) -> str:
    """Gemeinsamer Schlüssel für Dozenten-App und Tracker: Aktien über den Ticker (BRK.B = BRK-B), Treasuries über die ISIN
    (aus Feld, Name oder Ticker), sonst über den Namen."""
    if klasse == "Treasury":
        i = isin if isinstance(isin, str) and ISIN_RE.fullmatch(isin or "") else None
        if not i:
            m = ISIN_RE.search(f"{ticker} {name}")
            i = m.group(1) if m else (isin_aus_symbol(ticker) or isin_aus_symbol(name))
        return "T:" + (i or norm(name or ticker))
    return "A:" + _ticker_norm(ticker or name)


def abgleich(api_pos: pd.DataFrame, eigen: pd.DataFrame) -> pd.DataFrame:
    """Vergleicht Stückzahlen je Titel. eigen: Spalten klasse ('Aktie'/'Treasury'), ticker, name, menge.
    Aktien über den Ticker (BRK.B = BRK-B), Treasuries über die ISIN (aus Name/Ticker), sonst über den Namen."""
    schluessel = titel_schluessel

    a = {}
    for _, r in api_pos.iterrows():
        k = schluessel(r["klasse"], r.get("ticker"), r.get("name"), r.get("isin"))
        e = a.setdefault(k, dict(klasse=r["klasse"], titel=r.get("ticker") if r["klasse"] != "Treasury" else (r.get("name") or r.get("isin")),
                                 api=0.0, kurs=r.get("kurs"), wert=0.0))
        e["api"] += float(r["stueck"] or 0) if pd.notna(r.get("stueck")) else 0.0
        e["wert"] += float(r["wert"] or 0) if pd.notna(r.get("wert")) else 0.0
    b = {}
    for _, r in eigen.iterrows():
        k = schluessel(r["klasse"], r.get("ticker"), r.get("name"))
        e = b.setdefault(k, dict(klasse=r["klasse"], titel=r.get("ticker"), eigen=0.0))
        e["eigen"] += float(r["menge"] or 0)
    zeilen = []
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k, {}), b.get(k, {})
        api, eig = x.get("api"), y.get("eigen")
        status = "Nur Dozenten-App" if not y else "Nur unser Tracker" if not x else "Gleich"
        diff = (api or 0.0) - (eig or 0.0)
        if x and y and abs(diff) > 1e-6:
            q = (api or 0) / eig if eig else None
            if x.get("klasse") == "Treasury" and q and any(abs(q - f) < 1e-9 for f in (0.001, 0.01, 1000, 100)):
                status = "Gleich (andere Einheit: Stück vs. Nominal)"
            else:
                status = "Abweichung"
        zeilen.append(dict(Klasse=x.get("klasse") or y.get("klasse"), Titel=x.get("titel") or y.get("titel"),
                           **{"Stück Dozenten-App": api, "Stück unser Tracker": eig, "Differenz": diff if x and y else None,
                              "Kurs Dozenten-App": x.get("kurs"), "Marktwert Dozenten-App": x.get("wert") if x else None,
                              "Status": status, "_k": k}))
    df = pd.DataFrame(zeilen)
    if len(df):
        df["_o"] = df["Status"].map({"Abweichung": 0, "Nur Dozenten-App": 1, "Nur unser Tracker": 2}).fillna(3)
        df = df.sort_values(["_o", "Klasse", "Titel"]).drop(columns="_o")
    return df


def json_text(antworten: dict) -> str:
    """Alle Antworten als JSON-Text (ohne Schlüssel) – zum Herunterladen und Weitergeben."""
    return json.dumps({p: (a.get("daten") if a.get("daten") is not None else {"fehler": a.get("fehler")})
                       for p, a in antworten.items()}, ensure_ascii=False, indent=2, default=str)
