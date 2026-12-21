#!/usr/bin/env python3
"""
Series históricas para comparar contra el año anterior (cacheadas en data/):

- data/demanda_diaria.csv   fecha, energia_mwh, intervalos, max_mw     (Portal de Información, desde ene del año previo)
- data/recursos.csv         fecha, hora, pasada, regulacion, eolica     (IEOD · TIPO_RECURSO, MW)
- data/embalses_semanal.json                                            (Evaluación Semanal · hoja 5.2)
- data/volumenes_diarios.csv  fecha, cuenca, embalse, prom, final       (IEOD · PRINCIP_VOLÚMENES, Hm3)

Más los gráficos (matplotlib) para el PDF.
"""
import calendar
import csv
import datetime as dt
import json
import sys
import time
from pathlib import Path

import fuentes_coes as fc

DATA = Path("data")
F_DEM = DATA / "demanda_diaria.csv"
F_UL = DATA / "demanda_ul.csv"            # fecha, mwh de usuarios libres (IEOD, hoja DEMANDA_UL)
F_HID = DATA / "hidro_pasada.csv"     # formato anterior (solo pasada); se migra a recursos.csv
F_REC = DATA / "recursos.csv"
RECURSOS = ("pasada", "regulacion", "eolica", "solar")
F_GER = DATA / "ger_centrales.csv"          # fecha, tipo (Solar/Eólica), central, mwh (IEOD)
F_OC = DATA / "operacion_comercial.json"
F_OSI = DATA / "osinergmin_mercado_libre.json"  # consumo mensual por cliente libre (Osinergmin, por RUC)
F_PMAX = DATA / "pmax_centrales.json"      # MW máximo registrado por central (IEOD, despacho ejecutado)
F_EMB = DATA / "embalses_semanal.json"
F_VOL = DATA / "volumenes_diarios.csv"
F_HC = DATA / "hidro_centrales.csv"
F_HU = DATA / "huanchor_30min.csv"
CENTRAL_PROPIA = "Huanchor"
VENTANA_VOL = 31          # días de volumen diario (año actual y mismas fechas del año anterior)

C_ACT = "#f0590f"     # año actual (naranja Huanchor)
C_ANT = "#2b4fd1"     # año anterior (azul)
C_24 = "#1baf7a"
C_23 = "#9aa0a6"
NAVY = "#001a6f"
GRIS = "#5f6368"
MESES_C = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]


def _hm_a_horas(h):
    hh, mm = (int(x) for x in h.split(":"))
    return (hh + mm / 60) or 24.0


# --------------------------------------------------------------------------- demanda
def leer_ul():
    if not F_UL.exists():
        return {}
    with F_UL.open(encoding="utf-8") as f:
        return {dt.date.fromisoformat(r["fecha"]): (float(r["mwh"]) if r["mwh"] else None) for r in csv.DictReader(f)}


def guardar_ul(u):
    DATA.mkdir(exist_ok=True)
    with F_UL.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "mwh"])
        for d in sorted(u):
            w.writerow([d.isoformat(), "" if u[d] is None else f"{u[d]:.1f}"])


def _ul_de(hojas, d, u, dump=[False]):
    mwh, det = fc.demanda_ul_mwh(hojas)
    if not dump[0] and hojas.get("DEMANDA_UL"):
        dump[0] = True                    # extracto para verificar el formato real de la hoja
        try:
            fc.volcar_hojas({"DEMANDA_UL": hojas["DEMANDA_UL"]}, DATA / "explora8", nombres=["DEMANDA_UL"], filas=160, cols=120)
            (DATA / "explora8" / "demanda_ul_diag.txt").write_text(f"{d}: {mwh} MWh · {det}\n", encoding="utf-8")
        except Exception:
            pass
    if mwh is not None:
        u[d] = mwh


def actualizar_ul(dia: dt.date, presupuesto_s=240):
    """Rellena la energía diaria de usuarios libres desde el 1 de enero del año anterior (los días más recientes
    primero, en varias corridas). Un día no publicado queda vacío y no se reintenta."""
    u = leer_ul()
    ini = dt.date(dia.year - 1, 1, 1)
    dias = [dia - dt.timedelta(days=k) for k in range((dia - ini).days + 1)]
    # primero el año en curso y los mismos días del año anterior, alternados
    orden = []
    for d in dias:
        if d.year == dia.year:
            orden += [d, _un_anio_antes(d)]
    orden += [d for d in dias if d.year < dia.year]
    t0 = time.time()
    for d in dict.fromkeys(orden):
        if d in u:
            continue
        if time.time() - t0 > presupuesto_s:
            break
        try:
            hojas = fc.ieod_dia(d)
            if hojas:
                _ul_de(hojas, d, u)
            elif d < dia - dt.timedelta(days=5):
                u[d] = None
        except Exception as e:
            print("IEOD usuarios libres", d, e, file=sys.stderr)
    guardar_ul(u)
    return u


F_LVTEA = DATA / "lvtea_tipo_cliente.json"


