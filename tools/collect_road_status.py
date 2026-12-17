#!/usr/bin/env python3
"""Sakuplja stanje na putevima (10 zemalja) + Meteoalarm upozorenja -> data/road_status.json.
Pokrece ga GitHub Action (.github/workflows/road-status.yml) 5x dnevno.
Adapteri u tools/road_adapters/ su testirani uzivo 2026-07-23 (multi-agent provera).
Svaki adapter je nezavisan: pad jednog ne rusi ostale (ok:false + razlog u JSON-u)."""
import re, json, os, sys, time, traceback
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ADAPTERS = os.path.join(HERE, "road_adapters")
OUT = os.path.join(HERE, "..", "data", "road_status.json")

COUNTRIES = {  # kod -> (ime, adapter fajl, izvor za prikaz)
    "SI": ("Slovenija", "si.py", "promet.si (DARS)"),
    "HR": ("Hrvatska", "hr.py", "HAK"),
    "RS": ("Srbija", "rs.py", "JP Putevi Srbije"),
    "BA": ("BiH", "ba.py", "BIHAMK"),
    "ME": ("Crna Gora", "me.py", "AMSCG"),
    "MK": ("S. Makedonija", "mk.py", "AMSM"),
    "AL": ("Albanija", "al.py", "ARRSH"),
    "BG": ("Bugarska", "bg.py", "MVR granična policija"),
    "RO": ("Rumunija", "ro.py", "CNAIR/CESTRIN"),
    "GR": ("Grčka", "gr.py", "Nea Odos / Aegean"),
}
METEO_COUNTRIES = ["RS", "HR", "SI", "BA", "ME", "MK", "BG", "RO", "GR"]  # AL nije clan Meteoalarma
MAX_ITEMS = 100   # 5.10.2026: bilo 40 - vidi _redosled() ispod

def run_adapter(path, dodatno=None):
    """Exec adapter u izolovanom namespace-u i pozovi njegovu fetch* funkciju.

    0.9.95 (QA nalaz 93): vraca (stavke, nepotpuno). `nepotpuno` je spisak kategorija koje
    adapter NIJE uspeo da povuce, iako poziv nije bacio izuzetak - do sada je takav delimican
    pad zavrsavao kao `ok: true` i cela kategorija (npr. granicni prelazi) je nestajala bez
    traga. Adapter ga ostavlja u svom namespace-u pod imenom NEPOTPUNO."""
    ns = {"__name__": "adapter", "__file__": path}   # __main__ guard se ne pali; 3.12.: __file__ da ba.py nadje me.py pored sebe
    if dodatno:
        ns.update(dodatno)   # 5.10.: npr. MESTA_KES za rs.py (kes geokodiranih imena mesta, cuva se u fajlu)
    with open(path, encoding="utf-8") as f:
        exec(compile(f.read(), path, "exec"), ns)
    def _pale():
        v = ns.get("NEPOTPUNO")
        return [str(x)[:60] for x in v] if isinstance(v, (list, tuple)) else []
    for name in ("fetch_items", "fetch_hak_items", "fetch_bihamk",
                 "fetch_mk_road_items", "fetch_bg_border_items", "fetch_greece_traffic", "fetch"):
        if callable(ns.get(name)):
            try:
                return ns[name](), _pale()
            except TypeError:
                break   # funkcija trazi argumente = pomocna, ne ulazna tacka (npr. ro.py fetch(url))
    if isinstance(ns.get("items"), list) and ns["items"]:  # top-level items lista (si.py, ro.py)
        return ns["items"], _pale()
    raise RuntimeError("adapter nema fetch funkciju ni items listu")

def izdvoj_granice(items, cc):
    """Granicni prelazi idu u poseban top-level kljuc, NE u items.
    Razlog: norm() secе listu na MAX_ITEMS, a granice su kod HAK-a poslednje u
    odgovoru (indeks 133+ od 143) pa su do sada UVEK bile odsecene. Uz to norm()
    spljosti stavku na 4 stringa i baci minute, smer i vreme ocitavanja."""
    gr = []
    for it in items:
        if not isinstance(it, dict) or not it.get("border"):
            continue
        b = it["border"]
        gr.append({
            "prelaz": str(it.get("title", ""))[:80],
            "zemlja": cc,
            "ulaz_auto": b.get("ulaz_auto"), "izlaz_auto": b.get("izlaz_auto"),
            "ulaz_teretno": b.get("ulaz_teretno"), "izlaz_teretno": b.get("izlaz_teretno"),
            "ocitano": b.get("ocitano"),          # vreme merenja PO CELIJI, ne po feedu
            # 11.11.2026: vreme po smeru (ulaz i izlaz umeju da se razlikuju satima), duzina kolone
            # i susedni prelaz - za prikaz prelaza na ruti; app ih cita samo ako postoje
            **{k: b.get(k) for k in ("ocitano_ulaz_auto", "ocitano_izlaz_auto",
                                     "kolona_ulaz_km", "kolona_izlaz_km", "susedni") if b.get(k) is not None},
            "lat": b.get("lat"), "lon": b.get("lon"),
            "izvor": b.get("izvor"), "za": b.get("za", "putnicka vozila"),
        })
    return gr

