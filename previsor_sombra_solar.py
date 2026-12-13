# -*- coding: utf-8 -*-
"""
previsor_sombra_solar.py  ·  Variante del modelo en sombra con otro índice solar (en prueba)
-------------------------------------------------------------------------------------------
Es el modelo en sombra (análogos + inercia + lluvia de 30 días) cambiando SOLO cómo se estima la
fotovoltaica: en lugar de la radiación sobre superficie horizontal (GHI) se usa la media de
  · 50 % radiación horizontal (GHI)           → se parece a las plantas con seguidor
  · 50 % radiación sobre panel inclinado 30° orientado al sur (GTI, Open-Meteo «global_tilted_irradiance»)
En la evaluación con la producción real de REE (evaluacion_solar, 2024-2026) el error diario de la FV
bajó de 11,7 % a 10,3 % y en diciembre de 2026 de 13,7 % a 7,6 %.

Qué hace:
  1. Guarda la GTI horaria de los puntos solares en datos/meteo_gti/ (reanálisis desde 2021 la primera
     vez; luego solo los días nuevos, igual que la meteo del previsor).
  2. Rehace el catálogo de días análogos con el índice solar mezcla (y su potencia efectiva de 60 días).
  3. Para cada previsión congelada del previsor cambia en la demanda residual la solar prevista por la
     solar «mezcla» prevista con la MISMA fuente meteorológica:
        solar_mezcla = solar_previsor × (índice mezcla previsto / índice horizontal previsto)
     En tiempo real, con la previsión de hoy; para días anteriores (marcados «retro»), con lo que
     preveía Open-Meteo hz días antes (API «previous runs»), así que no usa información del futuro.
  4. Congela el resultado en datos/previsiones_sombra_solar/. No sustituye a nada.
"""
import os, json, glob, gzip, time
import datetime as dt
from previsor_comun import (DATOS, FECHA_INICIO, OM_ARCHIVO, OM_PREVISION, log, descargar, cf_solar,
                            leer_punto, tipo_dia)
from previsor_modelo import Base, Analogos, FRANJAS, prever_dia, sesgo_reciente, media
import previsor_sombra as ps

# Carpetas (la prueba aparte las redirige a evaluacion_solar/)
GTI_DIR = os.path.join(DATOS, "meteo_gti")
SALIDA_DIR = os.path.join(DATOS, "previsiones_sombra_solar")
PREV_DIR = os.path.join(DATOS, "previsiones")
SOMBRA_DIR = os.path.join(DATOS, "previsiones_sombra")

INCLINACION = 30
AZIMUT = 0                 # 0 = sur en Open-Meteo (comprobado en la evaluación)
PESO_GTI = 0.5             # 0 = como el previsor (solo horizontal); 1 = solo panel inclinado
OM_PREVIAS = "https://previous-runs-api.open-meteo.com/v1/forecast"
PAUSA_S = 8

def _hoy():
    return dt.date.today()

# ----------------------------------------------------------------------------
# Descargas
# ----------------------------------------------------------------------------
def _url(base, lat, lon, variables, extra):
    return (f"{base}?latitude={lat}&longitude={lon}&hourly={','.join(variables)}"
            f"&tilt={INCLINACION}&azimuth={AZIMUT}&timezone=Europe%2FMadrid&{extra}")

def _parsear(j, variables):
    """JSON Open-Meteo → {fecha: {var: [24]}} (hora local; días de 23/25 h normalizados como el previsor)."""
    hr = j["hourly"]
    tmp = {}
    for i, t in enumerate(hr["time"]):
        fecha, h = t[:10], int(t[11:13])
        dia = tmp.setdefault(fecha, {})
        for var in variables:
            v = (hr.get(var) or [None] * len(hr["time"]))[i]
            dia.setdefault(var, {}).setdefault(h, []).append(v)
    out = {}
    for fecha, vs in tmp.items():
        out[fecha] = {}
        for var, hs in vs.items():
            fila = []
            for h in range(24):
                xs = [x for x in hs.get(h, []) if x is not None]
                fila.append(sum(xs) / len(xs) if xs else None)
            for h in range(1, 23):
                if fila[h] is None and h not in hs and fila[h - 1] is not None and fila[h + 1] is not None:
                    fila[h] = (fila[h - 1] + fila[h + 1]) / 2
            out[fecha][var] = fila
    return out

