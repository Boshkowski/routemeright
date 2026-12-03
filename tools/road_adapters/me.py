import json, math, os, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

# 11.11.2026: AMSCG je presao sa WordPress-a na nov sajt (Next.js na Vercel-u); stari
# wp-json/wp/v2/pages/24 od 14.10. vraca 403. Izvestaj Informativnog centra je sada u samoj
# strani, u <div class="w-full rich-text">, isti <p> blokovi kao ranije.
URL = "https://amscg.org/informacije/stanje-na-putevima"  # "Stanje na putevima" (AMSCG)
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"

# ---- LOKACIJA IZ TEKSTA (2.12.2026) ----
# Bosko: zatvaranje (most na Tari) mora da stigne uzivo iz zvanicnog izvora, ne iz opisa ture. AMSCG salje samo tekst, pa
# planer do sada nikad nije mogao da kaze "na tvojoj ruti" ni da zaobidje zatvoren put u Crnoj Gori. Iz teksta se cita
# mesto ("u mjestu X"), objekat ("most na X", most "Ime", "tunel X") ili deonica ("M-2 Kolasin-Mojkovac", "dionica od
# raskrsnice na X do Y"); imena se geokodiraju kroz Nominatim (samo Crna Gora, 1 zahtev u sekundi, kes u
# road_status.json._mesta kao za Srbiju - posle prvog kruga isto ime ne ide ponovo na mrezu). Zapis dobija `tacka`
# [lat, lon] i `tacnost_km`: mesto ili objekat 1,5 km, deonica pola duzine + 1 km. Kad ime ne moze da se razresi bez
# dvoumljenja, zapis ostaje bez tacke (posten red "tacno mesto ne znamo"), nikad pogodjena tacka.
#
# LINIJA (2.12.2026, Bosko: "uradi da bude funkcionalno i tacno"). Tacka sela nije dovoljna: centar Rijeke Crnojevica je
# 2,2 km od magistrale M-10 Cetinje - Podgorica, pa bi svaka ruta za Podgoricu "prolazila" kroz zatvoren most na R-15; a OSM
# put Cevo - Ridjani zove M-13, ne R-17 kao AMSCG. Zato robot trazi SAM PUT na mapi (ruter Valhalla, isti graf kao planer):
#  - deonica "R-29 Bar - Krute": ruta izmedju krajeva; vazi deo koji nosi isti broj puta (R-29), a kad ga OSM ne nosi, cela
#    ruta samo ako je izmedju krajeva jedan par mesta i ruta nije zaobilazna (do 1,5 x vazdusno + 2 km), bez po 0,8 km na
#    krajevima (centar mesta i raskrsnica nisu zatvoreni);
#  - most ili tunel: ivica mape sa oznakom most/tunel, kategorije bar "tertiary", do 1,5 km od mesta iz teksta; vise
#    razlicitih mostova = ne znamo koji, bez linije.
# Polje `linija` je lista linija [[lon, lat], ...]. Aplikacija od 0.9.254 vezuje zapis sa linijom za rutu SAMO kad ruta ide
# po toj liniji. Stara aplikacija (0.9.251) ne cita ni `tacka` ni `linija`, pa za nju zapis ostaje kakav je bio (bez mesta).
VEL = "A-ZČĆŽŠĐ"
MAL = "a-zčćžšđ"
IME = rf"[{VEL}][{MAL}]+(?:\s+[{VEL}][{MAL}]+)?"
UA_GEO = "RouteMeRight-robot/1.0 (routemeright.app)"
SEG_MAX_KM = 80.0        # dalje od ovoga "A - B" nije deonica nego pravac
MESTO_TACNOST_KM = 1.5   # selo ili objekat imenovan po mestu (od centra sela do mosta)
RASIPANJE_KM = 6.0       # isto ime na vise mesta u CG dalje od ovoga, bez deonice za orijentir = ne znamo koje
VALHALLA = "https://valhalla1.openstreetmap.de"
LINIJA_TOL_M = 8.0       # linija u fajlu sme da odstupi od puta najvise ovoliko (uproscavanje)
KRAJ_REZ_KM = 0.8        # deonica bez broja puta: centar mesta i raskrsnica na krajevima nisu zatvoreni
ZAOBILAZNO = (1.5, 2.0)  # ruta izmedju krajeva je "taj put" do 1,5 x vazdusno + 2 km
KLASE_OBJEKTA = ("motorway", "trunk", "primary", "secondary", "tertiary")
MESTO_PUT_KM = 0.6       # "u mjestu X na putu M-2": ivice tog puta do 0,6 km od centra mesta (1 km je hvatao Mojkovac za Podbisce)


