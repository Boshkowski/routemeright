#!/usr/bin/env python3
"""Zatvoreni prevoji UZIVO (16.12.2026, Bosko: "Zar ne vucemo podatke uzivo o svim zatvaranjima?" pa "Dodaj za 13 prevoja te podatke").

Dva zvanicna, otvorena izvora, bez kljuca:
  - FR, 7 prevoja u Savoji: Bison Fute / DIR, DATEX II agregat mreze (tipi.bison-fute.gouv.fr .../grt/RRN/content.xml).
    Licence Ouverte 2.0 (transport.data.gouv.fr, skup 62558686864eeafd3af07eac; namena skupa izricito: "calculateurs d'itineraires").
    Zapise za savojske prevoje unosi PC Osiris Chambery (Departement de la Savoie) i u njima su tacka na vrhu i
    roadOrCarriagewayOrLaneManagementType = closedPermanentlyForTheWinter.
  - IT, 6 prevoja u Juznom Tirolu: South Tyrol Open Data Hub, Announcement (Provincija Bocen), CC0 po zapisu.
    Zapis nema broj puta ni ime prevoja ("Ab der Timmelsbrucke (km 18,500) WINTERSPERRE"), pa se za prevoj vezuje po tacki.

Pravila (ista kao u aplikaciji): podatak uzivo sme samo da DODA zatvaranje (ili da kalendarski tekst zameni sa "zatvoren danas").
Prevoj za koji izvor nema zapis NIJE otvoren - aplikacija tada gleda kalendar sezone (data/prelazi.json). Zato ovde u "stanje" ulaze
samo zatvoreni prevoji, a "pokriva" kaze za koje prevoje izvor uopste zna.
Preskace se: zapis koji je istekao (Glandon 2025, 44 od 83 zapisa ODH), zapis koji jos nije poceo, zabrana sa satnicom (noc 18-08:
to nije celodnevno zatvaranje), zabrane po duzini i tezini vozila (ne vaze za motor).

Izlaz (kljuc "prevoji" u data/road_status.json; stara aplikacija ga ne cita):
  {"izvori": {"FR": {...}, "IT-BZ": {...}}, "stanje": {"montcenis": {"stanje": "zatvoren", "izvor": "Bison Fute", ...}}}
Pad jednog izvora: njegovi prevoji ostaju iz poslednjeg dobrog citanja, sa starim "proveren" (aplikacija posle 12 h ne veruje).

Samoprovera bez mreze: python3 tools/road_adapters/prevoji.py --samoprovera (pravi odgovori od 16.12.2026 u tools/fixtures/prevoji-uzivo-16-12/).
"""
import json, math, os, re, sys, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

UA = "RouteMeRight/1.0 (+https://routemeright.app)"
BF_URL = "http://tipi.bison-fute.gouv.fr/bison-fute-ouvert/publicationsDIR/Evenementiel-DIR/grt/RRN/content.xml"
ODH_URL = "https://tourism.api.opendatahub.com/v1/Announcement?tagfilter=traffic-event:mountain-pass&source=PROVINCE_BZ&pagesize=500"

# Vrh prevoja (lon, lat) iz data/prelazi.json (polje vrh, OSM mountain_pass); samoprovera proverava da se nisu razisli.
PREVOJI_FR = {
    "montcenis": (6.900884, 45.259828), "iseran": (7.030851, 45.417113), "petitsb": (6.88294, 45.679249),
    "croixdefer": (6.203331, 45.22749), "madeleine": (6.375522, 45.434952), "roselend": (6.690625, 45.691329),
    "glandon": (6.175535, 45.239606),
}
PREVOJI_BZ = {
    "stelvio": (10.453206, 46.528618), "timmelsjoch": (11.09732, 46.905345), "staller": (12.19969, 46.887716),
    "penserjoch": (11.441254, 46.818775), "wuerzjoch": (11.814312, 46.675111), "jaufen": (11.321472, 46.839604),
}
# FR: tacka zapisa je na samom prevoju (0-823 m od vrha 16.12.); 3 km je dovoljno, a Col du Glandon i Croix de Fer (2,4 km) se ne mesaju
# jer se bira NAJBLIZI vrh. BZ: zapis stoji na mestu odakle vazi zabrana (Timmelsbrucke 2,8 km, Antholzer See 3,0 km, Afers-Wurzjoch 2,8 km).
RADIJUS_FR_KM = 3.0
RADIJUS_BZ_KM = 4.0