def actualizar_lvtea(dia: dt.date, presupuesto_s=240):
    """Retiros mensuales de clientes libres y regulados del LVTEA del COES (archivo Resumen, hoja Cuadro 4).
    La búsqueda de archivos se hace como máximo una vez al día; cada mes se descarga una sola vez."""
    try:
        c = json.loads(F_LVTEA.read_text(encoding="utf-8"))
    except Exception:
        c = {}
    c.setdefault("meses", {})
    t0 = time.time()
    # el COES publica el Resumen del mes anterior hacia el día 10 y luego revisiones: se busca cada día
    # mientras falten meses, y siempre entre el 8 y el 20 de cada mes (para captar publicaciones y revisiones)
    desde = f"{dia.year - 1}-01"
    ult = dt.date(dia.year, dia.month, 1) - dt.timedelta(days=1)
    esperado = f"{ult.year}-{ult.month:02d}" if dia.day >= 12 else f"{(ult.replace(day=1) - dt.timedelta(days=1)):%Y-%m}"
    faltan = any(not (c["meses"].get(f"{y}-{m:02d}") or {}).get("libre")
                 for y in (dia.year - 1, dia.year) for m in range(1, 13) if desde <= f"{y}-{m:02d}" <= esperado)
    hoy_s = dt.date.today().isoformat()
    nuevo_metodo = c.get("metodo") != fc.VERSION_FC
    if (c.get("buscado") != hoy_s or nuevo_metodo) and (faltan or 8 <= dia.day <= 20 or not c.get("archivos")):
        diag = {}
        hall = fc.buscar_lvtea(max_s=min(150, presupuesto_s // 2), diag=diag, volcar=DATA / "explora9" / "paginas")
        c["archivos"] = hall or c.get("archivos") or []
        c["diag"] = diag
        c["buscado"] = hoy_s
        c["metodo"] = fc.VERSION_FC
    elegidos = fc.lvtea_por_mes(c.get("archivos") or [])
    c["version_por_mes"] = elegidos
    for k, ruta in sorted(elegidos.items(), reverse=True):
        prev = c["meses"].get(k) or {}
        if k < desde or (prev.get("libre") and prev.get("ruta") == ruta and prev.get("parser") == fc.LVTEA_PARSER) \
                or time.time() - t0 > presupuesto_s:
            continue
        b = fc.bajar(ruta, timeout=240)
        if not b:
            continue
        try:
            if not c.get("volcado") and not ruta.lower().endswith(".zip"):   # extracto para verificar el formato
                try:
                    hojas = fc.libro(b)
                    h4 = [h for h in hojas if "CUADRO" in fc.norm(h)] or list(hojas)
                    fc.volcar_hojas(hojas, DATA / "explora9", nombres=h4[:12], filas=80, cols=40)
                    c["volcado"] = ruta
                except Exception:
                    pass
            lib, reg, det, cli = fc.lvtea_cuadro4(b, fc._nombre(ruta))
            if lib or not prev.get("libre") or prev.get("parser") != fc.LVTEA_PARSER:
                c["meses"][k] = {"libre": lib, "regulado": reg, "archivo": fc._nombre(ruta), "ruta": ruta,
                                 "revision": fc._rev_lvtea(ruta), "parser": fc.LVTEA_PARSER, "detalle": det,
                                 "clientes": cli}
        except Exception as e:
            if not prev.get("libre"):
                c["meses"][k] = {"libre": None, "regulado": None, "archivo": fc._nombre(ruta), "ruta": ruta,
                                 "detalle": str(e)[:200]}
    DATA.mkdir(exist_ok=True)
    F_LVTEA.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return c


def actualizar_osinergmin(dia: dt.date, presupuesto_s=240):
    """Consumo mensual por cliente libre (RUC) del informe «Mercado Libre de Electricidad» de Osinergmin.
    Se consulta el listado una vez al día; cada mes se descarga una vez (o de nuevo si se publica una versión actualizada)."""
    try:
        c = json.loads(F_OSI.read_text(encoding="utf-8"))
    except Exception:
        c = {}
    c.setdefault("meses", {})
    t0 = time.time()
    if c.get("buscado") != dt.date.today().isoformat() or not c.get("listado"):
        diag = {}
        try:
            lst = fc.osinergmin_ml_listado(diag)
            c["listado"], c["diag"] = lst or c.get("listado") or [], diag
        except Exception as e:
            c["diag"] = {"error": str(e)[:200]}
        c["buscado"] = dt.date.today().isoformat()
    por_mes = {}
    for x in c.get("listado") or []:
        if x["mes"] not in por_mes or (x.get("id") or 0) > (por_mes[x["mes"]].get("id") or 0):
            por_mes[x["mes"]] = x
    desde = f"{dia.year - 1}-01"
    for m, x in sorted(por_mes.items(), reverse=True):
        prev = c["meses"].get(m) or {}
        if m < desde or (prev.get("id") == x.get("id") and prev.get("sum") and prev.get("v") == fc.OSI_V) \
                or time.time() - t0 > presupuesto_s:
            continue
        try:
            r = fc.S.get(x["url"], timeout=240)
            if not r.ok:
                continue
            d = fc.osinergmin_ml_clientes(r.content)
            if d and d["sum"]:
                c["meses"][d["mes"]] = {"id": x.get("id"), "archivo": x["nombre"], "sum": d["sum"], "cab": d["cab"],
                                        "v": fc.OSI_V, "total_mwh": round(sum(v[2] for v in d["sum"].values()), 1)}
        except Exception as e:
            print("Osinergmin", m, e, file=sys.stderr)
    DATA.mkdir(exist_ok=True)
    F_OSI.write_text(json.dumps(c, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return c


# Reorganizaciones societarias (otro RUC, mismo cliente): nombre normalizado → nombre a usar
ALIAS_CLIENTES = {"UNION ANDINA DE CEMENTOS": "UNACEM PERU"}


def cambios_osinergmin(dia: dt.date, n=10):
    """Mayores cambios por cliente libre (RUC) según Osinergmin: último mes con datos en ambos años y acumulado del año."""
    try:
        c = json.loads(F_OSI.read_text(encoding="utf-8")).get("meses", {})
    except Exception:
        return None
    a_, b_ = dia.year, dia.year - 1
    c = {k: v for k, v in c.items() if v.get("sum")}
    ok = [m for m in range(1, 13) if f"{a_}-{m:02d}" in c and f"{b_}-{m:02d}" in c]
    if not ok:
        a_, b_ = a_ - 1, b_ - 1
        ok = [m for m in range(1, 13) if f"{a_}-{m:02d}" in c and f"{b_}-{m:02d}" in c]
    if not ok:
        return None

    c = {k: v for k, v in c.items() if v.get("sum")}
    # código de suministro → RUC y RUC → nombre, desde los meses que traen RUC (los archivos antiguos no lo tienen)
    cod_ruc, ruc_nom, nom_ruc = {}, {}, {}
    for k in sorted(c):
        for cod, v in c[k]["sum"].items():
            if v[0]:
                cod_ruc[cod] = v[0]
                ruc_nom[v[0]] = v[1]
                nom_ruc[fc.nombre_cliente(v[1])] = v[0]

    alias_ruc = {}
    for r_, n_ in ruc_nom.items():
        nn = fc.nombre_cliente(n_)
        if nn in ALIAS_CLIENTES or nn in ALIAS_CLIENTES.values():
            alias_ruc[r_] = "A:" + ALIAS_CLIENTES.get(nn, nn)

    def clave(cod, v):
        r = v[0] or cod_ruc.get(cod) or nom_ruc.get(fc.nombre_cliente(v[1]))
        r = r or "N:" + fc.nombre_cliente(v[1])
        return alias_ruc.get(r, r)

    def suma(ks):
        out, nom = {}, {}
        for k in ks:
            for cod, v in c[k]["sum"].items():
                r = clave(cod, v)
                out[r] = out.get(r, 0.0) + v[2]
                nom[r] = r[2:] if r.startswith("A:") else (ruc_nom.get(r) or v[1])
        return out, nom

    def top(ka, kb):
        a, na = suma(ka)
        b, nb = suma(kb)
        nom = {**nb, **na}
        dif = [{"cliente": fc.nombre_cliente(nom.get(r, r)), "ruc": r if not r[:2] in ("N:", "A:") else None, "act": round(a.get(r, 0) / 1e3, 2),
                "ant": round(b.get(r, 0) / 1e3, 2), "dif": round((a.get(r, 0) - b.get(r, 0)) / 1e3, 2),
                "pct": round((a[r] / b[r] - 1) * 100, 1) if b.get(r, 0) > 0 and r in a else None} for r in set(a) | set(b)]
        sube = sorted([x for x in dif if x["dif"] > 0], key=lambda x: -x["dif"])
        baja = sorted([x for x in dif if x["dif"] < 0], key=lambda x: x["dif"])
        ta, tb = sum(a.values()), sum(b.values())
        return {"sube": sube[:n], "baja": baja[:n], "neto": round((ta - tb) / 1e3, 1), "n": len(dif),
                "act_gwh": round(ta / 1e3, 1), "ant_gwh": round(tb / 1e3, 1), "pct": round((ta / tb - 1) * 100, 1) if tb else None,
                "n_nuevos": sum(1 for x in dif if x["ant"] == 0 and x["act"] > 0),
                "n_salen": sum(1 for x in dif if x["act"] == 0 and x["ant"] > 0), "excluidas": None}
    um = max(ok)
    return {"act": a_, "ant": b_, "mes": um, "meses": ok,
            "libre": {"mes": top([f"{a_}-{um:02d}"], [f"{b_}-{um:02d}"]),
                      "acum": top([f"{a_}-{m:02d}" for m in ok], [f"{b_}-{m:02d}" for m in ok])}}


def resumen_tipo_cliente(dia: dt.date, dem=None):
    """Crecimiento mensual y acumulado (vs año anterior) de la energía de clientes libres y regulados.
    Fuente principal: LVTEA mensual del COES (Resumen, Cuadro 4). Meses aún sin LVTEA (p. ej. el mes en curso):
    IEOD, usuarios libres (DEMANDA_UL) y regulado = demanda total − libres. Solo meses completos en ambos años."""
    u, dem = leer_ul(), dem or leer_demanda()
    try:
        lv = json.loads(F_LVTEA.read_text(encoding="utf-8")).get("meses", {})
    except Exception:
        lv = {}
    meses, acum = [], {"libre": [0.0, 0.0], "regulado": [0.0, 0.0]}
    for m_ in range(1, dia.month + 1):
        n = dia.day if m_ == dia.month else calendar.monthrange(dia.year, m_)[1]
        fila = {"mes": m_, "parcial": m_ == dia.month, "dias": n}
        ka, kb = f"{dia.year}-{m_:02d}", f"{dia.year - 1}-{m_:02d}"
        la = lb = ra = rb = None
        if not fila["parcial"] and (lv.get(ka) or {}).get("libre") and (lv.get(kb) or {}).get("libre"):
            la, ra, lb, rb = lv[ka]["libre"], lv[ka]["regulado"], lv[kb]["libre"], lv[kb]["regulado"]
            fila["fuente"] = "LVTEA"
        if la and lb and ra and rb:
            fila.update({"libre": round((la / lb - 1) * 100, 1), "regulado": round((ra / rb - 1) * 100, 1),
                         "libre_gwh": round(la / 1e3, 1), "regulado_gwh": round(ra / 1e3, 1), "pct_libre": round(la / (la + ra) * 100, 1),
                         "libre_gwh_ant": round(lb / 1e3, 1), "regulado_gwh_ant": round(rb / 1e3, 1)})
            acum["libre"][0] += la; acum["libre"][1] += lb; acum["regulado"][0] += ra; acum["regulado"][1] += rb
        meses.append(fila)
    ok = [x for x in meses if "libre" in x]
    cambios = None
    if ok:
        def suma(ks, g):
            out = {}
            for k in ks:
                for n, v in ((lv.get(k) or {}).get("clientes") or {}).get(g, {}).items():
                    out[n] = out.get(n, 0.0) + v
            return out

        # distribuidoras: empresas con retiros como cliente regulado en algún mes; se excluyen del ranking de libres
        distrib = {n for v in lv.values() for n in ((v or {}).get("clientes") or {}).get("regulado", {})}

        def top(a, b, n=10, excluir=()):
            ex = {"act": round(sum(v for c, v in a.items() if c in excluir) / 1e3, 1),
                  "ant": round(sum(v for c, v in b.items() if c in excluir) / 1e3, 1)}
            a = {c: v for c, v in a.items() if c not in excluir}
            b = {c: v for c, v in b.items() if c not in excluir}
            dif = [{"cliente": c, "act": round(a.get(c, 0) / 1e3, 2), "ant": round(b.get(c, 0) / 1e3, 2),
                    "dif": round((a.get(c, 0) - b.get(c, 0)) / 1e3, 2),
                    "pct": round((a[c] / b[c] - 1) * 100, 1) if b.get(c, 0) > 0 and c in a else None}
                   for c in set(a) | set(b)]
            sube = sorted([x for x in dif if x["dif"] > 0], key=lambda x: -x["dif"])
            baja = sorted([x for x in dif if x["dif"] < 0], key=lambda x: x["dif"])
            return {"sube": sube[:n], "baja": baja[:n], "neto": round((sum(a.values()) - sum(b.values())) / 1e3, 1),
                    "n_nuevos": sum(1 for x in dif if x["ant"] == 0 and x["act"] > 0),
                    "n_salen": sum(1 for x in dif if x["act"] == 0 and x["ant"] > 0), "n": len(dif),
                    "excluidas": dict(ex, dif=round(ex["act"] - ex["ant"], 1), n=len(set(excluir) & (set(a) | set(b) | set(excluir))))
                    if excluir else None}
        um = max(x["mes"] for x in ok)
        ka = [f"{dia.year}-{x['mes']:02d}" for x in ok]
        kb = [f"{dia.year - 1}-{x['mes']:02d}" for x in ok]
        if all((lv.get(k) or {}).get("clientes") for k in ka + kb):
            cambios = {"mes": um, "meses": [x["mes"] for x in ok]}
            for g in ("libre", "regulado"):
                ex = distrib if g == "libre" else ()
                cambios[g] = {"mes": top(suma([f"{dia.year}-{um:02d}"], g), suma([f"{dia.year - 1}-{um:02d}"], g), excluir=ex),
                              "acum": top(suma(ka, g), suma(kb, g), excluir=ex)}
    return {"act": dia.year, "ant": dia.year - 1, "meses": meses, "cambios": cambios,
            "acum": {k: round((v[0] / v[1] - 1) * 100, 1) for k, v in acum.items() if v[1]} if ok else None,
            "meses_ok": [x["mes"] for x in ok], "dias_ul": sum(1 for v in u.values() if v is not None),
            "meses_lvtea": sorted(k for k, v in lv.items() if v.get("libre"))}


def leer_demanda():
    if not F_DEM.exists():
        return {}
    with F_DEM.open(encoding="utf-8") as f:
        return {dt.date.fromisoformat(r["fecha"]): {"mwh": float(r["energia_mwh"]), "n": int(r["intervalos"]),
                                                  "max": float(r["max_mw"])} for r in csv.DictReader(f)}


def guardar_demanda(dem):
    DATA.mkdir(exist_ok=True)
    with F_DEM.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "energia_mwh", "intervalos", "max_mw"])
        for d in sorted(dem):
            w.writerow([d.isoformat(), f"{dem[d]['mwh']:.1f}", dem[d]["n"], f"{dem[d]['max']:.1f}"])


def actualizar_demanda(hasta: dt.date, presupuesto_s=240):
    dem = leer_demanda()
    t0 = time.time()
    for anio in (hasta.year - 1, hasta.year):
        for mes in range(1, 13):
            d0 = dt.date(anio, mes, 1)
            if d0 > hasta:
                break
            d1 = min(dt.date(anio, mes, calendar.monthrange(anio, mes)[1]), hasta)
            dias = [d0 + dt.timedelta(days=k) for k in range((d1 - d0).days + 1)]
            if all(d in dem and dem[d]["n"] >= 48 for d in dias):
                continue
            if time.time() - t0 > presupuesto_s:
                break
            try:
                serie = fc.demanda_rango(d0, d1)
            except Exception as e:
                print("demanda", d0, e, file=sys.stderr)
                continue
            por_dia = {}
            for ts, mw in serie:
                por_dia.setdefault((ts - dt.timedelta(minutes=1)).date(), []).append(mw)
            for d, v in por_dia.items():
                if d0 <= d <= d1:
                    dem[d] = {"mwh": sum(v) * 0.5, "n": len(v), "max": max(v)}
    guardar_demanda(dem)
    return dem


def resumen_demanda(dem, dia: dt.date):
    """Energía mensual (TWh) por año, acumulado del mes día a día y comparación a la fecha."""
    act, ant = dia.year, dia.year - 1
    mensual = {act: {}, ant: {}}
    for d, v in dem.items():
        if d.year in mensual:
            mensual[d.year][d.month] = mensual[d.year].get(d.month, 0) + v["mwh"] / 1e6
    # mes en curso: comparar los mismos días del año anterior
    ndias = dia.day
    mtd = {a: sum(dem[dt.date(a, dia.month, k)]["mwh"] for k in range(1, ndias + 1)
                  if dt.date(a, dia.month, k) in dem) / 1e3 for a in (act, ant)}
    acum = {}
    for a in (act, ant):
        s, serie = 0.0, []
        for k in range(1, calendar.monthrange(a, dia.month)[1] + 1):
            d = dt.date(a, dia.month, k)
            if d in dem and (a == ant or d <= dia):
                s += dem[d]["mwh"] / 1e3
                serie.append(round(s, 2))
        acum[a] = serie
    anual = {a: sum(v for m, v in mensual[a].items() if m < dia.month) + mtd[a] / 1e3 for a in (act, ant)}
    def _ant(d):
        try:
            return d.replace(year=d.year - 1)
        except ValueError:
            return d.replace(year=d.year - 1, day=28)

    # máximas (misma fuente para ambos años: demanda ejecutada del Portal COES)
    max_dia = {act: (dem.get(dia) or {}).get("max"), ant: (dem.get(_ant(dia)) or {}).get("max")}
    max_mes = {}
    for a in (act, ant):
        ds = [d for d in dem if d.year == a and d.month == dia.month and d.day <= ndias]
        if ds:
            d = max(ds, key=lambda x: dem[x]["max"])
            max_mes[a] = {"fecha": d.isoformat(), "mw": dem[d]["max"]}
    return {"mensual": {a: {m: round(v, 4) for m, v in sorted(mensual[a].items())} for a in mensual},
            "max_dia": max_dia, "max_mes": max_mes,
            "mtd_gwh": {a: round(v, 1) for a, v in mtd.items()}, "dias": ndias, "acum_gwh": acum,
            "ytd_twh": {a: round(v, 3) for a, v in anual.items()}, "mes": dia.month, "act": act, "ant": ant}


def grafico_demanda_mensual(rd, ruta, plt):
    act, ant, mes = rd["act"], rd["ant"], rd["mes"]
    meses = list(range(1, mes + 1))
    va = [rd["mensual"][ant].get(m, 0) for m in meses]
    vb = [rd["mensual"][act].get(m, 0) for m in meses]
    va[-1] = rd["mtd_gwh"][ant] / 1e3       # mismo período del año anterior
    fig, ax = plt.subplots(figsize=(8.5, 4.2), dpi=160)
    x = range(len(meses))
    ax.bar([i - 0.2 for i in x], va, width=0.38, color=C_ANT, label=str(ant))
    ax.bar([i + 0.2 for i in x], vb, width=0.38, color=C_ACT, label=str(act))
    tope = max(va + vb) if va else 1
    for i, (a, b) in enumerate(zip(va, vb)):
        if a:
            ax.text(i, max(a, b) + tope * 0.02, f"{(b / a - 1) * 100:+.1f}%", ha="center", fontsize=7.5,
                    weight="bold", color="#202124")
    ax.set_xticks(list(x), [MESES_C[m - 1] + ("*" if m == mes else "") for m in meses], fontsize=8)
    ax.set_ylim(0, tope * 1.15)
    ax.set_ylabel("TWh", fontsize=8)
    ax.tick_params(axis="y", labelsize=7)
    ax.set_title(f"Demanda de energía del SEIN · {act} vs {ant}", fontsize=10)
    ax.grid(axis="y", alpha=0.3)
    ax.legend(fontsize=7.5, frameon=False, loc="upper left", ncol=2)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.text(0.99, 0.01, f"* {MESES_C[mes - 1]}: primeros {rd['dias']} días de cada año · Fuente: COES (demanda ejecutada)",
             ha="right", fontsize=6, color=GRIS)
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(ruta)
    plt.close(fig)
    return ruta


def grafico_demanda_acum(rd, ruta, plt):
    act, ant = rd["act"], rd["ant"]
    fig, ax = plt.subplots(figsize=(8.5, 3.8), dpi=160)
    for a, c, lw in ((ant, C_ANT, 1.8), (act, C_ACT, 2.6)):
        s = rd["acum_gwh"][a]
        if s:
            ax.plot(range(1, len(s) + 1), s, color=c, lw=lw, label=str(a), marker="o" if a == act else None, ms=3)
    a1, a0 = rd["mtd_gwh"][act], rd["mtd_gwh"][ant]
    if a0:
        ax.annotate(f"{a1:,.0f} GWh vs {a0:,.0f} GWh ({(a1 / a0 - 1) * 100:+.1f}%)", (rd["dias"], a1),
                    xytext=(-10, 12), textcoords="offset points", ha="right", fontsize=8, weight="bold", color=NAVY)
    ax.set_xlim(0.5, 31.5)
    ax.set_xlabel(f"Día de {MESES_C[rd['mes'] - 1].lower()}", fontsize=8)
    ax.set_ylabel("GWh acumulados", fontsize=8)
    ax.tick_params(labelsize=7)
    ax.set_title("Demanda acumulada del mes · mismo período del año anterior", fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7.5, frameon=False, loc="upper left")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.tight_layout()
    fig.savefig(ruta)
    plt.close(fig)
    return ruta


# --------------------------------------------------------------------------- hidro de pasada
def leer_hidro():
    """{fecha: {hora: {pasada, regulacion, eolica}}}."""
    out = {}
    if F_REC.exists():
        with F_REC.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault(dt.date.fromisoformat(r["fecha"]), {})[r["hora"]] = {
                    k: float(r[k]) for k in RECURSOS if r.get(k) not in (None, "")}
    elif F_HID.exists():
        with F_HID.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                out.setdefault(dt.date.fromisoformat(r["fecha"]), {})[r["hora"]] = {"pasada": float(r["mw"])}
    return out


def guardar_hidro(h):
    DATA.mkdir(exist_ok=True)
    with F_REC.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "hora", *RECURSOS])
        for d in sorted(h):
            for hora in sorted(h[d], key=_hm_a_horas):
                w.writerow([d.isoformat(), hora, *(f"{h[d][hora][k]:.1f}" if k in h[d][hora] else "" for k in RECURSOS)])