def _km(la1, lo1, la2, lo2):
    p = math.radians
    a = math.sin(p(la2 - la1) / 2) ** 2 + math.cos(p(la1)) * math.cos(p(la2)) * math.sin(p(lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def izdvoj(t):
    """Iz teksta obavestenja: broj puta, mesto, objekat i krajevi deonice (sve moze da fali)."""
    t = re.sub(r"\s+", " ", str(t or ""))
    ref = re.search(r"\b([MR]-\d+(?:\.\d+)?)\b", t)
    r = {"ref": ref.group(1) if ref else None, "mesto": None, "od": None, "do": None, "objekat": None}
    m = re.search(rf"\bu (?:mjestu|mestu|naselju|selu)\s+({IME})", t)
    if m:
        r["mesto"] = m.group(1)
    m = (re.search(r'\b(?:most\w*|tunel\w*)\s+"([^"]{3,40})"', t, re.I)
         or re.search(rf"\bmost\w*\s+na\s+({IME})", t, re.I)
         or re.search(rf"\b(tunel\w*\s+{IME})", t, re.I))
    if m:
        r["objekat"] = m.group(1)
    m = re.search(rf"dionic\w*\s+od\s+(?:raskrsnic\w+\s+(?:na|u|kod)\s+)?({IME})\s+do\s+({IME})", t)
    if not m and ref:   # "R-17 dionica Cevo-Ridjani", "M-1, dionica Bar- Ulcinj", "R-29 Bar - Kamenicki most-Krute"
        m = re.match(rf"[\s,]*(?:dionic\w*\s+)?({IME})\s*-\s*(?:{IME}(?:\s+[{MAL}]+)?\s*-\s*)?({IME})", t[ref.end():])
    if m:
        r["od"], r["do"] = m.group(1), m.group(2)
    return r


def _varijante(ime):
    """Padezi u tekstu ("na Rijeci Crnojevica", "na Ulicima", "Ridjani"): prvo ime kako stoji, pa nominativ."""
    osn = re.sub(r"dj", "đ", re.sub(r"Dj", "Đ", ime))
    out = [ime, osn]
    if re.match(r"(?i)tunel\w*\s", osn):
        out.append("tunel " + osn.split(None, 1)[1])
    rec = osn.split()
    w, ost = rec[0], rec[1:]
    for suf, zam in (("ima", "i"), ("ci", "ka"), ("e", "a"), ("u", "e"), ("u", "a")):
        if w.endswith(suf) and len(w) > len(suf) + 2:
            out.append(" ".join([w[:-len(suf)] + zam] + ost))
    vid = []
    for x in out:
        if x not in vid:
            vid.append(x)
    return vid[:6]


def _geo(ime, kes):
    """Kandidati [[lat, lon], ...] za ime u Crnoj Gori: prvi oblik imena koji nadje nesto. Kes cuva i prazne odgovore."""
    for v in _varijante(ime):
        k = "ME|" + v
        if k not in kes:
            url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
                {"q": v, "format": "json", "limit": 5, "countrycodes": "me"})
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA_GEO})
                kes[k] = [[float(x["lat"]), float(x["lon"])] for x in json.load(urllib.request.urlopen(req, timeout=15))]
            except Exception:
                return []   # bez kesa: sledeci krug proba ponovo
            time.sleep(1.1)
        if kes[k]:
            return kes[k]
    return []


def _http_json(url, telo=None, rok=30):
    """GET/POST JSON. Na Mac-u sistemski Python 3.9 (LibreSSL) ne prodje TLS do valhalla1, pa ide isti zahtev kroz curl.
    3.12.2026: RMR_PROKSI=http://127.0.0.1:8990/f (isti dogovor kao tools/tura-kapije.mjs) salje zahtev kroz lokalni posrednik sa kesom
    i redom po hostu - za merenje na Mac-u dok vise alata radi istovremeno. Bez promenljive (robot na GitHub-u): direktno, kao do sada."""
    px = os.environ.get("RMR_PROKSI")
    if px:
        url = px + "?u=" + urllib.parse.quote(url, safe="") + "&m=" + ("POST&ct=application%2Fjson" if telo is not None else "GET")
    hdr = {"User-Agent": UA_GEO}
    data = None
    if telo is not None:
        data, hdr["Content-Type"] = json.dumps(telo).encode(), "application/json"
    try:
        return json.load(urllib.request.urlopen(urllib.request.Request(url, data=data, headers=hdr), timeout=rok))
    except urllib.error.HTTPError:
        raise
    except Exception:
        arg = ["curl", "-s", "-f", "-m", str(rok), "-A", UA_GEO]
        if telo is not None:
            arg += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(telo)]
        out = subprocess.run(arg + [url], capture_output=True, text=True, timeout=rok + 15)
        if out.returncode:
            raise RuntimeError("curl %d %s" % (out.returncode, url))
        return json.loads(out.stdout)


