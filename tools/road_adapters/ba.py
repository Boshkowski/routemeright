import html, json, math, os, re, sys, time, urllib.parse, urllib.request

URL = "https://bihamk.ba/spi/stanje-na-cesti-u-bih/rss"

# ---- VRSTA ZAPISA (3.12.2026) ----
# Do 3.12. je svaki zapis sa "zabranjen"/"ne mogu proci" bio "zatvaranje", i kad se zabrana tice SAMO teretnih: "Srbljani - Bosanska
# Krupa" (zabrana preko 20 t, a na mostu preko Une putnicka vozila naizmenicno) i "Brod na Drini - Hum" (putnicka prolaze otezano zbog
# odrona, teretna ne mogu). Sa linijom puta bi planer svaki motor slao oko otvorenog puta. Sada: zatvaranje je samo kad zatvaranje
# vazi za sva (ili putnicka) vozila, bez "povremeno"/"kratkotrajno" (isto kao tunel Sozina u CG); zatvaranje samo za teretna je
# "zabrana" (motor prolazi); jedna traka, semafor, odron, ostecen most su "radovi". Obrnuto: "Zbog sanacionih radova obustavljen je
# saobracaj u ulici Zvonka Cerica" je bio "radovi" (rec "radov" je gledana prva), a ulica je zatvorena.
_ZATV = re.compile(r"obustav|zatvoren|zabranjen|ne mogu pro")
_TERET = re.compile(r"teretn|autobus|kamion|nosivost|vozil\w*\s+(?:ukupne mase\s+)?preko|mas\w*\s+prelazi|\d\s*(?:t|tone|tona)\b")
_SVA = re.compile(r"sva vozila|svih vozila|sv\w* vrst\w* vozila|putni[čc]k")
_POVREMENO = re.compile(r"povremen|kratkotrajn|bez\s+(?:(?:totaln|potpun)\w*\s+)?obustav")
_RADOVI = ("radov", "sanacij", "rekonstrukcij", "izgradnj",
           "naizmjeni", "naizmeni", "jednom trakom", "semafor", "odron", "klizi", "ošteć", "ostec", "otežan", "otezan")
_GUZVA = ("pojacan", "pojačan", "zadrzavanj", "zadržavanj", "guzv", "gužv")


def vrsta(naslov, tekst, region):
    if "grani" in str(region or "").lower():
        return "granicni_prelaz"
    low = (str(naslov or "") + ". " + str(tekst or "")).lower()
    klauze = re.split(r"[.;:]|(?<!\d),|,(?!\d)|\bdok\b", low)   # "3,5 t" ostaje u jednoj klauzi; zagrada ostaje uz svoju klauzu ("povremeno se obustavlja (jedan sat obustava")
    zatv = [k for k in klauze if _ZATV.search(k)]
    if any(not (_TERET.search(k) and not _SVA.search(k)) and not _POVREMENO.search(k) for k in zatv):
        return "zatvaranje"
    if any(w in low for w in _RADOVI):
        return "radovi"
    if zatv:
        return "zabrana"   # zatvoreno samo za teretna: motor prolazi
    if any(w in low for w in _GUZVA):
        return "guzva"
    return "info"


# ---- LOKACIJA (3.12.2026, isti posao kao za Crnu Goru 2.12., docs/ODLUKE.md "Lokacija za Crnu Goru") ----
# BIHAMK salje tekst bez koordinata. Planer (od 0.9.254) vezuje zapis sa `linija` za rutu SAMO kad ruta ide po toj liniji, pa robot
# trazi SAM PUT na mapi (Valhalla, isti graf kao planer). Razlike od AMSCG: deonica je u NASLOVU ("Jablanica-Kosne Luke"), broj puta
# je retko u tekstu, a odeljak feeda kaze klasu ("Magistralne ceste" = M-..., "Regionalne" = R-..., "Autoceste" = A1). Pravila:
#  - uzi podatak u tekstu pobedjuje naslov (pravilo iz CG: zatvoren je objekat, ne cela deonica): "u mjestu X", "na lokalitetu X",
#    "na dionici X-Y", "od skretanja za X prema Y", most/tunel; ako se uzi podatak ne razresi, zapis ostaje BEZ linije (ne cela deonica);
#    "na ulazu u X", most bez imena, spisak ulica, "brdo X" se ne razresavaju;
#  - imena mesta: Overpass (cvorovi place=* i motorway_junction u BiH, i sr-Latn/alt/staro ime - "Brod na Drini" = Brod kod Foce,
#    "Skender Vakuf" = Knezevo), JEDAN upit za sva nova imena, kes u road_status.json._mesta ("BA|ime", cuva i prazne odgovore);
#    Nominatim vraca vrhove, ulice, skole i reke istog imena ("Jancica" mu je ulica Jovana Jancica u Banjaluci, 200 km dalje);
#  - isto ime: mesta do 6 km su jedno mesto; par krajeva deonice je jasan kad je jedini do 80 km ili kad je sledeci bar 2x dalji
#    (Jablanica ima 8 sela, Loncari 10, Kiseljak 6); inace bez linije;
#  - deonica: ruta izmedju krajeva, deo koji nosi broj puta iz teksta, a bez broja deo koji nosi klasu iz odeljka (M-/R-/A); taj deo
#    mora biti vecina rute (inace ruter ide drugim putem, npr. Zenica - Lasva magistralom a zapis je o regionalnoj), ruta ne sme biti
#    zaobilazna (1,5 x vazdusno + 2 km), krajevi (centar mesta) bez po 0,8 km;
#  - mesto na putu: ivice tog puta do 0,6 km od mesta (kao Podbisce u CG); most/tunel: ivica mape sa oznakom, jedan objekat.
# Linija ide samo uz "zatvaranje" i "radovi" (zabrana za teretna i obavestenja nisu prepreka ni radovi na ruti).
VEL = "A-ZČĆŽŠĐ"
MAL = "a-zčćžšđ"
IME = rf"[{VEL}][{MAL}]+(?:\s+(?:na\s+)?[{VEL}][{MAL}]+)?"
ULICA = rf"[{VEL}][{MAL}.]+(?:\s+(?!(?:od|do|u|na|i|zbog|kod|sa|prema|iz)\b)[{VEL}{MAL}][{MAL}.]+){{0,3}}"   # "Zvonka Cerića", "Husinskih rudara"
OVERPASS = "https://overpass-api.de/api/interpreter"
OVERPASS_ROK = 100       # s: upit po imenima u oblasti BiH traje i 40-60 s (30 s je pucalo)
SEG_MAX_KM = 80.0
RASIPANJE_KM = 6.0       # isto ime blize od ovoga = jedno mesto (selo, zaseok, cvor autoputa)
JASAN_PAR = 2.0          # drugi par krajeva mora biti bar ovoliko puta dalji od prvog
KLASA_UDEO = 0.6         # deo rute sa klasom/brojem puta mora biti bar ovoliki deo rute (bez krajeva)
LOK_KM = 0.6             # "na lokalitetu X" / "u mjestu X": put do 0,6 km od mesta (isto kao MESTO_PUT_KM u CG)
SKRETANJE_KM = 1.5       # "od skretanja za X": selo X najvise ovoliko od rute
DEO_MIN_KM = 0.5         # kraci komadi linije se ne salju (put koji deonicu samo preseca ne sme da je "pokrije")
RANG = {"city": 6, "town": 5, "village": 4, "suburb": 4, "quarter": 3, "neighbourhood": 3, "hamlet": 2, "locality": 1,
        "isolated_dwelling": 1, "motorway_junction": 0}
KLJUCEVI_IMENA = ("name", "name:sr-Latn", "alt_name", "old_name")   # RS: name je cirilicom, latinica u name:sr-Latn; "Brod na Drini" je alt_name

_ME = None


