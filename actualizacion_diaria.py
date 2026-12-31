# -*- coding: utf-8 -*-
"""
actualizacion_diaria.py  ·  Fase 2 del previsor de precios OMIE
-----------------------------------------------------------------
Pensado para ejecutarse una vez al día por la tarde (Programador de tareas),
cuando OMIE ya ha publicado el precio de mañana (D+1). Hace:

  1. Actualiza los datos: precios OMIE (hasta D+1), demanda y generación REE,
     embalses, gas MIBGAS y meteo (reanálisis + previsión a 7 días).
     Si el PC estuvo apagado varios días, recupera los que falten.
  2. Emite la previsión de D+1 a D+5 y la CONGELA en datos/previsiones/
     (nunca se sobrescribe: es la base honesta para comparar con la realidad).
  3. Verifica las previsiones anteriores contra el precio real y recalibra
     el sesgo y la anchura de la horquilla por horizonte y franja.
  4. Escribe datos/previsor_datos.js, que lee la herramienta HTML.

Uso:
  python actualizacion_diaria.py             actualización normal
  python actualizacion_diaria.py --sin-descarga   solo recalcula con los datos en disco
  python actualizacion_diaria.py --forzar         re-emite la previsión de hoy aunque ya exista
"""
import sys, json, glob, time
import datetime as dt
from previsor_comun import *
from previsor_modelo import *
import carga_historico as ch
import previsor_sombra

# Fecha de la emisión (31-dic-2026). Si la ejecución arranca de madrugada (00:00 a 05:59, hora peninsular; el
# workflow corre con TZ=Europe/Madrid) se emite como del día anterior: en las fiestas de 2026 GitHub retrasó
# ejecuciones de las 13:45 hasta pasada la medianoche y se perdieron días (el 30-dic salió como del 31). A esa
# hora la información es la misma que tendría una emisión de la tarde anterior (OMIE del día ya publicado, el
# del siguiente todavía no). Si la previsión del día anterior ya existe, no se repite (sigue congelada).
HORA_CORTE_MADRUGADA = 6

def fecha_emision(ahora=None):
    ahora = ahora or dt.datetime.now()
    d = ahora.date()
    return d - dt.timedelta(days=1) if ahora.hour < HORA_CORTE_MADRUGADA else d

HOY = fecha_emision()

def ahora_utc():
    """Marca de tiempo con su zona (UTC), para que el visor la muestre en hora peninsular sin ambigüedad."""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
PREV_DIR = os.path.join(DATOS, "previsiones")
os.makedirs(PREV_DIR, exist_ok=True)
REGISTRO = "registro_previsiones.csv"
CAB_REG = ["clave", "emitida", "objetivo", "horizonte", "franja", "p10", "p50", "p90",
           "coste", "p50_bruto", "semi_bruta", "sesgo_cal", "ensanche"]
HORIZONTES = [1, 2, 3, 4, 5]
# Desde esta fecha la horquilla diaria se calcula con el precio medio de los análogos;
# solo las previsiones posteriores sirven para calibrar su anchura.
CAMBIO_HORQUILLA_DIA = "2026-10-26"
# Calibración del sesgo: últimos SESGO_VENTANA casos por franja, ponderados con decaimiento geométrico.
# 0.93 → 0.85 el 2-nov-2026 para recoger antes los cambios de régimen (parada nuclear, salto del gas).
SESGO_DECAIMIENTO = 0.85
SESGO_VENTANA = 30
# Sesgo por tramo de viento (23-nov-2026): el error del modelo depende del viento previsto (con mucho
# viento sobrestima el precio bastante más que con poco), y un único sesgo por franja no corrige los dos casos.
# Las previsiones verificadas de cada franja se parten por la mediana de la eólica prevista del día y el
# sesgo se calcula solo con las del mismo tramo (todos los horizontes juntos). Si un tramo tiene menos de
# 10 casos se usa el sesgo de siempre. Prueba con las previsiones congeladas (24-oct a 22-nov): error del
# precio diario −1 %, de las franjas −5 % y horquilla algo más fiable; mejor en D+5, algo peor en D+2–D+4.
# Se desactiva con "sesgo_por_viento": false en config_previsor.json.
SESGO_POR_VIENTO = True
# Tope del sesgo de calibración (en ratio sobre el coste del ciclo). 0,40 → 0,15 el 23-dic-2026: con las
# previsiones verificadas (20-oct a 23-dic) el error medio de las franjas baja de 31,9 a 30,0 €/MWh y a
# D+1 queda igual (15,2); el 23-dic-2026 el sesgo del tramo de mucho viento (+0,35) metió +31 €/MWh.
# Se cambia con "sesgo_max" en config_previsor.json.
SESGO_MAX = 0.15
# A D+1 se usa la demanda prevista por REE en lugar de la del modelo (23-dic-2026): del 18-oct al
# 22-dic-2026 su error medio diario fue de 382 MW frente a 776 del modelo. Se desactiva con
# "demanda_ree_d1": false en config_previsor.json.
DEMANDA_REE_D1 = True
# Sesgo reciente (error del modelo con entradas reales en los últimos 14 días), 24-dic-2026: se acota a
# ±0,15 y se anula si el último precio publicado se separa de la media de la semana anterior más de 0,35
# veces el coste del ciclo (cambio de régimen: tras la calma de dic-2026 sumaba +20 €/MWh cuando el precio
# ya había bajado). Se cambia con "sesgo_reciente_max" y "sesgo_reciente_cambio" en config_previsor.json.
SESGO_RECIENTE_MAX = 0.15
# Sesgo de calibración (el aprendido de las previsiones verificadas) DESACTIVADO el 26-dic-2026: corrige lo mismo
# que el sesgo reciente pero con más retraso, y al cambiar la situación empuja al lado contrario. Prueba de 18
# meses (jul-2025 a dic-2026, D+2–D+5): con él 14,0 €/MWh, sin él 13,3; previsiones publicadas del 17-nov al
# 27-dic-2026: 25,4 → 22,7. Se sigue calculando (sesgo_cal_calculado en el JSON) y se sigue aplicando el
# ensanche de la horquilla. Se reactiva con "calibrar_sesgo": true en config_previsor.json.
CALIBRAR_SESGO = False
# Persistencia (27-dic-2026): la previsión de D+2 a D+5 se acerca un 15 % al último precio publicado (el del
# día siguiente a la emisión), en proporción al coste del ciclo. Se desplaza igual todo el día (P10, P50, P90,
# franjas y horas). Prueba de 18 meses (jul-2025 a dic-2026): 13,3 → 12,6 €/MWh, mejor o igual en todos los
# periodos salvo oct-dic 2025 (+0,2); publicadas sin calibración del 17-nov al 28-dic-2026: 26,6 → 23,0.
# D+1 no se toca. Se cambia con "peso_persistencia" (0 = desactivado) en config_previsor.json.
PESO_PERSISTENCIA = 0.15
# Nivel de la demanda de D+2 a D+5 corregido con la de REE a D+1 (27-dic-2026): k = demanda REE de mañana /
# demanda del modelo para mañana; a D+2 se aplica la mitad de la diferencia y a D+3–D+5 un cuarto. Error de la
# demanda D+2–D+5 (jun-2024 a dic-2026) 732 → 695 MW (fiestas 1.511 → 1.381); precio (prueba de 18 meses)
# 13,3 → 13,1 €/MWh, y junto con la persistencia 12,4. Se cambia con "peso_demanda_ree" en config_previsor.json.
PESO_DEMANDA_REE = {2: 0.5, 3: 0.25, 4: 0.25, 5: 0.25}
SESGO_RECIENTE_CAMBIO = 0.35

