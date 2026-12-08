# -*- coding: utf-8 -*-
"""
previsor_sombra.py  ·  Modelo en sombra (en prueba)
-----------------------------------------------------------------
Mismo motor de días análogos que el previsor, con dos rasgos más al buscar los días parecidos:

  · INERCIA: el precio real más reciente conocido al emitir (en proporción del coste del ciclo
    combinado). Resume lo que el modelo no ve: cómo ofertan la hidráulica y las baterías, el
    momento del mercado...
  · LLUVIA EN CUENCAS de los últimos 30 días hasta el día previsto (observada y, para los días
    que aún no han pasado, la prevista). Anticipa cuánta agua tiene que turbinar la hidráulica.

Emite cada día su previsión (D+1..D+5) a partir de las MISMAS entradas que el previsor principal
(demanda, eólica, solar, nuclear, embalses y coste del gas de la previsión congelada) y la congela
en datos/previsiones_sombra/. No sustituye a nada: solo se compara con el previsor y con el real.

Las previsiones anteriores a la puesta en marcha se recalculan una vez con las entradas que tenía
cada previsión congelada y se marcan como "retro" (la lluvia de esos días es la observada).
"""
import os, json, glob, math
import datetime as dt
from previsor_comun import DATOS, log, leer_tabla, tipo_dia
from previsor_modelo import FRANJAS, PESOS_RASGOS, rasgos, prever_dia, sesgo_reciente, media

SOMBRA_DIR = os.path.join(DATOS, "previsiones_sombra")
PREV_DIR = os.path.join(DATOS, "previsiones")
PESO_INERCIA = 1.0
PESO_LLUVIA30 = 1.0
DIAS_LLUVIA = 30

def _lluvia_obs():
    _, ds = leer_tabla("dataset_diario.csv")
    out = {}
    for f, r in ds.items():
        try:
            out[f] = float(r.get("lluvia_cuencas_mm"))
        except (TypeError, ValueError):
            pass
    return out

def lluvia_30(fecha, obs, prevista=None):
    """Lluvia acumulada en cuencas de los 30 días que acaban en `fecha` (observada; si falta, prevista)."""
    d0 = dt.date.fromisoformat(fecha)
    vals = []
    for k in range(DIAS_LLUVIA):
        f = (d0 - dt.timedelta(days=k)).isoformat()
        v = obs.get(f)
        if v is None and prevista:
            v = prevista.get(f)
        if v is not None:
            vals.append(v)
    return sum(vals) / len(vals) * DIAS_LLUVIA if len(vals) >= 0.8 * DIAS_LLUVIA else None

class Sombra:
    """Envoltorio del catálogo de análogos con los rasgos extra. L = días entre el día previsto y el
    último precio real que se usa como inercia."""
    def __init__(self, an, L, obs):
        self.an, self.base, self.dias, self.L = an, an.base, an.dias, L
        idx = {h["fecha"]: h for h in an.dias}
        self.ex = {}
        for h in an.dias:
            p = (dt.date.fromisoformat(h["fecha"]) - dt.timedelta(days=L)).isoformat()
            self.ex[h["fecha"]] = [idx[p]["ratio_dia"] if p in idx else None, lluvia_30(h["fecha"], obs)]
        cols = list(zip(*[v for v in self.ex.values() if None not in v]))
        self.esc = [(sum((x - sum(c) / len(c)) ** 2 for x in c) / len(c)) ** 0.5 or 1.0 for c in cols]
        self.pesos = [PESO_INERCIA, PESO_LLUVIA30]
        self.obj = None                    # rasgos extra del día a prever (None: los del propio día histórico)

    def buscar(self, d, antes_de, k=40, vida_media_dias=365):
        x = rasgos(d)
        xe = self.obj if self.obj is not None else self.ex.get(d["fecha"])
        if not xe or None in xe:
            return self.an.buscar(d, antes_de, k, vida_media_dias)
        ref = dt.date.fromisoformat(antes_de)
        cand = []
        for h in self.an.dias:
            if h["fecha"] >= antes_de:
                continue
            he = self.ex[h["fecha"]]
            if None in he:
                continue
            d2 = sum(PESOS_RASGOS[i] * ((x[i] - h["rasgos"][i]) / self.an.escala[i]) ** 2 for i in range(len(x)))
            d2 += sum(self.pesos[j] * ((xe[j] - he[j]) / self.esc[j]) ** 2 for j in range(2))
            dist = math.sqrt(d2)
            rec = 0.5 ** ((ref - dt.date.fromisoformat(h["fecha"])).days / vida_media_dias)
            cand.append((dist - 0.35 * math.log(rec), dist, rec, h))
        cand.sort(key=lambda t: t[0])
        sel = cand[:k]
        if not sel:
            return []
        dmax = max(t[1] for t in sel) * 1.05 or 1.0
        return [(h, max((1 - (dist / dmax) ** 3) ** 3, 0.02) * rec) for _, dist, rec, h in sel]

def _ratio_real(base, fecha):
    """Precio medio real del día / coste del ciclo combinado. Si aún no hay gas de ese día (MIBGAS publica
    el del día siguiente por la tarde), se usa el último gas conocido."""
    p = base.precio.get(fecha)
    if not p or None in p:
        return None
    c = base.coste_ccgt(fecha)
    if not c:
        g = [f for f, v in base.gas.items() if v is not None and f <= fecha]
        c = base.coste_ccgt(fecha, gas=base.gas[max(g)]) if g else None
    return media(p) / c if c else None