N = "{http://datex2.eu/schema/2/2_0}"
XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
FR_ZATVOREN = {"closedPermanentlyForTheWinter", "roadClosed"}
# satnica u tekstu: "von 18 bis 8 Uhr", "18:00 - 08:00", "dalle ore 18 alle ore 8", "de 18h a 8h" - zabrana deo dana, ne ceo dan
SATNICA = re.compile(r"\b\d{1,2}(?:[:.]\d{2})?\s*(?:uhr\s*)?(?:-|–|bis|alle(?:\s+ore)?|à|a)\s*\d{1,2}(?:[:.]\d{2})?\s*(?:uhr|h\b|ore\b)"
                     r"|von\s+\d{1,2}(?:[:.]\d{2})?\s+bis\s+\d{1,2}|dalle\s+(?:ore\s+)?\d{1,2}", re.I)
WINTER_TEKST = re.compile(r"wintersperre|chiusura\s+invernale", re.I)
BZ_ZATVOREN_TEKST = re.compile(r"wintersperre|gesperrt|sperre\b|chius[oa]|chiusura", re.I)
BZ_VOZILA = re.compile(r"fahrverbot\s+f[üu]r\s+(?:fahrzeuge|sattelschlepper|lkw|alle\s+fahrzeuge\s+mit\s+anh)|divieto\s+di\s+transito\s+per\s+(?:veicoli|autoarticolati|mezzi)", re.I)