def ajustar_sesgo_reciente(base, s, emitida, cfg):
    """Acota el sesgo reciente y lo anula si hay cambio brusco de régimen. Devuelve (sesgo, nota)."""
    tope = cfg.get("sesgo_reciente_max", SESGO_RECIENTE_MAX)
    umbral = cfg.get("sesgo_reciente_cambio", SESGO_RECIENTE_CAMBIO)
    e = dt.date.fromisoformat(emitida)
    f1 = (e + dt.timedelta(days=1)).isoformat()
    p1 = base.precio.get(f1)
    prev = [base.precio.get((e - dt.timedelta(days=j)).isoformat()) for j in range(7)]
    prev = [media(p) for p in prev if p and None not in p]
    gs = [f for f, v in base.gas.items() if v is not None and f <= f1]
    c = base.coste_ccgt(f1, gas=base.gas[max(gs)]) if gs else None
    if umbral and p1 and None not in p1 and prev and c:
        salto = abs(media(p1) - media(prev)) / c
        if salto > umbral:
            return {n: 0.0 for n in s}, f"anulado por cambio brusco ({salto:.2f} × coste)"
    acotado = {n: max(-tope, min(tope, v)) for n, v in s.items()}
    return acotado, ("acotado a ±%.2f" % tope) if acotado != s else "sin cambios"

def demanda_ree(fecha):
    """Demanda horaria prevista por REE para fecha (24 valores en MW) o None si falta alguna hora."""
    _, filas = leer_tabla("espana_demanda_prevista_d1.csv")
    r = filas.get(fecha)
    if not r:
        return None
    try:
        v = [float(r[f"h{h:02d}"]) for h in range(24)]
    except (KeyError, TypeError, ValueError):
        return None
    return v if all(x > 5000 for x in v) else None

# ============================================================================
# Meteo prevista → índices horarios
# ============================================================================
def indices_previstos(cfg, futuro, analisis):
    """Índices horarios para hoy+ (previsión) y registro de índices de análisis para corregir sesgo modelo/reanálisis."""
    fechas = sorted({f for d in futuro.values() for f in d})
    prev = {}
    for f in fechas:
        r = indices_dia(cfg, futuro, f)
        if all(x is not None for x in r["eol"] + r["sol"] + r["temp"]):
            prev[f] = r
    # registro de los últimos días según la API de previsión (para comparar con el reanálisis)
    cab, reg = leer_tabla("meteo_prevision_vs_reanalisis.csv")
    for f in sorted({f for d in analisis.values() for f in d}):
        r = indices_dia(cfg, analisis, f)
        if all(x is not None for x in r["eol"] + r["sol"]):
            reg[f] = {"fecha": f, "eol_prev": round(media(r["eol"]), 5), "sol_prev": round(media(r["sol"]), 5)}
    escribir_tabla("meteo_prevision_vs_reanalisis.csv", ["fecha", "eol_prev", "sol_prev"], reg)
    return prev

def correccion_meteo(base):
    """Cociente reanálisis / modelo de previsión en los últimos 30 días con ambos datos (1 si no hay)."""
    _, reg = leer_tabla("meteo_prevision_vs_reanalisis.csv")
    fin_archivo = (HOY - dt.timedelta(days=6)).isoformat()
    pares = [(f, r) for f, r in reg.items() if f <= fin_archivo and f in base.eolI][-30:]
    if len(pares) < 7:
        return 1.0, 1.0, len(pares)
    se = sum(media(base.eolI[f]) for f, _ in pares); pe = sum(float(r["eol_prev"]) for _, r in pares)
    ss = sum(media(base.solI[f]) for f, _ in pares); ps = sum(float(r["sol_prev"]) for _, r in pares)
    ce = max(0.7, min(1.4, se / pe)) if pe else 1.0
    cs = max(0.7, min(1.4, ss / ps)) if ps else 1.0
    return ce, cs, len(pares)

# ============================================================================
# Calibración a partir de previsiones verificadas
# ============================================================================
def publicados_al_emitir():
    """{(emitida, objetivo)} cuyo precio real OMIE ya estaba publicado al emitir (real_horas en el JSON congelado).
    Esas filas no son previsiones: se excluyen de la calibración y de las métricas."""
    pub = set()
    for a in glob.glob(os.path.join(PREV_DIR, "prevision_*.json")):
        try:
            with open(a, encoding="utf-8") as f:
                p = json.load(f)
        except Exception:
            continue
        for d in p.get("dias", []):
            if d.get("real_horas"):
                pub.add((p["emitida"], d["fecha"]))
    return pub

def eolica_prevista_por_dia():
    """{(emitida, objetivo): eólica media prevista en MW} leída de las previsiones congeladas."""
    eol = {}
    for a in glob.glob(os.path.join(PREV_DIR, "prevision_*.json")):
        try:
            with open(a, encoding="utf-8") as f:
                p = json.load(f)
        except Exception:
            continue
        for d in p.get("dias", []):
            v = (d.get("entradas") or {}).get("eolica_mw")
            if v and None not in v:
                eol[(p["emitida"], d["fecha"])] = media(v)
    return eol

