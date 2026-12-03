"""Transaktionsliste der Dozenten-App (CSV-Export «transaktionen-T3-….csv») in unseren Tracker übernehmen (Update 31.2).

Format (Semikolon): Team;Trade-ID;Ausgeführt;Handelstag;Symbol;Art;Stück;"Preis (USD; Anleihen % vom Nominal)";Preisbasis;
Betrag (USD);Marchzins (USD);Gegentrade zu;Bemerkung

- Aktien: Symbol wie «AAPL», Klassen-Aktien im Reuters-Stil «BFb» → BF-B.
- Treasuries: «T» + CUSIP («T912810FB9») → ISIN US912810FB99, Stück = Nominal in USD, Preis in % vom Nominal (clean).

Abgleich mit unseren Transaktionen (gleicher Titel, gleiche Art, gleicher Handelstag; sonst ±3 Tage):
- gefunden, Kurs/Stück anders → neue Version derselben Transaktion (alter Wert in der Notiz, rückgängig machbar)
- nicht gefunden → neue Buchung (Trade-ID in der Notiz, ein zweiter Import bucht sie nicht doppelt)
- bei uns, aber nicht in der Liste → nur angezeigt (optional stornieren)
"""
from __future__ import annotations

import io
import re

import pandas as pd

import simulation_api as S
from storage import zahl

NAME = "Simulationsportfolio FHGR"
MARKE_KURS = f"Kurs an {NAME} angeglichen (vorher "          # gleiche Marke wie «Startkurse übernehmen» → Rückgängig greift
MARKE_STUECK = f"Stück an {NAME} angeglichen (vorher "
MARKE_NEU = f"Nachgebucht aus dem {NAME}"                       # gleiche Marke wie «Buchen» → Rückgängig storniert
MARKE_STORNO = f"Storniert beim Abgleich mit dem {NAME}"
CUSIP_RE = re.compile(r"^T?([0-9]{3}[0-9A-Z]{5}[0-9])$")


def symbol(sym: str) -> tuple[str, str, str]:
    """(klasse, ticker, isin) aus dem Symbol der Dozenten-App."""
    s = str(sym or "").strip()
    m = CUSIP_RE.match(s.upper())
    if m and (s.upper().startswith("T") or s[:3].isdigit()) and len(m.group(1)) == 9 and any(c.isdigit() for c in m.group(1)[:3]):
        from analyse import isin_aus_cusip

        isin = isin_aus_cusip(m.group(1))
        return "Treasury", m.group(1), isin
    if re.fullmatch(r"[A-Z]{1,5}[a-z]", s):               # Reuters: BFb → BF-B, BRKb → BRK-B
        return "Aktie", f"{s[:-1]}-{s[-1].upper()}", ""
    return "Aktie", s.upper().replace(".", "-").replace("/", "-"), ""


def lesen(daten: bytes | str) -> tuple[pd.DataFrame, list[str]]:
    """CSV der Dozenten-App lesen. Gibt (Trades, Hinweise) zurück. Spalten: trade_id, datum, art, klasse, ticker, isin, stueck,
    preis, betrag, marchzins, basis, symbol."""
    txt = daten.decode("utf-8-sig", errors="replace") if isinstance(daten, bytes) else str(daten)
    hinweise = []
    sep = ";" if txt.count(";") >= txt.count(",") else ","
    df = pd.read_csv(io.StringIO(txt), sep=sep, dtype=str, keep_default_na=False)
    cols = {S.norm(c): c for c in df.columns}

    def c(*namen):
        for n in namen:
            for k, v in cols.items():
                if k == n or k.startswith(n):
                    return v
        return None
    sp = dict(id=c("tradeid", "id"), tag=c("handelstag", "datum", "valuta"), sym=c("symbol", "ticker"), art=c("art", "typ"),
              stk=c("stueck", "stuck", "nominal", "menge", "anzahl"), preis=c("preis", "kurs", "price"), betrag=c("betrag"),
              mz=c("marchzins"), basis=c("preisbasis"), gegen=c("gegentrade"), team=c("team"))
    fehlt = [k for k in ("tag", "sym", "art", "stk", "preis") if not sp[k]]
    if fehlt:
        raise ValueError("Spalten nicht gefunden: " + ", ".join(fehlt) + " – ist das der Transaktions-Export der Dozenten-App?")
    zeilen = []
    for _, r in df.iterrows():
        if not str(r[sp["sym"]]).strip():
            continue
        art = str(r[sp["art"]]).strip().capitalize()
        if art not in ("Kauf", "Verkauf"):
            hinweise.append(f"Zeile mit Art «{r[sp['art']]}» übersprungen ({r[sp['sym']]}).")
            continue
        kl, t, isin = symbol(r[sp["sym"]])
        datum = pd.to_datetime(str(r[sp["tag"]]).strip(), dayfirst=True, errors="coerce")
        zeilen.append(dict(trade_id=str(r[sp["id"]]).strip() if sp["id"] else "", datum=datum, art=art, klasse=kl, ticker=t,
                           isin=isin, stueck=zahl(r[sp["stk"]]), preis=zahl(r[sp["preis"]]),
                           betrag=zahl(r[sp["betrag"]]) if sp["betrag"] else None,
                           marchzins=zahl(r[sp["mz"]]) if sp["mz"] else None,
                           basis=str(r[sp["basis"]]).strip() if sp["basis"] else "",
                           gegen=str(r[sp["gegen"]]).strip() if sp["gegen"] else "", symbol=str(r[sp["sym"]]).strip()))
    d = pd.DataFrame(zeilen)
    if len(d):
        storniert = set(d.loc[d["gegen"] != "", "gegen"])            # Gegentrades heben das Original auf
        if storniert:
            hinweise.append(f"{len(storniert)} Trade(s) durch Gegentrades aufgehoben – werden nicht übernommen.")
            d = d[~d["trade_id"].isin(storniert) & (d["gegen"] == "")]
    return d.reset_index(drop=True), hinweise