_DATUM_RE = re.compile(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})")
_ISO_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_ZATV_RE = re.compile(r"closure|zatvar|obustav|zapora|zaprt|inchis", re.I)

def _datum_zapisa(it):
    """Datum objave koji zapis SAM nosi (isti sud kao _radDatum u aplikaciji); 0 kad ga nema."""
    t = str(it.get("title", "")) + " " + str(it.get("detail", ""))
    m = _DATUM_RE.search(t)
    try:
        if m:
            return int(m.group(3)) * 10000 + int(m.group(2)) * 100 + int(m.group(1))
        m = _ISO_RE.search(t)
        if m:
            return int(m.group(1)) * 10000 + int(m.group(2)) * 100 + int(m.group(3))
    except ValueError:
        pass
    return 0

def _redosled(obicni):
    """5.10.2026 (Boskova voznja Beograd-Bukulja 4.10.): rez je do danas isao PO REDOSLEDU FIDA, a Putevi
    Srbije salju zapise od NAJSTARIJEG ka najnovijem - pa je fajl nosio 40 zapisa iz 2005-2025 (samo dva iz
    2026), a sve tekuce je odsecano, ukljucujuci obustavu na IB-27 Lazarevac-Darosava (Krusevica) do 26.12.
    Sada: zatvaranja UVEK prva (nikad se ne seku), pa najnoviji ka najstarijem; zapis bez datuma zadrzava
    mesto iz fida iza datiranih (stabilno sortiranje)."""
    return sorted(obicni, key=lambda it: (0 if _ZATV_RE.search(str(it.get("type", "")) + " " + str(it.get("title", ""))[:60]) else 1,
                                         -_datum_zapisa(it)))

# fx-h (18.11.2026): urednici Puteva Srbije mesaju cirilicna slova u latinicni tekst ("Obustаvа" sa cirilicnim "а", "Кruševica", "nа") -
# na ekranu se ne vidi, ali pretraga, citac ekrana i poredjenje teksta ("obustava", "kod mesta") ih ne nalaze. Menjaju se SAMO slova koja
# izgledaju isto i isto se citaju (cirilicno а = latinicno a ...; ne р/с/у/х/в/н, koja liče na drugo latinicno slovo), i samo u reci koja
# ima oba pisma i pretežno je latinicna (izjednaceno: odlucuje ceo tekst). Cela cirilicna rec i cirilicni tekst ostaju kakvi jesu.
_CIR_ISTO_LAT = str.maketrans({"а": "a", "е": "e", "о": "o", "к": "k", "м": "m", "т": "t", "ј": "j",
                               "А": "A", "Е": "E", "О": "O", "К": "K", "М": "M", "Т": "T", "Ј": "J"})
_JE_CIR = re.compile(r"[\u0400-\u04FF]")
_JE_LAT = re.compile(r"[A-Za-z\u00C0-\u024F]")

def latinica_u_recima(tekst):
    s = str(tekst or "")
    if not _JE_CIR.search(s):
        return s
    lat_ukupno, cir_ukupno = len(_JE_LAT.findall(s)), len(_JE_CIR.findall(s))
    def rec(m):
        w = m.group(0)
        cir, lat = len(_JE_CIR.findall(w)), len(_JE_LAT.findall(w))
        if not cir or not lat:
            return w
        if lat > cir or (lat == cir and lat_ukupno > cir_ukupno):
            return w.translate(_CIR_ISTO_LAT)
        return w
    return re.sub(r"\w+", rec, s)