def _dek6(s):
    """Valhalla polyline6 -> [[lat, lon], ...]"""
    c, i, la, lo = [], 0, 0, 0
    while i < len(s):
        for k in (0, 1):
            sh = r = 0
            while True:
                b = ord(s[i]) - 63
                i += 1
                r |= (b & 0x1f) << sh
                sh += 5
                if b < 0x20:
                    break
            d = ~(r >> 1) if r & 1 else r >> 1
            if k == 0:
                la += d
            else:
                lo += d
        c.append([la / 1e6, lo / 1e6])
    return c


def _duzina(C):
    return sum(_km(*C[i - 1], *C[i]) for i in range(1, len(C)))


def _proredi(C, tol_m=LINIJA_TOL_M):
    """[[lat, lon]] -> [[lon, lat]] uproscena (Douglas-Peucker, odstupanje do tol_m): serpentina ostaje serpentina, a pravac
    ne nosi tacku na svakih 10 m. Aplikacija vezuje rutu za liniju do 40 m, pa linija sme da odstupi od puta najvise ~8 m."""
    if len(C) <= 2:
        return [[round(p[1], 5), round(p[0], 5)] for p in C]
    la0 = C[0][0]
    kx, ky = 111320 * math.cos(math.radians(la0)), 110570
    xy = [((p[1] - C[0][1]) * kx, (p[0] - la0) * ky) for p in C]
    zadrzi = [False] * len(C)
    zadrzi[0] = zadrzi[-1] = True
    stek = [(0, len(C) - 1)]
    while stek:
        a, b = stek.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        naj, ni = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            u = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2)) if L2 else 0.0
            d = math.hypot(px - ax - u * dx, py - ay - u * dy)
            if d > naj:
                naj, ni = d, i
        if ni > 0 and naj > tol_m:
            zadrzi[ni] = True
            stek += [(a, ni), (ni, b)]
    return [[round(C[i][1], 5), round(C[i][0], 5)] for i in range(len(C)) if zadrzi[i]]


def _rezi_krajeve(C, km):
    """Odseci po `km` sa oba kraja linije [[lat, lon]]; prekratka linija -> []"""
    if _duzina(C) <= 2 * km + 0.5:
        return []
    d, a = 0.0, 0
    while a < len(C) - 1 and d < km:
        d += _km(*C[a], *C[a + 1])
        a += 1
    d, b = 0.0, len(C) - 1
    while b > a and d < km:
        d += _km(*C[b - 1], *C[b])
        b -= 1
    return C[a:b + 1]


def _nosi_ref(m, ref):
    k = re.sub(r"[\s-]", "", ref.upper())
    return any(re.sub(r"[\s-]", "", str(x).upper()) == k for x in (m.get("street_names") or []) + (m.get("begin_street_names") or []))


def _valhalla_ruta(a, b):
    j = _http_json(VALHALLA + "/route", {"locations": [{"lat": a[0], "lon": a[1]}, {"lat": b[0], "lon": b[1]}], "costing": "auto"})
    L = j["trip"]["legs"][0]
    return _dek6(L["shape"]), L["maneuvers"]


def izaberi_liniju(ref, parovi, ruta_fn):
    """Linija deonice izmedju krajeva. parovi = [(a, b), ...] kandidati [lat, lon] (najblizi prvi). Vraca (vrsta, [linije [[lat, lon]]])
    ili None. "ref": deo rute koji nosi isti broj puta (bilo koji par); "put": jedini par, ruta nije zaobilazna, krajevi odseceni."""
    najbolji = None
    for a, b in parovi[:4]:
        C, M = ruta_fn(a, b)
        if len(C) < 2:
            continue
        if ref:
            # centar mesta na krajevima nije zatvoren (Kotor - Krtolska je hvatao ulice u samom Kotoru): bez po KRAJ_REZ_KM sa oba kraja
            D = [0.0]
            for i in range(1, len(C)):
                D.append(D[-1] + _km(*C[i - 1], *C[i]))
            ia = next((i for i in range(len(C)) if D[i] >= KRAJ_REZ_KM), len(C) - 1)
            ib = next((i for i in range(len(C) - 1, -1, -1) if D[-1] - D[i] >= KRAJ_REZ_KM), 0)
            delovi = [C[max(ia, m["begin_shape_index"]):min(ib, m["end_shape_index"]) + 1] for m in M if _nosi_ref(m, ref)]
            delovi = [x for x in delovi if len(x) >= 2]
            dug = sum(_duzina(x) for x in delovi)
            if dug >= 0.5 and (najbolji is None or najbolji[0] != "ref" or dug > najbolji[2]):
                najbolji = ("ref", delovi, dug)
                continue
        if len(parovi) == 1 and _duzina(C) <= ZAOBILAZNO[0] * _km(*a, *b) + ZAOBILAZNO[1] and najbolji is None:
            rez = _rezi_krajeve(C, KRAJ_REZ_KM)
            if rez:
                najbolji = ("put", [rez], _duzina(rez))
    return (najbolji[0], najbolji[1]) if najbolji else None