def _completo(dia_h):
    return len(dia_h) >= 46 and all(all(k in r for k in RECURSOS) for r in dia_h.values())


def leer_vol():
    """{fecha: {(cuenca, embalse): (prom, final)}}; un día sin embalses queda como {} (ya consultado)."""
    out = {}
    if F_VOL.exists():
        with F_VOL.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                d = out.setdefault(dt.date.fromisoformat(r["fecha"]), {})
                if r["embalse"] != "-":
                    d[(r["cuenca"], r["embalse"])] = (float(r["prom"]), float(r["final"]))
                elif r["cuenca"] != "-v2":      # marca antigua de "no publicado": se vuelve a intentar
                    out.pop(dt.date.fromisoformat(r["fecha"]), None)
    return out


def guardar_vol(v):
    DATA.mkdir(exist_ok=True)
    with F_VOL.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "cuenca", "embalse", "prom", "final"])
        for d in sorted(v):
            if not v[d]:
                w.writerow([d.isoformat(), "-v2", "-", "", ""])
            for (c, e), (pr, fi) in sorted(v[d].items()):
                w.writerow([d.isoformat(), c, e, f"{pr:.5f}", f"{fi:.5f}"])


def leer_hc():
    """{fecha: {central: (empresa, pasada MWh, regulacion MWh)}}; día sin datos = {} (consultado)."""
    out = {}
    if F_HC.exists():
        with F_HC.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                d = out.setdefault(dt.date.fromisoformat(r["fecha"]), {})
                if r["central"] != "-":
                    d[r["central"]] = (r["empresa"], float(r["pasada"]), float(r["regulacion"]))
    return out