def _ruta(nombre, sufijo):
    import re
    limpio = re.sub(r"[^A-Za-z0-9]+", "_", nombre).strip("_").lower()
    return os.path.join(GTI_DIR, f"{limpio}{sufijo}.json.gz")

def _leer(ruta):
    if not os.path.exists(ruta):
        return {}
    with gzip.open(ruta, "rt", encoding="utf-8") as f:
        return json.load(f)

def _escribir(ruta, datos):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with gzip.open(ruta + ".tmp", "wt", encoding="utf-8") as f:
        json.dump(datos, f, separators=(",", ":"))
    os.replace(ruta + ".tmp", ruta)

def cargar_gti(cfg, hoy=None):
    """Actualiza la GTI histórica de cada punto solar y devuelve la previsión de hoy en adelante:
       {punto: {fecha: {"ghi": [24], "gti": [24], "temp": [24]}}}"""
    hoy = hoy or _hoy()
    fin_archivo = hoy - dt.timedelta(days=6)
    ayer = (hoy - dt.timedelta(days=1)).isoformat()
    futuro, n_hist = {}, 0
    for nombre, lat, lon, _ in cfg["puntos_solares"]:
        ruta = _ruta(nombre, "")
        datos = _leer(ruta)                     # {fecha: [24] gti}
        ini = FECHA_INICIO
        if datos:
            # como el previsor: se vuelven a pedir al reanálisis los últimos días (llegaron de la previsión)
            ini = min(dt.date.fromisoformat(max(datos)) + dt.timedelta(days=1), fin_archivo - dt.timedelta(days=12))
        if ini <= fin_archivo:
            if (fin_archivo - ini).days > 60:
                n_hist += 1
                if n_hist > 1:
                    time.sleep(PAUSA_S)
            try:
                url = _url(OM_ARCHIVO, lat, lon, ["global_tilted_irradiance"], f"start_date={ini}&end_date={fin_archivo}")
                for f, v in _parsear(json.loads(descargar(url, intentos=3, timeout=120, espera_429=120)),
                                     ["global_tilted_irradiance"]).items():
                    if all(x is not None for x in v["global_tilted_irradiance"]):
                        datos[f] = [round(x, 1) for x in v["global_tilted_irradiance"]]
            except Exception as e:
                log(f"   ! sombra solar · {nombre} (reanálisis GTI): {e}")
        try:
            vs = ["shortwave_radiation", "global_tilted_irradiance", "temperature_2m"]
            url = _url(OM_PREVISION, lat, lon, vs, "past_days=10&forecast_days=7")
            for f, v in _parsear(json.loads(descargar(url, intentos=4, timeout=90, espera_429=120)), vs).items():
                if f > fin_archivo.isoformat() and f <= ayer and all(x is not None for x in v["global_tilted_irradiance"]):
                    datos[f] = [round(x, 1) for x in v["global_tilted_irradiance"]]
                elif f >= hoy.isoformat():
                    futuro.setdefault(nombre, {})[f] = {"ghi": v["shortwave_radiation"],
                                                        "gti": v["global_tilted_irradiance"],
                                                        "temp": v["temperature_2m"]}
        except Exception as e:
            log(f"   ! sombra solar · {nombre} (previsión GTI): {e}")
        _escribir(ruta, datos)
    return futuro