def calibrar(base, cfg=None):
    """Devuelve {horizonte: {"sesgo": {franja: ratio}, "ensanche": f, "n": n}} y la tabla de verificación."""
    _, reg = leer_tabla(REGISTRO)
    pub = publicados_al_emitir()
    eol_prev = eolica_prevista_por_dia()
    verif = {}
    por_h = {}
    por_franja_eol = {}          # franja → [(emitida, eólica prevista MW, (real − p50 bruto)/coste)]
    for k, r in reg.items():
        obj = r["objetivo"]
        p = base.precio.get(obj)
        if not p or any(x is None for x in p):
            continue
        fr = r["franja"]
        if fr == "dia":
            real = media(p)
        else:
            a, b = next((a, b) for n, a, b in FRANJAS if n == fr)
            real = media(p[a:b])
        p10, p50, p90, coste = (float(r[x]) for x in ("p10", "p50", "p90", "coste"))
        publicado = int((r["emitida"], obj) in pub)
        verif[k] = {**r, "real": round(real, 2), "error": round(p50 - real, 2),
                    "dentro": int(p10 <= real <= p90), "publicado": publicado}
        if publicado:
            continue          # el real ya se conocía al emitir: no enseña nada al calibrador
        por_h.setdefault(int(r["horizonte"]), []).append((r["emitida"], fr, real, coste,
                                                          float(r["p50_bruto"]), float(r["semi_bruta"])))
        e = eol_prev.get((r["emitida"], obj))
        if fr != "dia" and e is not None:
            por_franja_eol.setdefault(fr, []).append((r["emitida"], obj, e, (real - float(r["p50_bruto"])) / coste))
    # Mientras un horizonte no tenga casos suficientes, se usan los de todos los horizontes juntos
    # (cada franja tiene un comportamiento parecido a 2, 3, 4 o 5 días vista).
    todas = sorted(f for h in HORIZONTES for f in por_h.get(h, []))

    def media_decaida(xs):
        xs = xs[-SESGO_VENTANA:]
        if len(xs) < 10:
            return None
        pesos = [SESGO_DECAIMIENTO ** (len(xs) - 1 - i) for i in range(len(xs))]
        s = sum(x * w for x, w in zip(xs, pesos)) / sum(pesos)
        tope = (cfg or {}).get("sesgo_max", SESGO_MAX)
        return round(max(-tope, min(tope, s)), 4)

    def sesgo_de(filas_sel, n):
        return media_decaida([(real - p50b) / coste for _, fr, real, coste, p50b, _ in filas_sel if fr == n])

    # sesgo por tramo de viento: {franja: {"umbral_mw": mediana, "bajo": s | None, "alto": s | None}}
    por_viento = {}
    if (cfg or {}).get("sesgo_por_viento", SESGO_POR_VIENTO):
        for n, _, _ in FRANJAS:
            filas_n = sorted(por_franja_eol.get(n, []))
            if len(filas_n) < 20:
                continue
            eols = sorted(e for _, _, e, _ in filas_n)
            umbral = eols[len(eols) // 2]
            por_viento[n] = {"umbral_mw": round(umbral),
                             "bajo": media_decaida([x for _, _, e, x in filas_n if e < umbral]),
                             "alto": media_decaida([x for _, _, e, x in filas_n if e >= umbral])}

    # ensanche: el que habría hecho falta para que el 80 % de los reales cayera dentro
    def ens_de(filas_sel, minimo):
        rel = [abs(real - p50b) / semi for _, _, real, _, p50b, semi in filas_sel if semi > 0.5][-60:]
        if len(rel) < minimo:
            return None
        rel.sort()
        return round(max(0.4, min(3.0, rel[int(0.8 * (len(rel) - 1))])), 3)

    def primero(*vals):
        return next((v for v in vals if v is not None), None)

    cal = {}
    for h in HORIZONTES:
        filas = sorted(por_h.get(h, []))
        sesgo, origen = {}, {}
        for n, _, _ in FRANJAS:
            propio, comun = sesgo_de(filas, n), sesgo_de(todas, n)
            v = primero(propio, comun)
            if v is not None:
                sesgo[n] = v
                origen[n] = "horizonte" if propio is not None else "todos"
        sin_dia = lambda fs: [f for f in fs if f[1] != "dia"]
        ens_global = primero(ens_de(sin_dia(filas), 30), ens_de(sin_dia(todas), 30), 1.0)
        ens_f = {"_global": ens_global}
        for n, _, _ in FRANJAS:
            ens_f[n] = primero(ens_de([f for f in filas if f[1] == n], 15),
                               ens_de([f for f in todas if f[1] == n], 15), ens_global)
        dia_ok = lambda fs: [f for f in fs if f[1] == "dia" and f[0] >= CAMBIO_HORQUILLA_DIA]
        ens_f["dia"] = primero(ens_de(dia_ok(filas), 10), ens_de(dia_ok(todas), 10), 1.0)
        cal[h] = {"sesgo": sesgo, "origen_sesgo": origen, "ensanche": ens_global,
                  "ensanche_franja": ens_f, "n": len(filas), "sesgo_viento": por_viento}
    return cal, verif

def _fmt(s):
    return "–" if s is None else f"{s:+.3f}"

def sesgo_para_dia(c_h, eol_mw):
    """Sesgo por franja que se aplica a un día: el de su tramo de viento si existe; si no, el de siempre.
    Devuelve (sesgo, {franja: "bajo" | "alto" | "general"})."""
    sesgo, tramo = dict(c_h.get("sesgo", {})), {}
    for n, pv in (c_h.get("sesgo_viento") or {}).items():
        t = "alto" if eol_mw >= pv["umbral_mw"] else "bajo"
        if pv.get(t) is not None:
            sesgo[n] = pv[t]
            tramo[n] = t
    for n, _, _ in FRANJAS:
        tramo.setdefault(n, "general")
    return sesgo, tramo

# ============================================================================
# Emisión
# ============================================================================
# ============================================================================
# Meteo de varios modelos (ECMWF, ICON, Météo-France, GFS, UKMO) para los horizontes lejanos
# ============================================================================
# Prueba con el último año (nov-2026): con la media de modelos el error del precio baja ~7 % en D+4
# y ~8 % en D+5; en D+1–D+3 no mejora a la previsión por defecto. Se puede cambiar en config.
MEDIA_MODELOS_HORIZONTES = [4, 5]
CSV_MEDIA = "meteo_media_prevista.csv"

def media_modelos(cfg, fecha):
    """Índices eol/sol medios de los modelos con el día completo (None si hay menos de 2)."""
    res, usados = {}, {}
    for var in ("eol", "sol"):
        vals = {}
        for m, pts in ch.FUTURO_MODELOS.items():
            v = indices_dia(cfg, {n: {fecha: {**{k: [None] * 24 for k in VARS_HORARIAS.split(",")}, **d[fecha]}}
                                  for n, d in pts.items() if fecha in d}, fecha)[var]
            if all(x is not None for x in v):
                vals[m] = v
        if len(vals) < 2:
            return None, {}
        res[var] = [sum(v[h] for v in vals.values()) / len(vals) for h in range(24)]
        usados[var] = {m: round(media(v), 4) for m, v in vals.items()}
    return res, usados

# 22-dic-2026: desactivado el factor de los 30 días previos. Se activó solo el 12-dic, al reunir 15 días, y en
# semanas de calma da cocientes enormes (índices pequeños): ×1,2 a D+4 y ×1,4 (el tope) a D+5, que inflaron la
# eólica de los días de temporal del 18 al 23-dic hasta un 40 %. Recalculado desde el 12-dic con el factor anual:
# error del precio D+4 29,6 → 19,6 y D+5 33,2 → 20,4 €/MWh. Se vuelve a usar solo la evaluación anual.
# Se puede reactivar con "correccion_media_30d": true en config_previsor.json (no recomendado sin acotarlo).
CORRECCION_MEDIA_30D = False

def correccion_media(base, hz, emitida):
    """Ratio reanálisis/media de modelos para el horizonte hz: con el sesgo medido en evaluacion_meteo_modelos.csv
    (y, solo si se activa CORRECCION_MEDIA_30D, con las medias guardadas de los 30 días previos si hay al menos 15)."""
    usar_30d = cargar_config().get("correccion_media_30d", CORRECCION_MEDIA_30D)
    _, reg = leer_tabla(CSV_MEDIA)
    e = dt.date.fromisoformat(emitida)
    ventana = {(e - dt.timedelta(days=k)).isoformat() for k in range(7, 37)}
    out = {}
    for var, ref in (("eol", base.eolI), ("sol", base.solI)):
        a = b = 0.0; n = 0
        for r in reg.values():
            if int(r["horizonte"]) == hz and r["fecha"] in ventana and r.get(f"{var}_media") and ref.get(r["fecha"]) \
                    and None not in ref[r["fecha"]]:
                a += media(ref[r["fecha"]]); b += float(r[f"{var}_media"]); n += 1
        if usar_30d and n >= 15 and b:
            out[var] = (max(0.7, min(1.4, a / b)), f"30 días ({n})")
            continue
        _, ev = leer_tabla("evaluacion_meteo_modelos.csv")
        fila = ev.get(f"{var}|media_modelos|{hz}")
        if fila and fila.get("sesgo_pct") not in (None, ""):
            out[var] = (1 / (1 + float(fila["sesgo_pct"]) / 100), "evaluación anual")
        else:
            out[var] = (1.0, "sin corrección")
    return out

def guardar_medias(emitida, medias):
    cab, reg = leer_tabla(CSV_MEDIA)
    for (fecha, hz), v in medias.items():
        k = f"{emitida}|{fecha}"
        reg[k] = {"clave": k, "emitida": emitida, "fecha": fecha, "horizonte": hz,
                  "eol_media": round(media(v["eol"]), 5), "sol_media": round(media(v["sol"]), 5)}
    escribir_tabla(CSV_MEDIA, ["clave", "emitida", "fecha", "horizonte", "eol_media", "sol_media"], reg)

def nuclear_prevista(base, nuc_f, fechas):
    """Nuclear media prevista (MW) para cada fecha: el último dato real (día nuc_f) corregido con el cambio
    en la potencia indisponible anunciada a ENTSO-E entre ese día y el día previsto (recargas, paradas y
    vueltas a la red). Si falta la indisponibilidad de alguno de los dos días, se repite el último real.
    Prueba con las previsiones congeladas (oct-nov 2026): error medio de la nuclear 217 → 109 MW y, en los
    días con inicio o fin de parada, error del precio diario 20,0 → 17,5 €/MWh (en el resto, igual).
    22-dic-2026: las paradas anunciadas se descuentan, pero una VUELTA anunciada no se suma hasta que se ve en la
    generación real. Del 16 al 21-dic el aviso de vuelta de un reactor (~1 GW) se fue retrasando día a día y el
    previsor contó ese 1 GW cada día sin que llegara (recalculado: error del precio del 16 al 23-dic 30,5 → 26,3;
    antes, igual). Una vuelta puntual se cuenta con 1-2 días de retraso, cuando aparece en el dato real."""
    nuc = base.nuclear_mw(nuc_f)
    try:
        ind = leer_ancho("espana_nuclear_indisponible.csv")
    except Exception:
        ind = {}
    def ind_dia(f):
        v = ind.get(f)
        return media(v) if v and None not in v else None
    i0 = ind_dia(nuc_f)
    out = {}
    for f in fechas:
        i1 = ind_dia(f)
        if i0 is None or i1 is None:
            out[f] = (nuc, "último real")
        else:
            cambio = i0 - i1                  # > 0: el aviso dice que habrá MÁS nuclear que en el último dato real
            if cambio > 0:
                out[f] = (nuc, "último real (vuelta anunciada sin confirmar)")
            else:
                out[f] = (max(0.0, nuc + cambio), "último real ± paradas anunciadas")
    return out

def emitir(cfg, base, an, prev_meteo, cal, forzar=False):
    emitida = HOY.isoformat()
    ruta = os.path.join(PREV_DIR, f"prevision_{emitida}.json")
    if os.path.exists(ruta) and not forzar:
        log(f"   la previsión de {emitida} ya está congelada; no se re-emite (usa --forzar para rehacerla)")
        with open(ruta, encoding="utf-8") as f:
            return json.load(f)

    ce_corr, cs_corr, n_corr = correccion_meteo(base)
    log(f"   corrección meteo previsión→reanálisis: eólica ×{ce_corr:.2f}, solar ×{cs_corr:.2f} ({n_corr} días)")
    ult_gas = max(f for f, v in base.gas.items() if v is not None)
    gas_act = base.gas[ult_gas]
    nuc_f = base.ultimo_con({f: base.nuclear_mw(f) for f in base.gen}, emitida)
    nuc = base.nuclear_mw(nuc_f)
    nuc_dias = nuclear_prevista(base, nuc_f, [(HOY + dt.timedelta(days=hz)).isoformat() for hz in HORIZONTES])
    llen = base.llenado(emitida)
    cap = base.cap_actual
    f_dem = factor_nivel_demanda(base, emitida)
    s_rec_bruto = sesgo_reciente(base, an, emitida)
    s_rec, nota_srec = ajustar_sesgo_reciente(base, s_rec_bruto, emitida, cfg)
    log(f"   sesgo reciente: {nota_srec}")
    log(f"   gas {gas_act:.2f} €/MWh ({ult_gas}) · nuclear {nuc:.0f} MW ({nuc_f}) · embalses {llen} % · "
        f"pot. efectiva eól {cap[0]:.0f} / FV {cap[1]:.0f} MW · nivel demanda ×{f_dem:.3f}")

    # días de referencia para la explicación: últimas 4 semanas reales
    refs = [h for h in an.dias if h["fecha"] < emitida][-28:]
    precio_ref = media([media(base.precio[h["fecha"]]) for h in refs])
    coste_ref = media([base.coste_ccgt(h["fecha"]) for h in refs])
    ratio_ref = media([h["ratio_dia"] for h in refs])
    beta = ajustar_explicacion(an, emitida)

    dias = []
    medias_dia = {}
    k_dem = None
    for hz in HORIZONTES:
        obj = (HOY + dt.timedelta(days=hz)).isoformat()
        m = prev_meteo.get(obj)
        if not m:
            log(f"   ! sin meteo prevista para {obj}")
            continue
        temp_m = media(m["temp"])
        dem = prever_demanda(base, obj, temp_m, emitida)
        if not dem:
            log(f"   ! sin previsión de demanda para {obj}")
            continue
        dem = [x * f_dem for x in dem]
        dem_fuente = "modelo"
        if hz == 1 and cfg.get("demanda_ree_d1", DEMANDA_REE_D1):
            dr = demanda_ree(obj)
            if dr:
                log(f"   demanda {obj}: REE {media(dr):.0f} MW (modelo {media(dem):.0f} MW)")
                k_dem = media(dr) / media(dem) if media(dem) else None
                dem, dem_fuente = dr, "REE"
            else:
                log(f"   ! sin demanda prevista de REE para {obj}: se usa la del modelo")
        elif hz >= 2 and k_dem:
            w_dem = cfg.get("peso_demanda_ree", PESO_DEMANDA_REE)
            w = w_dem.get(hz, w_dem.get(str(hz), 0.0)) if isinstance(w_dem, dict) else float(w_dem or 0)
            if w:
                dem = [x * (1 + (k_dem - 1) * w) for x in dem]
                dem_fuente = f"modelo ×{1 + (k_dem - 1) * w:.3f} (REE D+1)"
        eolI = [x * ce_corr for x in m["eol"]]
        solI = [x * cs_corr for x in m["sol"]]
        info_meteo = {"fuente": "por defecto (best_match)", "eol_defecto": round(media(m["eol"]), 4),
                      "sol_defecto": round(media(m["sol"]), 4)}
        mm, usados = media_modelos(cfg, obj) if ch.FUTURO_MODELOS else (None, {})
        if mm:
            medias_dia[(obj, hz)] = mm
            info_meteo.update({"eol_media": round(media(mm["eol"]), 4), "sol_media": round(media(mm["sol"]), 4),
                               "modelos_eol": usados["eol"], "modelos_sol": usados["sol"]})
            if hz in cfg.get("media_modelos_horizontes", MEDIA_MODELOS_HORIZONTES):
                cm = correccion_media(base, hz, emitida)
                eolI = [x * cm["eol"][0] for x in mm["eol"]]
                solI = [x * cm["sol"][0] for x in mm["sol"]]
                info_meteo.update({"fuente": f"media de {len(usados['eol'])} modelos",
                                   "correccion": {k: [round(v[0], 3), v[1]] for k, v in cm.items()}})
        nuc_d, nuc_fuente = nuc_dias.get(obj, (nuc, "último real"))
        d = {"fecha": obj, "dem": dem, "eolI": eolI, "solI": solI, "nuc": nuc_d, "cap": cap, "temp": m["temp"],
             "llenado": llen, "tipo": tipo_dia(dt.date.fromisoformat(obj))}
        d["R"] = base.residual(dem, eolI, solI, nuc, cap)
        fr_rasgo = None
        if cfg.get("francia_analogos", FRANCIA_ANALOGOS):
            fr_rasgo = an.rasgo_francia(obj, max(hz - 1, 1), emitida)
            if fr_rasgo is not None:
                d["francia"] = (max(hz - 1, 1), fr_rasgo)
            else:
                log(f"   ! sin precio de Francia para {obj}: análogos sin Francia")
        if cfg.get("navidad_analogos", NAVIDAD_ANALOGOS):
            d["navidad"] = True
        coste = base.coste_ccgt(obj, gas=base.gas.get(obj, gas_act))
        c_h = cal.get(hz, {"sesgo": {}, "ensanche": 1.0, "ensanche_franja": {}})
        decaimiento = max(0.4, 1.0 - 0.12 * (hz - 1))          # el sesgo reciente pesa menos a más horizonte
        ajuste_bruto = {n: s_rec[n] * decaimiento for n, _, _ in FRANJAS}
        bruto = prever_dia(an, d, emitida, coste, ajuste=ajuste_bruto)
        sesgo_dia, tramo_viento = sesgo_para_dia(c_h, media(eolI) * cap[0])
        sesgo_calculado = sesgo_dia
        if not cfg.get("calibrar_sesgo", CALIBRAR_SESGO):
            sesgo_dia = {n: 0.0 for n, _, _ in FRANJAS}
        ajuste = {n: ajuste_bruto[n] + sesgo_dia.get(n, 0.0) for n, _, _ in FRANJAS}
        pr = prever_dia(an, d, emitida, coste, ajuste=ajuste,
                        ensanche=c_h.get("ensanche_franja") or c_h["ensanche"])
        persist = None
        peso_p = cfg.get("peso_persistencia", PESO_PERSISTENCIA)
        f1 = (dt.date.fromisoformat(emitida) + dt.timedelta(days=1)).isoformat()
        p1 = base.precio.get(f1)
        c1 = base.coste_ccgt(f1)
        if hz >= 2 and peso_p and p1 and None not in p1 and c1:
            ref = media(p1) / c1 * coste
            desp = peso_p * (ref - pr["dia"][1])
            pr["dia"] = [round(x + desp, 2) for x in pr["dia"]]
            pr["franjas"] = {n: [round(x + desp, 2) for x in v] for n, v in pr["franjas"].items()}
            pr["horas"] = {k: [round(x + desp, 2) for x in v] for k, v in pr["horas"].items()}
            persist = {"peso": peso_p, "dia_ref": f1, "precio_ref": round(ref, 2), "desplazamiento": round(desp, 2)}
        real_h = base.precio.get(obj) if hz == 1 else None
        dias.append({
            "fecha": obj, "horizonte": hz, "tipo_dia": d["tipo"],
            "franjas": pr["franjas"], "horas": pr["horas"], "dia": pr["dia"],
            "bruto": {"franjas": bruto["franjas"], "dia": bruto["dia"]},
            "real_horas": [round(x, 2) for x in real_h] if real_h and all(x is not None for x in real_h) else None,
            "semaforo": semaforo(pr, coste, precio_ref),
            "factores": explicar(beta, d, refs, coste, coste_ref, ratio_ref),
            "meteo": info_meteo,
            "analogos": pr["analogos"],
            "entradas": {"coste_ccgt": round(coste, 2), "temp_media": round(temp_m, 1),
                         "demanda_mw": [round(x) for x in dem], "demanda_fuente": dem_fuente,
                         "eolica_mw": [round(x * cap[0]) for x in eolI],
                         "solar_mw": [round(x * cap[1]) for x in solI],
                         "francia_ratio": round(fr_rasgo, 3) if fr_rasgo is not None else None,
                         "navidad": bool(d.get("navidad") and es_navidad(obj)),
                         "nuclear_mw": round(nuc_d), "nuclear_fuente": nuc_fuente, "residual_mw": [round(x) for x in d["R"]],
                         "llenado_pct": llen,
                         # Portugal: índices previstos guardados para evaluarlos (el modelo aún no los usa)
                         "portugal": {k: [None if x is None else round(x, 4) for x in m[k]]
                                      for k in ("eol_pt", "sol_pt", "temp_pt") if m.get(k)}},
            "persistencia": persist,
            "sesgo_cal": sesgo_dia, "sesgo_cal_calculado": sesgo_calculado, "tramo_viento": tramo_viento, "ensanche": c_h["ensanche"],
            "ensanche_franja": c_h.get("ensanche_franja", {}),
        })
    if medias_dia:
        try:
            guardar_medias(emitida, medias_dia)
        except Exception as e:
            log(f"   ! no se pudo guardar la media de modelos: {e}")
    log("   nuclear prevista: " + ", ".join(f"{d['fecha'][5:]} {d['entradas']['nuclear_mw']} MW" for d in dias)
        + f" (último real {nuc:.0f} MW del {nuc_f}, corregido con las paradas anunciadas)")
    usa = [d["fecha"] for d in dias if d["meteo"]["fuente"].startswith("media")]
    log(f"   meteo: media de varios modelos en {len(usa)} días ({', '.join(usa) or 'ninguno'})")
    salida = {"emitida": emitida, "generada": ahora_utc(),
              "gas": gas_act, "gas_fecha": ult_gas, "precio_ref_28d": round(precio_ref, 2),
              "coste_ref_28d": round(coste_ref, 2), "cap_efectiva_mw": [round(cap[0]), round(cap[1])],
              "correccion_meteo": [round(ce_corr, 3), round(cs_corr, 3)], "sesgo_reciente": s_rec, "sesgo_reciente_bruto": s_rec_bruto, "sesgo_reciente_nota": nota_srec,
              "dias": dias}
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False)

    # registro plano (una fila por día objetivo y franja)
    _, reg = leer_tabla(REGISTRO)
    for dd in dias:
        filas = [("dia", dd["dia"], dd["bruto"]["dia"])] + \
                [(n, dd["franjas"][n], dd["bruto"]["franjas"][n]) for n, _, _ in FRANJAS]
        for fr, (p10, p50, p90), (b10, b50, b90) in filas:
            clave = f"{emitida}|{dd['fecha']}|{fr}"
            reg[clave] = {"clave": clave, "emitida": emitida, "objetivo": dd["fecha"], "horizonte": dd["horizonte"],
                          "franja": fr, "p10": p10, "p50": p50, "p90": p90, "coste": dd["entradas"]["coste_ccgt"],
                          "p50_bruto": b50, "semi_bruta": round((b90 - b10) / 2, 2),
                          "sesgo_cal": dd["sesgo_cal"].get(fr, 0.0) if fr != "dia" else "",
                          "ensanche": dd.get("ensanche_franja", {}).get(fr, dd["ensanche"])}
    escribir_tabla(REGISTRO, CAB_REG, reg)
    log(f"   previsión congelada: {os.path.basename(ruta)} ({len(dias)} días)")
    return salida

