import json
import os
import re
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

# Meteoalarm (EUMETNET) legacy Atom feed - zvanicna meteo-upozorenja drzavnih zavoda.
# Isti URL obrazac: https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-<slug>
COUNTRY_SLUGS = {
    "RS": "serbia", "HR": "croatia", "SI": "slovenia", "BA": "bosnia-herzegovina",
    "ME": "montenegro", "MK": "republic-of-north-macedonia", "BG": "bulgaria",
    "RO": "romania", "GR": "greece", "HU": "hungary", "AT": "austria",
    # AL (Albanija) NIJE clan Meteoalarm-a - nema feed
}
ATOM = "{http://www.w3.org/2005/Atom}"
CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"
LEVEL_SR = {"yellow": "zuto", "orange": "narandzasto", "red": "crveno"}

# ---- IME OBLASTI NA JEZIKU ZEMLJE (3.12.2026, stari kvar 11 iz QA 0.9.250) ----
# Atom nosi samo jedno ime oblasti, najcesce englesko ("Slovenia / Central", "Velebit channel region"), pa je aplikacija imala svoj
# spisak prevoda (METEO_REGION) i oblast van spiska je na srpskom ekranu ostajala engleska. Pun CAP zapis (link u Atom zapisu) nosi
# <info> po jeziku, a zavodi cije jezike nasi vozaci citaju latinicom ponekad daju i svoje ime oblasti (ARSO: "Slovenija / osrednja").
# Robot zato za te zemlje procita CAP JEDNOM po oblasti u krugu i upise `oblast_lok` kad se lokalno ime razlikuje od engleskog;
# uz to `oblast_id` (EMMA_ID iz Atoma, npr. HR806) - stalna oznaka oblasti koja se ne menja kad zavod preimenuje oblast.
# Pad CAP-a nikad ne obara upozorenje: zapis ide kao do sada, bez lokalnog imena.
LOKALNI_JEZICI = {"RS": ("sr-latn", "sr"), "HR": ("hr",), "SI": ("sl",), "BA": ("bs", "hr", "sr-latn", "sr"), "ME": ("sr-latn", "cnr", "me", "sr")}   # latinica pre cirilice
CAP_NAJVISE = 20   # najvise CAP zahteva po zemlji u jednom krugu (po jedan za oblast)
CAP_ROK_S = 8      # rok jednog CAP zahteva; posle PRVOG pada CAP-a u zemlji ostale oblasti te zemlje se u ovom krugu ne pitaju
CAP_BUDZET_S = 30  # ukupno vreme za CAP po zemlji u krugu: kad su odgovori spori ali uspesni, posle njega se staje
                   # (pregled L7: najgore je sada oko 30 + 8 s po zemlji, 5 zemalja ~3 min; bez budzeta bi bilo do 20 x 8 s po zemlji)


def _utc16(s):
    """CAP vreme -> "YYYY-MM-DDTHH:MMZ" u UTC; neprepoznato ostaje odseceno kao pre."""
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    except ValueError:
        return s[:16]


