# -*- coding: utf-8 -*-
"""
previsor_vigilancia.py  ·  Vigilancia automática del previsor (desde el 23-dic-2026)
------------------------------------------------------------------------------------
En cada ejecución revisa dos cosas y, si algo no cuadra, lo deja escrito en datos/vigilancia.json, lo marca en el
registro con «! VIGILANCIA», lo muestra arriba en el visor y, si existe NTFY_TOPIC, avisa al móvil (una vez al día).

1. ENTRADAS de la previsión recién emitida (avisa el mismo día, sin esperar al precio real):
   · factores de corrección meteorológica cerca de sus topes (≥ ×1,30 o ≤ ×0,77)
   · eólica usada muy distinta (> 25 %) de lo que dan los modelos meteorológicos sin corregir
   · nuclear prevista más de 500 MW por encima del último dato real
   · D+4/D+5 sin la media de varios modelos, gas sin actualizar > 3 días, salto de la potencia efectiva > 8 %
   · precio de mañana tomado del respaldo de ENTSO-E o sin precio de mañana; previsión de hoy no emitida
2. RESULTADOS ya verificados (D+2 a D+5, sin el precio publicado al emitir):
   · cobertura de la horquilla < 50 % en los últimos 5 días con precio real
   · error medio de los 3 últimos días > 1,5 × el de los 60 días anteriores y > 30 €/MWh
Prueba con el histórico (oct-dic 2026): la vigilancia de entradas habría avisado el 13-dic del factor ×1,39 de la
eólica a D+5 (origen de los errores del 18 al 23-dic) y la de resultados el 15-dic (cobertura 35 %); en el resto
solo habría saltado del 9 al 20-nov, cuando los errores también eran grandes de verdad.
Nunca debe impedir la previsión: todo va protegido y, si falla, solo se anota.
"""
import os, json, glob, urllib.request, urllib.parse
import datetime as dt
import previsor_comun as pc
from previsor_comun import DATOS, log
from previsor_modelo import media

RUTA = os.path.join(DATOS, "vigilancia.json")
PREV_DIR = os.path.join(DATOS, "previsiones")
CORR_ALTA, CORR_BAJA = 1.30, 0.77
EOL_DESVIO = 0.25
NUC_DESVIO_MW = 500
GAS_DIAS = 3
CAP_SALTO = 0.08
COB_MIN, COB_DIAS = 0.50, 5
ERR_FACTOR, ERR_MIN, ERR_DIAS, BASE_DIAS = 1.5, 30.0, 3, 60

def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None

def _entradas(base, prevision, hoy):
    al = []
    if not prevision:
        return [("emision", "No hay ninguna previsión emitida.")]
    em = prevision["emitida"]
    if em != hoy.isoformat():
        al.append(("emision", f"La previsión de hoy no se ha emitido; la última es del {em}."))
    cm = prevision.get("correccion_meteo") or []
    for nom, v in zip(("eólica", "solar"), cm):
        if v is not None and (v >= CORR_ALTA or v <= CORR_BAJA):
            al.append(("correccion", f"Corrección meteo de la {nom} a 1-3 días ×{v:.2f}, cerca de su tope."))
    cap = prevision.get("cap_efectiva_mw") or [None, None]
    nuc_real_f = max((f for f in base.gen if f <= em and base.nuclear_mw(f) is not None), default=None)
    nuc_real = base.nuclear_mw(nuc_real_f) if nuc_real_f else None
    nuc_mas = []
    for d in prevision.get("dias", []):
        hz, f, e, me = d["horizonte"], d["fecha"][5:], d.get("entradas", {}), d.get("meteo") or {}
        for var, v in (me.get("correccion") or {}).items():
            if v and v[0] is not None and (v[0] >= CORR_ALTA or v[0] <= CORR_BAJA):
                al.append(("correccion", f"Corrección de la media de modelos ({var}) a D+{hz} ×{v[0]:.2f} ({v[1]}), cerca de su tope."))
        bruto = me.get("eol_media") if str(me.get("fuente", "")).startswith("media") else me.get("eol_defecto")
        if bruto is not None and cap[0] and e.get("eolica_mw"):
            usada, sin = media(e["eolica_mw"]), bruto * cap[0]
            if sin > 2000 and abs(usada / sin - 1) > EOL_DESVIO:
                al.append(("eolica", f"Eólica usada para el {f} (D+{hz}) {usada/1000:.1f} GW frente a {sin/1000:.1f} GW de los modelos sin corregir ({100*(usada/sin-1):+.0f} %)."))
        if hz >= 4 and not str(me.get("fuente", "")).startswith("media"):
            al.append(("modelos", f"D+{hz} ({f}) sin la media de varios modelos meteorológicos ({me.get('fuente', '¿?')})."))
        # solo si se cuenta MÁS nuclear de la que hay (una bajada anunciada, como una recarga, es normal)
        if nuc_real is not None and e.get("nuclear_mw") is not None and e["nuclear_mw"] - nuc_real > NUC_DESVIO_MW:
            nuc_mas.append((f, e["nuclear_mw"]))
    if nuc_mas:
        al.append(("nuclear", f"Nuclear prevista por encima de la real ({nuc_real/1000:.1f} GW el {nuc_real_f[5:]}) para "
                   + ", ".join(f"el {f} ({v/1000:.1f} GW)" for f, v in nuc_mas) + "."))
    gf = prevision.get("gas_fecha")
    if gf and (dt.date.fromisoformat(em) - dt.date.fromisoformat(gf)).days > GAS_DIAS:
        al.append(("gas", f"Precio del gas sin actualizar desde el {gf}."))
    anteriores = sorted(a for a in glob.glob(os.path.join(PREV_DIR, "prevision_*.json")) if os.path.basename(a)[10:20] < em)
    if anteriores and cap[0]:
        try:
            with open(anteriores[-1], encoding="utf-8") as fh:
                c0 = (json.load(fh).get("cap_efectiva_mw") or [None])[0]
            if c0 and abs(cap[0] / c0 - 1) > CAP_SALTO:
                al.append(("potencia", f"Potencia efectiva eólica {c0/1000:.1f} → {cap[0]/1000:.1f} GW en un día."))
        except Exception:
            pass
    # registro de esta ejecución: precio de mañana sin OMIE
    if pc._LOG_FILE and os.path.exists(pc._LOG_FILE):
        with open(pc._LOG_FILE, encoding="utf-8") as fh:
            txt = fh.read()
        if "precio España tomado de ENTSO-E" in txt:
            al.append(("precio", "El precio de mañana se ha tomado del respaldo de ENTSO-E (OMIE no lo tenía publicado)."))
        if "sin precio de mañana" in txt:
            al.append(("precio", "No hay precio de mañana ni en OMIE ni en ENTSO-E."))
    return al