def cargar_previas(cfg, desde, hasta, hoy=None):
    """Previsiones pasadas (API «previous runs»): lo que preveía el modelo k = 1..5 días antes de cada día.
       {punto: {fecha: {"k": {"ghi","gti","temp"}}}}. Los días ya pasados se guardan en disco y no se
       vuelven a pedir; los de hoy en adelante solo tienen las k cuyo cálculo ya se hizo y no se guardan."""
    hoy = (hoy or _hoy()).isoformat()
    vs = [f"{v}_previous_day{k}" for k in range(1, 6)
          for v in ("shortwave_radiation", "global_tilted_irradiance", "temperature_2m")]
    out = {}
    for i, (nombre, lat, lon, _) in enumerate(cfg["puntos_solares"]):
        ruta = _ruta(nombre, "_previas")
        datos = _leer(ruta)
        falta = [f for f in _fechas(desde, hasta) if f not in datos or f >= hoy]
        nuevos = {}
        if falta:
            if i:
                time.sleep(2)
            try:
                url = _url(OM_PREVIAS, lat, lon, vs, f"start_date={falta[0]}&end_date={falta[-1]}")
                for f, v in _parsear(json.loads(descargar(url, intentos=3, timeout=120, espera_429=120)), vs).items():
                    dia = {}
                    for k in range(1, 6):
                        g = v[f"shortwave_radiation_previous_day{k}"]
                        t = v[f"global_tilted_irradiance_previous_day{k}"]
                        te = v[f"temperature_2m_previous_day{k}"]
                        if all(x is not None for x in g + t):
                            dia[str(k)] = {"ghi": [round(x, 1) for x in g], "gti": [round(x, 1) for x in t],
                                           "temp": [None if x is None else round(x, 1) for x in te]}
                    if f < hoy and len(dia) == 5:
                        datos[f] = dia
                    elif f >= hoy and dia:
                        nuevos[f] = dia
                _escribir(ruta, datos)
            except Exception as e:
                log(f"   ! sombra solar · {nombre} (previsiones pasadas): {e}")
        out[nombre] = {**datos, **nuevos}
    return out

def _fechas(desde, hasta):
    d, h = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
    return [(d + dt.timedelta(days=i)).isoformat() for i in range((h - d).days + 1)]

# ----------------------------------------------------------------------------
# Índices
# ----------------------------------------------------------------------------
def _mezcla(ghi, gti, temp):
    a, b = cf_solar(ghi, temp), cf_solar(gti, temp)
    if a is None or b is None:
        return None
    return (1 - PESO_GTI) * a + PESO_GTI * b

def indice_historico(cfg):
    """{fecha: [24]} índice solar mezcla con la meteo guardada (GHI y temperatura del previsor + GTI)."""
    pts = [(n, w, leer_punto(n), _leer(_ruta(n, ""))) for n, _, _, w in cfg["puntos_solares"]]
    fechas = sorted(set.intersection(*[set(p[2]) & set(p[3]) for p in pts])) if pts else []
    out = {}
    for f in fechas:
        fila = []
        for h in range(24):
            num = den = 0.0
            for _, w, met, gti in pts:
                x = _mezcla(met[f]["shortwave_radiation"][h], gti[f][h], met[f]["temperature_2m"][h])
                if x is not None:
                    num += w * x
                    den += w
            fila.append(num / den if den else None)
        if None not in fila:
            out[f] = fila
    return out

def _indices_prevision(cfg, por_punto):
    """por_punto: {punto: {"ghi","gti","temp"}} de un mismo día → (índice horizontal, índice mezcla) [24]."""
    ih, im = [], []
    for h in range(24):
        nh = nm = den = 0.0
        for n, _, _, w in cfg["puntos_solares"]:
            d = por_punto.get(n)
            if not d:
                continue
            a = cf_solar(d["ghi"][h], d["temp"][h])
            b = _mezcla(d["ghi"][h], d["gti"][h], d["temp"][h])
            if a is None or b is None:
                continue
            nh += w * a; nm += w * b; den += w
        if not den:
            return None
        ih.append(nh / den); im.append(nm / den)
    return ih, im

class BaseMezcla(Base):
    """La base del previsor con el índice solar mezcla (y su potencia efectiva FV recalibrada)."""
    def __init__(self, cfg, sol_mezcla):
        super().__init__(cfg)
        self.solI = sol_mezcla
        self._cap = {}
        self._calibrar_capacidades()

