"""Rotación y antigüedad del inventario a 12 meses, por artículo.

Misma metodología del tablero «Inventarios ALDC» (repo Inventarios_, ``motor_lifo.calcular_indicadores_12_meses``),
alimentada por el libro de movimientos de esta aplicación en lugar del histórico mensual en Excel:

* Meses disponibles: desde el mes del primer movimiento registrado hasta el mes de corte. La ventana son los
  últimos 12 (o todos, si aún no hay 12). Si el artículo tuvo su primer stock (o, sin stock, su primer
  registro) hace menos de 6 meses, la ventana empieza en ese mes.
* Inventario promedio = suma del valor del inventario al cierre de cada mes de la ventana ÷ meses de la ventana.
  Si el valor de un cierre está entre −1 y 1, se usa el costo de las entradas de ese mes (como el original).
* CMV (costo de la mercancía consumida) = |valor de los consumos de la ventana|: salidas y consumos de producción,
  netos de las devoluciones a almacén. Traslados y ajustes no cuentan.
* Rotación = CMV ÷ inventario promedio. Días de rotación = (meses de la ventana × 30) ÷ rotación.
* Antigüedad, en este orden (solo con los últimos 12 meses):
    1. sin stock positivo pero con consumo → 0 a 3 meses;
    2. inventario promedio y CMV en cero → «Sin movimientos» (el original dice 0 a 3 meses);
    3. con CMV y días calculados → por días (90 / 180 / 360);
    4. sin CMV pero con primer stock → por meses desde el primer stock;
    5. sin stock ni CMV, con registros → por meses desde el primer registro.

Diferencias con el original (decisiones de este repositorio):
* Se calcula por artículo con todas sus bodegas, no por bodega.
* Un artículo sin inventario valorizado ni consumo (regla 2, o sin ningún movimiento) sale «Sin movimientos» y no
  «0 a 3 meses»: el original lo clasifica como de alta rotación, lo que engaña al pedir.
* El valor es el del libro (con o sin IVA según ``[inventario] iva_en_costo``; por defecto con IVA, como el original).
* No hay «stock inicial» anterior al primer mes: la carga inicial es un movimiento más dentro de su mes.
* Las bodegas en consignación valen cero en el libro, así que un artículo que solo se mueve en consignación no
  tiene rotación por valor.
"""

from __future__ import annotations

from datetime import date, datetime

import numpy as np
import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import StockMovement
from ..status import EXIT_TYPES, ENTRY_TYPES, MovementType

EPS = 1e-7
MESES_ANALISIS = 12
DIAS_POR_MES = 30
MESES_REFERENCIA_RECIENTE = 6
LIMITE_COSTE_REEMPLAZO = 1.0

AGE_0_3 = "Entre 0 y 3 meses"
AGE_4_6 = "Entre 4 y 6 meses"
AGE_7_12 = "Entre 7 y 12 meses"
AGE_12 = "Mayor a 12 meses"
AGE_NONE = "Sin movimientos"

CONSUMPTION_TYPES = [int(t) for t in EXIT_TYPES] + [int(MovementType.BUILD), int(MovementType.RETURN)]
ENTRY_COST_TYPES = [int(t) for t in ENTRY_TYPES] + [int(MovementType.OPENING), int(MovementType.BULK_LOAD)]


def _by_cuts(values: np.ndarray, c1: float, c2: float, c3: float) -> np.ndarray:
    return np.select([values <= c1, values <= c2, values <= c3], [AGE_0_3, AGE_4_6, AGE_7_12], default=AGE_12)


def _empty(part_ids: list[int]) -> dict[int, dict]:
    return {pid: {"rotacion": None, "dias_rotacion": None, "antiguedad": AGE_NONE, "inventario_promedio": 0.0,
                  "cmv": 0.0, "meses": 0, "ultima_entrada": None, "dias_ultima_entrada": None}
            for pid in part_ids}