def _dohvati(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "RouteMeRight/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _cap_emma(area):
    for gc in area.findall(CAP + "geocode"):
        if (gc.findtext(CAP + "valueName") or "").strip() == "EMMA_ID":
            return (gc.findtext(CAP + "value") or "").strip()
    return ""


def cap_lokalno_ime(xml_bytes, jezici, emma="", ime_en=""):
    """areaDesc iz <info> na jeziku zemlje (prvi jezik sa spiska koji CAP nosi) za OBLAST TOG ZAPISA; "" kad ga nema.
    Pregled L7: CAP ume da nosi vise oblasti - bira se po EMMA_ID, pa po engleskom imenu (isto mesto u engleskom <info>),
    pa jedina oblast; inace "" (ne pogadja se)."""
    root = ET.fromstring(xml_bytes)
    infos = root.findall(CAP + "info")
    jezik = lambda info: (info.findtext(CAP + "language") or "").strip().lower()
    en_imena = []
    for info in infos:
        if jezik(info).startswith("en"):
            en_imena = [(a.findtext(CAP + "areaDesc") or "").strip() for a in info.findall(CAP + "area")]
            break
    for jez in jezici:
        for info in infos:
            lang = jezik(info)
            if not (lang == jez or lang.startswith(jez + "-")):
                continue
            oblasti = info.findall(CAP + "area")
            izbor = None
            if emma:
                izbor = next((a for a in oblasti if _cap_emma(a) == emma), None)
            if izbor is None and ime_en and ime_en in en_imena and len(en_imena) == len(oblasti):
                izbor = oblasti[en_imena.index(ime_en)]
            if izbor is None and len(oblasti) == 1:
                izbor = oblasti[0]
            if izbor is not None:
                ime = (izbor.findtext(CAP + "areaDesc") or "").strip()
                if ime:
                    return ime
    return ""


def fetch_meteoalarm(country_code="RS", only_active=True, timeout=20, dohvati=None, sada=None, sat=None):
    """Vraca listu stavki {type,title,detail,region[,oblast_id][,oblast_lok]} za datu zemlju.
    dohvati(url) -> bytes: mreza (podrazumevano) ili sacuvani odgovori (samoprovera)."""
    cc = country_code.upper()
    dohvati_cap = dohvati or (lambda u: _dohvati(u, CAP_ROK_S))
    dohvati = dohvati or (lambda u: _dohvati(u, timeout))
    slug = COUNTRY_SLUGS[cc]
    root = ET.fromstring(dohvati("https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-" + slug))

    now = sada or datetime.now(timezone.utc)
    items = []
    lokalno = {}   # oblast -> lokalno ime ("" = CAP procitan, ime isto ili ga nema; None = nije uspelo)
    cap_zahteva, cap_pao = 0, False
    sat = sat or time.monotonic
    cap_do = sat() + CAP_BUDZET_S
    for entry in root.findall(ATOM + "entry"):
        def txt(tag, ns=CAP):
            el = entry.find(ns + tag)
            return (el.text or "").strip() if el is not None and el.text else ""

        if txt("status") and txt("status") != "Actual":
            continue  # preskoci testove/vezbe
        expires = txt("expires")
        if only_active and expires:
            try:
                if datetime.fromisoformat(expires) < now:
                    continue  # vec isteklo
            except ValueError:
                pass
        # boja moze biti na pocetku ("Yellow thunderstorm warning" - HR)
        # ili na kraju ("Thunderstorm yellow" - RS) - trazi je bilo gde
        event = txt("event")
        title = txt("title", ATOM)
        m = re.search(r"\b(yellow|orange|red)\b", (event + " " + title).lower())
        level = LEVEL_SR.get(m.group(1)) if m else "?"
        phenomenon = re.sub(r"(?i)\b(yellow|orange|red|warning)\b", "", event).strip(" -") or event
        onset = txt("onset") or txt("effective")
        detail = "nivo: " + level + " | pojava: " + phenomenon
        if onset or expires:
            # 0.9.91: vreme ide sa izricitom oznakom zone. Ranije je "[:16]" odsecalo "+00:00",
            # pa je app cinilo da su to LOKALNI sati - i upozorenje koje vazi od ponoci je
            # izgledalo kao da vazi od 22 h. Sada je zona u samom zapisu, pa nema nagadjanja.
            detail += " | vazi: " + _utc16(onset) + " do " + _utc16(expires)
        oblast = txt("areaDesc") or cc
        item = {
            "type": "meteo-upozorenje",
            "title": title or event,
            "detail": detail,
            "region": oblast,
        }
        for gc in entry.findall(CAP + "geocode"):
            if (gc.findtext("valueName") or gc.findtext(ATOM + "valueName") or "").strip() == "EMMA_ID":
                v = (gc.findtext("value") or gc.findtext(ATOM + "value") or "").strip()
                if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{1,8}", v):
                    item["oblast_id"] = v
        if cc in LOKALNI_JEZICI:
            if oblast not in lokalno and cap_zahteva < CAP_NAJVISE and not cap_pao and sat() < cap_do:
                url = ""
                for ln in entry.findall(ATOM + "link"):
                    if ln.get("type") == "application/cap+xml" and (ln.get("href") or "").startswith("https://feeds.meteoalarm.org/"):
                        url = ln.get("href")
                if url:
                    cap_zahteva += 1
                    try:
                        lokalno[oblast] = cap_lokalno_ime(dohvati_cap(url), LOKALNI_JEZICI[cc], emma=item.get("oblast_id", ""), ime_en=oblast)
                    except Exception:
                        lokalno[oblast] = None
                        cap_pao = True
            ime = lokalno.get(oblast)
            if ime and ime != oblast:
                item["oblast_lok"] = ime
        items.append(item)
    return items


def samoprovera():
    """Bez mreze: pravi Atom i CAP odgovori Meteoalarma od 3.12.2026 (tools/fixtures/meteoalarm-3-12/)."""
    D = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fixtures", "meteoalarm-3-12")
    with open(os.path.join(D, "odgovori.json"), encoding="utf-8") as f:
        mapa = json.load(f)   # url -> ime fajla
    pozivi = []

    def dohvati(url):
        pozivi.append(url)
        if url not in mapa:
            raise OSError("nema u snimku: " + url)
        with open(os.path.join(D, mapa[url]), "rb") as f:
            return f.read()

    sada = datetime(2026, 12, 3, 0, 30, tzinfo=timezone.utc)
    provere, pal = [], 0

    def proveri(uslov, opis):
        nonlocal pal
        provere.append(opis)
        if not uslov:
            pal += 1
            print("  PAD  " + opis)

    si = fetch_meteoalarm("SI", dohvati=dohvati, sada=sada)
    cent = [x for x in si if x["region"] == "Slovenia / Central"]
    proveri(cent and all(x.get("oblast_lok") == "Slovenija / osrednja" for x in cent), "SI: 'Slovenia / Central' dobija ime zavoda 'Slovenija / osrednja'")
    proveri(sorted({(x["region"], x.get("oblast_lok")) for x in si if x.get("oblast_lok")}) == [("Slovenia / Central", "Slovenija / osrednja"),
            ("Slovenia / South-East", "Slovenija / jugovzhod"), ("Slovenia / South-West", "Slovenija / jugozahod")], "SI: tri oblasti sa imenom zavoda (redom do prvog pada)")
    cap_si = [u for u in pozivi if "/api/v1/warnings/" in u]
    proveri(len(cap_si) == 4 and cap_si[3] not in mapa, "SI: posle prvog pada CAP-a (cetvrta oblast) nema vise CAP zahteva u toj zemlji: " + str(len(cap_si)))
    proveri(all("oblast_lok" not in x for x in si if x["region"] in ("Slovenia / North-West", "Slovenia / North-East", "Kraška Ljubljanica")), "SI: oblasti posle pada bez lokalnog imena (zapis ide kao do sada)")
    proveri(len(si) >= 5 and all(x["type"] == "meteo-upozorenje" and x["detail"].startswith("nivo: ") for x in si), "SI: upozorenja i dalje stizu (" + str(len(si)) + ")")
    pozivi.clear()
    hr = fetch_meteoalarm("HR", dohvati=dohvati, sada=sada)
    juz = [x for x in hr if x["region"] == "South Dalmatia region"]
    proveri(juz and all(x.get("oblast_id") == "HR806" for x in juz), "HR: EMMA_ID oblasti (HR806) ide uz zapis")
    proveri(sum(1 for u in pozivi if "/api/v1/warnings/" in u) == 2 and len(hr) > 10, "HR: drugi CAP pada (nije u snimku) - samo dva CAP zahteva, a sva upozorenja stizu (" + str(len(hr)) + ")")
    proveri(juz and all("oblast_lok" not in x for x in juz), "HR: DHMZ i na hrvatskom pise englesko ime - nema lokalnog imena")
    ba = fetch_meteoalarm("BA", dohvati=dohvati, sada=sada)
    foca = [x for x in ba if x["region"] == "Foca"]
    proveri(foca and all(x.get("oblast_id") == "BA009" and "oblast_lok" not in x for x in foca), "BA: Foca (BA009), lokalno ime isto kao englesko")
    rs = fetch_meteoalarm("RS", dohvati=dohvati, sada=sada)
    zap = [x for x in rs if x["region"] == "Western Serbia"]
    proveri(zap and all(x.get("oblast_lok") == "Zapadna Srbija" and x.get("oblast_id") == "RS011" for x in zap), "RS: RHMZ daje i latinicu - 'Zapadna Srbija' (RS011), ne cirilicu")
    # pregled L7: CAP sa VISE oblasti - ime se uzima za oblast tog zapisa (po EMMA_ID, pa po engleskom imenu), nikad prva po redu
    dve = (b'<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">'
           b'<info><language>sl</language><area><areaDesc>Slovenija / gorenjska</areaDesc><geocode><valueName>EMMA_ID</valueName><value>SI801</value></geocode></area>'
           b'<area><areaDesc>Slovenija / osrednja</areaDesc><geocode><valueName>EMMA_ID</valueName><value>SI802</value></geocode></area></info>'
           b'<info><language>en-GB</language><area><areaDesc>Slovenia / North-West</areaDesc><geocode><valueName>EMMA_ID</valueName><value>SI801</value></geocode></area>'
           b'<area><areaDesc>Slovenia / Central</areaDesc><geocode><valueName>EMMA_ID</valueName><value>SI802</value></geocode></area></info></alert>')
    proveri(cap_lokalno_ime(dve, ("sl",), emma="SI802") == "Slovenija / osrednja", "CAP sa dve oblasti: po EMMA_ID druga, ne prva")
    proveri(cap_lokalno_ime(dve, ("sl",), ime_en="Slovenia / Central") == "Slovenija / osrednja", "CAP sa dve oblasti bez EMMA_ID: po engleskom imenu")
    proveri(cap_lokalno_ime(dve, ("sl",)) == "", "CAP sa dve oblasti bez oznake: ne pogadja se")
    # rok za CAP po zemlji: sporo ali uspesno - posle budzeta vremena se staje (najgore ~ budzet + jedan rok po zemlji)
    sat = [0.0]
    def sporo(url):   # svaki CAP stize posle 7 s i uspesno (ime oblasti iz snimljenog SI CAP-a)
        if "/api/v1/warnings/" in url:
            sat[0] += 7.0
            return dohvati("https://feeds.meteoalarm.org/api/v1/warnings/feeds-slovenia/de553caa-e853-4119-b37d-666e6753fba3")
        return dohvati(url)
    pozivi.clear()
    fetch_meteoalarm("SI", dohvati=sporo, sada=sada, sat=lambda: sat[0])
    proveri(sat[0] <= CAP_BUDZET_S + 7.0, "SI: sporo a uspesno - CAP-ovi staju posle budzeta od " + str(CAP_BUDZET_S) + " s (potroseno " + str(sat[0]) + " s)")
    try:
        from collect_road_status import norm   # isti put kao robot: polja prolaze kroz norm
        z, _ = norm(cent[:1])
        proveri(z and z[0].get("oblast_lok") == "Slovenija / osrednja", "norm propusta oblast_lok")
        z, _ = norm(juz[:1])
        proveri(z and z[0].get("oblast_id") == "HR806", "norm propusta oblast_id")
    except ImportError as e:
        proveri(False, "norm se ne ucitava: " + str(e))
    print(f"meteo.py samoprovera: {len(provere) - pal}/{len(provere)}")
    return pal == 0


if __name__ == "__main__":
    if "--samoprovera" in sys.argv:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        sys.exit(0 if samoprovera() else 1)
    for it in fetch_meteoalarm("RS"):
        print(it)