# ============================================================================
# Exportación para la herramienta HTML
# ============================================================================
def exportar(base, prevision, cal, verif, sombra=None, vigilancia=None):
    # previsiones congeladas de los últimos 75 días (para comparar previsión y realidad día a día)
    archivos = sorted(glob.glob(os.path.join(PREV_DIR, "prevision_*.json")))[-80:]
    prev_por_dia = {}
    for a in archivos:
        try:
            with open(a, encoding="utf-8") as f:
                p = json.load(f)
        except Exception:
            continue
        for d in p.get("dias", []):
            prev_por_dia.setdefault(d["fecha"], {})[str(d["horizonte"])] = {
                "emitida": p["emitida"], "dia": d["dia"], "franjas": d["franjas"], "p50_horas": d["horas"]["p50"],
                "p10_horas": d["horas"]["p10"], "p90_horas": d["horas"]["p90"], "semaforo": d["semaforo"]}
    desde = (HOY - dt.timedelta(days=75)).isoformat()
    cuartos = leer_cuartos()
    if prevision:                       # copia para no tocar la previsión congelada
        def con_real(d):
            # si el precio real de ese día se ha publicado DESPUÉS de emitir la previsión, se añade aquí
            # (solo a la copia que va al visor; el JSON congelado no se toca y la verificación no cambia)
            rh = d.get("real_horas")
            if not rh:
                p = base.precio.get(d["fecha"])
                rh = [round(x, 2) for x in p] if p and all(x is not None for x in p) else None
            return {**d, "real_horas": rh, "real_cuartos": cuartos.get(d["fecha"]) if rh else None}
        prevision = {**prevision, "dias": [con_real(d) for d in prevision["dias"]]}
    historico = []
    for f in sorted(base.precio):
        if f < desde or f > HOY.isoformat():
            continue
        p = base.precio[f]
        if not p or any(x is None for x in p):
            continue
        historico.append({"fecha": f, "tipo_dia": tipo_dia(dt.date.fromisoformat(f)),
                          "real_horas": [round(x, 2) for x in p], "real_dia": round(media(p), 2),
                          "real_cuartos": cuartos.get(f),
                          "real_franjas": {n: round(media(p[a:b]), 2) for n, a, b in FRANJAS},
                          "coste_ccgt": round(base.coste_ccgt(f) or 0, 2),
                          "previsiones": prev_por_dia.get(f, {})})
    # métricas por horizonte y franja
    met = {}
    for r in verif.values():
        if r.get("publicado"):
            continue
        h, fr = r["horizonte"], r["franja"]
        m = met.setdefault(h, {}).setdefault(fr, {"n": 0, "ae": 0.0, "e": 0.0, "dentro": 0})
        m["n"] += 1; m["ae"] += abs(r["error"]); m["e"] += r["error"]; m["dentro"] += r["dentro"]
    metricas = {h: {fr: {"n": m["n"], "mae": round(m["ae"] / m["n"], 2), "sesgo": round(m["e"] / m["n"], 2),
                         "cobertura": round(m["dentro"] / m["n"], 3)} for fr, m in d.items()} for h, d in met.items()}
    # persistencia como referencia: repetir el último precio conocido al emitir (D+1, ya publicado por OMIE
    # a las 16:30). Para D+h el desfase es h-1 días; en D+1 no hay referencia (el precio ya se conoce).
    pers = {}
    fechas = sorted(f for f in base.precio if f >= (HOY - dt.timedelta(days=90)).isoformat())
    for h in HORIZONTES:
        if h == 1:
            pers[str(h)] = None
            continue
        errs = []
        for f in fechas:
            o = (dt.date.fromisoformat(f) + dt.timedelta(days=h - 1)).isoformat()
            if o in base.precio and base.precio[o] and base.precio[f] and None not in base.precio[o] + base.precio[f]:
                errs.append(abs(media(base.precio[o]) - media(base.precio[f])))
        pers[str(h)] = round(sum(errs) / len(errs), 2) if errs else None

    datos = {"generado": ahora_utc(), "umbrales_semaforo": list(SEMAFORO_UMBRALES),
             "franjas": [{"id": n, "nombre": NOMBRES_FRANJA[n], "desde": a, "hasta": b} for n, a, b in FRANJAS],
             "prevision": prevision, "historico": historico, "metricas": metricas, "vigilancia": vigilancia,
             "persistencia_mae_90d": pers,
             "calibracion": {str(h): c for h, c in cal.items()},
             "verificadas": len(verif), "sombra": sombra}
    ruta = os.path.join(DATOS, "previsor_datos.js")
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        f.write("window.PREVISOR_DATOS = ")
        json.dump(datos, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    os.replace(ruta + ".tmp", ruta)
    log(f"   {os.path.basename(ruta)} actualizado ({os.path.getsize(ruta) // 1024} kB)")
    exportar_consulta(base, prev_por_dia, cuartos)

def exportar_consulta(base, prev_por_dia, cuartos):
    """Datos del buscador de precios entre fechas (pestaña «Consulta»): todo el histórico real (horario y,
    desde que se guardan, cuartos de 15 min) y todas las previsiones emitidas, por fecha y horizonte.
    Va en un fichero aparte para que la página principal no pese más; el visor lo carga al abrir la pestaña."""
    try:
        r2 = lambda v: None if v is None else round(v, 2)
        real_h = {f: [r2(x) for x in p] for f, p in sorted(base.precio.items()) if p and None not in p}
        real_q = {f: [r2(x) for x in q] for f, q in sorted(cuartos.items()) if f in real_h and q and None not in q}
        prev = {f: {h: {"p10": v["p10_horas"], "p50": v["p50_horas"], "p90": v["p90_horas"], "dia": v["dia"]}
                    for h, v in sorted(hs.items())} for f, hs in sorted(prev_por_dia.items())}
        datos = {"generado": ahora_utc(),
                 "real_h": real_h, "real_q": real_q, "prev": prev}
        ruta = os.path.join(DATOS, "consulta_datos.js")
        with open(ruta + ".tmp", "w", encoding="utf-8") as f:
            f.write("window.PREVISOR_CONSULTA = ")
            json.dump(datos, f, ensure_ascii=False, separators=(",", ":"))
            f.write(";\n")
        os.replace(ruta + ".tmp", ruta)
        log(f"   {os.path.basename(ruta)} actualizado ({os.path.getsize(ruta) // 1024} kB · "
            f"{len(real_h)} días reales, {len(prev)} con previsión)")
    except Exception as e:
        log(f"   ! consulta_datos.js: {e}")

# ============================================================================
def ejecucion_reciente(minutos=60):
    """True si la previsión de hoy ya existe y otra ejecución terminó hace menos de 'minutos'.
       Evita la doble ejecución cuando coinciden el disparador de las 16:30 y el de inicio de sesión."""
    if not os.path.exists(os.path.join(PREV_DIR, f"prevision_{HOY.isoformat()}.json")):
        return False
    logs = glob.glob(os.path.join(LOGS, f"actualizacion_diaria_{HOY:%Y%m%d}_*.log"))
    if not logs:
        return False
    return time.time() - max(os.path.getmtime(f) for f in logs) < minutos * 60

def main():
    args_previos = [a.lower() for a in sys.argv[1:]]
    if not args_previos and ejecucion_reciente():
        print("La previsión de hoy ya está emitida y hubo una actualización hace menos de una hora: no se repite.")
        return
    iniciar_log("actualizacion_diaria")
    cfg = cargar_config()
    args = [a.lower() for a in sys.argv[1:]]
    t0 = time.time()
    log(f"Actualización diaria · {HOY} · carpeta: {BASE}")
    if HOY != dt.date.today():
        log(f"   ejecución de madrugada ({dt.datetime.now():%H:%M}): se emite como del {HOY}")

    futuro, analisis = {}, {}
    if "--sin-descarga" not in args:
        for paso in (ch.cargar_omie, lambda: ch.cargar_ree(rapido=True), lambda: ch.cargar_gas(rapido=True),
                     lambda: ch.cargar_co2(rapido=True), ch.cargar_entsoe):
            try:
                paso()
            except Exception as e:
                log(f"   ! error en la descarga: {e}")
        try:
            futuro, analisis = ch.cargar_meteo(cfg)
        except Exception as e:
            log(f"   ! error en la meteo: {e}")
        ch.consolidar(cfg)
    else:
        log("   (sin descarga: se usan los datos en disco)")

    log("== Modelo ==")
    base = Base(cfg)
    an = Analogos(base)
    log(f"   {len(an.dias)} días históricos utilizables como análogos")

    prev_meteo = indices_previstos(cfg, futuro, analisis) if futuro else {}
    if not prev_meteo:
        # sin descarga: reutiliza la meteo de la última previsión guardada si es de hoy
        log("   ! sin meteo prevista nueva: no se puede emitir previsión hoy")
    cal, verif = calibrar(base, cfg)
    log(f"   previsiones verificadas: {len(verif)} filas ({sum(v['publicado'] for v in verif.values())} con el real ya publicado al emitir, excluidas) · ensanche por horizonte: "
        + ", ".join(f"D+{h} ×{c['ensanche']}" for h, c in cal.items()))
    pv = next(iter(cal.values()), {}).get("sesgo_viento") or {}
    if pv:
        log("   sesgo por tramo de viento (poco / mucho): "
            + ", ".join(f"{n} {_fmt(v['bajo'])}/{_fmt(v['alto'])}" for n, v in pv.items())
            + f" · umbral ≈ {media([v['umbral_mw'] for v in pv.values()]):.0f} MW")
    else:
        log("   sesgo por tramo de viento: sin casos suficientes o desactivado; se usa el sesgo general")
    escribir_tabla("verificacion.csv", CAB_REG + ["real", "error", "dentro", "publicado"], verif)

    prevision = None
    if prev_meteo:
        prevision = emitir(cfg, base, an, prev_meteo, cal, forzar="--forzar" in args)
    else:
        ruta = os.path.join(PREV_DIR, f"prevision_{HOY.isoformat()}.json")
        if os.path.exists(ruta):
            with open(ruta, encoding="utf-8") as f:
                prevision = json.load(f)
        else:
            ult = sorted(glob.glob(os.path.join(PREV_DIR, "prevision_*.json")))
            if ult:
                with open(ult[-1], encoding="utf-8") as f:
                    prevision = json.load(f)
                log(f"   se muestra la última previsión disponible ({os.path.basename(ult[-1])})")

    if prevision:
        for d in prevision["dias"]:
            s = d["semaforo"]
            log(f"   {d['fecha']} D+{d['horizonte']}: P50 {d['dia'][1]:6.1f} €/MWh  [{d['dia'][0]:.0f}–{d['dia'][2]:.0f}]  "
                f"{s['nivel']}{'  · riesgo precio cero' if s['riesgo_cero'] else ''}"
                + (f"  · real {media(d['real_horas']):.1f}" if d.get("real_horas") else ""))
    # modelo en sombra (en prueba): nunca debe impedir la previsión principal
    sombra = None
    try:
        previsor_sombra.emitir_sombra(base, an, prev_meteo, HOY)
        sombra = previsor_sombra.resumen_sombra(base, verif)
        for tipo in ("retro", "real"):
            for h, r in sorted((sombra.get(tipo) or {}).items()):
                log(f"   sombra ({'recalculada' if tipo == 'retro' else 'en tiempo real'}) D+{h}: error {r['mae_sombra']:.1f} "
                    f"frente a {r['mae_previsor']:.1f} del previsor ({r['franjas']} franjas)")
    except Exception as e:
        log(f"   ! modelo en sombra: {e}")
    # variante de la sombra con índice solar mezcla (50 % horizontal + 50 % panel inclinado): tampoco debe impedir nada
    try:
        import previsor_sombra_solar
        rs = previsor_sombra_solar.resumen(previsor_sombra_solar.emitir(cfg, prev_meteo, HOY), verif)
        if rs and sombra is not None:
            sombra["solar"] = rs
            for tipo in ("retro", "real"):
                for h, r in sorted((rs.get(tipo) or {}).items()):
                    log(f"   sombra + solar ({'recalculada' if tipo == 'retro' else 'en tiempo real'}) D+{h}: error {r['mae_sombra_solar']:.1f} "
                        f"(sombra {r['mae_sombra']:.1f}, previsor {r['mae_previsor']:.1f}; {r['franjas']} franjas)")
    except Exception as e:
        log(f"   ! sombra + solar: {e}")
    # vigilancia automática (entradas de la previsión y errores recientes): tampoco debe impedir nada
    vigilancia = None
    try:
        import previsor_vigilancia
        vigilancia = previsor_vigilancia.vigilar(base, prevision, verif, HOY)
    except Exception as e:
        log(f"   ! vigilancia: {e}")
    exportar(base, prevision, cal, verif, sombra, vigilancia)
    log(f"Terminado en {(time.time() - t0) / 60:.1f} min")

if __name__ == "__main__":
    main()