def _resultados(verif):
    al, metr = [], {}
    por = {}
    for r in verif.values():
        if r.get("franja") != "dia" or str(r.get("publicado")) == "1" or _f(r.get("real")) is None:
            continue
        if int(r["horizonte"]) < 2:
            continue
        p50, real, p10, p90 = _f(r["p50"]), _f(r["real"]), _f(r["p10"]), _f(r["p90"])
        por.setdefault(r["objetivo"], []).append((abs(p50 - real), p10 <= real <= p90))
    dias = sorted(por)
    if len(dias) < ERR_DIAS + 10:
        return al, metr
    ult = dias[-ERR_DIAS:]
    e3 = [x[0] for d in ult for x in por[d]]
    base = [x[0] for d in dias[-(ERR_DIAS + BASE_DIAS):-ERR_DIAS] for x in por[d]]
    c5 = [x[1] for d in dias[-COB_DIAS:] for x in por[d]]
    metr = {"dias": [ult[0], ult[-1]], "error_3d": round(media(e3), 1), "error_60d": round(media(base), 1),
            "cobertura_5d_pct": round(100 * sum(c5) / len(c5)) if c5 else None}
    if c5 and len(c5) >= 10 and sum(c5) / len(c5) < COB_MIN:
        al.append(("cobertura", f"Solo el {metr['cobertura_5d_pct']} % de los precios reales de los últimos {COB_DIAS} días cayó dentro de la horquilla (objetivo 80 %)."))
    if media(e3) > max(ERR_MIN, ERR_FACTOR * media(base)):
        al.append(("error", f"Error medio de los días {ult[0][5:]} a {ult[-1][5:]} de {metr['error_3d']:.0f} €/MWh, frente a {metr['error_60d']:.0f} de los 60 días anteriores."))
    return al, metr

def _movil(alarmas, hoy):
    tema = os.environ.get("NTFY_TOPIC", "").strip()
    if not tema:
        return False
    titulo = f"Previsor OMIE: {len(alarmas)} aviso{'s' if len(alarmas) != 1 else ''} de vigilancia"
    url = f"https://ntfy.sh/{tema}?" + urllib.parse.urlencode({"title": titulo, "tags": "warning", "priority": "high"})
    cuerpo = "\n".join("· " + a["texto"] for a in alarmas[:8])
    urllib.request.urlopen(urllib.request.Request(url, data=cuerpo.encode("utf-8")), timeout=30).read()
    return True

def vigilar(base, prevision, verif, hoy):
    """Devuelve el resumen de la vigilancia (también lo guarda en datos/vigilancia.json)."""
    entr = _entradas(base, prevision, hoy)
    res, metr = _resultados(verif)
    alarmas = [{"origen": "entradas", "tipo": t, "texto": x} for t, x in entr] + \
              [{"origen": "resultados", "tipo": t, "texto": x} for t, x in res]
    previo = {}
    if os.path.exists(RUTA):
        try:
            with open(RUTA, encoding="utf-8") as fh:
                previo = json.load(fh)
        except Exception:
            previo = {}
    out = {"generado": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "fecha": hoy.isoformat(),
           "emitida": (prevision or {}).get("emitida"), "alarmas": alarmas, "metricas": metr,
           "avisado_movil": previo.get("avisado_movil")}
    for a in alarmas:
        log(f"   ! VIGILANCIA ({a['origen']}): {a['texto']}")
    if not alarmas:
        log("   vigilancia: sin avisos" + (f" · error 3 días {metr['error_3d']:.0f} €/MWh (60 días {metr['error_60d']:.0f}), "
                                           f"cobertura 5 días {metr['cobertura_5d_pct']} %" if metr else ""))
    elif out["avisado_movil"] != hoy.isoformat():
        try:
            if _movil(alarmas, hoy):
                out["avisado_movil"] = hoy.isoformat()
                log("   vigilancia: aviso enviado al móvil")
        except Exception as e:
            log(f"   ! vigilancia: no se pudo avisar al móvil: {e}")
    with open(RUTA + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    os.replace(RUTA + ".tmp", RUTA)
    return out