def _schluessel(klasse, ticker, name, isin="") -> str:
    return S.titel_schluessel(klasse, ticker, name, isin or None)


def abgleich(dz: pd.DataFrame, tx: pd.DataFrame, toleranz_tage: int = 3) -> pd.DataFrame:
    """Plan je Trade der Dozenten-App: aktion ∈ {«gleich», «anpassen», «neu»} und je unserer Transaktion ohne Gegenstück
    «nur bei uns». tx = portfolio.transaktionen(...)."""
    unsere = tx.copy()
    unsere["_k"] = [_schluessel(r["klasse"], r["ticker"], r["name"]) for _, r in unsere.iterrows()]
    unsere["_tid"] = unsere["notiz"].astype(str).str.extract(r"(TR-[A-Za-z0-9-]+)", expand=False)
    benutzt, zeilen = set(), []
    for _, d in dz.sort_values(["datum", "ticker"]).iterrows():
        k = _schluessel(d["klasse"], d["ticker"], d["ticker"], d["isin"])
        kand = unsere[(unsere["_tid"] == d["trade_id"]) & ~unsere["id"].isin(benutzt)] if d["trade_id"] else unsere.iloc[0:0]
        if not len(kand):
            kand = unsere[(unsere["_k"] == k) & (unsere["art"] == d["art"]) & ~unsere["id"].isin(benutzt)]
            if len(kand):
                abstand = (kand["datum"] - d["datum"]).abs().dt.days
                kand = kand[abstand <= toleranz_tage]
                if len(kand):
                    kand = kand.assign(_a=abstand[kand.index], _s=(kand["menge"] - (d["stueck"] or 0)).abs()).sort_values(["_a", "_s"])
        if len(kand):
            u = kand.iloc[0]
            benutzt.add(u["id"])
            kurs_anders = d["preis"] is not None and abs(float(u["kurs"]) - float(d["preis"])) > 1e-6
            stk_anders = d["stueck"] is not None and abs(float(u["menge"]) - float(d["stueck"])) > 1e-9
            datum_anders = pd.notna(d["datum"]) and u["datum"].normalize() != d["datum"].normalize()
            aktion = "anpassen" if (kurs_anders or stk_anders or datum_anders) else "gleich"
            zeilen.append(dict(aktion=aktion, trade_id=d["trade_id"], id=u["id"], klasse=d["klasse"], titel=u["ticker"],
                               art=d["art"], datum=d["datum"], datum_uns=u["datum"], stueck=d["stueck"], stueck_uns=u["menge"],
                               preis=d["preis"], preis_uns=u["kurs"], marchzins=d["marchzins"], isin=d["isin"]))
        else:
            zeilen.append(dict(aktion="neu", trade_id=d["trade_id"], id=None, klasse=d["klasse"],
                               titel=d["ticker"] if d["klasse"] == "Aktie" else (d["isin"] or d["ticker"]), art=d["art"],
                               datum=d["datum"], datum_uns=None, stueck=d["stueck"], stueck_uns=None, preis=d["preis"],
                               preis_uns=None, marchzins=d["marchzins"], isin=d["isin"]))
    if len(dz):
        von, bis = dz["datum"].min(), dz["datum"].max()
        rest = unsere[~unsere["id"].isin(benutzt) & (unsere["datum"] >= von - pd.Timedelta(days=toleranz_tage))
                      & (unsere["datum"] <= bis + pd.Timedelta(days=toleranz_tage))]
        for _, u in rest.iterrows():
            zeilen.append(dict(aktion="nur bei uns", trade_id="", id=u["id"], klasse=u["klasse"], titel=u["ticker"], art=u["art"],
                               datum=None, datum_uns=u["datum"], stueck=None, stueck_uns=u["menge"], preis=None, preis_uns=u["kurs"],
                               marchzins=None, isin=""))
    return pd.DataFrame(zeilen, columns=["aktion", "trade_id", "id", "klasse", "titel", "art", "datum", "datum_uns", "stueck",
                                         "stueck_uns", "preis", "preis_uns", "marchzins", "isin"])