def _valhalla_ivice(t):
    j = _http_json(VALHALLA + "/locate", {"locations": [{"lat": t[0], "lon": t[1], "radius": 1500}], "costing": "auto", "verbose": True})
    out = []
    for e in (j[0].get("edges") or []) if isinstance(j, list) and j else []:
        ed, ei = e.get("edge") or {}, e.get("edge_info") or {}
        out.append({"way": ei.get("way_id"), "most": bool(ed.get("bridge")), "tunel": bool(ed.get("tunnel")),
                    "klasa": (ed.get("classification") or {}).get("classification"), "imena": [x.get("value") if isinstance(x, dict) else x for x in (ei.get("names") or [])],
                    "linija": _dek6(ei.get("shape") or "")})
    return out


def izaberi_objekat(vrsta, ime, ivice):
    """Most/tunel iz ivica mape oko mesta: kategorija bar tertiary; ivica koja nosi ime objekta ima prednost; inace mora biti tacno
    jedan objekat (delovi istog mosta, tj. ivice do 60 m jedna od druge, su jedan objekat). Vraca [linije [[lat, lon]]] ili None."""
    kand = [e for e in ivice if e[vrsta] and e["klasa"] in KLASE_OBJEKTA and len(e["linija"]) >= 2]
    if not kand:
        return None
    rec = [w for w in re.findall(rf"[{VEL}{MAL}]{{4,}}", ime or "") if not re.match(r"(?i)(most|tunel)", w)]
    imenovani = [e for e in kand if rec and any(all(w[:-1].lower() in " ".join(e["imena"]).lower() for w in rec) for _ in [0])]
    if imenovani:
        kand = imenovani
    grupe = []
    for e in sorted(kand, key=lambda x: str(x["way"])):
        for g in grupe:
            if any(_km(*p, *q) <= 0.06 for p in e["linija"] for q in g[0]["linija"]):
                g.append(e)
                break
        else:
            grupe.append([e])
    if len(grupe) != 1:
        return None
    vid, out = set(), []
    for e in grupe[0]:
        if e["way"] in vid:
            continue
        vid.add(e["way"])
        out.append(e["linija"])
    return out


def izaberi_mesto_na_putu(ref, tacka, ivice):
    """"na putu M-2 u mjestu Podbisce": ivice mape koje nose taj broj puta i prolaze do MESTO_PUT_KM od mesta. Tacka sela sama nije dovoljna
    (ruta kroz Mojkovac ide 0,9 km od Podbisca, a tim delom M-2 ne prolazi). Vraca [linije [[lat, lon]]] ili None."""
    out, vid = [], set()
    for e in ivice:
        if e["way"] in vid or len(e["linija"]) < 2:
            continue
        if not any(re.sub(r"[\s-]", "", str(x).upper()) == re.sub(r"[\s-]", "", ref.upper()) for x in e["imena"]):
            continue
        if min(_km(*tacka, *p) for p in e["linija"]) > MESTO_PUT_KM:
            continue
        vid.add(e["way"])
        out.append(e["linija"])
    return out or None


def _linija_kes(kes, kljuc, fn):
    if kljuc not in kes:
        try:
            r = fn()
        except Exception:
            return None   # bez kesa: sledeci krug proba ponovo
        kes[kljuc] = {"v": r[0], "l": [_proredi(x) for x in r[1]]} if r else {}
        time.sleep(1.1)
    return kes[kljuc] or None