def guardar_hc(c):
    DATA.mkdir(exist_ok=True)
    with F_HC.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "central", "empresa", "pasada", "regulacion"])
        for d in sorted(c):
            if not c[d]:
                w.writerow([d.isoformat(), "-", "", "", ""])
            for n, (e, pa, re_) in sorted(c[d].items()):
                w.writerow([d.isoformat(), n, e, f"{pa:.2f}", f"{re_:.2f}"])


def leer_ger():
    out = {}
    if F_GER.exists():
        with F_GER.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                d = out.setdefault(dt.date.fromisoformat(r["fecha"]), {})
                if r["tipo"]:
                    d[(r["tipo"], r["central"])] = float(r["mwh"] or 0)
    return out


def guardar_ger(g):
    DATA.mkdir(exist_ok=True)
    with F_GER.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "tipo", "central", "mwh"])
        for d in sorted(g):
            for (t, c), v in sorted(g[d].items()):
                w.writerow([d.isoformat(), t, c, f"{v:.1f}"])
            if not g[d]:
                w.writerow([d.isoformat(), "", "", ""])        # día consultado sin solares/eólicas


def leer_pmax():
    try:
        return json.loads(F_PMAX.read_text(encoding="utf-8"))
    except Exception:
        return {"centrales": {}, "dias": []}


def _pmax_de(hojas, d, pm):
    """Acumula el MW máximo por central (solo días del año en curso y el anterior)."""
    try:
        x = fc.pmax_centrales(hojas)
    except Exception:
        return
    if not x:
        return
    for (t, c), mw in x.items():
        k = f"{t}|{c}"
        e = pm["centrales"].get(k)
        if not e or mw > e["mw"]:
            pm["centrales"][k] = {"tipo": t, "central": c, "mw": mw, "fecha": d.isoformat()}
    pm["dias"] = sorted(set(pm.get("dias", [])) | {d.isoformat()})[-60:]


def guardar_pmax(pm):
    DATA.mkdir(exist_ok=True)
    F_PMAX.write_text(json.dumps(pm, ensure_ascii=False, indent=1), encoding="utf-8")


def pmax_de_central(nombre, tipo, pm=None):
    """MW máximo registrado de una central (tipo: pasada/regulacion → Hidro, eolica, solar)."""
    pm = pm or leer_pmax()
    t = {"pasada": "Hidro", "regulacion": "Hidro", "eolica": "Eólica", "solar": "Solar"}.get(tipo, tipo)
    cand = [e for e in pm.get("centrales", {}).values() if e["tipo"] == t]
    k = fc._clave_unidad(fc.clave_central(nombre))
    exacta = [e for e in cand if fc._clave_unidad(fc.clave_central(e["central"])) == k]
    if exacta:
        return max(exacta, key=lambda e: e["mw"])
    parecidas = [e for e in cand if fc.misma_central(nombre, e["central"])]
    return parecidas[0] if len(parecidas) == 1 else None


def _hc_de(hojas):
    return {n: (x["empresa"], x["pasada"], x["regulacion"]) for n, x in fc.hidro_por_central(hojas).items()}


def leer_hu():
    out = {}
    if F_HU.exists():
        with F_HU.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                d = out.setdefault(dt.date.fromisoformat(r["fecha"]), {})
                if r["min"] != "-":
                    d[int(r["min"])] = float(r["mw"])
    return out


def guardar_hu(u):
    DATA.mkdir(exist_ok=True)
    with F_HU.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["fecha", "min", "mw"])
        for d in sorted(u):
            if not u[d]:
                w.writerow([d.isoformat(), "-", ""])
            for k in sorted(u[d]):
                w.writerow([d.isoformat(), k, f"{u[d][k]:.2f}"])


BARRA_HU, BARRA_MAT = "Huanchor 50", "Matucana"


def precio_huanchor(hist, tc):
    """{fecha operativa: {minuto fin: (USD/MWh, "H"|"M")}} con prioridad por intervalo
    Huanchor 50 kV -> Matucana. Intervalo sin ninguna de las dos = ausente (no se rellena)."""
    out = {}
    for t, r in hist.items():
        v, src = r.get(BARRA_HU), "H"
        if not isinstance(v, (int, float)):
            v, src = r.get(BARRA_MAT), "M"
        if not isinstance(v, (int, float)):
            continue
        u = t - dt.timedelta(minutes=1)
        out.setdefault(u.date(), {})[u.hour * 60 + u.minute + 1] = (v / tc, src)
    return out


def _titulo_precio(e_h, e_m, parcial):
    if e_h > 0 and e_m == 0:
        t = "Precio capturado · Huanchor 50 kV"
    elif e_m > 0 and e_h == 0:
        t = "Precio capturado estimado · referencia Matucana"
    elif e_h > 0 and e_m > 0:
        t = "Precio capturado estimado · Huanchor / Matucana"
    else:
        return "Precio capturado · sin dato disponible"
    return t + (" (parcial)" if parcial else "")