def norm(items):
    """Vrati (stavke, koliko_je_odseceno).

    0.9.97 (QA nalaz 56): rez na MAX_ITEMS sece po redosledu fida, ne po vaznosti - zatvoren put
    ume tiho da ispadne, a kartica se predstavlja kao pun spisak. Broj odsecenih se od sada UPISUJE
    u fajl da bi moglo da se MERI koliko se stvarno gubi. Namerno se vozacu NE prikazuje (Boskova
    odluka ceka): posle sortiranja se gube samo radovi, nikad zatvaranja, a stotinak zapisa koje ne
    moze da poveze sa svojom rutom su sum.
    """
    out = []
    # granicni prelazi se izdvajaju posebno pa ne trose mesto u limitu
    obicni = _redosled([it for it in items if isinstance(it, dict) and not it.get("border")])
    odseceno = max(0, len(obicni) - MAX_ITEMS)
    for it in obicni[:MAX_ITEMS]:
        if not isinstance(it, dict):
            continue
        zap = {
            "type": str(it.get("type", "info"))[:40],
            "title": latinica_u_recima(it.get("title", ""))[:160],
            "detail": latinica_u_recima(it.get("detail", ""))[:300],
            "region": latinica_u_recima(it.get("region", ""))[:80],
        }
        # GEOGRAFIJA (19.8.): do sada je norm() spljostavao svaku stavku na 4 stringa, pa je
        # aplikacija radove mogla da poredi SAMO po oznaci puta - a D8 je cela jadranska
        # magistrala, pa su radovi kod Opatije iskakali na ruti Murter-Sibenik. Izvor (HAK)
        # salje koordinatu za svaki dogadjaj; ovde je samo propustamo dalje.
        try:
            la, lo = it.get("lat"), it.get("lon")
            if la is not None and lo is not None:
                zap["lat"], zap["lon"] = round(float(la), 5), round(float(lo), 5)
                if it.get("tacnost_km") is not None:   # 5.10.: priblizna tacka (RS - pretvorena sa slike mape) nosi svoju nesigurnost
                    zap["tacnost_km"] = float(it["tacnost_km"])
        except (TypeError, ValueError):
            pass
        # 2.12.2026 (robot CG): priblizna tacka mesta u svom polju (stara aplikacija je ne cita) i LINIJA puta sa mape. Linija se ne
        # proredjuje ovde: robot ju je vec uprostio do 8 m odstupanja, a aplikacija vezuje rutu za nju do 40 m - proredjivanje bi
        # serpentinu pretvorilo u tetive daleko od puta. Granica velicine: 2.000 tacaka po zapisu.
        try:
            tk = it.get("tacka")
            if isinstance(tk, (list, tuple)) and len(tk) == 2:
                zap["tacka"] = [round(float(tk[0]), 5), round(float(tk[1]), 5)]
                if it.get("tacnost_km") is not None and "tacnost_km" not in zap:
                    zap["tacnost_km"] = float(it["tacnost_km"])
        except (TypeError, ValueError):
            pass
        for k in ("mesto", "naziv"):
            if isinstance(it.get(k), str) and it.get(k).strip():
                zap[k] = latinica_u_recima(it[k])[:80]
        # 3.12.2026 (meteo, stari kvar 11): stalna oznaka oblasti Meteoalarma (EMMA_ID) i ime oblasti na jeziku zemlje iz CAP-a
        if isinstance(it.get("oblast_id"), str) and re.fullmatch(r"[A-Z]{2}[A-Z0-9]{1,8}", it["oblast_id"]):
            zap["oblast_id"] = it["oblast_id"]
        if isinstance(it.get("oblast_lok"), str) and it["oblast_lok"].strip():
            zap["oblast_lok"] = latinica_u_recima(it["oblast_lok"].strip())[:80]
        lin = it.get("linija")
        if isinstance(lin, list) and lin:
            linije, ukupno = [], 0
            for L in (lin if isinstance(lin[0], list) and lin[0] and isinstance(lin[0][0], list) else [lin]):
                t = []
                for p in L:
                    try:
                        t.append([round(float(p[0]), 5), round(float(p[1]), 5)])
                    except (TypeError, ValueError, IndexError):
                        pass
                if len(t) >= 2 and ukupno + len(t) <= 2000:
                    linije.append(t)
                    ukupno += len(t)
            if linije:
                zap["linija"] = linije
                if isinstance(it.get("linija_vrsta"), str):
                    zap["linija_vrsta"] = it["linija_vrsta"][:12]
        ln = it.get("coords")
        if isinstance(ln, list) and len(ln) >= 2:
            # deonica: [[lon,lat],...] - isti oblik kao deonice[].coords u stanje_puta.json.
            # Prorediemo na najvise 40 tacaka: dovoljno za "koliko je daleko od rute", a fajl
            # ostaje mali (robot ga osvezava 5x dnevno).
            korak = max(1, len(ln) // 40)
            tanko = []
            for p in ln[::korak]:
                try:
                    tanko.append([round(float(p[0]), 5), round(float(p[1]), 5)])
                except (TypeError, ValueError, IndexError):
                    pass
            if len(tanko) >= 2:
                zap["coords"] = tanko
        out.append(zap)
    return out, odseceno

def load_prev():
    """Prethodni rezultat - da pad jednog izvora ne obrise ono sto smo vec znali."""
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"countries": {}}