def lociraj(items, kes, mreza=True):
    """Zapisima bez mesta dodaje tacka/tacnost_km/mesto kad tekst imenuje mesto, objekat ili deonicu, i `linija` kad se sam put
    nadje na mapi bez dvoumljenja. Vraca broj lociranih."""
    n = 0
    for it in items:
        if it.get("lat") is not None or it.get("tacka") is not None:
            continue
        x_tekst = re.sub(r"\s+", " ", str(it.get("detail") or it.get("title") or ""))
        x = izdvoj(x_tekst)
        seg = parovi = None
        if x["od"] and x["do"]:
            A, B = _geo(x["od"], kes), _geo(x["do"], kes)
            parovi = sorted(((a, b) for a in A for b in B if _km(*a, *b) <= SEG_MAX_KM), key=lambda p: _km(*p[0], *p[1]))
            if parovi:
                par = parovi[0]
                seg = ([(par[0][0] + par[1][0]) / 2, (par[0][1] + par[1][1]) / 2], _km(*par[0], *par[1]))
        tacka = ime = None
        tac = MESTO_TACNOST_KM
        for kand in (x["mesto"], x["objekat"]):
            if not kand:
                continue
            K = _geo(kand, kes)
            if not K:
                continue
            if seg:   # deonica je orijentir: najblizi kandidat, i to samo ako lezi uz deonicu
                k = min(K, key=lambda p: _km(*p, *seg[0]))
                if _km(*k, *seg[0]) <= seg[1] / 2 + 5:
                    tacka, ime = k, kand
                    break
            else:
                ras = max(_km(*K[0], *p) for p in K)
                if ras <= RASIPANJE_KM:   # isto ime blizu (selo i reka istog imena): prvi pogodak, tacnost pokriva rasipanje
                    tacka, ime, tac = K[0], kand, max(MESTO_TACNOST_KM, round(ras / 2 + 1, 1))
                    break
        lin = None
        if mreza and x["objekat"] and tacka and ime == x["objekat"]:
            vrsta = "tunel" if re.match(r"(?i)tunel", x["objekat"]) else "most"
            t0 = tacka
            lin = _linija_kes(kes, "ME|objekat|%s|%s|%.3f,%.3f" % (vrsta, ime, t0[0], t0[1]),
                              lambda: (lambda L: (vrsta, L) if L else None)(izaberi_objekat(vrsta, ime, _valhalla_ivice(t0))))
        elif mreza and x["mesto"] and x["ref"] and tacka and ime == x["mesto"]:
            t0, rf = tacka, x["ref"]
            lin = _linija_kes(kes, "ME|mesto|%s|%s|%.3f,%.3f" % (rf, ime, t0[0], t0[1]),
                              lambda: (lambda L: ("mesto", L) if L else None)(izaberi_mesto_na_putu(rf, t0, _valhalla_ivice(t0))))
        elif mreza and parovi and not x["objekat"] and not x["mesto"]:   # most ili mesto na deonici: zatvoren je objekat, ne cela deonica
            pp = parovi
            lin = _linija_kes(kes, "ME|deonica|%s|%s|%s" % (x["ref"] or "", x["od"], x["do"]), lambda: izaberi_liniju(x["ref"], pp, _valhalla_ruta))
        if tacka:
            it["tacka"], it["tacnost_km"], it["mesto"] = [round(tacka[0], 5), round(tacka[1], 5)], tac, ime
        elif seg:
            it["tacka"] = [round(seg[0][0], 5), round(seg[0][1], 5)]
            it["tacnost_km"], it["mesto"] = round(seg[1] / 2 + 1, 1), x["od"] + " - " + x["do"]
        else:
            continue
        if x["objekat"] and ime == x["objekat"]:   # naziv za ekran: "tunela Sozina" -> "tunel Sozina", most "Ujtin potok" -> "most Ujtin potok"
            it["naziv"] = re.sub(r"(?i)^tunel\w*", "tunel", ime) if re.match(r"(?i)tunel", ime) else "most " + ("na " + ime if re.search(r"most\w*\s+na\s+" + re.escape(ime), x_tekst) else ime)
        if lin:
            it["linija"], it["linija_vrsta"] = lin["l"], lin["v"]
            sve = [[q[1], q[0]] for L in lin["l"] for q in L]   # tacka za prikaz: sredina linije (R-29: ne obalske Krute)
            sred = min(sve, key=lambda q: max(_km(*q, *r) for r in (sve[0], sve[-1])))
            it["tacka"], it["tacnost_km"] = [round(sred[0], 5), round(sred[1], 5)], round(max(0.2, max(_km(*sred, *r) for r in sve)), 1)
        n += 1
    return n


def _samo_kratke_obustave(low):
    """2.12.2026: "saobracaj se u tunelu odvija naizmjenicno jednom trakom. U tom terminu moguce su i kratkotrajne potpune
    obustave" (tunel Sozina) je put koji radi jednom trakom, ne zatvoren put: planer bi nocni prolaz kroz Sozinu slao
    preko Virpazara. Zatvaranje je samo kad tekst obustavu kaze bez "kratkotrajne" i nije naizmenicno propustanje."""
    if "naizmjeni" not in low and "naizmeni" not in low:
        return False
    return "obustav" not in re.sub(r"kratkotrajn\w*\s+(?:(?:potpun|totaln)\w*\s+)?obustav\w*", "", low)