def resumen_huanchor(dia: dt.date, hist, tc, diag=None):
    """Producción de CH Huanchor en el mes vs año anterior, perfil del día y valorización referencial
    con el CMg de Huanchor 50 kV (o Matucana si falta ese intervalo). Santa Rosa NO se usa."""
    hc, hu = leer_hc(), leer_hu()
    pr_all = precio_huanchor(hist, tc)

    def mwh(d):
        x = hc.get(d, {}).get(CENTRAL_PROPIA)
        return round(x[1] + x[2], 2) if x else None

    diario = []
    tot = {"e": 0.0, "e_h": 0.0, "e_m": 0.0, "ing": 0.0, "n_int": 0, "n_h": 0, "n_m": 0, "n_sin": 0}
    for k in range(1, dia.day + 1):
        d = dt.date(dia.year, dia.month, k)
        perf, pr = hu.get(d) or {}, pr_all.get(d) or {}
        e = sum(v for v in perf.values()) * 0.5                       # MWh del perfil 30 min
        e_h = sum(perf[m] for m in perf if m in pr and pr[m][1] == "H") * 0.5
        e_m = sum(perf[m] for m in perf if m in pr and pr[m][1] == "M") * 0.5
        ing = sum(perf[m] * pr[m][0] for m in perf if m in pr) * 0.5
        n_sin = sum(1 for m in range(30, 1441, 30) if m not in pr)
        if perf:
            tot["e"] += e; tot["e_h"] += e_h; tot["e_m"] += e_m; tot["ing"] += ing
            tot.setdefault("dias_perfil", []).append(d)
        elif mwh(d):
            tot["e"] += mwh(d)                     # día sin perfil 30 min: energía sin valorizar
            tot.setdefault("dias_sin_perfil", []).append(k)
        n_h = sum(1 for x in pr.values() if x[1] == "H")
        n_m = sum(1 for x in pr.values() if x[1] == "M")
        tot["n_int"] += 48; tot["n_h"] += n_h; tot["n_m"] += n_m; tot["n_sin"] += n_sin
        e_val = e_h + e_m
        diario.append({
            "dia": k, "mwh": mwh(d), "mwh_ant": mwh(_un_anio_antes(d)),
            "cmg": round(sum(x[0] for x in pr.values()) / len(pr), 2) if pr else None,
            "capturado": round(ing / e_val, 2) if e_val > 0 else None,
            "ingreso": round(ing, 0) if e_val > 0 else None,
            "energia_30": round(e, 1) if perf else None,
            "e_h": round(e_h, 1), "e_m": round(e_m, 1),
            "cobertura": round(e_val / e * 100, 1) if e > 0 else None,
            "n_h": n_h, "n_m": n_m, "n_sin": n_sin,
        })
    con = [x for x in diario if x["mwh"] is not None and x["mwh_ant"] is not None]
    e_val = tot["e_h"] + tot["e_m"]
    cobertura = round(e_val / tot["e"] * 100, 1) if tot["e"] > 0 else None
    parcial = bool(tot["e"] > 0 and e_val < tot["e"] - 1e-6)
    # promedio de la misma referencia en los mismos días valorizados (todas sus medias horas con precio)
    precios_mes = [x[0] for d in tot.get("dias_perfil", []) for x in (pr_all.get(d) or {}).values()]
    perfil = hu.get(dia) or {}
    pd_ = pr_all.get(dia) or {}
    usadas = (diag or {}).get("usadas") or {}
    return {
        "central": CENTRAL_PROPIA, "mes": dia.month, "act": dia.year, "ant": dia.year - 1,
        "barra_hu": usadas.get(BARRA_HU), "barra_mat": usadas.get(BARRA_MAT),
        "candidatas": (diag or {}).get("candidatas") or {}, "diag_fecha": (diag or {}).get("actualizado"),
        "diario": diario,
        "mes_mwh": round(sum(x["mwh"] for x in con), 1), "mes_mwh_ant": round(sum(x["mwh_ant"] for x in con), 1),
        "dias_comp": len(con),
        "titulo_precio": _titulo_precio(tot["e_h"], tot["e_m"], parcial),
        "capturado_mes": round(tot["ing"] / e_val, 2) if e_val > 0 else None,
        "ingreso_mes": round(tot["ing"], 0) if e_val > 0 else None,
        "energia_perfil": round(tot["e"], 1), "energia_h": round(tot["e_h"], 1), "energia_m": round(tot["e_m"], 1),
        "energia_sin": round(tot["e"] - e_val, 1),
        "pct_h": round(tot["e_h"] / tot["e"] * 100, 1) if tot["e"] > 0 else None,
        "pct_m": round(tot["e_m"] / tot["e"] * 100, 1) if tot["e"] > 0 else None,
        "cobertura": cobertura, "parcial": parcial,
        # promedio simple de la MISMA referencia (Huanchor->Matucana) en todas las medias horas con precio
        "cmg_ref_mes": round(sum(precios_mes) / len(precios_mes), 2) if precios_mes else None,
        "int_total": tot["n_int"], "int_h": tot["n_h"], "int_m": tot["n_m"], "int_sin": tot["n_sin"],
        "dias_capturado": sum(1 for x in diario if x["capturado"] is not None),
        "dias_sin_perfil": tot.get("dias_sin_perfil", []), "dias_mes": dia.day,
        "perfil": [[m, perfil.get(m), round(pd_[m][0], 2) if m in pd_ else None, pd_[m][1] if m in pd_ else None]
                   for m in range(30, 1441, 30)],
        "dia_mwh": mwh(dia), "dia_mwh_ant": mwh(_un_anio_antes(dia)),
    }


def _agregar_centrales(c, fechas):
    tot = {}
    for d in fechas:
        for n_anio, f in ((0, d), (1, _un_anio_antes(d))):
            for n, (e, pa, re_) in c[f].items():
                t = tot.setdefault(n, {"central": n, "empresa": e, "act": 0.0, "ant": 0.0, "pasada": 0.0, "regulacion": 0.0})
                t["act" if n_anio == 0 else "ant"] += pa + re_
                if n_anio == 0:
                    t["pasada"] += pa
                    t["regulacion"] += re_
                    t["empresa"] = e or t["empresa"]
    filas = []
    for t in tot.values():
        t["act"], t["ant"] = round(t["act"] / 1000, 3), round(t["ant"] / 1000, 3)       # GWh
        t["delta"] = round(t["act"] - t["ant"], 3)
        t["var_pct"] = (t["act"] / t["ant"] - 1) * 100 if t["ant"] else None
        t["tipo"] = "Regulación" if t["regulacion"] > t["pasada"] else "Pasada"
        t["central"] = " ".join(w.upper() if w.upper() in ("II", "III", "IV", "VI", "VII", "HER") else w
                                for w in t["central"].split()).replace("Canon", "Cañón").replace("Restitucion", "Restitución")
        for k in ("pasada", "regulacion"):
            t.pop(k)
        filas.append(t)
    filas.sort(key=lambda t: t["delta"])
    return filas, round(sum(t["act"] for t in filas), 2), round(sum(t["ant"] for t in filas), 2)


def cargar_oc(hoy: dt.date, max_s=120):
    """Lista del COES de unidades/centrales con conformidad de operación comercial (Excel «OC de centrales y unidades
    de generación»), leída como registros con fecha y MW. Se refresca como máximo una vez por semana."""
    try:
        c = json.loads(F_OC.read_text(encoding="utf-8"))
    except Exception:
        c = {}
    viejo = c.get("metodo") != fc.VERSION_FC or not c.get("registros")
    if not c.get("fecha") or (hoy - dt.date.fromisoformat(c["fecha"])).days >= 7 or viejo:
        diag = {}
        lista = fc.operacion_comercial_coes(max_s=max_s, diag=diag, volcar=DATA / "explora10")
        regs = []
        for x in lista:
            if "OPERACI" in fc.norm(x["ruta"]) and x["archivo"].lower().endswith((".xlsx", ".xls", ".xlsm")):
                b = fc.bajar(x["ruta"], timeout=240)
                if not b:
                    continue
                try:
                    hojas = fc.libro(b)
                    fc.volcar_hojas(hojas, DATA / "explora10" / "oc_xlsx", nombres=list(hojas)[:4], filas=60, cols=30)
                    regs += fc.oc_excel(hojas)
                    diag["excel"] = {"archivo": x["archivo"], "hojas": list(hojas)[:10], "registros": len(regs)}
                except Exception as e:
                    diag["excel_error"] = str(e)[:200]
        c = {"fecha": hoy.isoformat(), "metodo": fc.VERSION_FC, "lista": lista or c.get("lista") or [],
             "registros": regs or c.get("registros") or [], "diag": diag}
        DATA.mkdir(exist_ok=True)
        F_OC.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    return c.get("registros") or []