# ----------------------------------------------------------------------------
# Previsión
# ----------------------------------------------------------------------------
def _prevision(base, modelos, prev, obs, lluvia_prev, retro, fc):
    """fc: {(fecha, horizonte): (índice horizontal previsto, índice mezcla previsto)}"""
    em = prev["emitida"]
    ult_real = max(f for f, p in base.precio.items() if p and None not in p and f <= (
        dt.date.fromisoformat(em) + dt.timedelta(days=1)).isoformat())
    cap_prev = (prev.get("cap_efectiva_mw") or [None, None])[1]
    cap_mez = base.capacidad(em)[1]
    sesgos, dias = {}, []
    for x in prev["dias"]:
        hz, T, e = x["horizonte"], x["fecha"], x["entradas"]
        par = fc.get((T, hz))
        if not par or not cap_prev or not cap_mez:
            continue
        ih, im = par
        sol_prev = e["solar_mw"]
        sol_mez = [s / cap_prev * (im[h] / ih[h] if ih[h] > 0.005 else 1.0) * cap_mez for h, s in enumerate(sol_prev)]
        R = [r + s - m for r, s, m in zip(e["residual_mw"], sol_prev, sol_mez)]
        L = max(hz - 1, 1)
        m = modelos[min(L, max(modelos))]
        f_in = min((dt.date.fromisoformat(T) - dt.timedelta(days=m.L)).isoformat(), ult_real)
        inercia = ps._ratio_real(base, f_in)
        ll = ps.lluvia_30(T, obs, lluvia_prev)
        if inercia is None or ll is None:
            continue
        if m.L not in sesgos:
            m.obj = None
            sesgos[m.L] = sesgo_reciente(base, m, em)
        dec = max(0.4, 1.0 - 0.12 * (hz - 1))
        aj = {n: sesgos[m.L][n] * dec for n, _, _ in FRANJAS}
        d = {"fecha": T, "R": R, "llenado": e["llenado_pct"], "tipo": tipo_dia(dt.date.fromisoformat(T))}
        m.obj = [inercia, ll]
        r = prever_dia(m, d, em, e["coste_ccgt"], ajuste=aj)
        m.obj = None
        dias.append({"fecha": T, "horizonte": hz, "dia": r["dia"], "franjas": r["franjas"],
                     "p50_horas": r["horas"]["p50"],
                     "solar": {"previsor_mw": round(media(sol_prev)), "mezcla_mw": round(media(sol_mez)),
                               "cap_mezcla_mw": round(cap_mez)},
                     "rasgos": {"inercia_fecha": f_in, "inercia_ratio": round(inercia, 4), "lluvia30_mm": round(ll, 1)}})
    return {"emitida": em, "generada": dt.datetime.now().isoformat(timespec="seconds"), "retro": retro,
            "peso_gti": PESO_GTI, "inclinacion": INCLINACION, "dias": dias}

