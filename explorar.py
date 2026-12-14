#!/usr/bin/env python3
"""Explorador (modo=explora): despacho ejecutado por unidad (IEOD, hoja DESPACHO_EJECUTADO) de varios días,
para comparar central por central (p. ej. viernes 11 vs sábado 12/12/2026)."""
import datetime as dt
import json
from pathlib import Path

import fuentes_coes as fc

OUT = Path("data") / "explora17"
DIAS = [dt.date(2026, 12, 5), dt.date(2026, 12, 11), dt.date(2026, 12, 12)]


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    res = {"paginas": {}}
    for d in DIAS:
        info = {}
        try:
            fecha, hojas = fc.descargar_ieod(d, dias_atras=1, solo={"DESPACHO_EJECUTADO", "HOP"})
            info["fecha"] = str(fecha)
            if fecha == d and hojas:
                du = fc.despacho_unidades(hojas)
                info["status"] = 200
                info["unidades"] = len(du)
                salida = {u: {"empresa": x["empresa"], "tipo": x["tipo"],
                              "mw": [x["mw"].get(30 * (k + 1)) for k in range(48)]} for u, x in du.items()}
                (OUT / f"despacho_{d.isoformat()}.json").write_text(json.dumps(salida, ensure_ascii=False),
                                                                     encoding="utf-8")
                fc.volcar_hojas(hojas, OUT / d.isoformat(), nombres=["HOP"], filas=400, cols=30)
        except Exception as e:
            info["error"] = str(e)[:300]
        res["paginas"][d.isoformat()] = info
    (OUT / "resumen.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return res