def cambios_centrales(anio: int, mes: int, hasta_dia: int, oc=None, umbral=0.01):
    """Centrales que generaron en el período y no en el mismo período del año anterior (y al revés),
    por tecnología: pasada, regulacion, eolica, solar. Usa los días con datos en ambos años.
    Agrega la potencia máxima registrada (MW) de cada central nueva y su publicación de operación comercial."""
    hc, gr, pm = leer_hc(), leer_ger(), leer_pmax()
    pares = [(dt.date(anio, mes, k), _un_anio_antes(dt.date(anio, mes, k))) for k in range(1, hasta_dia + 1)]
    out = {}

    def armar(tot_a, tot_b, clave, n):
        sa, sb = sum(tot_a.values()), sum(tot_b.values())
        lim = max(sa, sb) * umbral
        ya = vistas_ant.get(clave, set())          # generaron algún día del año anterior (cualquier mes registrado)
        nuevas = [{"central": c, "mwh": round(v, 1)} for c, v in sorted(tot_a.items(), key=lambda x: -x[1])
                  if v > lim and tot_b.get(c, 0) <= 0.5 and c not in ya]
        paradas = [{"central": c, "mwh": round(v, 1)} for c, v in sorted(tot_a.items(), key=lambda x: -x[1])
                   if v > lim and tot_b.get(c, 0) <= 0.5 and c in ya]
        sin = [{"central": c, "mwh_ant": round(v, 1)} for c, v in sorted(tot_b.items(), key=lambda x: -x[1])
               if v > lim and tot_a.get(c, 0) <= 0.5]
        for x in nuevas:
            p = pmax_de_central(x["central"], clave, pm)
            if p:
                x["mw_max"] = p["mw"]
            x["mw_medio"] = round(x["mwh"] / (24 * n), 1)
        for x in nuevas + sin:
            hit = fc.oc_de_central(x["central"], oc or [], desde=f"{anio - 2}-01-01")
            if hit:
                x["oc"] = hit
                if x in nuevas and hit.get("mw"):
                    x["mw_oc"] = hit["mw"]
        # también nuevas: centrales que entraron en operación comercial (lista OC del COES) después del inicio
        # del mismo mes del año anterior, aunque entonces ya generaran en pruebas
        ini_ant, fin_per = dt.date(anio - 1, mes, 1).isoformat(), pares[-1][0].isoformat()
        ya_n = {x["central"] for x in nuevas}
        for c_, v in sorted(tot_a.items(), key=lambda x: -x[1]):
            if v <= lim or c_ in ya_n:
                continue
            hit = fc.oc_de_central(c_, oc or [], desde=f"{anio - 2}-01-01")
            if hit and ini_ant <= hit["fecha"] <= fin_per:
                x = {"central": c_, "mwh": round(v, 1), "mwh_ant": round(tot_b.get(c_, 0), 1), "oc": hit,
                     "por_oc": True, "mw_medio": round(v / (24 * n), 1)}
                if hit.get("mw"):
                    x["mw_oc"] = hit["mw"]
                p_ = pmax_de_central(c_, clave, pm)
                if p_:
                    x["mw_max"] = p_["mw"]
                nuevas.append(x)
                paradas[:] = [y for y in paradas if y["central"] != c_]
        out[clave] = {"nuevas": nuevas, "sin_gen": sin, "sin_gen_ant": paradas, "dias": n,
                      "mw_nuevas": round(sum(x.get("mw_oc") or x.get("mw_max") or 0 for x in nuevas), 1),
                      "desde": pares[0][0].isoformat(), "hasta": max(d for d, _ in pares).isoformat()}

    vistas_ant = {"pasada": set(), "regulacion": set(), "eolica": set(), "solar": set()}
    for d, x in hc.items():
        if d.year == anio - 1:
            for c, y in x.items():
                if (y[1] or 0) + (y[2] or 0) > 0.5:
                    vistas_ant["pasada"].add(c)
                    vistas_ant["regulacion"].add(c)
    for d, x in gr.items():
        if d.year == anio - 1:
            for (tt, c), v in x.items():
                if v > 0.5:
                    vistas_ant["solar" if tt == "Solar" else "eolica"].add(c)
    ph = [(d, e) for d, e in pares if d in hc and e in hc]
    if ph:
        for k, idx in (("pasada", 1), ("regulacion", 2)):
            ta, tb = {}, {}
            for d, e in ph:
                for c, x in hc[d].items():
                    ta[c] = ta.get(c, 0) + x[idx]
                for c, x in hc[e].items():
                    tb[c] = tb.get(c, 0) + x[idx]
            armar(ta, tb, k, len(ph))
    pg = [(d, e) for d, e in pares if d in gr and e in gr]
    if pg:
        for k, t in (("eolica", "Eólica"), ("solar", "Solar")):
            ta, tb = {}, {}
            for d, e in pg:
                for (tt, c), v in gr[d].items():
                    if tt == t:
                        ta[c] = ta.get(c, 0) + v
                for (tt, c), v in gr[e].items():
                    if tt == t:
                        tb[c] = tb.get(c, 0) + v
            armar(ta, tb, k, len(pg))
    return out


def resumen_centrales(dia: dt.date):
    """Energía hidráulica por central en lo que va del mes (y en el día evaluado) vs el año anterior."""
    c = leer_hc()
    dias = [k for k in range(1, dia.day + 1)
            if c.get(dt.date(dia.year, dia.month, k)) and c.get(_un_anio_antes(dt.date(dia.year, dia.month, k)))]
    if not dias:
        return None
    filas, ta, tb = _agregar_centrales(c, [dt.date(dia.year, dia.month, k) for k in dias])
    out = {"dias": len(dias), "desde": dias[0], "hasta": dias[-1], "mes": dia.month, "act": dia.year,
           "ant": dia.year - 1, "centrales": filas, "total_act": ta, "total_ant": tb, "dia": None}
    if c.get(dia) and c.get(_un_anio_antes(dia)):
        fd, da, db = _agregar_centrales(c, [dia])
        out["dia"] = {"fecha": dia.isoformat(), "centrales": fd, "total_act": da, "total_ant": db}
    return out


def _un_anio_antes(d: dt.date, n=1):
    try:
        return d.replace(year=d.year - n)
    except ValueError:            # 29 de febrero
        return d.replace(year=d.year - n, day=28)


ANIOS_VOL = 3             # años anteriores a comparar en los volúmenes diarios


def _clave_emb(e):
    """Nombre de embalse comparable entre años (el COES cambia prefijos y mayúsculas)."""
    s = fc.norm(e)
    for w in ("EMBALSE", "EMBALSES", "PRESA", "RESERVORIO", "LAGO", "PULMON", "COMPENSACION"):
        s = s.replace(w, " ")
    return "".join(ch for ch in s if ch.isalnum())


def _vol_de(hojas):
    return {(r["cuenca"], r["embalse"]): (r["prom"], r["final"]) for r in fc.volumenes_dia(hojas)}


def actualizar_hidro(dia: dt.date, hojas_dia=None, presupuesto_s=600):
    """Rellena hidro de pasada (mes actual y mismo mes del año anterior) y volúmenes diarios de embalses
    (últimos VENTANA_VOL días y mismas fechas del año anterior) con una sola descarga del IEOD por día."""
    h, v, hc, hu, ul, gr = leer_hidro(), leer_vol(), leer_hc(), leer_hu(), leer_ul(), leer_ger()
    pm = leer_pmax()
    if hojas_dia:
        _ul_de(hojas_dia, dia, ul)
        _pmax_de(hojas_dia, dia, pm)
        gr[dia] = fc.energia_ger(hojas_dia)
        x = fc.recursos_dia(hojas_dia)
        if x:
            h[dia] = x
        y = _vol_de(hojas_dia)
        if y:
            v[dia] = y
        z = _hc_de(hojas_dia)
        if z:
            hc[dia] = z
        w = fc.despacho_unidad(hojas_dia)
        if w:
            hu[dia] = w
    act = [dt.date(dia.year, dia.month, k) for k in range(1, dia.day + 1)]
    ant = [dt.date(dia.year - 1, dia.month, k) for k in range(1, calendar.monthrange(dia.year - 1, dia.month)[1] + 1)]
    vact = [dia - dt.timedelta(days=k) for k in range(VENTANA_VOL)]
    vant = [_un_anio_antes(d, n) for n in range(1, ANIOS_VOL + 1) for d in vact]
    falta_h = {d for d in act + ant if d not in h or not _completo(h[d])}
    falta_v = {d for d in vact + vant if d not in v}
    falta_c = {d for d in act + [_un_anio_antes(x) for x in act] if d not in hc} | {d for d in act if d not in hu}
    # mes anterior completo (ambos años) para la comparación de centrales nuevas o sin generación
    fin_ant = dia.replace(day=1) - dt.timedelta(days=1)
    mant = [dt.date(fin_ant.year, fin_ant.month, k) for k in range(1, fin_ant.day + 1)]
    falta_g = {d for d in act + ant + mant + [_un_anio_antes(x) for x in mant] if d not in gr}
    falta_c |= {d for d in mant + [_un_anio_antes(x) for x in mant] if d not in hc}
    # días guardados antes de sumar las filas repetidas de una central (Cerro del Águila / Chaglla quedaban solo
    # con su pequeña central de pasada): se vuelven a leer
    viejo = lambda d: any(n in hc.get(d, {}) and hc[d][n][2] == 0 for n in ("Cerro Del Aguila", "Chaglla"))
    falta_c |= {d for d in act + [_un_anio_antes(x) for x in act] + mant + [_un_anio_antes(x) for x in mant] if viejo(d)}
    # potencia máxima por central: últimos días disponibles del año en curso (referencia de capacidad)
    falta_p = {d for d in [dia - dt.timedelta(days=k) for k in range(1, 8)] if d.isoformat() not in pm.get("dias", [])}
    orden = list(dict.fromkeys(vact[:3] + act[::-1] + vact + vant + ant + sorted(falta_g, reverse=True)
                               + sorted(falta_p, reverse=True)))
    t0 = time.time()
    for d in orden:
        if d not in falta_h and d not in falta_v and d not in falta_c and d not in falta_g and d not in falta_p:
            continue
        if time.time() - t0 > presupuesto_s:
            break
        try:
            hojas = fc.ieod_dia(d)
            if not hojas:
                if d < dia - dt.timedelta(days=5):
                    v.setdefault(d, {})      # no publicado: no reintentar en cada corrida
                continue
            x = fc.recursos_dia(hojas)
            if x:
                h[d] = x
            v[d] = _vol_de(hojas)
            hc[d] = _hc_de(hojas)
            if d.year == dia.year:
                hu[d] = fc.despacho_unidad(hojas)
            _ul_de(hojas, d, ul)
            gr[d] = fc.energia_ger(hojas)
            if d.year >= dia.year - 1:
                _pmax_de(hojas, d, pm)
        except Exception as e:
            print("IEOD diario", d, e, file=sys.stderr)
    guardar_hidro(h)
    guardar_vol(v)
    guardar_hc(hc)
    guardar_hu(hu)
    guardar_ul(ul)
    guardar_ger(gr)
    guardar_pmax(pm)
    pend = [d for d in act + ant if d not in h]
    return h, pend