def _prevision_sombra(base, modelos, prev, obs, lluvia_prev, retro):
    em = prev["emitida"]
    ult_real = max(f for f, p in base.precio.items() if p and None not in p and f <= (
        dt.date.fromisoformat(em) + dt.timedelta(days=1)).isoformat())
    sesgos, dias = {}, []
    for x in prev["dias"]:
        hz, T, e = x["horizonte"], x["fecha"], x["entradas"]
        L = max(hz - 1, 1)
        m = modelos[min(L, max(modelos))]
        f_in = min((dt.date.fromisoformat(T) - dt.timedelta(days=m.L)).isoformat(), ult_real)
        inercia = _ratio_real(base, f_in)
        ll = lluvia_30(T, obs, lluvia_prev)
        if inercia is None or ll is None:
            continue
        if m.L not in sesgos:
            m.obj = None
            sesgos[m.L] = sesgo_reciente(base, m, em)
        dec = max(0.4, 1.0 - 0.12 * (hz - 1))
        aj = {n: sesgos[m.L][n] * dec for n, _, _ in FRANJAS}
        d = {"fecha": T, "R": e["residual_mw"], "llenado": e["llenado_pct"],
             "tipo": tipo_dia(dt.date.fromisoformat(T))}
        m.obj = [inercia, ll]
        r = prever_dia(m, d, em, e["coste_ccgt"], ajuste=aj)
        m.obj = None
        dias.append({"fecha": T, "horizonte": hz, "dia": r["dia"], "franjas": r["franjas"],
                     "p50_horas": r["horas"]["p50"],
                     "rasgos": {"inercia_fecha": f_in, "inercia_ratio": round(inercia, 4), "lluvia30_mm": round(ll, 1)}})
    return {"emitida": em, "generada": dt.datetime.now().isoformat(timespec="seconds"), "retro": retro,
            "pesos": {"inercia": PESO_INERCIA, "lluvia30": PESO_LLUVIA30}, "dias": dias}

def emitir_sombra(base, an, prev_meteo, hoy):
    """Congela la previsión en sombra de hoy (si hay previsión principal de hoy) y recalcula, marcadas
    como retro, las de días anteriores que aún no tengan versión en sombra."""
    os.makedirs(SOMBRA_DIR, exist_ok=True)
    obs = _lluvia_obs()
    lluvia_prev = {f: m.get("lluvia") for f, m in (prev_meteo or {}).items() if m.get("lluvia") is not None}
    modelos = {L: Sombra(an, L, obs) for L in (1, 2, 3, 4)}
    hechas, retro = 0, 0
    for a in sorted(glob.glob(os.path.join(PREV_DIR, "prevision_*.json"))):
        with open(a, encoding="utf-8") as f:
            prev = json.load(f)
        ruta = os.path.join(SOMBRA_DIR, "sombra_" + prev["emitida"] + ".json")
        if os.path.exists(ruta):
            continue
        es_hoy = prev["emitida"] == hoy.isoformat()
        s = _prevision_sombra(base, modelos, prev, obs, lluvia_prev if es_hoy else None, retro=not es_hoy)
        if not s["dias"]:
            continue
        with open(ruta + ".tmp", "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
        os.replace(ruta + ".tmp", ruta)
        hechas += 1
        retro += 0 if es_hoy else 1
    if hechas:
        log(f"   modelo en sombra: {hechas} previsiones congeladas ({retro} recalculadas de días anteriores)")

def resumen_sombra(base, verif):
    """Error del previsor y de la sombra sobre las mismas franjas ya conocidas, por horizonte y tipo."""
    res = {"retro": {}, "real": {}}
    for a in sorted(glob.glob(os.path.join(SOMBRA_DIR, "sombra_*.json"))):
        with open(a, encoding="utf-8") as f:
            s = json.load(f)
        tipo = "retro" if s.get("retro") else "real"
        for x in s["dias"]:
            p = base.precio.get(x["fecha"])
            if not p or None in p:
                continue
            for n, a_, b_ in FRANJAS:
                v = verif.get(f"{s['emitida']}|{x['fecha']}|{n}")
                if not v:
                    continue
                real = media(p[a_:b_])
                acc = res[tipo].setdefault(str(x["horizonte"]), {"n": 0, "e_prev": 0.0, "e_sombra": 0.0, "dias": set()})
                acc["n"] += 1
                acc["e_prev"] += abs(float(v["p50"]) - real)
                acc["e_sombra"] += abs(x["franjas"][n][1] - real)
                acc["dias"].add(x["fecha"])
    out = {}
    for tipo, porh in res.items():
        out[tipo] = {h: {"franjas": a["n"], "dias": len(a["dias"]), "mae_previsor": round(a["e_prev"] / a["n"], 2),
                         "mae_sombra": round(a["e_sombra"] / a["n"], 2)} for h, a in sorted(porh.items()) if a["n"]}
    reales = sorted(glob.glob(os.path.join(SOMBRA_DIR, "sombra_*.json")))
    desde = None
    for a in reales:
        with open(a, encoding="utf-8") as f:
            if not json.load(f).get("retro"):
                desde = os.path.basename(a)[7:17]
                break
    out["desde"] = desde
    out["pesos"] = {"inercia": PESO_INERCIA, "lluvia30": PESO_LLUVIA30}
    return out