def fetch_items():
    req = urllib.request.Request(URL, headers={"User-Agent": UA})
    strana = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
    i = strana.find('class="w-full rich-text"')
    if i < 0:
        raise RuntimeError("AMSCG: nema bloka izvestaja (rich-text) - strana promenjena")
    html = strana[i:]
    kraj = re.search(r"</div>\s*</div>", html)   # izvestaj je jedan div sa <p> blokovima
    if kraj:
        html = html[:kraj.start()]
    blocks = re.findall(r"(?s)<(?:p|li)[^>]*>(.*?)</(?:p|li)>", html)
    items = []
    for b in blocks:
        t = re.sub(r"(?s)<[^>]+>", " ", b)
        t = re.sub(r"&#8211;|&#8212;", "-", t)
        t = re.sub(r"&#822[0-1];|&#8217;|&quot;", '"', t)
        t = re.sub(r"&nbsp;| ", " ", t)
        t = re.sub(r"&amp;", "&", t)
        t = re.sub(r"\s+", " ", t).strip()
        if len(t) < 40:  # preskoci naslove/datum/prazno
            continue
        low = t.lower()
        if "frekvencija" in low or "uslovi za vo" in low:
            typ = "stanje"
        elif "obustav" in low and not _samo_kratke_obustave(low):   # 11.11.: "potpune obustave saobracaja" je ispadalo
            typ = "zatvaranje"
        elif "naizmjeni" in low or "naizmeni" in low:   # 2.12.: tunel Sozina, jedna traka uz "moguce kratkotrajne obustave"
            typ = "radovi"
        elif "zabranjuje" in low or "zabrana" in low:
            typ = "zabrana"
        elif "radov" in low or "rekonstrukcij" in low or "adaptacij" in low:
            typ = "radovi"
        else:
            continue  # kontakt/footer tekst
        road = re.search(r"\b([MR]-\d+)\b", t)
        m = re.search(r"dionic\w*\s+([A-ZĐŠČĆŽ][\w đšČćžŠĐČŽšćč\-]{2,40}?)(?:,| zbog| na | i |\.|$)", t)
        region = (road.group(1) + (" " + m.group(1).strip() if m else "")) if road else (m.group(1).strip() if m else "Crna Gora")
        items.append({
            "type": typ,
            "title": (t[:90] + "...") if len(t) > 90 else t,
            "detail": t,
            "region": region,
        })
    kes = globals().get("MESTA_KES")   # kolektor ubacuje kes imena (kao za Srbiju); bez njega nema mreznih upita za lokaciju
    if isinstance(kes, dict):
        lociraj(items, kes)
    return items