def km(lon1, lat1, lon2, lat2):
    r = math.pi / 180
    a = math.sin((lat2 - lat1) * r / 2) ** 2 + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin((lon2 - lon1) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def _vreme(s):
    """ISO (sa zonom ili 'Z') -> aware datetime; None kad nema ili ne cita."""
    if not s:
        return None
    try:
        t = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _najblizi(lon, lat, prevoji, radijus):
    best, bd = None, None
    for k, (plo, pla) in prevoji.items():
        d = km(lon, lat, plo, pla)
        if d <= radijus and (bd is None or d < bd):
            best, bd = k, d
    return best, bd


def _iso(t):
    return t.astimezone(timezone.utc).isoformat(timespec="minutes") if t else None


def parse_bison(xml_bytes, sada):
    """DATEX II (Bison Fute agregat) -> ({prevoj: zapis}, objavljeno). Samo zatvaranja koja vaze SADA, na nekom od 7 prevoja."""
    root = ET.fromstring(xml_bytes)
    pub = root.find(f".//{N}payloadPublication/{N}publicationTime")
    out = {}
    for s in root.iter(N + "situation"):
        for r in s.iter(N + "situationRecord"):
            if r.get(XSI_TYPE, "").split(":")[-1] != "RoadOrCarriagewayOrLaneManagement":
                continue
            mt = r.find(f"{N}roadOrCarriagewayOrLaneManagementType")
            if mt is None or (mt.text or "").strip() not in FR_ZATVOREN:
                continue
            val = r.find(f"{N}validity")
            st = (val.findtext(f"{N}validityStatus") or "").strip() if val is not None else ""
            if st == "suspended":
                continue
            if val is not None and val.find(f".//{N}validPeriod") is not None:
                continue   # vazi samo u odredjenim periodima (satnica) - nije celodnevno zatvaranje
            od = _vreme(val.findtext(f".//{N}overallStartTime")) if val is not None else None
            do = _vreme(val.findtext(f".//{N}overallEndTime")) if val is not None else None
            if (od and od > sada) or (do and do <= sada):
                continue   # jos nije pocelo / isteklo (Glandon 23.10.2025-29.5.2026 i dalje stoji u fidu)
            la, lo = r.findtext(f".//{N}latitude"), r.findtext(f".//{N}longitude")
            try:
                la, lo = float(la), float(lo)
            except (TypeError, ValueError):
                continue
            k, d = _najblizi(lo, la, PREVOJI_FR, RADIJUS_FR_KM)
            if not k:
                continue
            tekst = " ".join((v.text or "").strip() for v in r.findall(f"{N}generalPublicComment//{N}value") if (v.text or "").strip())
            tekst = re.sub(r"\s+", " ", tekst)[:240]
            zap = {"stanje": "zatvoren", "izvor": "Bison Futé", "od": _iso(od), "do": _iso(do),
                   "zimsko": (mt.text or "").strip() == "closedPermanentlyForTheWinter", "tekst": tekst,
                   "zapis": s.get("id"), "km_od_vrha": round(d, 2), "lat": round(la, 5), "lon": round(lo, 5)}
            if k not in out or (zap["od"] or "") > (out[k]["od"] or ""):
                out[k] = zap
    return out, (pub.text.strip() if pub is not None and pub.text else None)


def parse_odh(obj, sada):
    """South Tyrol Open Data Hub (Announcement, PROVINCE_BZ, mountain-pass) -> {prevoj: zapis}. Samo aktivna zatvaranja."""
    items = obj.get("Items") if isinstance(obj, dict) else obj
    out = {}
    for a in items or []:
        if not isinstance(a, dict) or a.get("Active") is False:
            continue
        tagovi = a.get("TagIds") or []
        od, do = _vreme(a.get("StartTime")), _vreme(a.get("EndTime"))
        if (od and od > sada) or (do and do <= sada):
            continue   # 44 od 83 zapisa 16.12. su istekli (EndTime u 2025.)
        det = a.get("Detail") or {}
        de = (det.get("de") or {}).get("BaseText") or ""
        it_ = (det.get("it") or {}).get("BaseText") or ""
        tekst = (de or it_).strip()
        sve = de + " " + it_
        # Zimsko zatvaranje se pise izricito ("WINTERSPERRE", "CHIUSURA INVERNALE") i vazi i kad je zapis oznacen samo kao "caution"
        # (Wurzjoch 16.12.: zapadna strana zatvorena, a u istom zapisu nocna zabrana 18-08 na SPOREDNIM putevima - to ne gasi zimsku).
        # Ostala zatvaranja: samo zapis oznacen "closure", bez satnice i bez zabrana po vrsti vozila.
        if not WINTER_TEKST.search(sve):
            if "traffic-event:closure" not in tagovi or not BZ_ZATVOREN_TEKST.search(sve) or BZ_VOZILA.search(sve) or SATNICA.search(sve):
                continue
        g = ((a.get("Geo") or {}).get("position") or {})
        try:
            la, lo = float(g.get("Latitude")), float(g.get("Longitude"))
        except (TypeError, ValueError):
            continue
        k, d = _najblizi(lo, la, PREVOJI_BZ, RADIJUS_BZ_KM)
        if not k:
            continue
        zap = {"stanje": "zatvoren", "izvor": "Provinz Bozen (Open Data Hub)", "od": None, "do": _iso(do),
               "zimsko": bool(WINTER_TEKST.search(sve)),
               "tekst": re.sub(r"\s+", " ", tekst)[:240], "zapis": a.get("Id"), "km_od_vrha": round(d, 2),
               "lat": round(la, 5), "lon": round(lo, 5),
               "azurirano": _iso(_vreme(((a.get("_Meta") or {}).get("LastUpdate"))))}
        # StartTime ODH-a je pocetak PRVE sezone zapisa (Stelvio: 17.11.2024, zapis se svake zime ponovo ukljuci) - ne pise se kao "od"
        if k not in out or d < out[k]["km_od_vrha"]:
            out[k] = zap
    return out


def _dohvati(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/xml, application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


IZVORI = {
    "FR": {"ime": "Bison Futé (DIR, Département de la Savoie)", "licenca": "Licence Ouverte 2.0", "url": "https://transport.data.gouv.fr/datasets/62558686864eeafd3af07eac",
           "pokriva": sorted(PREVOJI_FR)},
    "IT-BZ": {"ime": "Provinz Bozen, South Tyrol Open Data Hub", "licenca": "CC0", "url": "https://opendatahub.com",
              "pokriva": sorted(PREVOJI_BZ)},
}


def fetch_prevoji(prethodno=None, sada=None, dohvati=None):
    """Jedan krug robota. prethodno = poslednji "prevoji" iz road_status.json (pad izvora zadrzava njegove prevoje sa starim vremenom)."""
    sada = sada or datetime.now(timezone.utc)
    dohvati = dohvati or _dohvati
    prethodno = prethodno if isinstance(prethodno, dict) else {}
    staro_stanje = prethodno.get("stanje") or {}
    staro_izv = prethodno.get("izvori") or {}
    izvori, stanje, log = {}, {}, []
    for kod, citaj, prevoji in (("FR", lambda: parse_bison(dohvati(BF_URL), sada), PREVOJI_FR),
                                ("IT-BZ", lambda: (parse_odh(json.loads(dohvati(ODH_URL)), sada), None), PREVOJI_BZ)):
        meta = dict(IZVORI[kod])
        try:
            nadjeno, objavljeno = citaj()
            for z in nadjeno.values():
                z["proveren"] = _iso(sada)
            stanje.update(nadjeno)
            meta.update({"ok": True, "proveren": _iso(sada), "zatvoreno": sorted(nadjeno)})
            if objavljeno:
                meta["objavljeno"] = objavljeno
            log.append(f"[OK ] prevoji {kod}: zatvoreno {len(nadjeno)} od {len(prevoji)} ({', '.join(sorted(nadjeno)) or '-'})")
        except Exception as e:
            st = staro_izv.get(kod) or {}
            meta.update({"ok": False, "greska": str(e)[:200], "proveren": st.get("proveren"), "zatvoreno": st.get("zatvoreno") or []})
            for k in prevoji:
                if k in staro_stanje:
                    stanje[k] = staro_stanje[k]   # zadrzava svoj stari "proveren": aplikacija posle 12 h ne veruje
            log.append(f"[FAIL] prevoji {kod}: {e}")
        izvori[kod] = meta
    return {"izvori": izvori, "stanje": stanje}, log


def _samoprovera():
    koren = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    fx = os.path.join(koren, "tools", "fixtures", "prevoji-uzivo-16-12")
    xml = open(os.path.join(fx, "bison-fute-rrn-2026-12-16T1724.xml"), "rb").read()
    odh = json.load(open(os.path.join(fx, "odh-bz-mountain-pass-2026-12-16T1752.json"), encoding="utf-8"))
    sada = datetime(2026, 12, 16, 17, 30, tzinfo=timezone.utc)
    greske = []

    def ok(uslov, poruka):
        if not uslov:
            greske.append(poruka)

    # vrhovi ne smeju da se raziđu sa data/prelazi.json
    pr = json.load(open(os.path.join(koren, "data", "prelazi.json"), encoding="utf-8"))["prelazi"]
    for k, (lo, la) in {**PREVOJI_FR, **PREVOJI_BZ}.items():
        v = (pr.get(k) or {}).get("vrh")
        ok(v and km(lo, la, v[0], v[1]) < 0.2, f"{k}: vrh u adapteru se razisao sa data/prelazi.json ({v})")

    fr, objavljeno = parse_bison(xml, sada)
    ok(set(fr) == {"montcenis", "iseran", "petitsb", "croixdefer", "madeleine", "roselend"}, f"FR zatvoreni 16.12.: {sorted(fr)}")
    ok("glandon" not in fr, "Glandon: zapis 23.10.2025-29.5.2026 je istekao, ne sme da se cita kao zatvaranje")
    ok(fr.get("montcenis", {}).get("zimsko") is True and fr["montcenis"]["od"] == "2026-11-05T09:48+00:00", f"Mont Cenis: {fr.get('montcenis')}")
    ok("Mont-Cenis" in fr.get("montcenis", {}).get("tekst", ""), "Mont Cenis: tekst izvora")
    ok(objavljeno and objavljeno.startswith("2026-12-16T17:24"), f"vreme objave: {objavljeno}")
    # Glandon bi bio zatvoren da je citan 2026-01-15 (zapis je tada vazio): isti zapis, drugi trenutak
    fr_jan, _ = parse_bison(xml, datetime(2026, 1, 15, 12, tzinfo=timezone.utc))
    ok("glandon" in fr_jan, "Glandon 15.1.2026: zapis tada vazi")

    bz = parse_odh(odh, sada)
    ok(set(bz) == {"stelvio", "timmelsjoch", "staller", "wuerzjoch"}, f"BZ zatvoreni 16.12.: {sorted(bz)}")
    ok("jaufen" not in bz and "penserjoch" not in bz, "Jaufen i Penser Joch: zabrane za duga vozila nisu zatvaranje za motor")
    ok(bz.get("timmelsjoch", {}).get("zimsko") is True and "Timmelsbr" in bz.get("timmelsjoch", {}).get("tekst", ""), f"Timmelsjoch: {bz.get('timmelsjoch')}")
    ok(bz.get("stelvio", {}).get("od") is None, "Stelvio: StartTime 2024 se ne pise kao 'od'")
    # zabrana sa satnicom nije celodnevno zatvaranje
    noc = {"Items": [{"Id": "x", "Active": True, "TagIds": ["traffic-event:mountain-pass", "traffic-event:closure"], "StartTime": "2026-12-01T00:00:00Z",
                      "EndTime": None, "_Meta": {"LastUpdate": "2026-12-16T08:00:00Z"}, "Geo": {"position": {"Latitude": 46.8396, "Longitude": 11.3214}},
                      "Detail": {"de": {"BaseText": "Jaufenpass: Sperre von 18 bis 8 Uhr (km 32,5 - km 41)."}}}]}
    ok(parse_odh(noc, sada) == {}, "nocna zabrana 18-08 ne sme da postane celodnevno zatvaranje")

    # pad jednog izvora: njegovi prevoji ostaju iz prethodnog kruga sa STARIM vremenom; drugi izvor ide normalno
    def dohv(url):
        if "bison" in url:
            raise OSError("timeout")
        return json.dumps(odh).encode()
    pret = {"izvori": {"FR": {"proveren": "2026-12-16T12:00+00:00", "zatvoreno": ["montcenis"]}},
            "stanje": {"montcenis": {"stanje": "zatvoren", "izvor": "Bison Futé", "proveren": "2026-12-16T12:00+00:00"}}}
    rez, log = fetch_prevoji(pret, sada, dohv)
    ok(rez["izvori"]["FR"]["ok"] is False and rez["stanje"]["montcenis"]["proveren"] == "2026-12-16T12:00+00:00", f"pad FR: {rez['izvori']['FR']}")
    ok(rez["izvori"]["IT-BZ"]["ok"] is True and "timmelsjoch" in rez["stanje"], "BZ radi i kad FR padne")
    ok(all(z["proveren"] == "2026-12-16T17:30+00:00" for k, z in rez["stanje"].items() if k != "montcenis"), "svez zapis nosi vreme ovog kruga")

    for l in log:
        print(l)
    print("FR:", ", ".join(f"{k} {v['km_od_vrha']} km" for k, v in sorted(fr.items())))
    print("BZ:", ", ".join(f"{k} {v['km_od_vrha']} km" for k, v in sorted(bz.items())))
    if greske:
        print("PALO:\n  " + "\n  ".join(greske))
        sys.exit(1)
    print("prevoji.py samoprovera: OK")


if __name__ == "__main__":
    if "--samoprovera" in sys.argv:
        _samoprovera()
    else:
        r, log = fetch_prevoji()
        print("\n".join(log))
        print(json.dumps(r, ensure_ascii=False, indent=1)[:3000])