def _me():
    """Zajednicki alati sa me.py (Valhalla, uproscavanje linije, most/tunel, mesto na putu). Kolektor izvrsava adapter bez __file__,
    pa se folder uzima iz imena fajla sa kojim je kod preveden (collect_road_status.run_adapter prevodi sa punom putanjom)."""
    global _ME
    if _ME is None:
        import importlib.util
        put = globals().get("__file__") or _me.__code__.co_filename
        spec = importlib.util.spec_from_file_location("rmr_me_alati", os.path.join(os.path.dirname(os.path.abspath(put)), "me.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _ME = m
    return _ME


def _km(la1, lo1, la2, lo2):
    p = math.radians
    a = math.sin(p(la2 - la1) / 2) ** 2 + math.cos(p(la1)) * math.cos(p(la2)) * math.sin(p(lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def _duzina(C):
    return sum(_km(*C[i - 1][:2], *C[i][:2]) for i in range(1, len(C)))


def _varijante(ime):
    """Ime sa "~" je iz padeza ("u Buzimu", "u Busovaci", "za Tusnjice", "u Bosanskoj Krupi"): prvo kako stoji, pa nominativ. Overpass
    trazi tacno ime, pa pogresan oblik vrati prazno (ne drugo mesto). Ime iz naslova deonice je vec nominativ (samo red reci)."""
    padez = ime.startswith("~")
    ime = ime.lstrip("~")
    zam = (("oj", "a"), ("om", "o"), ("u", ""), ("i", "a"), ("e", "i"), ("e", "a")) if padez else ()
    reci = ime.split()
    out = [ime]
    for suf, z in zam:
        nove = []
        for w in reci:
            nove.append(w[:-len(suf)] + z if w.endswith(suf) and len(w) > len(suf) + 2 else w)
        out.append(" ".join(nove))
    m = re.match(rf"^([{VEL}][{MAL}]+)\s+(Donje|Gornje|Donji|Gornji|Donja|Gornja|Veliki|Mali|Velika|Mala)$", ime)
    if m:   # "Dubrave Donje" = "Donje Dubrave" (isti naziv, drugi red reci)
        out.append(m.group(2) + " " + m.group(1))
    vid = []
    for x in out:
        if x and x not in vid:
            vid.append(x)
    return vid[:7]


def _overpass_cel(j):
    """Overpass koji ne stigne u svom roku vrati HTTP 200 sa "remark": "runtime error: Query timed out ..." i praznim ili krnjim
    `elements`. Takav odgovor ne sme u kes (sva imena bi ostala "nema ih" zauvek): izuzetak, sledeci krug proba ponovo."""
    rem = str((j or {}).get("remark") or "")
    if not isinstance(j, dict) or "elements" not in j or re.search(r"(?i)error|timed out|timeout|out of memory", rem):
        raise RuntimeError("Overpass nije zavrsio: " + rem[:120])
    return j


def _overpass_mesta(imena):
    """Jedan upit: cvorovi place=* i motorway_junction u BiH cije ime (bilo koji kljuc imena) je TACNO neko od imena. -> {ime: [[lat, lon, vrsta]]}"""
    ok = [i for i in imena if re.match(rf"^[{VEL}{MAL} .-]+$", i, re.I)]
    rx = "^(" + "|".join(ok) + ")$"
    # po jedan iskaz za svaki kljuc imena (regex po kljucu je mnogo brzi od regexa po svim kljucevima; 3.12. je taj upit trajao preko 55 s)
    mesto = '["place"~"^(' + "|".join(k for k in RANG if k != "motorway_junction") + ')$"]'
    q = ('[out:json][timeout:90];area["ISO3166-1"="BA"][admin_level=2]->.a;('
         + "".join('node%s["%s"~"%s",i](area.a);' % (mesto, k, rx) for k in KLJUCEVI_IMENA)
         + 'node["highway"="motorway_junction"]["name"~"' + rx + '",i](area.a););out;')
    j = _overpass_cel(_me()._http_json(OVERPASS + "?" + urllib.parse.urlencode({"data": q}), rok=OVERPASS_ROK))
    return _overpass_razvrstaj(j, ok)


def _overpass_razvrstaj(j, imena):
    out = {i: [] for i in imena}
    niz = {i.lower(): i for i in imena}
    for e in (j or {}).get("elements") or []:
        t = e.get("tags") or {}
        vr = t.get("place") or ("motorway_junction" if t.get("highway") == "motorway_junction" else None)
        if vr not in RANG or e.get("lat") is None:
            continue
        sva = set()
        for k in KLJUCEVI_IMENA:
            for v in str(t.get(k) or "").split(";"):
                if v.strip():
                    sva.add(v.strip().lower())
        for v in sva:
            if v in niz:
                out[niz[v]].append([round(float(e["lat"]), 5), round(float(e["lon"]), 5), vr])
    return out


def _mesta(imena, kes, mreza=True):
    """Puni kes za sva imena (i njihove padeze) koja jos nisu u njemu - jednim Overpass upitom. Bez mreze ili na gresku: kes ostaje
    kakav jeste (sledeci krug proba ponovo)."""
    sva = []
    for i in imena:
        for v in _varijante(i):
            if "BA|" + v not in kes and v not in sva:
                sva.append(v)
    if not sva or not mreza:
        return
    try:
        r = _overpass_mesta(sva)
    except Exception:
        return
    for v in sva:
        kes["BA|" + v] = r.get(v, [])
    time.sleep(1.1)


def _nom(ime, kes):
    """Ime za ekran: oblik koji je Overpass nasao ("~Buzimu" -> "Bužim")."""
    return next((v for v in _varijante(ime) if kes.get("BA|" + v)), ime.lstrip("~"))


def _kand(ime, kes):
    """Kandidati za ime (prvi padez koji nadje nesto): [[lat, lon, vrsta], ...]"""
    for v in _varijante(ime):
        if kes.get("BA|" + v):
            return kes["BA|" + v]
    return []


def _grupe(K, klasa=None):
    """Kandidati istog imena do RASIPANJE_KM su jedno mesto. Predstavnik grupe: za autoput cvor (izlaz), inace najvece mesto."""
    grupe = []
    for k in K:
        for g in grupe:
            if any(_km(k[0], k[1], q[0], q[1]) <= RASIPANJE_KM for q in g):
                g.append(k)
                break
        else:
            grupe.append([k])
    out = []
    for g in grupe:
        if klasa == "A" and any(q[2] == "motorway_junction" for q in g):
            p = next(q for q in g if q[2] == "motorway_junction")
        else:
            p = max(g, key=lambda q: RANG.get(q[2], 0))
        out.append([p[0], p[1]])
    return out


def _parovi(A, B):
    return sorted(((a, b) for a in A for b in B if 0.3 <= _km(*a, *b) <= SEG_MAX_KM), key=lambda p: _km(*p[0], *p[1]))


def _jasan(parovi):
    return len(parovi) == 1 or (len(parovi) > 1 and _km(*parovi[1][0], *parovi[1][1]) >= JASAN_PAR * _km(*parovi[0][0], *parovi[0][1]))


def _klasa(region, ref):
    if ref:
        return ref[0].upper()
    r = str(region or "").lower()
    return "M" if "magistral" in r else "R" if "regional" in r else "A" if ("autocest" in r or "autoput" in r) else None


RS_OZNAKA = re.compile(r"^[MR]-?I{1,2}\s*-?\s*\d")   # Republika Srpska od 2021: "M-I 114", "R-II 5511" (stara M-20 je sada R-II 5511)


def _klasa_oznake(x, klasa):
    """Oznaka puta pripada klasi iz odeljka BIHAMK-a. Federacija pise "M-17", "R-445a", "A1"; Republika Srpska ima svoju podelu (M-I, M-II,
    R-I, R-II) koja se ne poklapa sa BIHAMK-ovom ("magistralni put Brod na Drini - Hum" je u OSM-u R-II 5511), pa se svaka RS oznaka
    prihvata i za M i za R. Ostaje: deo mora biti vecina rute, ruta nije zaobilazna, par krajeva je jasan."""
    x = str(x).strip().upper()
    return bool(re.match(rf"^{klasa}-?\d", x)) or (klasa in ("M", "R") and bool(RS_OZNAKA.match(x)))


def _nosi(m, ref, klasa):
    imena = [str(x).strip() for x in (m.get("street_names") or []) + (m.get("begin_street_names") or [])]
    if ref:
        k = re.sub(r"[\s-]", "", ref.upper())
        return any(re.sub(r"[\s-]", "", x.upper()) == k for x in imena)
    return bool(klasa) and any(_klasa_oznake(x, klasa) for x in imena)


def _spoji(delovi):
    """Susedni komadi (kraj jednog = pocetak drugog) u jednu liniju: kratak komad (jedan manevar) bi inace sam "pokrio" svoju duzinu
    pa bi ga vezala i ruta koja deonicu samo preseca."""
    out = []
    for d in delovi:
        if out and _km(*out[-1][-1][:2], *d[0][:2]) <= 0.02:
            out[-1] = out[-1] + d[1:]
        else:
            out.append(list(d))
    return [x for x in out if len(x) >= 2 and _duzina(x) >= DEO_MIN_KM]


MESTO_MIN_KM = 0.15      # "mesto na putu": komad puta kraci od ovoga se ne salje (posle spajanja ivica)


def _ulancaj(linije, tol_km=0.015):
    """Ivice mape (svaka svoja linija, proizvoljan smer) u neprekinute lance: ivica od 20 m bi sama bila "pokrivena" vec kad je ruta
    preseca pod uglom. Spajaju se krajevi do 15 m (bez dodavanja tacaka preko rupe), pa se kratki lanci (< MESTO_MIN_KM) izbacuju."""
    ost = [list(L) for L in linije if len(L) >= 2]
    out = []
    while ost:
        lan = ost.pop(0)
        menja = True
        while menja:
            menja = False
            for i, L in enumerate(ost):
                for cel, nov in ((L[0], L), (L[-1], L[::-1])):
                    if _km(*lan[-1][:2], *cel[:2]) <= tol_km:
                        lan = lan + nov[1:]
                    elif _km(*lan[0][:2], *nov[-1][:2]) <= tol_km:
                        lan = nov[:-1] + lan
                    else:
                        continue
                    ost.pop(i)
                    menja = True
                    break
                if menja:
                    break
        out.append(lan)
    return [L for L in out if _duzina(L) >= MESTO_MIN_KM]


# ---- TUDJI PUT UZ LINIJU (3.12.2026, nadjeno merenjem) ----
# Planer vezuje zapis za rutu kad su tacke rute do 40 m od linije (RAD_LINIJA_M) duz bar min(1 km, 60 % linije). Ulica Zvonka Cerica u
# Tuzli (zatvorena) ide 9-25 m uz magistralu M-4 (Obala Zmaja od Bosne): svaka ruta magistralom bi bila "na zatvorenoj ulici", a planer
# bi je slao u obilazak. Zato se posle izbora linija proverava kroz Valhalla /locate (uzorak na 50 m, na 100 m za linije duze od 5 km,
# po 100 tacaka u zahtevu): gde DRUGI put za vozila (drugo ime/broj) ide paralelno na 8-45 m dovoljno dugo da bi ga planer racunao, taj
# deo linije se isece (sa po jednim uzorkom sa strane), a ostaju komadi od bar 150 m. Drugi kolovoz istog puta nosi isto ime pa nije tudji.
PARALEL_M = 45.0
SVOJ_M = 8.0
ZA_VOZILA = ("motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential")


def _uzorci(L, korak_km):
    """Tacke na liniji [[lat, lon]] na svakih korak_km, sa pravcem (stepeni) segmenta na kome leze."""
    out, ost = [], 0.0
    for i in range(1, len(L)):
        a, b = L[i - 1], L[i]
        d = _km(*a[:2], *b[:2])
        if d <= 0:
            continue
        smer = math.degrees(math.atan2((b[1] - a[1]) * math.cos(math.radians(a[0])), b[0] - a[0]))
        t = ost
        while t <= d:
            f = t / d
            out.append(([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f], smer))
            t += korak_km
        ost = t - d
    return out


def _do_ivice(p, linija):
    """(rastojanje m, pravac stepeni) od tacke p do najblize duzi ivice"""
    kx, ky = 111320 * math.cos(math.radians(p[0])), 110570
    naj, smer = 1e9, 0.0
    for a, b in zip(linija, linija[1:]):
        ax, ay, bx, by = (a[1] - p[1]) * kx, (a[0] - p[0]) * ky, (b[1] - p[1]) * kx, (b[0] - p[0]) * ky
        dx, dy = bx - ax, by - ay
        u = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        d = math.hypot(ax + u * dx, ay + u * dy)
        if d < naj:
            naj, smer = d, math.degrees(math.atan2(dx, dy))
    return naj, smer


def iseci_tudji_put(linije, ivice_po_uzorku, uzorci_po_liniji, korak_po_liniji):
    """linije [[lat, lon]], za svaki uzorak spisak ivica ({imena, klasa, linija}). Vraca linije bez delova uz tudji paralelan put.
    Sece se samo niz uzoraka uz tudji put dovoljno dug da ga planer racuna: (broj uzoraka + 1) x korak >= 0,6 x min(1 km, 60 % komada)
    - kratka seoska ulica 20 m pored magistrale od 12 km ne pokrije ni 300 m pa ostaje, a M-4 uz celu ulicu u Tuzli se sece; posle
    secenja se komadi proveravaju ponovo (kraci komad = manji prag)."""
    out = []
    k = 0
    for L, U, korak in zip(linije, uzorci_po_liniji, korak_po_liniji):
        iv = ivice_po_uzorku[k:k + len(U)]
        k += len(U)
        if not U:
            out.append(L)
            continue
        # svoja imena: ime/broj koji lezi NA liniji (do 8 m, paralelno) na bar 30 % uzoraka. Ne "bilo gde do 8 m": na raskrsnici je i
        # poprecni put do 8 m od linije (3.12.: M-4 dodiruje Zvonka Cerica na kraju, pa je bila "svoja" i nista se nije seklo)
        broj = {}
        for (p, smer), E in zip(U, iv):
            vid = set()
            for e in E:
                if len(e["linija"]) < 2:
                    continue
                d, sm = _do_ivice(p, e["linija"])
                if d <= SVOJ_M and abs((sm - smer + 90) % 180 - 90) <= 35:
                    vid.update(str(x).strip().upper() for x in e["imena"])
            for x in vid:
                broj[x] = broj.get(x, 0) + 1
        svoja = {x for x, c in broj.items() if c >= 0.3 * len(U)}
        tudj = []
        for (p, smer), E in zip(U, iv):
            t = False
            for e in E:
                if e.get("klasa") not in ZA_VOZILA or len(e["linija"]) < 2:
                    continue
                d, sm = _do_ivice(p, e["linija"])
                ug = abs((sm - smer + 90) % 180 - 90)   # 0 = paralelno (u bilo kom smeru)
                if SVOJ_M < d <= PARALEL_M and ug <= 35 and not (svoja & {str(x).strip().upper() for x in e["imena"]}):
                    t = True
                    break
            tudj.append(t)
        sec = [False] * len(U)
        while True:   # komadi = nizovi uzoraka koji nisu iseceni; u svakom se traze dovoljno dugi nizovi uz tudji put
            nov = list(sec)
            i = 0
            while i < len(U):
                if sec[i]:
                    i += 1
                    continue
                j = i
                while j < len(U) and not sec[j]:
                    j += 1
                prag = 0.6 * min(1.0, 0.6 * (j - i) * korak)
                a = i
                while a < j:
                    if not tudj[a]:
                        a += 1
                        continue
                    b = a
                    while b < j and tudj[b]:
                        b += 1
                    if (b - a + 1) * korak >= prag:
                        for x in range(max(i, a - 1), min(j, b + 1)):   # po jedan uzorak sa strane
                            nov[x] = True
                    a = b
                i = j
            if nov == sec:
                break
            sec = nov
        if not any(sec):
            out.append(L)
            continue
        kom, tek = [], []
        for q in L:
            jn = min(range(len(U)), key=lambda x: _km(*q[:2], *U[x][0]))
            if sec[jn]:
                if len(tek) >= 2:
                    kom.append(tek)
                tek = []
            else:
                tek.append(q)
        if len(tek) >= 2:
            kom.append(tek)
        out += [x for x in kom if _duzina(x) >= MESTO_MIN_KM]
    return out


def _valhalla_ivice_uzoraka(tacke):
    me = _me()
    odg = []
    for i in range(0, len(tacke), 100):   # po 100 tacaka u zahtevu
        j = me._http_json(me.VALHALLA + "/locate", {"locations": [{"lat": t[0], "lon": t[1], "radius": int(PARALEL_M)} for t in tacke[i:i + 100]], "costing": "auto", "verbose": True}, rok=60)
        odg += j if isinstance(j, list) else []
        if i + 100 < len(tacke):
            time.sleep(1.1)
    out = []
    for loc in odg:
        E = []
        for e in (loc or {}).get("edges") or []:
            ed, ei = e.get("edge") or {}, e.get("edge_info") or {}
            E.append({"klasa": (ed.get("classification") or {}).get("classification"), "imena": [x.get("value") if isinstance(x, dict) else x for x in (ei.get("names") or [])],
                      "linija": me._dek6(ei.get("shape") or "")})
        out.append(E)
    if len(out) != len(tacke):
        raise RuntimeError("locate: %d odgovora za %d tacaka" % (len(out), len(tacke)))
    return out


def bez_tudjeg_puta(linije, locate_fn):
    """Linije [[lat, lon]] posle provere tudjeg paralelnog puta (vidi gore). Most/tunel: kratak objekat, uzorak na 50 m."""
    U, K = [], []
    for L in linije:
        K.append(0.05 if _duzina(L) <= 5 else 0.1)
        U.append(_uzorci(L, K[-1]))
    tacke = [p for u in U for p, _ in u]
    if not tacke:
        return linije
    return iseci_tudji_put(linije, locate_fn(tacke), U, K)


def _kum(C):
    D = [0.0]
    for i in range(1, len(C)):
        D.append(D[-1] + _km(*C[i - 1][:2], *C[i][:2]))
    return D


def _delovi(C, M, ref, klasa, ia, ib):
    D = [C[max(ia, m["begin_shape_index"]):min(ib, m["end_shape_index"]) + 1] for m in M if _nosi(m, ref, klasa)]
    return _spoji([d for d in D if len(d) >= 2])   # manevar ceo u odsecenom kraju daje prazan komad (3.12.: Grude - Privalj je tu pucao)


def izaberi_deonicu(ref, klasa, parovi, ruta_fn, rez_km=0.8):
    """Linija deonice izmedju krajeva. Vraca (vrsta, [linije [[lat, lon]]]) ili None.
    ref: od najvise 4 para, redom od najblizeg, PRVI cija ruta nosi taj broj puta (3.12.: "najduzi deo" je za A-1 Sarajevo zapad - Lepenica
    birao Lepenicu kod Rogatice, 59 km dalje, jer ruta do nje ide 8,5 km autoputem na drugu stranu). Bez broja: samo jasan par (_jasan), ruta nije
    zaobilazna, a deo sa klasom iz odeljka je vecina rute; bez klase cela ruta bez krajeva."""
    najbolji = None
    for a, b in (parovi[:4] if ref else parovi[:1] if _jasan(parovi) else []):
        C, M = ruta_fn(a, b)
        if len(C) < 2:
            continue
        D = _kum(C)
        ia = next((i for i in range(len(C)) if D[i] >= rez_km), len(C) - 1)
        ib = next((i for i in range(len(C) - 1, -1, -1) if D[-1] - D[i] >= rez_km), 0)
        if ia >= ib:
            continue
        if ref:
            L = _delovi(C, M, ref, None, ia, ib)
            dug = sum(_duzina(x) for x in L)
            if dug >= DEO_MIN_KM:
                return ("ref", L)
            continue
        if D[-1] > 1.5 * _km(*a, *b) + 2.0:
            continue   # zaobilazno: ruter ne ide "tim putem"
        if klasa:
            L = _delovi(C, M, None, klasa, ia, ib)
            dug = sum(_duzina(x) for x in L)
            if L and dug >= KLASA_UDEO * (D[ib] - D[ia]):
                najbolji = ("klasa", L, dug)
            continue
        najbolji = ("put", [C[ia:ib + 1]], D[ib] - D[ia])
    return (najbolji[0], najbolji[1]) if najbolji else None


def izaberi_lokalitet(ref, klasa, par, tacka, ruta_fn):
    """"Na lokalitetu Orljani" na deonici Bihac - Ripac: deo rute deonice do LOK_KM od mesta, na putu sa brojem/klasom. Ruta koja
    deonicu vozi daleko od Orljana nije na radovima."""
    C, M = ruta_fn(*par)
    if len(C) < 2:
        return None
    ok = [False] * len(C)
    for m in M:
        if _nosi(m, ref, klasa) or not (ref or klasa):
            for i in range(m["begin_shape_index"], min(len(C) - 1, m["end_shape_index"]) + 1):
                ok[i] = True
    blizu = [i for i in range(len(C)) if ok[i] and _km(*C[i][:2], *tacka) <= LOK_KM]
    if not blizu:
        return None
    # jedan neprekinut komad oko najblize tacke (ruta koja se kroz mesto vraca drugim putem ne daje drugi komad)
    k = min(blizu, key=lambda i: _km(*C[i][:2], *tacka))
    a = b = k
    while a - 1 >= 0 and ok[a - 1] and _km(*C[a - 1][:2], *tacka) <= LOK_KM:
        a -= 1
    while b + 1 < len(C) and ok[b + 1] and _km(*C[b + 1][:2], *tacka) <= LOK_KM:
        b += 1
    L = C[a:b + 1]
    return ("lokalitet", [L]) if len(L) >= 2 and _duzina(L) >= 0.2 else None


def izaberi_skretanje(ref, klasa, par, tacka_x, ka_kraju, ruta_fn, rez_km=0.8):
    """"Od skretanja za Tusnjice prema Kiseljaku" na Visoko - Kiseljak: od tacke rute najblize selu X (najvise SKRETANJE_KM) do kraja
    deonice u smeru teksta (ka_kraju: 1 = prema drugom kraju para, 0 = prema prvom); kraj bez centra mesta."""
    C, M = ruta_fn(*par)
    if len(C) < 2:
        return None
    k = min(range(len(C)), key=lambda i: _km(*C[i][:2], *tacka_x))
    if _km(*C[k][:2], *tacka_x) > SKRETANJE_KM:
        return None
    D = _kum(C)
    if ka_kraju:
        ia, ib = k, next((i for i in range(len(C) - 1, -1, -1) if D[-1] - D[i] >= rez_km), 0)
    else:
        ia, ib = next((i for i in range(len(C)) if D[i] >= rez_km), len(C) - 1), k
    if ia >= ib:
        return None
    L = _delovi(C, M, ref, klasa, ia, ib) if (ref or klasa) else [C[ia:ib + 1]]
    return ("skretanje", L) if L else None


def _valhalla_atributi(C):
    """Ivice rute sa oznakom most/tunel i imenima (Valhalla trace_attributes nad oblikom rute)."""
    me = _me()
    j = me._http_json(me.VALHALLA + "/trace_attributes", {"shape": [{"lat": c[0], "lon": c[1]} for c in C], "costing": "auto", "shape_match": "edge_walk",
                      "filters": {"attributes": ["edge.tunnel", "edge.bridge", "edge.names", "edge.begin_shape_index", "edge.end_shape_index"], "action": "include"}})
    return [{"most": bool(e.get("bridge")), "tunel": bool(e.get("tunnel")), "imena": e.get("names") or [], "a": e.get("begin_shape_index"), "b": e.get("end_shape_index")}
            for e in (j or {}).get("edges") or [] if e.get("begin_shape_index") is not None and e.get("end_shape_index") is not None]


def izaberi_objekat_na_deonici(vrsta, ime, par, ruta_fn, atributi_fn):
    """"Zenica jug - Zenica sjever ... na ulazu u tunel Klopce": tunel/most SA TIM IMENOM na ruti deonice, u oba smera (dve cevi, dva
    kolovoza). Do 3.12. se objekat trazio samo oko centra mesta (1,5 km), a tunel Klopce je 1,3 km od cvora "Klopce" i ruter ga tu ne
    vrati. Ime se trazi na ivici (bez poslednjeg slova, padez); isto ime dva puta na ruti ili nijednom = bez linije."""
    rec = [w for w in re.findall(rf"[{VEL}{MAL}]{{4,}}", ime or "") if not re.match(r"(?i)(most|tunel)", w)]
    if not rec:
        return None
    out = []
    for a, b in (par, (par[1], par[0])):
        C, M = ruta_fn(a, b)
        if len(C) < 2:
            continue
        E = [e for e in atributi_fn(C) if e[vrsta] and all(w[:-1].lower() in " ".join(map(str, e["imena"])).lower() for w in rec)]
        grupe = []
        for e in sorted(E, key=lambda e: e["a"]):
            if grupe and e["a"] <= grupe[-1][1] + 1:
                grupe[-1][1] = max(grupe[-1][1], e["b"])
            else:
                grupe.append([e["a"], e["b"]])
        if len(grupe) > 1:
            return None
        if grupe and grupe[0][1] > grupe[0][0]:
            out.append(C[grupe[0][0]:grupe[0][1] + 1])
    return out or None


def izaberi_mesto_klasa(klasa, tacka, ivice):
    """"Izmjena rezima saobracaja u Busovaci" (odeljak Magistralne ceste, bez broja): ivice sa oznakom te klase do LOK_KM od mesta, i to
    samo ako sve nose ISTI broj puta (dva magistralna puta kroz mesto = ne znamo koji)."""
    refovi = set()
    for e in ivice:
        for x in e["imena"]:
            if _klasa_oznake(x, klasa) and min(_km(*tacka, *p) for p in e["linija"]) <= LOK_KM:
                refovi.add(re.sub(r"[\s-]", "", str(x).upper()))
    if len(refovi) != 1:
        return None
    return _me().izaberi_mesto_na_putu(next(iter(refovi)), tacka, ivice)


ULICA_PUT = re.compile(r"^(motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street)(_link)?$")
ULICA_MIN_KM = 0.15


def _overpass_ulice(grad, imena):
    """Ulice sa tim imenima do 6 km od centra grada i kruzni tokovi na njima (geometrija i cvorovi)."""
    rx = "^(Ulica )?(" + "|".join(i for i in imena if re.match(rf"^[{VEL}{MAL} .-]+$", i, re.I)) + ")$"
    # kruzni tokovi samo uz te ulice (do 30 m), ne svi u gradu: upit je i do 10 puta laksi
    q = ('[out:json][timeout:60];way["highway"]["name"~"%s",i](around:6000,%.5f,%.5f)->.s;(.s;way(around.s:30)["highway"]["junction"="roundabout"];);out geom;'
         % (rx, grad[0], grad[1]))
    return _overpass_cel(_me()._http_json(OVERPASS + "?" + urllib.parse.urlencode({"data": q}), rok=OVERPASS_ROK))


def _isto_ime_ulice(a, b):
    f = lambda x: re.sub(r"\s+", " ", re.sub(r"(?i)^ulica\s+", "", str(x or ""))).strip().lower()
    return bool(a) and f(a) == f(b)


def izaberi_ulicu(ime, j, od=(), do=None):
    """Ulica u gradu iz Overpass odgovora: ivice za vozila sa tim imenom. Dve ulice istog imena (delovi dalje od 300 m jedan od drugog) =
    ne znamo koja. "Od raskrsnice sa ulicama A i B do kruznog toka C": samo deo ulice izmedju cvora koji deli sa A/B i cvora koji deli
    sa kruznim tokom (jedan kruzni tok; vise = ne znamo koji). Vraca [linije [[lat, lon]]] ili None."""
    W = [e for e in (j or {}).get("elements") or [] if e.get("type") == "way" and e.get("geometry") and e.get("nodes")
         and ULICA_PUT.match(str((e.get("tags") or {}).get("highway") or ""))]
    S = [w for w in W if _isto_ime_ulice(w["tags"].get("name"), ime) and w["tags"].get("junction") != "roundabout"]
    if not S:
        return None
    tacka, susedi = {}, {}
    for w in S:
        for a, g in zip(w["nodes"], w["geometry"]):
            tacka[a] = (g["lat"], g["lon"])
        for a, b in zip(w["nodes"], w["nodes"][1:]):
            susedi.setdefault(a, set()).add(b)
            susedi.setdefault(b, set()).add(a)
    # komponente ulice
    komp, vid = [], set()
    for a in susedi:
        if a in vid:
            continue
        st, k = [a], []
        vid.add(a)
        while st:
            x = st.pop()
            k.append(x)
            for y in susedi[x]:
                if y not in vid:
                    vid.add(y)
                    st.append(y)
        komp.append(k)
    for i in range(len(komp)):
        for k2 in komp[i + 1:]:
            if min(_km(*tacka[a], *tacka[b]) for a in komp[i] for b in k2) > 0.3:
                return None   # dve ulice istog imena u gradu
    if od or do:
        cv = set(tacka)
        X = {a for w in W if any(_isto_ime_ulice(w["tags"].get("name"), o) for o in od) for a in w["nodes"] if a in cv}
        # kruzni tok: deli cvor sa ulicom ili je do 40 m od njenog cvora (3.12., Tuzla: Zvonka Cerica se zavrsava 28 m od kruznog toka
        # Husino, preko kratkog neimenovanog prilaza)
        blizu = lambda w: {a for a in cv if a in w["nodes"] or any(_km(*tacka[a], g["lat"], g["lon"]) <= 0.04 for g in w["geometry"])}
        kt = [w for w in W if w["tags"].get("junction") == "roundabout" and blizu(w)]
        if do and any(_isto_ime_ulice(w["tags"].get("name"), do) for w in kt):
            kt = [w for w in kt if _isto_ime_ulice(w["tags"].get("name"), do)]
        Y = {a for w in kt for a in blizu(w)}
        if not X or not Y:
            return None
        sve = list(X) + list(Y)
        if max(_km(*tacka[a], *tacka[b]) for a in X for b in X) > 0.08 or max(_km(*tacka[a], *tacka[b]) for a in Y for b in Y) > 0.15:
            return None   # vise raskrsnica ili vise kruznih tokova: ne znamo odakle dokle
        # najkraci put kroz ulicu od X do Y (po broju cvorova)
        pret, red = {a: None for a in X}, list(X)
        while red:
            x = red.pop(0)
            if x in Y:
                put = []
                while x is not None:
                    put.append(tacka[x])
                    x = pret[x]
                L = [list(p) for p in reversed(put)]
                return [L] if len(L) >= 2 and _duzina(L) >= ULICA_MIN_KM else None
            for y in susedi.get(x, ()):
                if y not in pret:
                    pret[y] = x
                    red.append(y)
        return None
    # cela ulica: lanci izmedju cvorova koji nisu stepena 2 (raskrsnice same ulice), da bi pravac ulice bio jedna linija
    linije, vid_iv = [], set()
    for a in susedi:
        if len(susedi[a]) == 2:
            continue
        for b in susedi[a]:
            if (a, b) in vid_iv:
                continue
            L, x, y = [a], a, b
            while True:
                vid_iv.add((x, y))
                vid_iv.add((y, x))
                L.append(y)
                if len(susedi[y]) != 2:
                    break
                z = next(iter(susedi[y] - {x}))
                x, y = y, z
                if y == a:
                    L.append(y)
                    break
            linije.append([list(tacka[q]) for q in L])
    out = [L for L in linije if _duzina(L) >= ULICA_MIN_KM]
    return out or None


# ---- tekst -> sta trazimo ----
def _naslov_deonica(naslov):
    """"Brod na Drini-GP Hum/Scepan Polje" -> ["Brod na Drini", "Hum"]; zagrada ide posebno. Tri imena ("Mostar-Citluk-brdo Hum") ili
    naslov koji nije deonica ("Izmjena rezima ... u Busovaci", "M-17 Ilidza", "Ulica Jablanska") -> None."""
    t = re.sub(r"\s+", " ", str(naslov or "")).strip()
    zag = [z.strip() for z in re.findall(r"\(([^)]*)\)", t)]
    t0 = re.sub(r"\([^)]*\)", " ", t).strip()
    if re.search(r"\b[MRA]-\d", t0) or re.match(r"(?i)(izmjena|izmena|obustava|zatvaranje|ulica|izgradnja|most|tunel|radovi)\b", t0):
        return None, zag
    dij = [x.strip() for x in re.split(r"\s*[-–—]\s*", t0) if x.strip()]
    if len(dij) != 2:
        return None, zag
    out = []
    for d in dij:
        d = d.split("/")[0].strip()
        d = re.sub(r"(?i)^(?:GP|grani[čc]ni\s+prijelaz|grani[čc]ni\s+prelaz)\s+", "", d).strip()
        if not re.match(rf"^[{VEL}][{MAL}]+(?:\s+(?:na\s+)?[{VEL}{MAL}][{MAL}]+){{0,2}}$", d):
            return None, zag
        out.append(d)
    return out, zag


def izdvoj(naslov, tekst, region):
    """Sta zapis kaze o mestu. Vraca dict: ref, klasa, deonica [od, do], uze (najuzi podatak iz teksta) ili None."""
    t = re.sub(r"\s+", " ", str(tekst or ""))
    n = re.sub(r"\s+", " ", str(naslov or "")).strip()
    mref = re.search(r"\b([MRA]-\d+(?:\.\d+)?[a-z]?)\b", t) or re.search(r"\b([MRA]-\d+(?:\.\d+)?[a-z]?)\b", n)
    ref = mref.group(1) if mref else None
    deonica, zag = _naslov_deonica(n)
    r = {"ref": ref, "klasa": _klasa(region, ref), "deonica": deonica, "uze": None}
    # najuzi podatak, redom od najuzeg; "neodredjeno" = tekst kaze uze mesto koje se ne moze naci (zapis ostaje bez linije)
    if re.search(r"\bu ulicama\b|\bna spoju od\b|\bbrdo\b", t + " " + n) or len(re.split(r"\s*[-–—]\s*", re.sub(r"\([^)]*\)", " ", n).strip())) > 2:
        r["uze"] = ("neodredjeno",)
        return r
    m = re.search(rf"\btunel\w*\s+({IME})", t) or re.match(rf"(?i)tunel\s+({IME})$", n)
    if m:
        r["uze"] = ("tunel", m.group(1))
        return r
    m = re.search(rf"\bmost\w*\s+({IME})", t) or re.match(rf"(?i)most\s+({IME})$", n)
    if m and not re.match(r"(?i)preko\b", m.group(1)):
        r["uze"] = ("most", m.group(1))
        return r
    if re.search(r"\bmost(?:a|u|om|ovi|ova|ove|ovima)?\b", t) or re.search(r"\b[Nn]a ulazu u\b", t):   # most bez imena, "na ulazu u Bijeljinu": ne znamo gde tacno
        r["uze"] = ("neodredjeno",)
        return r
    m = re.search(rf"\b(?:u|na)\s+ulic[iu]\s+({ULICA})", n + " " + t) or re.match(rf"(?i)ulica\s+({ULICA})", n)
    if m:
        g = next((z for z in zag if re.match(rf"^{IME}$", z)), None)
        od = re.search(rf"\bod raskrsnic\w+\s+sa\s+ulic\w+\s+({ULICA}(?:\s*(?:,|\bi\b)\s*{ULICA})*)\s+do\s+kru[žz]nog\s+toka\s+({IME})", t)
        r["uze"] = ("ulica", m.group(1), g) + ((tuple(re.split(r"\s*,\s*|\s+i\s+", od.group(1))), od.group(2)) if od else ())
        return r
    if re.search(r"\bspoj\w*\b.*\bsa ulicom\b", t):   # "spoj M-17 sa ulicom X" (Ilidza): raskrsnice, ne cela ulica ni ceo put
        r["uze"] = ("neodredjeno",)
        return r
    m = re.search(rf"\b[Nn]a dionici\s+({IME})\s*[-–]\s*({IME})", t)
    if m and (not deonica or {m.group(1), m.group(2)} != set(deonica)):
        r["uze"] = ("pod", m.group(1), m.group(2))
        return r
    m = re.search(rf"\bod skretanja za\s+({IME})\s+prema\s+({IME})", t)
    if m:
        r["uze"] = ("skretanje", "~" + m.group(1), "~" + m.group(2))
        return r
    pod = next((z for z in zag if re.match(rf"^{IME}\s*[-–]\s*{IME}$", z)), None)
    if pod:
        a, b = [x.strip() for x in re.split(r"\s*[-–]\s*", pod)]
        r["uze"] = ("pod", a, b)
        return r
    m = re.search(rf"\b(?:[Uu]|[Nn]a)\s+(?:mjestu|mestu|naselju|selu|lokalitetu)\s+({IME})", t)   # posle "u mjestu" ime stoji u nominativu
    if m:
        r["uze"] = ("mesto", m.group(1))
        return r
    m = re.search(rf"\b[MRA]-\d+(?:\.\d+)?[a-z]?\s*,?\s+u\s+({IME})", t) or re.search(rf"\bu\s+({IME})$", n)   # "M-4.3 u Buzimu": padez
    if m and not re.match(r"(?i)(kanton|op[ćc]in|op[šs]tin|grad|federacij|republi)", m.group(1)):
        r["uze"] = ("mesto", "~" + m.group(1))
        return r
    lok = next((z for z in zag if re.match(rf"^{IME}$", z)), None)
    if lok and deonica:
        r["uze"] = ("mesto", lok)
        return r
    if re.match(rf"^[MRA]-\d+(?:\.\d+)?[a-z]?\s+({IME})$", n):   # "M-17 Ilidza"
        r["uze"] = ("mesto", re.match(rf"^[MRA]-\S+\s+({IME})$", n).group(1))
    return r


def _imena_zapisa(x):
    out = list(x["deonica"] or [])
    u = x["uze"] or ()
    if u and u[0] in ("tunel", "most", "mesto"):
        out.append(u[1])
    elif u and u[0] in ("pod", "skretanje"):
        out += [u[1], u[2]]
    elif u and u[0] == "ulica" and u[2]:
        out.append(u[2])
    return out


LOK_ROK_S = 240   # s: robot (svih 10 zemalja) traje 170-230 s od 15 min; BA posle ovoga ne pocinje nove mrezne upite


def lociraj(items, kes, mreza=True, ruta_fn=None, ivice_fn=None, ulica_fn=None, atributi_fn=None, locate_fn=None, rok_s=LOK_ROK_S):
    """Zapisima "zatvaranje" i "radovi" dodaje `linija` (+ tacka na sredini linije, mesto, naziv) kad se put nadje bez dvoumljenja.
    Vraca broj zapisa sa linijom. ruta_fn/ivice_fn: zamena za Valhalla (samoprovera bez mreze).
    rok_s: prvi krug ide na mrezu za svaku liniju (Overpass do 100 s, Valhalla 2-5 poziva po liniji); ako Overpass ili Valhalla tog
    sata kasne, ceo robot bi mogao da predje 15 min i ne objavi nista (ni ostale zemlje), pa bi i sledeci krug krenuo od praznog kesa.
    Posle rok_s sekundi BA uzima samo ono sto je vec u kesu; ostali zapisi cekaju sledeci krug."""
    me = _me()
    t0 = time.time()
    ruta_fn = ruta_fn or me._valhalla_ruta
    ivice_fn = ivice_fn or me._valhalla_ivice
    ulica_fn = ulica_fn or _overpass_ulice
    atributi_fn = atributi_fn or _valhalla_atributi
    locate_fn = locate_fn or (_valhalla_ivice_uzoraka if mreza else (lambda t: [[] for _ in t]))   # bez mreze: nista se ne sece
    posao = []
    for it in items:
        if it.get("type") not in ("zatvaranje", "radovi") or it.get("linija") or it.get("lat") is not None:
            continue
        x = izdvoj(it.get("title"), it.get("detail"), it.get("region"))
        if x["uze"] == ("neodredjeno",) or not (x["deonica"] or x["uze"]):
            continue
        posao.append((it, x))
    _mesta([i for _, x in posao for i in _imena_zapisa(x)], kes, mreza and rok_s > 0)
    n = 0
    for it, x in posao:
        try:
            r = _lociraj_jedan(x, kes, mreza, ruta_fn, ivice_fn, ulica_fn, atributi_fn, locate_fn, mreza and time.time() - t0 >= rok_s)
        except Exception:
            r = None   # linija je dodatak: greska u jednom zapisu ne sme da obori ceo BIHAMK (zapis ostaje kakav je bio)
        if not r:
            continue
        vrsta_l, linije, mesto, naziv = r
        it["linija"], it["linija_vrsta"] = linije, vrsta_l
        if mesto:
            it["mesto"] = mesto
        if naziv:
            it["naziv"] = naziv
        sve = [[q[1], q[0]] for L in linije for q in L]   # tacka za prikaz: sredina najduzeg komada (po duzini, ne teme: ulica od 2 tacke)
        naj = max(([[q[1], q[0]] for q in L] for L in linije), key=_duzina)
        pola, sred = _duzina(naj) / 2, naj[0]
        for a0, b0 in zip(naj, naj[1:]):
            d0 = _km(*a0, *b0)
            if d0 >= pola and d0 > 0:
                sred = [a0[0] + (b0[0] - a0[0]) * pola / d0, a0[1] + (b0[1] - a0[1]) * pola / d0]
                break
            pola -= d0
        it["tacka"] = [round(sred[0], 5), round(sred[1], 5)]
        it["tacnost_km"] = round(max(0.2, max(_km(*sred, *r0) for r0 in sve)), 1)
        n += 1
    return n


def _lociraj_jedan(x, kes, mreza, ruta_fn, ivice_fn, ulica_fn, atributi_fn, locate_fn, samo_kes=False):
    me = _me()
    ref, kl, deo, uze = x["ref"], x["klasa"], x["deonica"], x["uze"]

    def isecen(fn):   # tudji put uz liniju se sece PRE upisa u kes (u kesu je vec isecena linija, jednom)
        def f():
            r = fn()
            if not r:
                return r
            L = bez_tudjeg_puta(r[1], locate_fn)
            return (r[0], L) if L else None
        return f
    if samo_kes:   # potrosen rok: samo ono sto je vec nadjeno
        def kesiraj(kljuc, fn):
            return kes.get(kljuc) or None
    elif not mreza:
        def kesiraj(kljuc, fn):
            v = kes.get(kljuc)
            if v is None:   # samoprovera: racunaj bez kesa (lazni ruter), ne pisi u kes
                r = isecen(fn)()
                return {"v": r[0], "l": [me._proredi(L) for L in r[1]]} if r else None
            return v or None
    else:
        def kesiraj(kljuc, fn):
            return me._linija_kes(kes, kljuc, isecen(fn))

    def par_deonice():
        if not deo:
            return None
        A, B = _grupe(_kand(deo[0], kes), kl), _grupe(_kand(deo[1], kes), kl)
        p = _parovi(A, B)
        return p if p else None

    if uze and uze[0] in ("tunel", "most") and deo:   # objekat na deonici iz naslova: trazi se na ruti deonice, po imenu
        p = par_deonice()
        if not p or not _jasan(p):
            return None
        k = "BA|objekat_deonica|%s|%s|%s|%s" % (uze[0], uze[1], deo[0], deo[1])
        v = kesiraj(k, lambda: (lambda L: (uze[0], L) if L else None)(izaberi_objekat_na_deonici(uze[0], uze[1], p[0], ruta_fn, atributi_fn)))
        return (v["v"], v["l"], deo[0] + " - " + deo[1], uze[0] + " " + uze[1]) if v else None
    if uze and uze[0] in ("tunel", "most"):
        G = _grupe(_kand(uze[1], kes))
        nadjeno = []
        for g in G[:4]:
            k = "BA|objekat|%s|%s|%s|%.3f,%.3f" % (uze[0], uze[1], ref or kl or "", g[0], g[1])
            v = kesiraj(k, lambda g=g: (lambda L: (uze[0], L) if L else None)(
                me.izaberi_objekat(uze[0], uze[1], [e for e in ivice_fn(g) if _ivica_na_putu(e, ref, kl)])))
            if v:
                nadjeno.append(v)
        if len(nadjeno) != 1:   # isto ime na dva mesta i na oba most = ne znamo koji
            return None
        return nadjeno[0]["v"], nadjeno[0]["l"], uze[1], uze[0] + " " + uze[1]
    if uze and uze[0] == "mesto":
        G = _grupe(_kand(uze[1], kes))
        if deo:   # mesto na deonici: deo rute deonice kroz mesto
            p = par_deonice()
            if not p or not _jasan(p) or not G:
                return None
            sred, pola = [(p[0][0][0] + p[0][1][0]) / 2, (p[0][0][1] + p[0][1][1]) / 2], _km(*p[0][0], *p[0][1]) / 2
            G = [q for q in G if _km(*q, *sred) <= pola + 3]   # mesto mora lezati uz deonicu (isto ime drugde se ne gleda)
            if len(G) != 1:
                return None
            g = G[0]
            k = "BA|lokalitet|%s|%s|%s|%s|%s" % (ref or kl or "", deo[0], deo[1], uze[1], "%.3f,%.3f" % tuple(g))
            v = kesiraj(k, lambda: izaberi_lokalitet(ref, kl, p[0], g, ruta_fn))
            return (v["v"], v["l"], _nom(uze[1], kes), None) if v else None
        if not (ref or kl):
            return None   # mesto bez broja i klase puta: ne znamo koji put
        nadjeno = []
        for g in G[:4]:
            k = "BA|mesto|%s|%s|%.3f,%.3f" % (ref or kl, uze[1], g[0], g[1])
            fn = (lambda g=g: (lambda L: ("mesto", L) if L else None)(_ulancaj(me.izaberi_mesto_na_putu(ref, g, ivice_fn(g)) or []))) if ref else \
                 (lambda g=g: (lambda L: ("mesto", L) if L else None)(_ulancaj(izaberi_mesto_klasa(kl, g, ivice_fn(g)) or [])))
            v = kesiraj(k, fn)
            if v:
                nadjeno.append(v)
        if len(nadjeno) != 1:
            return None
        return nadjeno[0]["v"], nadjeno[0]["l"], _nom(uze[1], kes), None
    if uze and uze[0] == "pod":
        A, B = _grupe(_kand(uze[1], kes), kl), _grupe(_kand(uze[2], kes), kl)
        p = _parovi(A, B)
        glavni = par_deonice()
        if glavni and _jasan(glavni):   # "Turbe-Knezevo (Sesici-Smet)": deo mora lezati na glavnoj deonici
            sred = [(glavni[0][0][0] + glavni[0][1][0]) / 2, (glavni[0][0][1] + glavni[0][1][1]) / 2]
            pola = _km(*glavni[0][0], *glavni[0][1]) / 2
            p = [q for q in p if _km(*q[0], *sred) <= pola + 3 and _km(*q[1], *sred) <= pola + 3]
        if not p:
            return None
        k = "BA|deonica|%s|%s|%s|%s" % (ref or "", kl or "", uze[1], uze[2])
        v = kesiraj(k, lambda: izaberi_deonicu(ref, kl, p, ruta_fn))
        return (v["v"], v["l"], uze[1] + " - " + uze[2], None) if v else None
    if uze and uze[0] == "skretanje":
        p = par_deonice()
        X = _grupe(_kand(uze[1], kes))
        if not p or not _jasan(p) or len(X) != 1:
            return None
        Y = _grupe(_kand(uze[2], kes), kl)
        if not Y:
            return None
        ka_kraju = 1 if min(_km(*p[0][1], *y) for y in Y) < min(_km(*p[0][0], *y) for y in Y) else 0
        k = "BA|skretanje|%s|%s|%s|%s|%s|%s" % (ref or "", kl or "", deo[0], deo[1], uze[1], uze[2])
        v = kesiraj(k, lambda: izaberi_skretanje(ref, kl, p[0], X[0], ka_kraju, ruta_fn))
        return (v["v"], v["l"], deo[0] + " - " + deo[1] + ", od skretanja za " + uze[1].lstrip("~") + " prema " + uze[2].lstrip("~"), None) if v else None
    if uze and uze[0] == "ulica":
        G = _grupe(_kand(uze[2], kes)) if uze[2] else []
        if len(G) != 1:
            return None   # grad nije u tekstu ili ga ima vise: ne znamo cija je ulica
        od, do = (uze[3], uze[4]) if len(uze) > 4 else ((), None)
        k = "BA|ulica|%s|%s|%s|%s" % (uze[1], uze[2], ",".join(od), do or "")
        v = kesiraj(k, lambda: (lambda L: ("ulica", L) if L else None)(izaberi_ulicu(uze[1], ulica_fn(G[0], (uze[1],) + tuple(od)), od, do)))
        return (v["v"], v["l"], uze[2], "ulica " + uze[1]) if v else None
    if uze:
        return None
    p = par_deonice()
    if not p:
        return None
    k = "BA|deonica|%s|%s|%s|%s" % (ref or "", kl or "", deo[0], deo[1])
    v = kesiraj(k, lambda: izaberi_deonicu(ref, kl, p, ruta_fn))
    return (v["v"], v["l"], deo[0] + " - " + deo[1], None) if v else None


def _ivica_na_putu(e, ref, klasa):
    """Most/tunel: ivica mora nositi broj puta iz teksta; bez broja klasu iz odeljka (ako ivica ima ikakvu oznaku puta)."""
    if ref:
        k = re.sub(r"[\s-]", "", ref.upper())
        return any(re.sub(r"[\s-]", "", str(x).upper()) == k for x in e["imena"])
    if klasa:
        oznake = [str(x).strip().upper() for x in e["imena"] if re.match(r"^[MRAE]\s?-?\d", str(x).strip().upper()) or RS_OZNAKA.match(str(x).strip().upper())]
        return not oznake or any(_klasa_oznake(o, klasa) for o in oznake)
    return True


def fetch_bihamk():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")

    def strip_tags(s):
        s = re.sub(r"<!--.*?-->", " ", s, flags=re.S)
        s = re.sub(r"<[^>]+>", " ", s)
        return re.sub(r"\s+", " ", html.unescape(s)).strip()

    items = []
    # RSS description HTML: <div class="category"><h2>Sekcija</h2> + N x <div class="row"><h3>Naslov</h3><p>tekst</p>...
    for cat in re.split(r'<div class="category">', raw)[1:]:
        m = re.search(r"<h2>(.*?)</h2>", cat, re.S)
        region = strip_tags(m.group(1)) if m else "BiH"
        for row in re.split(r'<div class="row">', cat)[1:]:
            row = row.split("</div>")[0]
            t = re.search(r"<h3>(.*?)</h3>", row, re.S)
            title = strip_tags(t.group(1)) if t else ""
            detail = strip_tags(row[t.end():]) if t else strip_tags(row)
            if not (title or detail):
                continue
            items.append({"type": vrsta(title, detail, region), "title": title, "detail": detail, "region": region})
    kes = globals().get("MESTA_KES")   # kolektor ubacuje kes imena (kao za Srbiju i Crnu Goru); bez njega nema mreznih upita za lokaciju
    if isinstance(kes, dict):
        try:
            lociraj(items, kes)
        except Exception as e:   # bez linija, ali sa svim zapisima (kao do 3.12.)
            print("BA lokacija pala:", str(e)[:120])
    return items


# ---- SAMOPROVERA (bez mreze; CI: python3 tools/road_adapters/ba.py --samoprovera) ----
# Tekstovi su pravi zapisi BIHAMK-a od 2. i 3.12.2026, cvorovi mesta su pravi odgovori Overpass-a od 3.12. (podskup), a ruter je lazan
# (oblici kao pravi Valhalla odgovori). Svaka provera je oborena namernim kvarom pre komita (docs/GRANA-robot-ba.md).
_SP_TEKST = [   # (naslov, tekst, odeljak, ocekivana vrsta, ocekivano: deonica ili uze)
    ("Brod na Drini-GP Hum/Šćepan Polje", "Zbog brojnih odrona i opasnosti od klizišta na magistralnom putu Brod na Drini-GP Hum/Šćepan Polje putnička vozila saobraćaju otežano, dok teretna ne mogu proći.", "Magistralne ceste", "radovi", ["Brod na Drini", "Hum"]),
    ("Jablanica-Blidinje", "Dozvoljen je saobraćaj za vozila do 3,5 tone, dok je za vozila preko 3,5 t saobraćaj i dalje obustavljen.", "Magistralne ceste", "zabrana", ["Jablanica", "Blidinje"]),
    ("Izmjena režima saobraćaja u Bužimu", "Na magistralnoj cesti M-4.3 u Bužimu, zbog urušavanja potpornog zida i pješačke staze na dionici između Doma zdravlja i Osnovne škole u Bužimu ( dužini od 35 metara) putnička vozila saobraćaju naizmjenično, jednom trakom, dok je saobaćaj obustavljen za teretna vozila.", "Magistralne ceste", "radovi", ("mesto", "~Bužimu")),
    ("Srbljani-Bosanska Krupa", "Na magistralnoj cesti Srbljani-Bosanska Krupa, zabranjen je saobraćaj za vozila čija ukupna masa prelazi 20 tona. Na istoj dionici, na lokaciji mosta preko rijeke Une (u blizini lokaliteta Crno Jezero) vozila saobraćaju naizmjenično, jednom trakom, uz postavljene semafore.", "Magistralne ceste", "radovi", ("neodredjeno",)),
    ("Rudo-Granični prelaz Uvac", "Zbog oštećenja mosta, zabranjen je saobraćaj za teretna vozila i autobuse, dok je za putnička vozila brzina kretanja na mostu ograničena na 20 km/h.", "Regionalne ceste", "radovi", ("neodredjeno",)),
    ("Obustava saobraćaja u ulici Zvonka Cerića (Tuzla)", "Zbog sanacionih radova obustavljen je saobraćaj u ulici Zvonka Cerića, od raskrsnice sa ulicama Nikole Tesle i Husinskih rudara do kružnog toka Husino.", "Gradske ceste", "zatvaranje", ("ulica", "Zvonka Cerića", "Tuzla", ("Nikole Tesle", "Husinskih rudara"), "Husino")),
    ("Dobro Polje-Miljevina", "09.11.2026. godine - Kako smo upravo obaviješteni iz Policijske stanice Foča, počelo je saobraćanje vozila do 30 tona na magistralnoj cesti Dobro Polje-Miljevina.", "Magistralne ceste", "info", ["Dobro Polje", "Miljevina"]),
    ("Sarajevo zapad-Lepenica", "Zbog izvođenja neophodnih radova na A-1 Sarajevo zapad-Lepenica, saobraćaj je preusmjeren u preticajnu traku.", "Autoceste", "radovi", ["Sarajevo zapad", "Lepenica"]),
    ("Zenica jug-Zenica sjever", "Zbog sanacije potpornog zida na ulazu u tunel Klopče, saobraća se usporeno, a radovi se izvode u desnoj traci.", "Autoceste", "radovi", ("tunel", "Klopče")),
    ("Podromanija-Sumbulovac (prevoj Romanija)", "Zbog radova na izgradnji dodatne trake za spora vozila na magistralnom putu Podromanija-Sumbulovac, prevoj Romanija (uspon iz pravca Podromanije) dolazit će do povremenih obustava saobraćaja.", "Magistralne ceste", "radovi", ["Podromanija", "Sumbulovac"]),
    ("Mostar-Čitluk-brdo Hum", "U toku su sanacioni radovi, zbog čega se svakog dana (osim nedjelje), saobraća usporeno, naizmjeničnim propuštanjem vozila.", "Magistralne ceste", "radovi", ("neodredjeno",)),
    ("Brčko-Bijeljina", "Zbog radova na proširenju mosta, izmijenjen je režim saobraćaja na ulazu u Bijeljinu. Vozila ukupne mase do 3,5 tone usmjeravaju se preko privremene obilaznice koja se nalazi u neposrednoj blizini gradilišta, dok se vozila preko 3,5 tone ukupne mase usmjeravaju kroz naselje Velika Obarska.", "Magistralne ceste", "radovi", ("neodredjeno",)),
    ("Jablanica-Kosne Luke", "Na magistralnoj cesti Jablanica-Blidinje, na dionici Jablanica-Kosne Luke, zbog radova svakog dana (osim nedjelje) od 7 do 17 sati saobraća se usporeno, naizmjeničnim propuštanjem vozila.", "Magistralne ceste", "radovi", ["Jablanica", "Kosne Luke"]),
    ("M-17 Ilidža", "Zbog radova na izgradnji dva kružna toka (spoj magistralnog puta M-17 sa ulicom Samira Ćatovića Kobre i spoj magistralnog puta M-17 sa ulicom Željeznička-Emira Bogunića Čarlija), saobraćaj je preusmjeren na alternativne pravce. Molimo vozače za oprez i poštivanje privremene signalizacije.", "Magistralne ceste", "radovi", ("neodredjeno",)),
    ("Cazin–Srbljani", "Zbog izvođenja radova na magistralnoj cesti M-4.2, u mjestu Gnjilavac, saobraća se uspredno, svakog dana, osim nedjelje, u vremenu od 07 do 17 sati.", "Magistralne ceste", "radovi", ("mesto", "Gnjilavac")),
    ("Bihać -Ripač", "Na lokalitetu Orljani, u toku su radovi, zbog čega se radnim danima saobraća usporedno, jednom trakom.", "Magistralne ceste", "radovi", ("mesto", "Orljani")),
    ("Tasovčići-Stolac", "Na dionici Jančica-Bobanovo zbog sanacionih radova, svakog radnog dana u vremenu od 07 do 16 sati, saobraća se usporeno-jednom trakom.", "Magistralne ceste", "radovi", ("pod", "Jančica", "Bobanovo")),
    ("Turbe-Skender Vakuf/Kneževo (Šešići-Smet)", "U toku su sanacioni radovi, zbog čega se svakim danom (osim nedjelje) u vremenu od 7 do 17 sati saobraća usporeno, jednom trakom.", "Regionalne ceste", "radovi", ("pod", "Šešići", "Smet")),
    ("Visoko-Kiseljak", "Na regionalnoj cesti R-443 Visoko-Kiseljak (dionica od skretanja za Tušnjiće prema Kiseljaku) zbog sanacionih radova od 10 do 15:30 sati saobraća se usporeno, jednom trakom (osim nedjelje).", "Regionalne ceste", "radovi", ("skretanje", "~Tušnjiće", "~Kiseljaku")),
    ("Izmjena režima saobraćaja u Busovači", "Zbog izgradnje kružne raskrsnice, svakog radnog dana od 07 do 17 sati, saobraća se naizmjenično, jednom trakom.", "Magistralne ceste", "radovi", ("mesto", "~Busovači")),
    ("Izmjena režima saobraćaja u Kantonu Sarajevo", "Zbog izvođenja sanacionih radova usporeno se saobraća u ulicama: Jošanička, Hiseta, Patriotske lige (u blizini stadiona A.F.Hase), Dobrinjska, Marka Marulića.", "Gradske ceste", "radovi", ("neodredjeno",)),
    ("Izgradnja XII transverzale u Sarajevu", "U toku je izgradnja XII transverzale na spoju od Stupske petlje do aerodroma u Sarajevu, zbog čega se saobraćaj preusmjerava sa postojeće magistralne ceste na novoizgrađeni dio XII transverzale, bez totalne obustave saobraćaja.", "Gradske ceste", "radovi", ("neodredjeno",)),
    ("Most Ostrožac", "na regionalnoj cesti R-437 na mostu Ostrožac, zbog radova od 08 do 16 sati svakog radnog dana, povremeno se obustavlja saobraćaj (jedan sat obustava, jedan sat propuštanje vozila).", "Regionalne ceste", "radovi", ("most", "Ostrožac")),
    ("GP Karakaj", "Zadržavanja putničkih vozila nisu duža od 30 minuta.", "Granični prijelazi", "granicni_prelaz", None),
]
# pravi cvorovi Overpass-a 3.12.2026 (podskup): isto ime na vise mesta, staro/alternativno ime
_SP_OVERPASS = {"elements": [
    {"lat": 43.4865751, "lon": 18.7469375, "tags": {"alt_name": "Brod na Drini", "name": "Brod", "name:sr-Latn": "Brod", "place": "village"}},
    {"lat": 45.1464044, "lon": 17.9991557, "tags": {"name": "Brod", "old_name": "Bosanski Brod;Srpski Brod", "place": "town"}},
    {"lat": 43.3042666, "lon": 17.7987845, "tags": {"name": "Brod", "place": "quarter"}},
    {"lat": 42.7284887, "lon": 18.1946559, "tags": {"name": "Hum", "place": "village"}},
    {"lat": 44.0371336, "lon": 17.5664971, "tags": {"name": "Hum", "place": "hamlet"}},
    {"lat": 43.3554521, "lon": 18.8393103, "tags": {"name": "Hum", "place": "village"}},
    {"lat": 43.659482, "lon": 18.0152211, "tags": {"name": "Hum", "place": "locality"}},
    {"lat": 44.4899319, "lon": 17.3800905, "tags": {"name": "Кнежево", "name:sr-Latn": "Kneževo", "old_name": "Skender Vakuf", "place": "town"}},
    {"lat": 43.3435855, "lon": 17.8076584, "tags": {"name": "Mostar", "place": "city"}},
    {"lat": 43.2267192, "lon": 17.6963313, "tags": {"name": "Čitluk", "place": "town"}},
    {"lat": 43.2902025, "lon": 18.0958909, "tags": {"name": "Čitluk", "place": "hamlet"}},
    {"lat": 44.9414268, "lon": 18.6774141, "tags": {"name": "Lončari", "place": "village"}},
    {"lat": 44.6917674, "lon": 17.9153917, "tags": {"name": "Lončari", "place": "village"}},
    {"lat": 44.1439157, "lon": 17.8759981, "tags": {"name": "Lončari", "place": "village"}},
    {"lat": 44.9064243, "lon": 18.6119121, "tags": {"name": "Pelagićevo", "place": "village"}},
    {"lat": 43.8703995, "lon": 18.1448463, "tags": {"name": "Lepenica", "place": "village"}},
    {"lat": 43.8644184, "lon": 18.1469419, "tags": {"highway": "motorway_junction", "name": "Lepenica"}},
    {"lat": 43.8311428, "lon": 18.978044, "tags": {"name": "Lepenica", "place": "village"}},
    {"lat": 43.862228, "lon": 18.2444298, "tags": {"highway": "motorway_junction", "name": "Sarajevo zapad"}},
    {"lat": 44.908837, "lon": 15.9322736, "tags": {"name": "Ostrožac", "place": "village"}},
    {"lat": 43.6850325, "lon": 17.82552, "tags": {"name": "Ostrožac", "place": "village"}},
    {"lat": 43.5109627, "lon": 18.6421846, "tags": {"name": "Miljevina", "place": "village"}},
    {"lat": 44.80224, "lon": 15.90891, "tags": {"name": "Orljani", "place": "hamlet"}},
    {"lat": 44.81466, "lon": 15.86896, "tags": {"name": "Bihać", "place": "city"}},
    {"lat": 44.76535, "lon": 15.95411, "tags": {"name": "Ripač", "place": "village"}},
    {"lat": 44.54902, "lon": 16.5792, "tags": {"name": "Bravsko", "place": "hamlet"}},
    {"lat": 44.53334, "lon": 16.7762, "tags": {"name": "Ključ", "place": "town"}},
    {"lat": 43.13571, "lon": 17.82763, "tags": {"name": "Bobanovo selo", "place": "hamlet"}},
]}


def samoprovera():
    me = _me()
    provere = []
    # 1) vrsta i najuzi podatak iz pravog teksta
    for nas, tek, odj, vr, ocek in _SP_TEKST:
        v = vrsta(nas, tek, odj)
        x = izdvoj(nas, tek, odj)
        dobro = v == vr and (ocek is None or (x["deonica"] == ocek and x["uze"] is None if isinstance(ocek, list) else x["uze"] == ocek))
        provere.append(("vrsta/mesto: " + nas[:40] + " -> " + vr + " " + str(ocek)[:40], dobro))
    # 2) imena iz Overpass-a: alternativno/staro ime, cirilica sa sr-Latn, padez
    imena = ["Brod na Drini", "Hum", "Skender Vakuf", "Kneževo", "Mostar", "Čitluk", "Lončari", "Pelagićevo", "Lepenica", "Sarajevo zapad", "Ostrožac",
             "Miljevina", "Bihać", "Ripač", "Orljani", "Gornje Bravsko", "Ključ", "Jančica", "Bobanovo"]
    kes = {}
    for i in imena:
        for v in _varijante(i):
            kes.setdefault("BA|" + v, [])
    for k, v in _overpass_razvrstaj(_SP_OVERPASS, [k[3:] for k in kes]).items():
        kes["BA|" + k] = v
    provere.append(("'Brod na Drini' je samo Brod kod Foce (alt_name), ne Brod na Savi ni kvart u Mostaru", [k[:2] for k in _kand("Brod na Drini", kes)] == [[43.48658, 18.74694]]))
    provere.append(("'Skender Vakuf' = Knezevo (staro ime)", [k[:2] for k in _kand("Skender Vakuf", kes)] == [[44.48993, 17.38009]]))
    provere.append(("cirilicno ime u OSM-u nalazi se po name:sr-Latn ('Kneževo')", [k[:2] for k in _kand("Kneževo", kes)] == [[44.48993, 17.38009]]))
    provere.append(("'Gornje Bravsko' nije 'Bravsko' (ime se ne skracuje), 'Jancica' nije nadjena", not _kand("Gornje Bravsko", kes) and not _kand("Jančica", kes)))
    provere.append(("padez: 'Buzimu' -> Buzim, 'Busovaci' -> Busovaca, 'Tusnjice' -> Tusnjici, 'Dubrave Donje' -> 'Donje Dubrave'",
                    "Bužim" in _varijante("~Bužimu") and "Busovača" in _varijante("~Busovači") and "Tušnjići" in _varijante("~Tušnjiće") and "Donje Dubrave" in _varijante("Dubrave Donje")
                    and _varijante("Brod na Drini") == ["Brod na Drini"]))   # ime iz naslova je nominativ: bez "Brod na Drina"
    p = _parovi(_grupe(_kand("Brod na Drini", kes), "M"), _grupe(_kand("Hum", kes), "M"))
    provere.append(("Brod na Drini - Hum: jasan par (Hum kod Foce, 16 km; sledeci Hum 62 km)", _jasan(p) and _km(*p[0][1], 43.35545, 18.83931) < 0.01))
    p = _parovi(_grupe(_kand("Mostar", kes), "M"), _grupe(_kand("Čitluk", kes), "M"))
    provere.append(("Mostar - Citluk: grad Citluk 16 km, zaseok Citluk 24 km = nije jasno", len(p) == 2 and not _jasan(p)))
    p = _parovi(_grupe(_kand("Lončari", kes), "M"), _grupe(_kand("Pelagićevo", kes), "M"))
    provere.append(("Loncari - Pelagicevo: od tri sela Loncari samo ono kod Pelagiceva", _jasan(p) and _km(*p[0][0], 44.94143, 18.67741) < 0.01))
    g = _grupe(_kand("Lepenica", kes), "A")
    provere.append(("Lepenica na autoputu: selo i izlaz su jedno mesto, predstavnik je izlaz", len(g) == 2 and [43.86442, 18.14694] in g))

    # 3) izbor linije nad laznim ruterom
    def prava(a, b, n=60):
        return [[a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n] for i in range(n + 1)]
    T, N = [44.2411, 17.5767], [44.1975, 17.7077]   # Turbe - Nevic Polje (11,5 km)
    man = lambda *d: [{"street_names": s, "begin_shape_index": a, "end_shape_index": b} for a, b, s in d]
    zvao = []

    def ruter(a, b):
        zvao.append((a, b))
        return prava(a, b), man((0, 3, ["Bosanska"]), (3, 20, ["M-5", "E 661"]), (20, 40, ["M-5"]), (40, 57, ["Travnička", "M-5"]), (57, 60, []))
    r = izaberi_deonicu(None, "M", [(T, N)], ruter)
    provere.append(("deonica bez broja: deo sa klasom M, susedni komadi spojeni u jednu liniju", r is not None and r[0] == "klasa" and len(r[1]) == 1))
    provere.append(("deonica: krajevi (centar mesta) odseceni", r is not None and _km(*r[1][0][0], *T) >= 0.7 and _km(*r[1][0][-1], *N) >= 0.7))
    r = izaberi_deonicu(None, "M", [(T, N)], lambda a, b: (prava(a, b), man((0, 2, ["M-5"]), (2, 4, []), (4, 58, ["Crnogorska", "R-II 5511"]), (58, 60, []))))
    provere.append(("Republika Srpska: 'R-II 5511' je drzavni put i za BIHAMK-ov 'magistralni' (Brod na Drini - Hum); manevar u odsecenom kraju ne obara",
                    r is not None and r[0] == "klasa" and len(r[1]) == 1))
    r = izaberi_deonicu(None, "M", [(T, N)], lambda a, b: (prava(a, b), man((0, 60, ["E 761", "Romanijska"]))))
    provere.append(("evropska oznaka (E 761) nije broj drzavnog puta", r is None))
    r = izaberi_deonicu(None, "R", [(T, N)], lambda a, b: (prava(a, b), man((0, 60, ["M-17"]))))
    provere.append(("ruter vozi magistralom, a zapis je o regionalnoj (Zenica - Lasva): bez linije", r is None))
    r = izaberi_deonicu(None, "M", [(T, N)], lambda a, b: (prava(a, b)[:31] + prava([44.30, 17.66], b, 30), man((0, 60, ["M-5"]))))
    provere.append(("zaobilazna ruta (vise od 1,5 x vazdusno + 2 km) nije taj put", r is None))
    del zvao[:]
    r = izaberi_deonicu(None, "M", [(T, N), (T, [44.25, 17.75])], ruter)
    provere.append(("dva slicna para bez broja puta: ne pogadjaj (ni ruter se ne pita)", r is None and not zvao))
    r = izaberi_deonicu("M-5", "M", [(T, N)], lambda a, b: (prava(a, b), man((0, 29, ["Bosanska"]), (29, 31, ["M-5"]), (31, 60, []))))
    provere.append(("kratak komad sa brojem puta (put koji deonicu preseca) se ne salje", r is None))
    PR, SA, SA2 = [44.6016, 18.9301], [44.4917, 19.0027], [44.53, 19.10]

    def ruter2(a, b):
        return (prava(a, b), man((0, 60, ["R-456"]))) if b == SA else (prava(a, b), man((0, 60, ["M-18"])))
    r = izaberi_deonicu("R-456", "R", [(PR, SA2), (PR, SA)], ruter2)
    provere.append(("broj puta iz teksta (R-456): blizi par cija ruta ga ne nosi se preskace", r is not None and r[0] == "ref" and bool(r[1]) and _km(*r[1][0][-1], *SA) < 1.5))
    SZ, LK, LR = [43.86223, 18.24443], [43.86442, 18.14694], [43.83114, 18.97804]   # A-1 Sarajevo zapad - Lepenica (Kiseljak) i Lepenica kod Rogatice

    def ruter3(a, b):   # pravi odgovori 3.12.: do Lepenice (Kiseljak) 9,2 km A1 na zapad; do Lepenice kod Rogatice 8,5 km A1 na istok, pa dalje
        if b == LK:
            return prava(a, b, 60), man((0, 4, []), (4, 60, ["A1", "E 73"]))
        C = prava(a, [43.9074, 18.3238], 30) + prava([43.9074, 18.3238], b, 90)[1:]
        return C, man((0, 1, []), (1, 30, ["A1", "E 73"]), (30, 120, ["M-I 114"]))
    r = izaberi_deonicu("A-1", "A", [(SZ, LK), (SZ, LR)], ruter3)
    provere.append(("A-1 Sarajevo zapad - Lepenica: najblizi par koji nosi A1, ne Lepenica kod Rogatice ciji put ide autoputem na drugu stranu",
                    r is not None and r[1][0][-1][1] < 18.24 and all(q[1] < 18.25 for L in r[1] for q in L)))
    BI, RI = [44.8147, 15.8690], [44.7654, 15.9541]
    OR = [prava(BI, RI, 120)[40][0] + 0.003, prava(BI, RI, 120)[40][1]]   # mesto ~330 m od puta, na trecini deonice
    r = izaberi_lokalitet(None, "M", (BI, RI), OR, lambda a, b: (prava(a, b, 120), man((0, 120, ["M-14"]))))
    provere.append(("'na lokalitetu Orljani': samo deo do 0,6 km od mesta, ne cela deonica",
                    r is not None and all(_km(*q, *OR) <= LOK_KM + 0.01 for q in r[1][0]) and 0.5 < _duzina(r[1][0]) < 1.3))
    r = izaberi_lokalitet(None, "M", (BI, RI), [44.79, 15.85], lambda a, b: (prava(a, b, 120), man((0, 120, ["M-14"]))))
    provere.append(("mesto 2 km od puta deonice: bez linije", r is None))
    VI, KI, TU = [43.9895, 18.1816], [43.9432, 18.0775], [43.9597, 18.1147]
    r = izaberi_skretanje("R-443", "R", (VI, KI), TU, 1, lambda a, b: (prava(a, b, 100), man((0, 100, ["R-443"]))))
    k0 = min(range(101), key=lambda i: _km(*prava(VI, KI, 100)[i], *TU))
    provere.append(("'od skretanja za Tusnjice prema Kiseljaku': od tacke kod Tusnjica do Kiseljaka, bez dela prema Visokom",
                    r is not None and _km(*r[1][0][0], *prava(VI, KI, 100)[k0]) < 0.05 and _km(*r[1][0][-1], *KI) >= 0.7))
    iv = lambda way, most, tunel, klasa, imena, L: {"way": way, "most": most, "tunel": tunel, "klasa": klasa, "imena": imena, "linija": L}
    BU = [44.09848, 17.87913]
    dva = [iv(1, False, False, "trunk", ["M-5"], [[44.0990, 17.8780], [44.1000, 17.8800]]), iv(2, False, False, "primary", ["M-16"], [[44.0980, 17.8790], [44.0970, 17.8800]])]
    provere.append(("mesto bez broja, dva magistralna puta kroz mesto: ne znamo koji", izaberi_mesto_klasa("M", BU, dva) is None))
    r = izaberi_mesto_klasa("M", BU, dva[:1] + [iv(3, False, False, "tertiary", [], [[44.0985, 17.8791], [44.0990, 17.8795]])])
    provere.append(("mesto bez broja, jedan magistralni put: njegove ivice", r is not None and len(r) == 1 and r[0][0] == [44.0990, 17.8780]))
    KL = [44.19614, 17.95387]
    cevi = [iv(10, False, True, "motorway", ["A1", "Tunel Klopče"], [[44.2040, 17.9440], [44.2061, 17.9418]]),
            iv(11, False, True, "motorway", ["A1", "Tunel Klopče"], [[44.20405, 17.94415], [44.20615, 17.94195]]),
            iv(12, False, True, "secondary", ["M-17", "Tunel Klopče"], [[44.19, 17.96], [44.191, 17.961]])]   # stari put kroz isto ime
    r = me.izaberi_objekat("tunel", "Klopče", [e for e in cevi if _ivica_na_putu(e, None, "A")])
    provere.append(("tunel Klopce: dve cevi autoputa su jedan objekat; tunel na M-17 nije autoput", r is not None and len(r) == 2))
    ZJ, ZS = [44.17307, 17.97219], [44.24436, 17.90231]
    atr = lambda C: [{"most": False, "tunel": True, "imena": ["A1", "Tunel Klopče"], "a": 20, "b": 24}, {"most": False, "tunel": True, "imena": ["A1", "Tunel Ričice"], "a": 40, "b": 46},
                     {"most": True, "tunel": False, "imena": ["A1", "Vijadukt Klopačke Stijene"], "a": 26, "b": 28}]
    r = izaberi_objekat_na_deonici("tunel", "Klopče", (ZJ, ZS), lambda a, b: (prava(a, b), []), atr)
    provere.append(("tunel Klopce na ruti deonice: samo ivice sa tim imenom, oba smera", r is not None and len(r) == 2 and len(r[0]) == 5 and _km(*r[0][0], *prava(ZJ, ZS)[20]) < 0.01))
    r = izaberi_objekat_na_deonici("tunel", "Klopče", (ZJ, ZS), lambda a, b: (prava(a, b), []), lambda C: atr(C) + [{"most": False, "tunel": True, "imena": ["Tunel Klopče"], "a": 50, "b": 52}])
    provere.append(("isto ime tunela dva puta na ruti: ne znamo koji", r is None))
    r = izaberi_objekat_na_deonici("most", "Klopče", (ZJ, ZS), lambda a, b: (prava(a, b), []), atr)
    provere.append(("most koji se ne zove po mestu iz teksta nije taj objekat", r is None))
    iv1 = [[[45.0600, 16.0300], [45.0603, 16.0302]], [[45.0606, 16.0304], [45.0603, 16.0302]], [[45.0606, 16.0304], [45.0620, 16.0310]], [[45.0700, 16.0400], [45.0701, 16.0401]]]
    r = _ulancaj(iv1)
    provere.append(("ivice puta kroz mesto: susedne (i obrnute) spojene u jedan lanac, usamljena kratka ivica izbacena",
                    len(r) == 1 and r[0][0] == [45.0600, 16.0300] and r[0][-1] == [45.0620, 16.0310] and len(r[0]) == 4))
    # ulica (Overpass): cvorovi 1-7 duz ulice (istok), Nikole Tesle preseca u cvoru 3, kruzni tok u cvoru 6
    def put(i, ime, cvorovi, xy, **tag):
        return {"type": "way", "id": i, "nodes": cvorovi, "geometry": [{"lat": a, "lon": b} for a, b in xy], "tags": dict(highway=tag.pop("hw", "secondary"), name=ime, **tag)}
    X = lambda k: (44.53, 18.60 + 0.004 * k)   # ~320 m izmedju cvorova
    zc = [put(1, "Zvonka Cerića", [1, 2, 3], [X(1), X(2), X(3)]), put(2, "Zvonka Cerića", [3, 4, 5], [X(3), X(4), X(5)]), put(3, "Zvonka Cerića", [5, 6, 7], [X(5), X(6), X(7)])]
    nt = put(4, "Nikole Tesle", [30, 3, 31], [(44.527, X(3)[1]), X(3), (44.533, X(3)[1])], hw="tertiary")
    kt = put(5, "", [6, 60, 61, 6], [X(6), (44.5305, X(6)[1] + 0.0005), (44.5295, X(6)[1] + 0.0005), X(6)], junction="roundabout")
    r = izaberi_ulicu("Zvonka Cerića", {"elements": zc + [nt, kt]}, ("Nikole Tesle", "Husinskih rudara"), "Husino")
    provere.append(("ulica od raskrsnice do kruznog toka: samo cvorovi 3-6", r is not None and len(r) == 1 and r[0][0] == list(X(3)) and r[0][-1] == list(X(6)) and len(r[0]) == 4))
    r = izaberi_ulicu("Zvonka Cerića", {"elements": zc + [nt]}, ("Nikole Tesle",), "Husino")
    provere.append(("ulica: kruzni tok iz teksta nije nadjen = bez linije (ne cela ulica)", r is None))
    kt2 = put(6, "", [70, 71, 72, 70], [(X(1)[0] - 0.00025, X(1)[1]), (X(1)[0] - 0.0006, X(1)[1] + 0.0004), (X(1)[0] - 0.0006, X(1)[1] - 0.0004), (X(1)[0] - 0.00025, X(1)[1])], junction="roundabout")
    r = izaberi_ulicu("Zvonka Cerića", {"elements": zc + [nt, kt2]}, ("Nikole Tesle", "Husinskih rudara"), "Husino")
    provere.append(("ulica: kruzni tok 28 m od kraja ulice (Tuzla, bez zajednickog cvora) je kraj dela: cvorovi 3-1",
                    r is not None and r[0][0] == list(X(3)) and r[0][-1] == list(X(1))))
    kt3 = put(7, "", [80, 81, 82, 80], [(X(1)[0] - 0.0009, X(1)[1]), (X(1)[0] - 0.0013, X(1)[1] + 0.0004), (X(1)[0] - 0.0013, X(1)[1] - 0.0004), (X(1)[0] - 0.0009, X(1)[1])], junction="roundabout")
    provere.append(("ulica: kruzni tok 100 m od ulice nije njen", izaberi_ulicu("Zvonka Cerića", {"elements": zc + [nt, kt3]}, ("Nikole Tesle",), "Husino") is None))
    r = izaberi_ulicu("Ulica Zvonka Cerića", {"elements": zc + [put(9, "Ulica Zvonka Cerića", [90, 91], [(44.60, 18.70), (44.605, 18.70)])]})
    provere.append(("dve ulice istog imena u gradu: ne znamo koja", r is None))
    r = izaberi_ulicu("Zvonka Cerića", {"elements": zc + [nt, kt]})
    provere.append(("cela ulica: jedna linija (raskrsnica sa drugom ulicom je ne cepa)", r is not None and len(r) == 1 and len(r[0]) == 7))
    # tudji put uz liniju: Zvonka Cerica (ulica) i M-4 25 m pored na sredini; drugi kolovoz istog imena 15 m pored nije tudji
    ZL = prava([44.5150, 18.6115], [44.5246, 18.6242], 40)
    pomeri = lambda L, m: [[q[0] + m / 110570.0, q[1]] for q in L]

    def lok(t, tudji_od=0.35, tudji_do=0.75, ime="M-4"):
        out = []
        for p in t:
            E = [{"klasa": "secondary", "imena": ["Zvonka Cerića"], "linija": ZL}, {"klasa": "secondary", "imena": ["Zvonka Cerića"], "linija": pomeri(ZL, 15)}]
            f = _km(*ZL[0], *p) / _km(*ZL[0], *ZL[-1])
            if tudji_od <= f <= tudji_do:
                E.append({"klasa": "primary", "imena": [ime, "Obala Zmaja od Bosne"], "linija": pomeri(ZL, 25)})
            if f >= 0.97:   # na kraju ulice M-4 je uz nju (raskrsnica): to ne sme da je ucini "svojom"
                E.append({"klasa": "primary", "imena": [ime, "Obala Zmaja od Bosne"], "linija": pomeri(ZL, 4)})
            out.append(E)
        return out
    r = bez_tudjeg_puta([ZL], lok)
    sred = prava([44.5150, 18.6115], [44.5246, 18.6242], 40)[20]
    uk = _km(*ZL[0], *ZL[-1])
    van = lambda q: (lambda x: x < 0.35 * uk - 0.04 or x > 0.75 * uk + 0.04)(_km(*ZL[0], *q))   # bar 40 m (jedan uzorak) od dela uz M-4
    provere.append(("ulica uz magistralu (Tuzla): deo uz M-4 isecen sa po uzorkom sa strane, krajevi ostaju; drugi kolovoz istog imena nije tudji",
                    len(r) == 2 and all(van(q) for L in r for q in L) and _duzina(r[0]) > 0.3))
    provere.append(("bez tudjeg puta linija ostaje cela", bez_tudjeg_puta([ZL], lambda t: lok(t, 2, 2)) == [ZL]))
    provere.append(("kratka ulica (90 m) uz liniju od 1,8 km: planer je ne bi racunao, linija ostaje cela", bez_tudjeg_puta([ZL], lambda t: lok(t, 0.47, 0.52, "")) == [ZL]))
    provere.append(("tudji put duz cele linije: nista ne ostaje", bez_tudjeg_puta([ZL], lambda t: lok(t, -1, 2)) == []))
    # Overpass koji ne zavrsi u roku (200 + remark) ne sme da upise "nema" za sva imena; isto za ulicu
    me_stari = me._http_json
    try:
        me._http_json = lambda url, telo=None, rok=30: {"elements": [], "remark": "runtime error: Query timed out in \"query\" at line 1 after 91 seconds."}
        k3 = {}
        _mesta(["Brod na Drini", "Hum"], k3)
        k4 = {}
        v4 = me._linija_kes(k4, "BA|ulica|x", lambda: (lambda L: ("ulica", L) if L else None)(izaberi_ulicu("Jablanska", _overpass_ulice([44.81, 15.87], ("Jablanska",)))))
        provere.append(("Overpass 'Query timed out' (HTTP 200): ni imena ni ulica ne idu u kes, sledeci krug proba ponovo", k3 == {} and k4 == {} and v4 is None))
    except Exception as e:
        provere.append(("Overpass 'Query timed out' se ne kesira (" + str(e)[:60] + ")", False))
    finally:
        me._http_json = me_stari
    # rok: posle LOK_ROK_S nema novih mreznih upita; sto je u kesu i dalje stize
    zvan = []
    def mrezno(*a, **k):
        zvan.append(1)
        raise RuntimeError("mreza")
    it0 = {"type": "radovi", "title": _SP_TEKST[0][0], "detail": _SP_TEKST[0][1], "region": "Magistralne ceste"}
    it1 = {"type": "radovi", "title": "Grude-Privalj", "detail": "Na magistralnoj cesti Grude-Privalj, zbog radova na izgradnji pješačke staze svaki dan osim nedjelje od 05 do 16 sati saobraća se naizmjenično, jednom trakom.", "region": "Magistralne ceste"}
    k5 = dict(kes)
    k5["BA|deonica||M|Grude|Privalj"] = {"v": "klasa", "l": [[[17.42, 43.368], [17.51, 43.373]]]}
    k5["BA|Grude"], k5["BA|Privalj"] = [[43.37233, 17.41418, "town"]], [[43.37892, 17.51395, "village"]]
    n5 = lociraj([it0, it1], k5, mreza=True, ruta_fn=mrezno, ivice_fn=mrezno, ulica_fn=mrezno, atributi_fn=mrezno, locate_fn=mrezno, rok_s=0)
    provere.append(("rok potrosen: nijedan mrezni upit, zapis bez kesa ostaje bez linije, zapis iz kesa dobija liniju",
                    not zvan and n5 == 1 and "linija" not in it0 and it1.get("linija") == [[[17.42, 43.368], [17.51, 43.373]]]))
    # lociraj sece tudji put pre upisa: Grude - Privalj sa lokalnim putem 25 m pored cele deonice = bez linije; bez njega = linija
    G0, P0 = [43.37233, 17.41418], [43.37892, 17.51395]
    k6 = dict(kes)
    k6["BA|Grude"], k6["BA|Privalj"] = [[G0[0], G0[1], "town"]], [[P0[0], P0[1], "village"]]
    lok6 = lambda tudji: (lambda t: [[{"klasa": "secondary", "imena": ["M-6"], "linija": prava(G0, P0)}]
                                     + ([{"klasa": "residential", "imena": [], "linija": [[q[0] + 25 / 110570.0, q[1]] for q in prava(G0, P0)]}] if tudji else []) for _ in t])
    it6, it7 = dict(it1), dict(it1)
    it6.pop("linija", None)
    it7.pop("linija", None)
    n6 = lociraj([it6], k6, mreza=False, ruta_fn=lambda a, b: (prava(a, b), man((0, 60, ["M-6"]))), locate_fn=lok6(True))
    n7 = lociraj([it7], k6, mreza=False, ruta_fn=lambda a, b: (prava(a, b), man((0, 60, ["M-6"]))), locate_fn=lok6(False))
    provere.append(("lociraj: lokalni put 25 m uz celu deonicu = bez linije (planer bi i njega vezao); bez tog puta linija ima",
                    n6 == 0 and "linija" not in it6 and n7 == 1 and bool(it7.get("linija"))))
    # 4) put kroz kolektor: adapter ucitan kao u run_adapter (bez __file__), linija iz kesa, norm je propusta
    try:
        import importlib.util
        put = os.path.join(os.path.dirname(os.path.abspath(globals().get("__file__") or samoprovera.__code__.co_filename)), "..", "collect_road_status.py")
        spec = importlib.util.spec_from_file_location("crs_proba_ba", put)
        crs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(crs)
        ba_put = os.path.join(os.path.dirname(put), "road_adapters", "ba.py")
        ns = {"__name__": "adapter"}
        exec(compile(open(ba_put, encoding="utf-8").read(), ba_put, "exec"), ns)
        L = [[18.80, 43.40], [18.79, 43.39], [18.78, 43.38]]
        kes2 = dict(kes)
        kes2["BA|deonica||M|Brod na Drini|Hum"] = {"v": "klasa", "l": [L]}
        kes2["BA|Jablanica"], kes2["BA|Blidinje"] = [[43.66175, 17.76185, "town"]], [[43.63165, 17.54141, "locality"]]
        kes2["BA|deonica||M|Jablanica|Blidinje"] = {"v": "klasa", "l": [L]}   # i da je put nadjen, zabrana za teretna ne dobija liniju
        it = {"type": ns["vrsta"](*_SP_TEKST[0][:2], "Magistralne ceste"), "title": _SP_TEKST[0][0], "detail": _SP_TEKST[0][1], "region": "Magistralne ceste"}
        stari = {"type": "zabrana", "title": _SP_TEKST[1][0], "detail": _SP_TEKST[1][1], "region": "Magistralne ceste"}
        n = ns["lociraj"]([it, stari], kes2, mreza=False, ruta_fn=lambda a, b: ([], []), ivice_fn=lambda t: [], locate_fn=lambda t: [[] for _ in t])
        z = crs.norm([it, stari])[0]
        provere.append(("kroz kolektor: linija iz kesa stize u fajl (tacka, mesto), zabrana za teretna bez linije",
                        n == 1 and z[0].get("linija") == [L] and z[0].get("linija_vrsta") == "klasa" and z[0].get("mesto") == "Brod na Drini - Hum"
                        and z[0].get("tacka") is not None and "linija" not in z[1]))
    except Exception as e:
        provere.append(("kolektor i adapter se ucitavaju kao na robotu (" + str(e)[:80] + ")", False))
    pal = 0
    for ime, ok in provere:
        if not ok:
            pal += 1
            print("PAD:", ime)
    print(f"ba.py samoprovera: {len(provere) - pal}/{len(provere)}")
    return pal == 0


if __name__ == "__main__":
    if "--samoprovera" in sys.argv:
        sys.exit(0 if samoprovera() else 1)
    for it in fetch_bihamk():
        print(it)