def main():
    prev = load_prev()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="minutes")
    result = {"updated": now_iso, "countries": {}, "meteo": {}, "borders": []}
    mesta_kes = prev.get("_mesta") if isinstance(prev.get("_mesta"), dict) else {}   # 5.10.: ime mesta -> kandidati [lat, lon] (Nominatim)
    result["_mesta"] = mesta_kes
    fails = []
    for code, (name, fname, src) in COUNTRIES.items():
        entry = {"name": name, "source": src, "ok": False, "items": []}
        last_err = None
        for pokusaj in (1, 2, 3):   # izvori drzava umeju da budu spori iz tudje mreze
            try:
                sirovo, nepotpuno = run_adapter(os.path.join(ADAPTERS, fname), {"MESTA_KES": mesta_kes} if code in ("RS", "ME", "BA") else None)   # 2.12.: i ME (lokacija iz teksta AMSCG, kljucevi "ME|ime"); 3.12.: i BA (BIHAMK, kljucevi "BA|...")
                entry["items"], odseceno = norm(sirovo)
                if odseceno:
                    entry["odseceno"] = odseceno   # nalaz 56: merljivo u fajlu, nevidljivo vozacu
                result["borders"].extend(izdvoj_granice(sirovo, code))   # granice u poseban kljuc
                entry["ok"] = True
                entry["fetched"] = now_iso
                # 0.9.95 (nalaz 93): ok ostaje True (ostale kategorije JESU stigle), ali se
                # upisuje spisak onoga sto nije - inace app nema nacin ni da posteno cuti.
                if nepotpuno:
                    entry["nepotpuno"] = nepotpuno
                print(f"[OK ] {code} {name}: {len(entry['items'])} stavki"
                      + (f", NEPOTPUNO: {', '.join(nepotpuno)}" if nepotpuno else "")
                      + (f" (iz {pokusaj}. pokusaja)" if pokusaj > 1 else ""))
                break
            except Exception as e:
                last_err = e
                if pokusaj < 3:
                    time.sleep(4 * pokusaj)
        if not entry["ok"]:
            entry["error"] = str(last_err)[:200]
            fails.append(code)
            print(f"[FAIL] {code} {name}: {last_err}")
            # zadrzi poslednje poznato stanje umesto prazne liste, ali ga jasno oznaci
            p = (prev.get("countries") or {}).get(code) or {}
            if p.get("items"):
                entry["items"] = p["items"]
                entry["stale"] = True
                entry["fetched"] = p.get("fetched") or prev.get("updated")
                for g in (prev.get("borders") or []):   # granice iz poslednjeg poznatog stanja
                    if g.get("zemlja") == code:
                        result["borders"].append({**g, "stale": True})
                print(f"       zadrzano {len(entry['items'])} stavki od {entry['fetched']}")
        result["countries"][code] = entry
    # Meteoalarm - jedan adapter, po zemlji
    try:
        ns = {"__name__": "adapter"}
        with open(os.path.join(ADAPTERS, "meteo.py"), encoding="utf-8") as f:
            exec(compile(f.read(), "meteo.py", "exec"), ns)
        for cc in METEO_COUNTRIES:
            try:
                result["meteo"][cc], _ods = norm(ns["fetch_meteoalarm"](cc))   # 4.10.: norm vraca PAR (stavke, odseceno) od 0.9.97 - ceo par je 5 nedelja isao u fajl, pa je app crtao dva prazna reda
                print(f"[OK ] meteo {cc}: {len(result['meteo'][cc])} upozorenja")
            except Exception as e:
                result["meteo"][cc] = []
                print(f"[FAIL] meteo {cc}: {e}")
    except Exception as e:
        print(f"[FAIL] meteoalarm modul: {e}")
    # 16.12.2026: zatvoreni prevoji uzivo (Bison Fute za 7 prevoja u Savoji, Provincija Bocen za 6) - poseban kljuc, aplikacija 0.9.259+;
    # pad izvora zadrzava njegove prevoje iz prethodnog kruga sa starim vremenom (tools/road_adapters/prevoji.py)
    try:
        ns = {"__name__": "adapter", "__file__": os.path.join(ADAPTERS, "prevoji.py")}
        with open(os.path.join(ADAPTERS, "prevoji.py"), encoding="utf-8") as f:
            exec(compile(f.read(), "prevoji.py", "exec"), ns)
        result["prevoji"], plog = ns["fetch_prevoji"](prev.get("prevoji"))
        for l in plog:
            print(l)
    except Exception as e:
        print(f"[FAIL] prevoji modul: {e}")
        if isinstance(prev.get("prevoji"), dict):
            result["prevoji"] = prev["prevoji"]
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(result, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    ok_c = sum(1 for c in result["countries"].values() if c["ok"])
    print(f"\nGOTOVO: {ok_c}/{len(COUNTRIES)} zemalja, meteo za {sum(1 for v in result['meteo'].values() if v is not None)} zemalja -> {os.path.normpath(OUT)}")
    if ok_c < 5:
        sys.exit(1)   # vecina pala = ne komituj polupraznu datoteku

if __name__ == "__main__":   # 5.10.: test uvozi norm() bez mreznog kruga
    main()