def _leer(v):
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) or str(v) in ("nan", "NaT", "None") else v


def zeilen_bauen(plan: pd.DataFrame, roh: pd.DataFrame, tx: pd.DataFrame, person: str, jetzt: str, ids_neu,
                 sektor_von: dict | None = None, mit_stueck: bool = True, mit_datum: bool = True,
                 storno_ids: set | None = None) -> list[dict]:
    """Zeilen fürs Blatt «transaktionen» zu den gewählten Plan-Zeilen (plan bereits gefiltert)."""
    neu_id = iter(ids_neu)
    letzte = roh.sort_values("zeit").drop_duplicates("id", keep="last").set_index("id", drop=False) if len(roh) else roh
    # Kupon/Fälligkeit je ISIN und Sektor je Ticker aus unseren bisherigen Buchungen
    kupon_von, faellig_von, sektor_tx = {}, {}, {}
    for _, t in tx.iterrows():
        m = S.ISIN_RE.search(f"{t['ticker']} {t['name']}")
        if t["klasse"] == "Treasury" and m:
            if pd.notna(t.get("kupon")):
                kupon_von[m.group(1)] = t["kupon"]
            if pd.notna(t.get("faelligkeit")):
                faellig_von[m.group(1)] = t["faelligkeit"]
        elif t["klasse"] == "Aktie" and t.get("sektor"):
            sektor_tx[str(t["ticker"]).upper()] = t["sektor"]
    out = []
    for _, p in plan.iterrows():
        if p["aktion"] == "anpassen" and p["id"] in letzte.index:
            z = {c: _leer(v) for c, v in letzte.loc[p["id"]].to_dict().items()}
            notiz = str(z.get("notiz") or "")
            if p["preis"] is not None and abs(float(p["preis_uns"]) - float(p["preis"])) > 1e-6:
                notiz += f" · {MARKE_KURS}{z.get('kurs')})"
                z["kurs"] = round(float(p["preis"]), 6)
            if mit_stueck and p["stueck"] is not None and abs(float(p["stueck_uns"]) - float(p["stueck"])) > 1e-9:
                notiz += f" · {MARKE_STUECK}{z.get('menge')})"
                z["menge"] = float(p["stueck"])
            if mit_datum and pd.notna(p["datum"]) and pd.notna(p["datum_uns"]) and p["datum"].normalize() != p["datum_uns"].normalize():
                notiz += f" · Handelstag laut {NAME} (vorher {pd.Timestamp(p['datum_uns']):%d.%m.%Y})"
                z["datum"] = pd.Timestamp(p["datum"]).date().isoformat()
            if p["trade_id"] and p["trade_id"] not in notiz:
                notiz += f" [{p['trade_id']}]"
            z.update(zeit=jetzt, person=person, notiz=notiz.strip(" ·"), storniert="")
            out.append(z)
        elif p["aktion"] == "neu":
            tr = p["klasse"] == "Treasury"
            isin = p["isin"] or ""
            kupon = kupon_von.get(isin, "")
            faellig = faellig_von.get(isin)
            ticker = p["titel"] if not tr else (isin or p["titel"])
            out.append(dict(zeit=jetzt, person=person, id=next(neu_id), datum=pd.Timestamp(p["datum"]).date().isoformat(),
                            art=p["art"], klasse=p["klasse"], ticker=ticker,
                            name=(f"Treasury – {isin}" if tr and isin else ""),
                            sektor="" if tr else ((sektor_von or {}).get(p["titel"]) or sektor_tx.get(str(p["titel"]).upper(), "")),
                            menge=float(p["stueck"]), kurs=round(float(p["preis"]), 6), kupon=kupon,
                            faelligkeit=pd.Timestamp(faellig).date().isoformat() if faellig is not None and pd.notna(faellig) else "",
                            notiz=f"{MARKE_NEU} – Transaktionsliste der Dozenten-App [{p['trade_id']}]", storniert=""))
        elif p["aktion"] == "nur bei uns" and storno_ids and p["id"] in storno_ids and p["id"] in letzte.index:
            z = {c: _leer(v) for c, v in letzte.loc[p["id"]].to_dict().items()}
            z.update(zeit=jetzt, person=person, storniert="1", notiz=(str(z.get("notiz") or "") + f" · {MARKE_STORNO}").strip(" ·"))
            out.append(z)
    return out