def emitir(cfg, prev_meteo, hoy=None, futuro_gti=None):
    """Descarga lo necesario y congela las previsiones que falten (la de hoy en tiempo real; las anteriores,
    retro). Devuelve la base mezcla (para el resumen)."""
    hoy = hoy or _hoy()
    os.makedirs(SALIDA_DIR, exist_ok=True)
    if futuro_gti is None:
        futuro_gti = cargar_gti(cfg, hoy)
    sol = indice_historico(cfg)
    base = BaseMezcla(cfg, sol)
    an = Analogos(base)
    log(f"   sombra solar: índice mezcla en {len(sol)} días · {len(an.dias)} análogos · "
        f"pot. efectiva FV {base.cap_actual[1]:.0f} MW")
    if len(an.dias) < 300:
        log("   ! sombra solar: faltan datos de radiación inclinada; no se emite")
        return None
    pendientes = []
    for a in sorted(glob.glob(os.path.join(PREV_DIR, "prevision_*.json"))):
        with open(a, encoding="utf-8") as f:
            prev = json.load(f)
        if not os.path.exists(os.path.join(SALIDA_DIR, "sombra_solar_" + prev["emitida"] + ".json")):
            pendientes.append(prev)
    if not pendientes:
        return base
    obs = ps._lluvia_obs()
    lluvia_prev = {f: m.get("lluvia") for f, m in (prev_meteo or {}).items() if m.get("lluvia") is not None}
    modelos = {L: ps.Sombra(an, L, obs) for L in (1, 2, 3, 4)}
    viejas = [p for p in pendientes if p["emitida"] != hoy.isoformat()]
    previas = {}
    if viejas:
        desde = min(p["emitida"] for p in viejas)
        hasta = max(x["fecha"] for p in viejas for x in p["dias"])
        previas = cargar_previas(cfg, (dt.date.fromisoformat(desde) + dt.timedelta(days=1)).isoformat(), hasta, hoy)
    hechas = retro = 0
    for prev in pendientes:
        es_hoy = prev["emitida"] == hoy.isoformat()
        fc = {}
        for x in prev["dias"]:
            T, hz = x["fecha"], x["horizonte"]
            if es_hoy:
                pp = {n: d[T] for n, d in futuro_gti.items() if T in d}
            else:
                pp = {n: d[T][str(hz)] for n, d in previas.items() if T in d and str(hz) in d[T]}
            if len(pp) == len(cfg["puntos_solares"]):
                r = _indices_prevision(cfg, pp)
                if r:
                    fc[(T, hz)] = r
        s = _prevision(base, modelos, prev, obs, lluvia_prev if es_hoy else None, not es_hoy, fc)
        if not s["dias"]:
            continue
        ruta = os.path.join(SALIDA_DIR, "sombra_solar_" + prev["emitida"] + ".json")
        with open(ruta + ".tmp", "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(ruta + ".tmp", ruta)
        hechas += 1
        retro += 0 if es_hoy else 1
    if hechas:
        log(f"   sombra solar: {hechas} previsiones congeladas ({retro} recalculadas de días anteriores)")
    return base

def resumen(base, verif):
    if base is None:
        return None
    """Error del previsor, de la sombra y de la sombra solar sobre las MISMAS franjas, por horizonte;
    y error de la FV prevista (previsor frente a mezcla) contra la real de REE."""
    sombra = {}
    for a in glob.glob(os.path.join(SOMBRA_DIR, "sombra_*.json")):
        with open(a, encoding="utf-8") as f:
            s = json.load(f)
        for x in s["dias"]:
            sombra[(s["emitida"], x["fecha"])] = x
    res = {"retro": {}, "real": {}}
    fv = {}
    for a in sorted(glob.glob(os.path.join(SALIDA_DIR, "sombra_solar_*.json"))):
        with open(a, encoding="utf-8") as f:
            s = json.load(f)
        tipo = "retro" if s.get("retro") else "real"
        for x in s["dias"]:
            g = base.gen.get(x["fecha"], {}).get("Solar fotovoltaica")
            if g is not None:
                acc = fv.setdefault(str(x["horizonte"]), {"n": 0, "e_prev": 0.0, "e_mez": 0.0, "real": 0.0})
                acc["n"] += 1; acc["real"] += g / 24
                acc["e_prev"] += abs(x["solar"]["previsor_mw"] - g / 24)
                acc["e_mez"] += abs(x["solar"]["mezcla_mw"] - g / 24)
            p = base.precio.get(x["fecha"])
            so = sombra.get((s["emitida"], x["fecha"]))
            if not p or None in p or not so:
                continue
            for n, a_, b_ in FRANJAS:
                v = verif.get(f"{s['emitida']}|{x['fecha']}|{n}")
                if not v:
                    continue
                real = media(p[a_:b_])
                acc = res[tipo].setdefault(str(x["horizonte"]), {"n": 0, "ep": 0.0, "es": 0.0, "eso": 0.0})
                acc["n"] += 1
                acc["ep"] += abs(float(v["p50"]) - real)
                acc["es"] += abs(so["franjas"][n][1] - real)
                acc["eso"] += abs(x["franjas"][n][1] - real)
    out = {t: {h: {"franjas": a["n"], "mae_previsor": round(a["ep"] / a["n"], 2), "mae_sombra": round(a["es"] / a["n"], 2),
                   "mae_sombra_solar": round(a["eso"] / a["n"], 2)} for h, a in sorted(r.items()) if a["n"]}
           for t, r in res.items()}
    out["fv"] = {h: {"dias": a["n"], "error_previsor_pct": round(100 * a["e_prev"] / a["real"], 1),
                     "error_mezcla_pct": round(100 * a["e_mez"] / a["real"], 1)} for h, a in sorted(fv.items()) if a["n"]}
    out["peso_gti"] = PESO_GTI
    return out