def rotation_indicators(session: Session, part_ids: list[int], *, as_of: date | None = None) -> dict[int, dict]:
    """Indicadores a 12 meses de cada artículo pedido.

    Devuelve ``{part_id: {rotacion, dias_rotacion, antiguedad, inventario_promedio, cmv, meses,
    ultima_entrada, dias_ultima_entrada}}``. ``rotacion`` y ``dias_rotacion`` son ``None`` cuando no se pueden
    calcular (sin inventario o sin consumo).
    """
    from .reports import ledger_frame  # import diferido: reports importa servicios que no hacen falta aquí

    part_ids = sorted({int(p) for p in part_ids})
    out = _empty(part_ids)
    if not part_ids:
        return out
    as_of = as_of or date.today()
    first = session.scalar(select(func.min(StockMovement.date)))
    if first is None:
        return out
    first = first.date() if isinstance(first, datetime) else first
    if first > as_of:
        return out
    months = pd.period_range(pd.Period(first, "M"), pd.Period(as_of, "M"), freq="M")
    n_m = len(months)
    k = min(MESES_ANALISIS, n_m)

    # Con muchos artículos (p. ej. el reporte de existencias) se lee el libro completo y se filtra aquí: una lista
    # IN de miles de ids es más lenta que leerlo todo.
    df = ledger_frame(session, date_to=as_of, part_ids=part_ids if len(part_ids) <= 500 else None)
    df = df[df["part_id"].isin(part_ids)]
    if df.empty:
        return out
    df["mes"] = df["fecha"].dt.to_period("M")
    pids = sorted(df["part_id"].unique())

    def monthly(frame: pd.DataFrame, col: str) -> np.ndarray:
        if frame.empty:
            return np.zeros((len(pids), n_m))
        p = frame.pivot_table(index="part_id", columns="mes", values=col, aggfunc="sum")
        return p.reindex(index=pids, columns=months, fill_value=0.0).fillna(0.0).to_numpy(dtype=float)

    qty_m = monthly(df, "cantidad")
    val_m = monthly(df, "valor")
    stock = qty_m.cumsum(axis=1)                       # existencia al cierre de cada mes
    coste = val_m.cumsum(axis=1)                       # valor del inventario al cierre de cada mes
    entries = df[df["tipo"].isin(ENTRY_COST_TYPES) & (df["cantidad"] > 0)]
    costo_entrada = monthly(entries, "valor")
    costo_salida = monthly(df[df["tipo"].isin(CONSUMPTION_TYPES)], "valor")  # negativo: consumo
    df["uno"] = 1.0
    registro = monthly(df, "uno") > 0

    n = len(pids)
    idx = np.arange(n_m)
    periods = np.array([m.year * 12 + m.month for m in months])
    last = periods[-1]
    inicio_12 = n_m - k
    en_12 = idx >= inicio_12

    stock_pos = stock > EPS
    hay_stock = stock_pos.any(axis=1)
    hay_registro = registro.any(axis=1)
    primer_idx = np.where(hay_stock, stock_pos.argmax(axis=1),
                          np.where(hay_registro, registro.argmax(axis=1), -1))
    meses_desde = np.where(primer_idx >= 0, last - periods[np.clip(primer_idx, 0, None)] + 1, 0)

    reciente = (primer_idx >= 0) & (meses_desde < MESES_REFERENCIA_RECIENTE)
    inicio = np.where(reciente, primer_idx, inicio_12)
    ventana = idx[None, :] >= inicio[:, None]
    divisor = np.maximum(ventana.sum(axis=1), 1)
    dias_periodo = divisor * DIAS_POR_MES

    coste_usado = np.where(np.abs(coste) <= LIMITE_COSTE_REEMPLAZO, costo_entrada, coste)
    inv_prom = (coste_usado * ventana).sum(axis=1) / divisor
    cmv = np.abs((costo_salida * ventana).sum(axis=1))

    rot = np.full(n, np.nan)
    m_rot = inv_prom > EPS
    rot[m_rot] = cmv[m_rot] / inv_prom[m_rot]
    dias = np.full(n, np.nan)
    m_dias = ~np.isnan(rot) & (rot > EPS)
    dias[m_dias] = dias_periodo[m_dias] / rot[m_dias]

    tuvo_stock_12 = stock_pos[:, en_12].any(axis=1)
    tuvo_consumo_12 = (np.abs(costo_salida[:, en_12]) > EPS).any(axis=1)
    age = np.select(
        [~tuvo_stock_12 & tuvo_consumo_12,
         (np.abs(inv_prom) <= EPS) & (cmv <= EPS),
         (cmv > EPS) & ~np.isnan(dias),
         hay_stock,
         meses_desde > 0],
        [AGE_0_3, AGE_NONE, _by_cuts(np.nan_to_num(dias), 90, 180, 360),
         _by_cuts(meses_desde, 3, 6, 12), _by_cuts(meses_desde, 3, 6, 12)],
        default=AGE_0_3).astype(object)

    last_entry = entries.groupby("part_id")["fecha"].max() if not entries.empty else pd.Series(dtype=object)
    for i, pid in enumerate(pids):
        le = last_entry.get(pid)
        le_date = le.date() if le is not None and pd.notna(le) else None
        out[int(pid)] = {
            "rotacion": None if np.isnan(rot[i]) else float(rot[i]),
            "dias_rotacion": None if np.isnan(dias[i]) else float(dias[i]),
            "antiguedad": str(age[i]),
            "inventario_promedio": float(inv_prom[i]),
            "cmv": float(cmv[i]),
            "meses": int(divisor[i]),
            "ultima_entrada": le_date,
            "dias_ultima_entrada": (as_of - le_date).days if le_date else None,
        }
    return out