def resumen_vol(dia: dt.date):
    """Volumen útil diario por cuenca (suma de los embalses que el IEOD reporta a diario) vs el año anterior.
    Chaglla es de regulación horaria: se usa el promedio del día; en el resto, el volumen al cierre del día."""
    v = leer_vol()
    out = {}
    for cuenca in sorted({c for d in v.values() for c, _ in d}):
        dias = sorted(d for d in v if d <= dia and any(c == cuenca for c, _ in v[d]))
        if not dias:
            continue
        ult = dias[-1]
        embs = sorted(e for c, e in v[ult] if c == cuenca)
        claves = [_clave_emb(e) for e in embs]
        k = 0 if cuenca == "Chaglla" else 1

        def valores(d):
            return {_clave_emb(e): x[k] for (c, e), x in v.get(d, {}).items() if c == cuenca}

        def total(d):
            x = valores(d)
            if not x or any(c not in x for c in claves):
                return None
            return round(sum(x[c] for c in claves), 3)

        series = {}
        for n in range(0, ANIOS_VOL + 1):
            pts = []
            for i in range(VENTANA_VOL - 1, -1, -1):
                d = ult - dt.timedelta(days=i)
                y = total(_un_anio_antes(d, n) if n else d)
                if y is not None:
                    pts.append([d.isoformat(), y])
            if pts:
                series[str(ult.year - n)] = pts
        t1, t0 = total(ult), total(_un_anio_antes(ult))
        x0 = valores(_un_anio_antes(ult))
        out[cuenca] = {
            "fecha": ult.isoformat(), "embalses": embs, "medida": "promedio del día" if k == 0 else "cierre del día",
            "total": t1, "anterior": t0, "var_pct": (t1 / t0 - 1) * 100 if t1 is not None and t0 else None,
            "detalle": [[e, round(v[ult][(cuenca, e)][k], 3),
                         round(x0[c], 3) if c in x0 else None] for e, c in zip(embs, claves)],
            "serie": series,
        }
    return out


def resumen_hidro(h, dia: dt.date, clave="pasada"):
    act, ant = dia.year, dia.year - 1
    diario = {a: {} for a in (act, ant)}
    serie = {a: [] for a in (act, ant)}
    for a in (act, ant):
        for k in range(1, calendar.monthrange(a, dia.month)[1] + 1):
            d = dt.date(a, dia.month, k)
            if d in h and (a == ant or d <= dia):
                hs = [x for x in sorted(h[d], key=_hm_a_horas) if clave in h[d][x]]
                if not hs:
                    continue
                diario[a][k] = round(sum(h[d][x][clave] for x in hs) / len(hs), 1)
                serie[a] += [[round(k - 1 + _hm_a_horas(x) / 24, 4), h[d][x][clave]] for x in hs]
    mtd = {}
    for a in (act, ant):
        vals = [v for k, v in diario[a].items() if k <= dia.day]
        mtd[a] = round(sum(vals) / len(vals), 1) if vals else None
    # perfil horario: promedio de cada media hora en los mismos días (1..dia.day) de ambos años
    perfil = {}
    for a in (act, ant):
        acc = {}
        for x, v in serie[a]:
            n = round(x * 48)                          # media hora absoluta: 1 = 00:30 del día 1
            if (n - 1) // 48 + 1 <= dia.day and isinstance(v, (int, float)):
                acc.setdefault((n - 1) % 48 + 1, []).append(v)
        perfil[str(a)] = [round(sum(acc[i]) / len(acc[i]), 1) if acc.get(i) else None for i in range(1, 49)]
    perfil["horas"] = [f"{(i * 30) // 60:02d}:{(i * 30) % 60:02d}" if i < 48 else "24:00" for i in range(1, 49)]
    return {"diario": diario, "serie": serie, "mtd": mtd, "act": act, "ant": ant, "mes": dia.month, "dias": dia.day,
            "clave": clave, "perfil": perfil}


NOMBRES_REC = {"pasada": "Generación hidroeléctrica de pasada", "regulacion": "Generación hidroeléctrica de embalse (regulación)",
               "eolica": "Generación eólica"}


def grafico_hidro(rh, ruta, plt):
    act, ant = rh["act"], rh["ant"]
    fig, ax = plt.subplots(figsize=(8.5, 4.2), dpi=160)
    for a, c in ((ant, C_ANT), (act, C_ACT)):
        s = rh["serie"][a]
        if s:
            ax.plot([p[0] + 1 for p in s], [p[1] for p in s], color=c, lw=0.6, alpha=0.25)
        d = rh["diario"][a]
        if d:
            ks = sorted(d)
            ax.plot([k + 0.5 for k in ks], [d[k] for k in ks], color=c, lw=2.4 if a == act else 1.8,
                    marker="o", ms=3, label=f"{a} · promedio diario")
    m1, m0 = rh["mtd"][act], rh["mtd"][ant]
    sub = ""
    if m1 and m0:
        sub = f"Promedio a la fecha: {m1:,.0f} MW ({act}) vs {m0:,.0f} MW ({ant}) · {(m1 / m0 - 1) * 100:+.0f}%"
    ax.set_xlim(1, 32)
    ax.set_xticks([k + 0.5 for k in range(1, 32, 2)], [str(k) for k in range(1, 32, 2)], fontsize=7)
    ax.tick_params(axis="y", labelsize=7)
    ax.set_ylim(bottom=0)
    ax.set_ylabel("MW", fontsize=8)
    ax.set_xlabel(f"Día de {MESES_C[rh['mes'] - 1].lower()} (líneas tenues: cada 30 min)", fontsize=8)
    ax.set_title(f"{NOMBRES_REC.get(rh.get('clave', 'pasada'))}\n{sub}", fontsize=9.5)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=7.5, frameon=False, loc="lower left", ncol=2)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    fig.text(0.99, 0.01, "Fuente: COES – IEOD (potencia por tipo de recurso)", ha="right", fontsize=6, color=GRIS)
    fig.tight_layout(rect=(0, 0.02, 1, 1))
    fig.savefig(ruta)
    plt.close(fig)
    return ruta


# --------------------------------------------------------------------------- embalses semanales
def etiqueta_semana(txt):
    """'SEMANAL N° 42 (17.09.2026 - 23.10.2026)' → 'Semana 42 · 17/10 al 23/10/2026' (el COES a veces trae mal el inicio)."""
    import re
    if not txt:
        return txt
    m = re.search(r"(\d+)\D+(\d{1,2})\.(\d{1,2})\.(\d{4})\s*-\s*(\d{1,2})\.(\d{1,2})\.(\d{4})", txt)
    if not m:
        return txt
    n, *f = m.groups()
    fin = dt.date(int(f[5]), int(f[4]), int(f[3]))
    ini = fin - dt.timedelta(days=6)
    return f"Semana {int(n)} · {ini:%d/%m} al {fin:%d/%m/%Y}"