def samoprovera():
    """Bez mreze: tekstovi AMSCG od 2.12.2026 i kes sa pravim Nominatim odgovorima tog dana."""
    kes = {"ME|Rijeka Crnojevića": [[42.3563513, 19.0226515], [42.3598678, 19.0601705]],
           "ME|Ulići": [[42.379202, 18.988027], [42.3829173, 18.9968399]], "ME|tunel Sozina": [[42.18278, 19.04168]],
           "ME|Bar": [[42.0979745, 19.0954528]], "ME|Krute": [[42.0139861, 19.2619899], [41.9696582, 19.1841934]],
           "ME|Čevo": [[42.5455378, 18.9191085]], "ME|Ridjani": [[42.7668913, 18.8940367]],
           "ME|Kolašin": [[42.8223, 19.5168]], "ME|Mojkovac": [[42.9604, 19.5833]], "ME|Podbišće": [[42.94885, 19.57761]],
           "ME|Ulcinj": [[41.9294, 19.2245]], "ME|Ujtin potok": [[42.04897, 19.1387]],
           "ME|Žabljak": [[43.1555, 19.1226], [42.4, 19.3]]}
    for v in ("Rijeci Crnojevića", "Rijeke Crnojevića", "Ulićima", "tunela Sozina"):
        for x in _varijante(v):
            kes.setdefault("ME|" + x, [])
    tekst = [
        ("Do 16.12.2026.godine, odobrava se totalna obustava saobraćaja, zbog izvođenja radova na rekonstrukciji regionalnog puta R-15 dionica most na Rijeci Crnojevića.", "Rijeci Crnojevića", 42.35635, 2.6),
        ("Do 15.12. 2026. godine u vremenskom intervalu od 08.00 do 10.00 časova i od 11.00 do 16.00 časova, odobrava se totalna obustava saobraćaja zbog izvođenja radova na rekonstrukciji regionalnog puta R-15, dionica od raskrsnice na Ulićima do Rijeke Crnojevića.", "Ulićima - Rijeke Crnojevića", 42.36963, 2.8),
        ("Zbog planiranih radova na redovnom održavanju tunela Sozina, od 15.09. 2026. do 15. 06. 2027. godine saobraćaj se u tunelu od 22.00 do 6.00 časova odvija naizmjenično jednom trakom.", "tunela Sozina", 42.18278, 1.5),
        ("U toku je rekonstrukcija regionalnog puta R-29 Bar - Kamenički most-Krute, a saobraćaj se obustavlja za sve vrste vozila u terminima od 08.00 do 11.00 i od 13.00 do 16.00 časova.", "Bar - Krute", 42.03382, 9.0),
        ("Do završetka radova odobrava se totalna obustava saobraćaja za sve vrste vozila u terminu od 08.00 do 14.00 časova na regionalnom putu R-17 dionica Čevo-Ridjani zbog izvodjenja radova na adaptaciji puta.", "Čevo - Ridjani", 42.65621, 13.3),
        ("U periodu od 01.12.2026. godine do 12.01.2027. godine, odobrava se promjena režima saobraćaja sa dvosmjernog na naizmjenično odvijanje saobra'aja,zbog izvođenja radova na rekonstrukciji kablovskog voda na magistralnom putu M-2 Kolašin-Mojkovac u mjestu Podbišće.", "Podbišće", 42.94885, 1.5),
        ('Od 01.12.2026. godine do 12.01.2027. godine, odobrava promjena režima saobraćaja sa dvosmjernog na naizmjenično odvijanje saobraćaja, zbog izvođenja radova na sanaciji mosta "Ujtin potok" na magistralnom putu M-1, dionica Bar- Ulcinj.', "Ujtin potok", 42.04897, 1.5),
        ("Na snazi su zimski uslovi za vožnju pa u skladu s tim dolazi do zabrane saobraćaja kamionima sa prikolicom.", None, None, None),
        ("Obustava saobraćaja u mjestu Žabljak zbog radova.", None, None, None),   # isto ime 40 km razmaka, bez deonice: ne pogadjaj
    ]
    items = [{"detail": t} for t, *_ in tekst]
    pre = len(kes)
    lociraj(items, kes, mreza=False)
    assert len(kes) == pre, "samoprovera ne sme da ide na mrezu (fali kljuc u kesu)"
    pal = 0
    for it, (t, ime, la, tac) in zip(items, tekst):
        ok = it.get("mesto") == ime and (la is None or abs(it["tacka"][0] - la) < 1e-4) and (tac is None or it["tacnost_km"] == tac) and "lat" not in it
        if not ok:
            pal += 1
            print("PAD:", t[:70], "->", it.get("mesto"), it.get("tacka"), it.get("tacnost_km"))
    # LINIJA (2.12.): izbor bez mreze, nad lazim odgovorima rutera (oblici kao pravi Valhalla odgovori od 2.12.)
    def prava(a, b, n=60):
        return [[a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n] for i in range(n + 1)]
    BAR, KR_OBALA, KR_R29 = [42.098, 19.095], [41.970, 19.184], [42.014, 19.262]

    def ruter(a, b):   # Bar -> obalske Krute: M-1; Bar -> Krute na R-29: prvih 6 km M-1, ostatak R-29
        C = prava(a, b)
        if b == KR_R29:
            return C, [{"street_names": ["M-1"], "begin_shape_index": 0, "end_shape_index": 20}, {"street_names": ["R-29"], "begin_shape_index": 20, "end_shape_index": 60}]
        return C, [{"street_names": ["M-1", "E 851"], "begin_shape_index": 0, "end_shape_index": 60}]
    provere = []
    r = izaberi_liniju("R-29", [(BAR, KR_OBALA), (BAR, KR_R29)], ruter)
    provere.append(("R-29: par cija ruta nosi R-29, ne blizi par na M-1", r is not None and r[0] == "ref" and abs(r[1][0][-1][1] - KR_R29[1]) < 0.02))
    provere.append(("R-29: kraj kod Kruta odsecen (centar mesta)", r is not None and _km(*r[1][0][-1], *KR_R29) >= 0.7))
    provere.append(("bez broja puta i dva para: ne pogadjaj", izaberi_liniju("R-17", [(BAR, KR_OBALA), (BAR, KR_R29)], lambda a, b: (prava(a, b), [{"street_names": ["M-13"], "begin_shape_index": 0, "end_shape_index": 60}])) is None))
    CEVO, RIDJ = [42.5455, 18.9191], [42.7669, 18.8940]
    r = izaberi_liniju("R-17", [(CEVO, RIDJ)], lambda a, b: (prava(a, b), [{"street_names": ["M-13"], "begin_shape_index": 0, "end_shape_index": 60}]))
    provere.append(("jedan par, ruta nije zaobilazna: ceo put bez krajeva", r is not None and r[0] == "put" and _km(*r[1][0][0], *CEVO) >= 0.7))
    ULICI, RC = [42.3792, 18.9880], [42.3556, 19.0255]
    zaob = prava(ULICI, [42.385, 19.06], 30) + prava([42.385, 19.06], RC, 30)[1:]   # Ulici -> RC preko M-10: ~2,7 x vazdusno
    provere.append(("zaobilazna ruta (M-10 umesto R-15) nije taj put", izaberi_liniju("R-15", [(ULICI, RC)], lambda a, b: (zaob, [{"street_names": ["M-10"], "begin_shape_index": 0, "end_shape_index": 60}])) is None))
    iv = lambda way, most, klasa, imena, L: {"way": way, "most": most, "tunel": False, "klasa": klasa, "imena": imena, "linija": L}
    NOVI = [[42.35560, 19.02790], [42.35530, 19.02860]]
    r = izaberi_objekat("most", "Rijeci Crnojevića", [iv(1, False, "tertiary", [], [[42.356, 19.022], [42.357, 19.023]]), iv(2, True, "residential", [], [[42.3551, 19.0270], [42.3552, 19.0275]]), iv(3, True, "secondary", ["Novi most"], NOVI)])
    provere.append(("most: jedini most kategorije bar tertiary (Novi most), ne ulicni", r is not None and r[0] == NOVI))
    provere.append(("dva razlicita mosta: ne znamo koji", izaberi_objekat("most", "Rijeci Crnojevića", [iv(3, True, "secondary", [], NOVI), iv(4, True, "primary", [], [[42.37, 19.05], [42.371, 19.051]])]) is None))
    r = izaberi_objekat("most", "Ujtin potok", [iv(5, True, "primary", ["Ujtin potok"], [[42.0477, 19.1381], [42.0478, 19.1386]]), iv(6, True, "primary", [], [[42.06, 19.15], [42.061, 19.151]])])
    provere.append(("most koji nosi ime iz teksta ima prednost", r is not None and len(r) == 1 and r[0][0] == [42.0477, 19.1381]))
    POD = [42.94885, 19.57761]
    r = izaberi_mesto_na_putu("M-2", POD, [iv(7, False, "trunk", ["M-2", "E 65"], [[42.9480, 19.5770], [42.9500, 19.5780]]), iv(8, False, "trunk", ["M-2"], [[42.9567, 19.5759], [42.9597, 19.5781]]), iv(9, False, "tertiary", [], [[42.9485, 19.5776], [42.9490, 19.5790]])])
    provere.append(("mesto na putu: ivica M-2 kroz Podbisce da, M-2 u Mojkovcu (0,9 km) ne, drugi put ne", r is not None and len(r) == 1 and r[0][0] == [42.9480, 19.5770]))
    provere.append(("Sozina: jedna traka uz kratkotrajne obustave nije zatvaranje", _samo_kratke_obustave("saobraćaj se u tunelu od 22.00 do 6.00 časova odvija naizmjenično jednom trakom. u tom terminu moguće su i kratkotrajne potpune obustave saobraćaja.")))
    provere.append(("Sozina 2: 'kratkotrajne totalne obustave' isto", _samo_kratke_obustave("odvijati naizmjeničnim propuštanjem vozila. može doći i do povremene kratkotrajne totalne obustave saobraćaja")))
    provere.append(("totalna obustava ostaje zatvaranje", not _samo_kratke_obustave("saobraćaj se odvija naizmjenično, a od 10 do 12 časova totalna obustava saobraćaja")))
    def do_linije_m(p, L):   # p [lat, lon], L [[lon, lat]]: najmanje odstojanje do segmenata, m
        kx, ky = 111320 * math.cos(math.radians(p[0])), 110570
        best = 1e9
        for (x1, y1), (x2, y2) in zip(L, L[1:]):
            ax, ay, bx, by = (x1 - p[1]) * kx, (y1 - p[0]) * ky, (x2 - p[1]) * kx, (y2 - p[0]) * ky
            dx, dy = bx - ax, by - ay
            u = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
            best = min(best, math.hypot(ax + u * dx, ay + u * dy))
        return best
    serp = [[42.6 + 0.001 * math.sin(i / 5), 18.9 + 0.0001 * i] for i in range(200)]
    uproscena = _proredi(serp)
    provere.append(("uproscena linija drzi serpentinu do 8 m, sa manje tacaka", max(do_linije_m(p, uproscena) for p in serp) <= LINIJA_TOL_M + 0.5 and len(uproscena) < len(serp) / 2))
    # 2.12.: polja moraju da prodju kroz sakupljac (norm u collect_road_status.py) - jutarnja proba je isla mimo njega i linije su odbacene
    try:
        import importlib.util, os
        put = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "collect_road_status.py")
        spec = importlib.util.spec_from_file_location("crs_proba", put)
        crs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(crs)
        L = [[19.13, 42.05], [19.131, 42.0505], [19.132, 42.051]]
        z = crs.norm([{"type": "zatvaranje", "title": "t", "detail": "d", "region": "R-29", "tacka": [42.05, 19.13], "tacnost_km": 3.0,
                       "mesto": "Bar - Krute", "naziv": "most Ujtin potok", "linija": [L, L], "linija_vrsta": "ref"}])[0][0]
        provere.append(("sakupljac propusta tacka/linija/mesto/naziv bez proredjivanja linije", z.get("tacka") == [42.05, 19.13] and z.get("tacnost_km") == 3.0
                        and z.get("linija") == [L, L] and z.get("linija_vrsta") == "ref" and z.get("mesto") == "Bar - Krute" and z.get("naziv") == "most Ujtin potok" and "lat" not in z))
    except Exception as e:
        provere.append(("sakupljac se ucitava (" + str(e)[:60] + ")", False))
    for ime, ok in provere:
        if not ok:
            pal += 1
            print("PAD:", ime)
    print(f"me.py samoprovera: {len(tekst) + len(provere) - pal}/{len(tekst) + len(provere)}")
    return pal == 0


if __name__ == "__main__":
    if "--samoprovera" in sys.argv:
        sys.exit(0 if samoprovera() else 1)
    for it in fetch_items():
        print(it["type"], "|", it["region"], "|", it["title"])