def actualizar_embalses(hoy: dt.date):
    previo = json.loads(F_EMB.read_text(encoding="utf-8")) if F_EMB.exists() else None
    if (previo and (hoy - dt.date.fromisoformat(previo["consultado"])).days < 2 and previo.get("bloques")
            and "caudales" in previo):
        return previo
    try:
        semana, hojas = fc.informe_semanal_reciente()
        bloques = fc.embalses_semanales(hojas) if hojas else []
        caudales = fc.caudales_semanales(hojas) if hojas else []
    except Exception as e:
        print("embalses semanales", e, file=sys.stderr)
        semana, bloques, caudales = None, [], []
    if not bloques:
        return previo or {"semana": None, "bloques": [], "caudales": [], "consultado": hoy.isoformat()}

    def txt(bs):
        return [{**b, "anios": {str(a): {str(k): v for k, v in s.items()} for a, s in b["anios"].items()}} for b in bs]

    datos = {"semana": semana, "consultado": hoy.isoformat(), "bloques": txt(bloques), "caudales": txt(caudales)}
    DATA.mkdir(exist_ok=True)
    F_EMB.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    return datos


def _caudal_cuenca(emb, cuenca):
    """Caudal natural semanal de la cuenca (hoja 5.4). Si hay varios tramos (Mantaro) se suman semana a semana."""
    bs = [b for b in emb.get("caudales") or [] if b.get("cuenca") == cuenca]
    if not bs:
        return None
    anios = {}
    for a in sorted({a for b in bs for a in b["anios"]}, key=int):
        sems = set.intersection(*[set(b["anios"].get(a, {})) for b in bs])
        if sems:
            anios[a] = {k: round(sum(b["anios"][a][k] for b in bs), 3) for k in sorted(sems, key=int)}
    if not anios:
        return None
    act = max(anios, key=int)
    sem = max(int(k) for k in anios[act])
    v1, v0 = anios[act].get(str(sem)), anios.get(str(int(act) - 1), {}).get(str(sem))
    return {"titulos": [b["titulo"] for b in bs], "anios": anios, "semana": sem, "actual": v1, "anterior": v0,
            "var_pct": (v1 / v0 - 1) * 100 if v1 is not None and v0 else None}


def cuencas_seleccionadas(emb, diario=None):
    """Bloques de las cuencas de interés, en orden, con comparación de la última semana vs año anterior y,
    si el IEOD reporta a diario una parte representativa del volumen de la cuenca, el dato diario."""
    diario = diario or {}
    orden = [c for c, _ in fc.CUENCAS_SEMANAL]
    out = []
    for b in sorted([b for b in emb.get("bloques", []) if b.get("cuenca")], key=lambda b: orden.index(b["cuenca"])):
        anios = sorted(b["anios"], key=int)
        act = anios[-1]
        sem = max(int(k) for k in b["anios"][act])
        v1 = b["anios"][act].get(str(sem))
        ant = str(int(act) - 1)
        v0 = b["anios"].get(ant, {}).get(str(sem))
        centrales = fc.CENTRALES_CUENCA.get(b["cuenca"], [])
        di = diario.get(b["cuenca"])
        if di and di["total"] is not None and v1:
            di = {**di, "cobertura": di["total"] / v1}
            # Rímac/Santa: el IEOD solo trae reservorios de regulación horaria (las lagunas van en el semanal)
            if b["cuenca"] != "Chaglla" and di["cobertura"] < 0.5:
                di = {**di, "representativo": False}
            else:
                di = {**di, "representativo": True}
        out.append({**b, "semana": sem, "actual": v1, "anterior": v0, "caudal": _caudal_cuenca(emb, b["cuenca"]),
                    "var_pct": (v1 / v0 - 1) * 100 if v1 is not None and v0 else None,
                    "centrales": centrales, "mw_total": round(sum(mw for _, mw in centrales), 1),
                    "diario": di, "solo_diario": False})
    return out


def _semanal(ax, anios_dict, estilos, unidad):
    anios = sorted(anios_dict, key=int)[-4:]
    for j, a in enumerate(anios):
        c, lw, ls = estilos[j + (4 - len(anios))]
        s = anios_dict[a]
        ks = sorted(int(k) for k in s)
        ax.plot(ks, [s[str(k)] for k in ks], color=c, lw=lw, ls=ls, label=a,
                marker="o" if j == len(anios) - 1 else None, ms=1.8)
    ax.set_xlim(1, 53)
    ax.set_ylim(bottom=0)
    ax.tick_params(labelsize=6)
    ax.grid(alpha=0.3)
    ax.set_ylabel(unidad, fontsize=6.5)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    return anios


def grafico_embalses(cuencas, ruta, plt):
    """Una fila por cuenca: caudal natural semanal (izquierda), volumen útil semanal (centro) y centrales."""
    if not cuencas:
        return None
    n = len(cuencas)
    alto = 2.35 * n + 0.6
    fig = plt.figure(figsize=(8.5, alto), dpi=160)
    gs = fig.add_gridspec(n, 3, width_ratios=[1.55, 1.55, 0.85], hspace=0.62, wspace=0.22)
    estilos = {0: (C_23, 0.9, "--"), 1: (C_24, 1.1, "-"), 2: (C_ANT, 1.6, "-"), 3: (C_ACT, 2.3, "-")}
    for idx, cu in enumerate(cuencas):
        nom = "Embalse Chaglla (río Huallaga)" if cu["cuenca"] == "Chaglla" else f"Cuenca del río {cu['cuenca']}"
        # caudal natural
        axq = fig.add_subplot(gs[idx, 0])
        q = cu.get("caudal")
        if q:
            anios = _semanal(axq, q["anios"], estilos, "m3/s")
            var = f" ({q['var_pct']:+.0f}% vs {int(anios[-1]) - 1})" if q.get("var_pct") is not None else ""
            axq.set_title(f"$\\bf{{{nom.replace(' ', '~')}}}$\nCaudal natural · sem {q['semana']}: {q['actual']:,.1f} m3/s{var}",
                          fontsize=7.2, loc="left", color=NAVY)
            axq.legend(fontsize=5.6, frameon=False, loc="upper right", ncol=2)
        else:
            axq.axis("off")
            axq.set_title(f"$\\bf{{{nom.replace(' ', '~')}}}$", fontsize=7.2, loc="left", color=NAVY)
            axq.text(0.5, 0.5, "Caudal natural no publicado", ha="center", va="center", fontsize=7, color=GRIS)
        # volumen útil
        ax = fig.add_subplot(gs[idx, 1])
        anios = _semanal(ax, cu["anios"], estilos, "Hm3")
        var = f" ({cu['var_pct']:+.0f}% vs {int(anios[-1]) - 1})" if cu["var_pct"] is not None else ""
        ax.set_title(f"\nVolumen útil · sem {cu['semana']}: {cu['actual']:,.1f} Hm3{var}", fontsize=7.2, loc="left")
        di = cu.get("diario") or {}
        if di.get("representativo") and di.get("total") is not None:
            vd = f" ({di['var_pct']:+.0f}%)" if di.get("var_pct") is not None else ""
            ax.text(0.02, 0.04, f"Diario {dt.date.fromisoformat(di['fecha']):%d/%m}: {di['total']:,.1f} Hm3{vd}",
                    transform=ax.transAxes, fontsize=5.8, color=NAVY,
                    bbox=dict(boxstyle="round,pad=0.2", fc="white", ec="#d0d4dc"))
        if idx == n - 1:
            axq.set_xlabel("Semana del año", fontsize=6.5)
            ax.set_xlabel("Semana del año", fontsize=6.5)
        tx = fig.add_subplot(gs[idx, 2])
        tx.axis("off")
        if cu["centrales"]:
            lineas = [f"• {c} – {mw:g} MW" for c, mw in cu["centrales"]]
            tx.text(0.02, 0.98, "Centrales:", fontsize=6.8, weight="bold", color=NAVY, va="top")
            tx.text(0.02, 0.86, "\n".join(lineas), fontsize=5.9, color="#202124", va="top", linespacing=1.3)
            tx.text(0.02, 0.0, f"TOTAL = {cu['mw_total']:,.1f} MW", fontsize=6.8, weight="bold", color=NAVY,
                    va="bottom", bbox=dict(boxstyle="round,pad=0.3", fc="#fff3c4", ec="none"))
    h, l = ax.get_legend_handles_labels()
    fig.legend(h, l, fontsize=7, frameon=False, loc="lower left", ncol=4, bbox_to_anchor=(0.06, 0.0))
    fig.text(0.99, 0.005, "Fuente: COES – Informe de Evaluación Semanal (5.2 volúmenes, 5.4 caudales) e IEOD (dato diario)",
             ha="right", fontsize=5.8, color=GRIS)
    fig.subplots_adjust(left=0.07, right=0.99, top=1 - 0.42 / alto, bottom=0.62 / alto)
    fig.savefig(ruta)
    plt.close(fig)
    return ruta
