"""Reportes de inventario y requisiciones.

Todos los datos de cantidades y valores salen del libro de movimientos (`stock_movement_line`), los de
requisiciones de sus tablas y de su bitácora de estados. Ningún reporte guarda cálculos propios.
Cada función devuelve un DataFrame con columnas en español listo para mostrar o exportar.
"""

from __future__ import annotations

import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from ..models import (
    Company, CostCenter, Part, PartCategory, PurchaseOrderLine, Requisition, StockLocation, StockMovement,
    StockMovementLine, User,
)
from ..status import EXIT_TYPES, MovementType, req_group
from ..status import RequisitionStatus as R
from .parts import descendant_ids, stock_totals
from .requisitions import delivered_by_line, purchase_orders_of
from .warehouses import company_label, ownership_label, warehouse_map

CONSUMPTION_TYPES = [int(t) for t in EXIT_TYPES] + [int(MovementType.BUILD)]


def _start(d: date | None) -> datetime | None:
    return datetime.combine(d, time.min) if d else None


def _end(d: date | None) -> datetime | None:
    return datetime.combine(d + timedelta(days=1), time.min) if d else None


def _category_ids(session: Session, category_id: int | None) -> list[int] | None:
    return descendant_ids(session, PartCategory, category_id) if category_id else None


# ---------------------------------------------------------------- base: el libro
def ledger_frame(session: Session, *, date_to: date | None = None, part_ids: list[int] | None = None,
                 category_id: int | None = None, location_id: int | None = None,
                 company_id: int | None = None) -> pd.DataFrame:
    """Renglones del libro (hasta `date_to` inclusive) con sus datos de documento, artículo y ubicación.

    `company_id` deja solo los renglones de bodegas de esa empresa propia (propias y de consignación)."""
    Loc = aliased(StockLocation)
    q = (select(StockMovementLine.id.label("line_id"), StockMovement.id.label("movement_id"),
                StockMovement.date.label("fecha"), StockMovement.reference.label("documento"),
                StockMovement.type.label("tipo"), StockMovement.created_by.label("responsable"),
                StockMovement.delivered_by.label("entrega"), StockMovement.received_by.label("recibe"),
                StockMovement.notes.label("notas"), Part.id.label("part_id"), Part.IPN.label("codigo"),
                Part.name.label("articulo"), Part.units.label("unidad"), Part.category_id.label("category_id"),
                Loc.id.label("location_id"), StockMovementLine.quantity.label("cantidad"),
                StockMovementLine.unit_cost.label("costo"), StockMovementLine.value.label("valor"),
                StockMovementLine.tax_amount.label("iva"), StockMovementLine.requisition_line_id.label("req_line"),
                StockMovement.cost_center_id.label("cc_id"), StockMovement.work_order.label("ot"),
                StockMovement.requisition_id.label("req_id"))
         .join(StockMovement, StockMovementLine.movement_id == StockMovement.id)
         .join(Part, StockMovementLine.part_id == Part.id)
         .outerjoin(Loc, StockMovementLine.location_id == Loc.id))
    if date_to:
        q = q.where(StockMovement.date < _end(date_to))
    if part_ids:
        q = q.where(Part.id.in_(part_ids))
    cats = _category_ids(session, category_id)
    if cats is not None:
        q = q.where(Part.category_id.in_(cats))
    if location_id:
        q = q.where(Loc.id.in_(descendant_ids(session, StockLocation, location_id)))
    df = pd.DataFrame(session.execute(q.order_by(StockMovement.date, StockMovementLine.id)).mappings().all())
    if df.empty:
        return pd.DataFrame(columns=["line_id", "movement_id", "fecha", "documento", "tipo", "responsable", "entrega",
                                     "recibe", "notas", "part_id", "codigo", "articulo", "unidad", "category_id",
                                     "location_id", "cantidad", "costo", "valor", "iva", "req_line", "cc_id", "ot",
                                     "req_id", "bodega_id", "bodega", "consignacion", "empresa_id", "empresa"])
    for c in ("cantidad", "costo", "valor", "iva"):
        df[c] = df[c].astype(float)
    df["fecha"] = pd.to_datetime(df["fecha"])
    whs = warehouse_map(session)
    found = [whs.get(int(lid)) if pd.notna(lid) else None for lid in df["location_id"]]
    df["bodega_id"] = [w.id if w is not None else None for w in found]
    df["bodega"] = [w.name if w is not None else "" for w in found]
    df["consignacion"] = [bool(w is not None and w.consignment_supplier_id) for w in found]
    df["empresa_id"] = [w.owner_company_id if w is not None else None for w in found]
    df["empresa"] = [company_label(w) for w in found]
    if company_id:
        df = df[df["empresa_id"] == company_id].reset_index(drop=True)
    return df


def _loc_paths(session: Session) -> dict[int, str]:
    return {loc.id: loc.pathstring for loc in session.scalars(select(StockLocation))}


def _cat_paths(session: Session) -> dict[int, str]:
    return {c.id: c.pathstring for c in session.scalars(select(PartCategory))}


# ---------------------------------------------------------------- kardex
def kardex(session: Session, date_from: date | None, date_to: date | None, *, part_ids: list[int] | None = None,
           category_id: int | None = None, types: list[int] | None = None,
           company_id: int | None = None) -> pd.DataFrame:
    """Movimientos por artículo con saldo acumulado en cantidad y valor (costo promedio ponderado).

    Con `company_id` el saldo es el de esa empresa propia (cada empresa lleva su costo); sin ella, el total.

    El saldo se calcula con TODOS los movimientos; el filtro por tipo solo oculta filas, para que el saldo
    mostrado siempre sea el real.
    """
    df = ledger_frame(session, date_to=date_to, part_ids=part_ids, category_id=category_id, company_id=company_id)
    if df.empty:
        return pd.DataFrame()
    df = df.sort_values(["part_id", "fecha", "line_id"])
    df["saldo"] = df.groupby("part_id")["cantidad"].cumsum()
    df["saldo_valor"] = df.groupby("part_id")["valor"].cumsum()
    locs = _loc_paths(session)
    rows = []
    for pid, g in df.groupby("part_id", sort=False):
        before = g[g["fecha"] < _start(date_from)] if date_from else g.iloc[0:0]
        within = g[g["fecha"] >= _start(date_from)] if date_from else g
        first = g.iloc[0]
        if date_from:
            rows.append({"Fecha": _start(date_from), "Documento": "", "Tipo": "Saldo anterior",
                         "Código": first["codigo"] or "", "Artículo": first["articulo"], "Empresa": "",
                         "Bodega": "", "Ubicación": "",
                         "Entrada": None, "Salida": None,
                         "Saldo": float(before["cantidad"].sum()), "Costo unitario": None,
                         "Valor movimiento": None, "Saldo valorizado": float(before["valor"].sum()),
                         "Responsable": ""})
        if types:
            within = within[within["tipo"].isin(types)]
        for r in within.itertuples():
            rows.append({"Fecha": r.fecha, "Documento": r.documento, "Tipo": MovementType.label_of(r.tipo),
                         "Código": r.codigo or "", "Artículo": r.articulo, "Empresa": r.empresa,
                         "Bodega": r.bodega, "Ubicación": locs.get(r.location_id, ""),
                         "Entrada": r.cantidad if r.cantidad > 0 else None,
                         "Salida": -r.cantidad if r.cantidad < 0 else None, "Saldo": r.saldo,
                         "Costo unitario": r.costo, "Valor movimiento": r.valor, "Saldo valorizado": r.saldo_valor,
                         "Responsable": r.responsable})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- inventario actual y mensual
def _status(qty: float, minimum: float) -> str:
    if qty <= 0:
        return "Agotado"
    if minimum and qty < minimum:
        return "Bajo mínimo"
    return "OK"


def current_inventory(session: Session, *, category_id: int | None = None, location_id: int | None = None,
                      by_location: bool = False, include_zero: bool = False,
                      company_id: int | None = None) -> pd.DataFrame:
    """Existencia y valor actuales por referencia (o por referencia y ubicación) según el libro.

    El valor por ubicación se calcula con el costo promedio de la parte PROPIA en la empresa de esa bodega
    (provisional: el método definitivo está pendiente de Contabilidad). `company_id` limita a una empresa propia. La mercancía en bodegas de consignación se muestra con valor cero
    y aparte («En consignación»): no es inventario de la empresa. «Disponible» excluye ítems en cuarentena,
    perdidos, destruidos o rechazados.
    """
    parts_q = select(Part).where(Part.virtual.is_(False))
    cats = _category_ids(session, category_id)
    if cats is not None:
        parts_q = parts_q.where(Part.category_id.in_(cats))
    parts = {p.id: p for p in session.scalars(parts_q)}
    catp, locs, avail = _cat_paths(session), _loc_paths(session), stock_totals(session)
    allp = ledger_frame(session, category_id=category_id, company_id=company_id)
    own = allp[~allp["consignacion"].astype(bool)] if not allp.empty else allp
    tot = own.groupby("part_id")[["cantidad", "valor"]].sum() if not own.empty else pd.DataFrame()
    avg = {pid: (r.valor / r.cantidad if r.cantidad > 0 else 0.0) for pid, r in tot.iterrows()}
    # costo promedio por artículo y empresa (cada empresa lleva el suyo)
    own_c = own.assign(emp=own["empresa_id"].fillna(0).astype(int)) if not own.empty else own
    tot_c = own_c.groupby(["part_id", "emp"])[["cantidad", "valor"]].sum() if not own.empty else pd.DataFrame()
    avg_c = {k: (r.valor / r.cantidad if r.cantidad > 0 else 0.0) for k, r in tot_c.iterrows()}
    df = ledger_frame(session, category_id=category_id, location_id=location_id, company_id=company_id) \
        if location_id else allp
    keys = ["part_id", "location_id"] if by_location else ["part_id"]
    if not df.empty:
        df = df.assign(consig_qty=df["cantidad"].where(df["consignacion"].astype(bool), 0.0))
        agg = df.groupby(keys)[["cantidad", "valor", "consig_qty"]].sum().reset_index()
    else:
        agg = pd.DataFrame(columns=keys + ["cantidad", "valor", "consig_qty"])
    whs = warehouse_map(session)
    rows, seen = [], set()
    for r in agg.itertuples():
        p = parts.get(r.part_id)
        if p is None:
            continue
        seen.add(r.part_id)
        qty = float(r.cantidad)
        if not include_zero and abs(qty) < 1e-9:
            continue
        minimum = float(p.minimum_stock or 0)
        row = {"Código": p.IPN or "", "Artículo": p.name, "Categoría": catp.get(p.category_id, ""), "Unidad": p.units}
        consig_qty = float(r.consig_qty)
        if by_location:
            wh = whs.get(int(r.location_id)) if pd.notna(r.location_id) else None
            emp = (wh.owner_company_id or 0) if wh is not None else 0
            cost = 0.0 if (wh is not None and wh.consignment_supplier_id) else avg_c.get((p.id, emp), 0.0)
            row.update({"Empresa": company_label(wh), "Bodega": wh.name if wh else "",
                        "Propiedad": ownership_label(wh),
                        "Ubicación": locs.get(r.location_id, ""), "Existencia": qty,
                        "Costo promedio": cost, "Valor": qty * cost})
        else:
            loc_wh = whs.get(location_id) if location_id else None
            loc_emp = (loc_wh.owner_company_id or 0) if loc_wh is not None else 0
            value = float(r.valor) if not location_id else (qty - consig_qty) * avg_c.get((p.id, loc_emp), 0.0)
            row.update({"Existencia": qty, "En consignación": consig_qty,
                        "Disponible": float(avail.get(p.id, 0)) if not location_id else None,
                        "Costo promedio": avg.get(p.id, 0.0), "Valor": value, "Mínimo": minimum,
                        "Estado": _status(qty, minimum)})
        rows.append(row)
    if include_zero and not by_location and not location_id:
        for pid, p in parts.items():
            if pid not in seen and p.active:
                minimum = float(p.minimum_stock or 0)
                rows.append({"Código": p.IPN or "", "Artículo": p.name, "Categoría": catp.get(p.category_id, ""),
                             "Unidad": p.units, "Existencia": 0.0, "En consignación": 0.0, "Disponible": 0.0,
                             "Costo promedio": 0.0,
                             "Valor": 0.0, "Mínimo": minimum, "Estado": _status(0, minimum)})
    out = pd.DataFrame(rows)
    return out.sort_values(["Artículo"] + (["Ubicación"] if by_location else [])) if not out.empty else out


def month_ends(date_from: date, date_to: date) -> list[date]:
    out, y, m = [], date_from.year, date_from.month
    while (y, m) <= (date_to.year, date_to.month):
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        out.append(min(nxt - timedelta(days=1), date.today()))
        y, m = nxt.year, nxt.month
    return out


def monthly_inventory(session: Session, date_from: date, date_to: date, *,
                      category_id: int | None = None, company_id: int | None = None) -> pd.DataFrame:
    """Existencias y valoración al cierre de cada mes (el mes en curso, al día de hoy), de una empresa o total."""
    if date_from > date_to:
        raise ValueError("La fecha inicial es posterior a la final.")
    df = ledger_frame(session, date_to=date_to, category_id=category_id, company_id=company_id)
    if df.empty:
        return pd.DataFrame()
    catp = _cat_paths(session)
    info = df.drop_duplicates("part_id").set_index("part_id")
    rows = []
    for end in month_ends(date_from, date_to):
        upto = df[df["fecha"] < _end(end)]
        upto = upto.assign(own_qty=upto["cantidad"].where(~upto["consignacion"].astype(bool), 0.0))
        g = upto.groupby("part_id")[["cantidad", "valor", "own_qty"]].sum()
        for pid, r in g.iterrows():
            if abs(r.cantidad) < 1e-9 and abs(r.valor) < 1e-6:
                continue
            i = info.loc[pid]
            rows.append({"Mes": end.strftime("%Y-%m"), "Cierre": end, "Código": i.codigo or "",
                         "Artículo": i.articulo, "Categoría": catp.get(i.category_id, ""), "Unidad": i.unidad,
                         "Existencia": float(r.cantidad), "En consignación": float(r.cantidad - r.own_qty),
                         "Costo promedio": float(r.valor / r.own_qty) if r.own_qty > 0 else 0.0,
                         "Valor": float(r.valor)})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- histórico de movimientos (por documento)
def movement_history(session: Session, date_from: date | None, date_to: date | None, *,
                     types: list[int] | None = None, responsible: str = "") -> pd.DataFrame:
    q = select(StockMovement).order_by(StockMovement.date.desc(), StockMovement.id.desc())
    if date_from:
        q = q.where(StockMovement.date >= _start(date_from))
    if date_to:
        q = q.where(StockMovement.date < _end(date_to))
    if types:
        q = q.where(StockMovement.type.in_(types))
    if responsible:
        q = q.where(StockMovement.created_by == responsible)
    rows = []
    for mv in session.scalars(q):
        rows.append({"Documento": mv.reference, "Fecha": mv.date, "Tipo": MovementType.label_of(mv.type),
                     "Responsable": mv.created_by, "Proveedor": mv.supplier.name if mv.supplier else "",
                     "OC": mv.purchase_order.reference if mv.purchase_order else "", "Factura": mv.invoice_number,
                     "Requisición": mv.requisition.reference if mv.requisition else "", "Entrega": mv.delivered_by,
                     "Recibe": mv.received_by, "Renglones": len(mv.lines),
                     "Unidades": float(sum(Decimal(ln.quantity) for ln in mv.lines)),
                     "Valor": float(sum(Decimal(ln.value) for ln in mv.lines)),
                     "IVA": float(mv.tax_total), "Soportes": len(mv.attachments), "Notas": mv.notes})
    return pd.DataFrame(rows)


def responsibles(session: Session) -> list[str]:
    return sorted(set(session.scalars(select(StockMovement.created_by))))


# ---------------------------------------------------------------- análisis de existencias
def stock_analysis(session: Session, date_from: date, date_to: date, *, category_id: int | None = None,
                   company_id: int | None = None) -> pd.DataFrame:
    """Existencia, estado (agotado / bajo mínimo), salidas del periodo y rotación / antigüedad a 12 meses.

    Salidas del periodo = consumo en unidades: las salidas de bodega (y, en bases antiguas, los despachos de venta y
    consumos de producción que haya en el libro). No cuenta traslados ni ajustes. Días de cobertura = existencia ÷
    salidas diarias del periodo.

    La rotación, los días de rotación y la antigüedad son los de ``services.rotation`` al cierre de `date_to` (la
    misma cifra que se ve al pedir en requisiciones y órdenes de compra), no del periodo elegido. Con `company_id`,
    existencia y salidas son de esa empresa; la rotación sigue siendo la del artículo en todas las bodegas.
    """
    from .rotation import rotation_indicators

    df = ledger_frame(session, date_to=date_to, category_id=category_id, company_id=company_id)
    parts_q = select(Part).where(Part.active.is_(True), Part.virtual.is_(False))
    cats = _category_ids(session, category_id)
    if cats is not None:
        parts_q = parts_q.where(Part.category_id.in_(cats))
    catp = _cat_paths(session)
    days = max((date_to - date_from).days + 1, 1)
    parts = list(session.scalars(parts_q))
    rot = rotation_indicators(session, [p.id for p in parts], as_of=date_to)
    rows = []
    for p in parts:
        g = df[df["part_id"] == p.id] if not df.empty else df
        closing = float(g["cantidad"].sum()) if not g.empty else 0.0
        per = g[(g["fecha"] >= _start(date_from)) & g["tipo"].isin(CONSUMPTION_TYPES) & (g["cantidad"] < 0)] \
            if not g.empty else g
        out = float(-per["cantidad"].sum()) if not per.empty else 0.0
        r = rot[p.id]
        daily = out / days
        rows.append({"Código": p.IPN or "", "Artículo": p.name, "Categoría": catp.get(p.category_id, ""),
                     "Unidad": p.units, "Existencia": closing, "Mínimo": float(p.minimum_stock or 0),
                     "Estado": _status(closing, float(p.minimum_stock or 0)), "Salidas del periodo": out,
                     "Días de cobertura": closing / daily if daily > 0 else None,
                     "Rotación 12 meses": r["rotacion"], "Días de rotación": r["dias_rotacion"],
                     "Antigüedad": r["antiguedad"]})
    out_df = pd.DataFrame(rows)
    if out_df.empty:
        return out_df
    return out_df.sort_values(["Salidas del periodo", "Artículo"], ascending=[False, True])


# ---------------------------------------------------------------- consumos por centro de costo y consignación
def consumption_detail(session: Session, date_from: date | None, date_to: date | None, *,
                       consignment_only: bool = False, supplier_id: int | None = None,
                       cost_center_id: int | None = None, company_id: int | None = None) -> pd.DataFrame:
    """Renglones de consumo (salidas) del periodo con su centro de costo, OT, requisición y bodega.

    Las devoluciones a almacén salen con cantidad y valor negativos, así el consumo queda neto de lo devuelto.

    Con `consignment_only` solo salen las salidas de bodegas en consignación (para validar la factura mensual del
    proveedor); `supplier_id` filtra por dueño de la consignación.
    """
    df = ledger_frame(session, date_to=date_to, company_id=company_id)
    if df.empty:
        return pd.DataFrame()
    # las devoluciones a almacén (DEV-…) llevan el centro de costo de su salida y restan del consumo
    df = df[(df["tipo"].isin(CONSUMPTION_TYPES) & (df["cantidad"] < 0)) | (df["tipo"] == int(MovementType.RETURN))]
    if date_from:
        df = df[df["fecha"] >= _start(date_from)]
    whs = warehouse_map(session)
    owner = {lid: (w.consignment_supplier_id if w is not None else None) for lid, w in whs.items()}
    if consignment_only:
        df = df[df["consignacion"].astype(bool)]
    if supplier_id:
        df = df[[pd.notna(b) and owner.get(int(b)) == supplier_id for b in df["bodega_id"]]]
    if cost_center_id:
        df = df[df["cc_id"] == cost_center_id]
    if df.empty:
        return pd.DataFrame()
    ccs = {c.id: c for c in session.scalars(select(CostCenter))}
    sups = {c.id: c.name for c in session.scalars(select(Company))}
    reqs = dict(session.execute(select(Requisition.id, Requisition.reference)).all())
    rows = []
    for r in df.itertuples():
        cc = ccs.get(int(r.cc_id)) if pd.notna(r.cc_id) else None
        wh = whs.get(int(r.bodega_id)) if pd.notna(r.bodega_id) else None
        area = cc.area.name if cc is not None and cc.area is not None else (
            cc.name if cc is not None and cc.kind == "area" else "")
        rows.append({"Fecha": r.fecha, "Documento": r.documento,
                     "Requisición": reqs.get(int(r.req_id), "") if pd.notna(r.req_id) else "",
                     "Centro de costo": cc.code if cc else "", "Nombre centro de costo": cc.name if cc else "",
                     "Área": area, "Centro contable": cc.accounting_center if cc else "", "OT": r.ot or "",
                     "Código": r.codigo or "", "Artículo": r.articulo,
                     "Unidad": r.unidad, "Empresa": r.empresa, "Bodega": r.bodega,
                     "Propiedad": ownership_label(wh), "Proveedor consignación": sups.get(wh.consignment_supplier_id, "") if wh else "",
                     "Cantidad": -r.cantidad, "Valor": -r.valor, "Recibe": r.recibe})
    return pd.DataFrame(rows).sort_values(["Fecha", "Documento"]).reset_index(drop=True)


def service_receipts(session: Session, date_from: date | None, date_to: date | None) -> pd.DataFrame:
    """Servicios recibidos a satisfacción en el periodo, con su centro de costo y valor.

    SUPUESTO (pregunta N): el valor es cantidad × precio de la orden de servicio, antes de IVA (la OS no guarda IVA).
    """
    from ..models import ServiceReceipt

    q = select(ServiceReceipt)
    if date_from:
        q = q.where(ServiceReceipt.received_on >= date_from)
    if date_to:
        q = q.where(ServiceReceipt.received_on <= date_to)
    rows = []
    for r in session.scalars(q.order_by(ServiceReceipt.received_on, ServiceReceipt.id)):
        ln = r.po_line
        price = Decimal(ln.purchase_price) if ln.purchase_price is not None else Decimal(0)
        req = ln.requisition_line.requisition.reference if ln.requisition_line else ""
        rows.append({"Fecha": r.received_on, "Orden": ln.order.reference, "Requisición": req,
                     "Proveedor": ln.order.supplier.name, "Código": ln.supplier_part.part.IPN or "",
                     "Servicio": ln.supplier_part.part.name,
                     "Centro de costo": r.cost_center.code if r.cost_center else "",
                     "Centro contable": r.cost_center.accounting_center if r.cost_center else "",
                     "Cantidad": float(r.quantity), "Valor antes de IVA": float(Decimal(r.quantity) * price),
                     "Recibió": r.received_by, "Observaciones": r.notes})
    return pd.DataFrame(rows)


def consumption_by_cost_center(detail: pd.DataFrame, legalized: dict[str, float] | None = None) -> pd.DataFrame:
    """Resumen del detalle de consumo por centro de costo: salidas, unidades (propias y en consignación) y valor.

    `legalized` = {código del centro de costo: valor legalizado de consignación en el periodo}: se agrega como
    columna aparte y se suma al total cargado.
    """
    if detail.empty:
        return detail
    d = detail.assign(Salida=detail["Documento"].where(detail["Cantidad"] > 0))  # las devoluciones no son salidas
    d = d.assign(**{"Unidades en consignación": detail["Cantidad"].where(detail["Propiedad"] == "Consignación",
                                                                               0.0)})
    g = d.groupby(["Centro de costo", "Nombre centro de costo", "Área", "Centro contable"], dropna=False).agg(
        Salidas=("Salida", "nunique"), Unidades=("Cantidad", "sum"),
        **{"Unidades en consignación": ("Unidades en consignación", "sum")}, Valor=("Valor", "sum")).reset_index()
    if legalized is not None:
        g["Consignación legalizada"] = [legalized.get(c, 0.0) for c in g["Centro de costo"]]
        g["Total cargado"] = g["Valor"] + g["Consignación legalizada"]
    return g.sort_values("Valor", ascending=False).reset_index(drop=True)


def consignment_summary(detail: pd.DataFrame) -> pd.DataFrame:
    """Consumo en consignación consolidado por proveedor y referencia: lo que debe traer la factura mensual."""
    if detail.empty:
        return detail
    d = detail.assign(Salida=detail["Documento"].where(detail["Cantidad"] > 0))  # las devoluciones no son salidas
    return (d.groupby(["Proveedor consignación", "Código", "Artículo", "Unidad"], dropna=False)
            .agg(Cantidad=("Cantidad", "sum"), Salidas=("Salida", "nunique")).reset_index()
            .sort_values(["Proveedor consignación", "Artículo"]).reset_index(drop=True))


# ---------------------------------------------------------------- requisiciones
def _req_query(session: Session, date_from, date_to, statuses, department, requester, user: User | None = None):
    """Requisiciones del reporte, limitadas a las que `user` puede ver (regla única de requisitions.py)."""
    from .requisitions import visible

    q = visible(session, select(Requisition).order_by(Requisition.id.desc()), user)
    if date_from:
        q = q.where(Requisition.created_at >= _start(date_from))
    if date_to:
        q = q.where(Requisition.created_at < _end(date_to))
    if statuses:
        q = q.where(Requisition.status.in_(statuses))
    if department:
        q = q.where(Requisition.department == department)
    if requester:
        q = q.where(Requisition.requested_by == requester)
    return list(session.scalars(q))


def _event_time(req: Requisition, statuses) -> datetime | None:
    times = [e.at for e in req.events if e.status in statuses]
    return min(times) if times else None


def requisitions_report(session: Session, date_from: date | None = None, date_to: date | None = None, *,
                        statuses: list[int] | None = None, department: str = "", requester: str = "",
                        user: User | None = None) -> pd.DataFrame:
    from .purchasing import PURCHASE_TYPES
    from .requisitions import pending_with

    rows = []
    for req in _req_query(session, date_from, date_to, statuses, department, requester, user):
        done = delivered_by_line(session, req)
        asked = sum((Decimal(ln.quantity) for ln in req.lines), Decimal(0))
        approved = sum((ln.effective_quantity for ln in req.lines), Decimal(0))
        given = sum((min(done.get(ln.id, Decimal(0)), ln.effective_quantity) for ln in req.lines), Decimal(0))
        rows.append({"Referencia": req.reference, "Tipo": req.kind, "Área": req.department,
                     "Centro de costo": req.cost_center.code if req.cost_center else "",
                     "Tipo de compra": PURCHASE_TYPES.get(req.purchase_type, req.purchase_type),
                     "Solicitó": req.requested_by, "Estado": R.label_of(req.status), "Grupo": req_group(req.status),
                     "Pendiente de": pending_with(session, req), "Creada": req.created_at,
                     "Radicada": req.submitted_at, "Aprobó área": req.area_approved_by or "",
                     "Aprobó general": req.general_approved_by or "", "Decidió": req.decided_by or "",
                     "Fecha decisión": req.decided_at, "Anuló": req.cancelled_by or "",
                     "Motivo anulación": req.cancel_reason or "",
                     "Atendida": _event_time(req, [R.FULFILLED]), "Necesaria para": req.needed_by,
                     "Plazo de entrega": req.delivery_deadline,
                     "Líneas": len(req.lines), "Cantidad solicitada": float(asked),
                     "Cantidad aprobada": float(approved), "Cantidad entregada": float(given),
                     "% atendido": float(given / approved * 100) if approved else 0.0,
                     "Órdenes de compra": ", ".join(p.reference for p in purchase_orders_of(req))})
    return pd.DataFrame(rows)


def requisitions_summary(df: pd.DataFrame) -> dict[str, int]:
    """Conteos para los indicadores, con los estados agrupados que usa Área Limpia (fase 4)."""
    keys = {"Creadas": None, "Pendientes de aprobación": "En aprobaciones", "En compras": "En compras",
            "Cerradas": "Cerrada", "Anuladas": "Anulada", "Atendidas": None}
    if df.empty:
        return dict.fromkeys(keys, 0)
    grp = df["Grupo"]
    out = {k: int((grp == g).sum()) for k, g in keys.items() if g}
    out["Creadas"] = len(df)
    out["Atendidas"] = int((df["Estado"] == R.label_of(R.FULFILLED)).sum())
    return {k: out[k] for k in keys}


def pending_approvals(session: Session, *, department: str = "", requester: str = "",
                      user: User | None = None) -> pd.DataFrame:
    from .requisitions import pending_with

    now = datetime.now()
    rows = []
    for req in _req_query(session, None, None, [int(R.SUBMITTED), int(R.GENERAL)], department, requester,
                          user):
        rows.append({"Referencia": req.reference, "Área": req.department, "Responsable (solicitó)": req.requested_by,
                     "Etapa": R.label_of(req.status), "Pendiente de": pending_with(session, req),
                     "Fecha de radicación": req.submitted_at, "Días en espera":
                         round((now - req.submitted_at).total_seconds() / 86400, 1) if req.submitted_at else None,
                     "Necesaria para": req.needed_by, "Líneas": len(req.lines), "Justificación": req.justification})
    df = pd.DataFrame(rows)
    return df.sort_values("Fecha de radicación") if not df.empty else df


def _hours(a: datetime | None, b: datetime | None) -> float | None:
    if a is None or b is None:
        return None
    return round((b - a).total_seconds() / 3600, 2)


def approval_times(session: Session, date_from: date | None = None, date_to: date | None = None, *,
                   department: str = "", requester: str = "", user: User | None = None) -> pd.DataFrame:
    """Tiempos entre creación, radicación (envío a aprobación), decisión y atención, en horas.

    No existe un paso de «revisión» separado de la aprobación; la radicación es el inicio de la revisión.
    """
    rows = []
    for req in _req_query(session, date_from, date_to, None, department, requester, user):
        created = _event_time(req, [R.DRAFT]) or req.created_at
        fulfilled = _event_time(req, [R.FULFILLED])
        rows.append({"Referencia": req.reference, "Área": req.department, "Solicitó": req.requested_by,
                     "Decidió": req.decided_by or "", "Estado": R.label_of(req.status), "Creada": created,
                     "Radicada": req.submitted_at, "Decidida": req.decided_at, "Atendida": fulfilled,
                     "Horas creación → radicación": _hours(created, req.submitted_at),
                     "Aprobada área": req.area_approved_at, "Aprobada general": req.general_approved_at,
                     "Horas radicación → aprobación área": _hours(req.submitted_at, req.area_approved_at),
                     "Horas aprobación área → general": _hours(req.area_approved_at, req.general_approved_at),
                     "Horas radicación → decisión": _hours(req.submitted_at, req.decided_at),
                     "Horas decisión → atención": _hours(req.decided_at, fulfilled),
                     "Horas totales": _hours(created, fulfilled or req.decided_at)})
    return pd.DataFrame(rows)


def departments(session: Session, user: User | None = None) -> list[str]:
    from .requisitions import visible

    return sorted(set(session.scalars(visible(session, select(Requisition.department), user))))


def requesters(session: Session, user: User | None = None) -> list[str]:
    from .requisitions import visible

    return sorted(set(session.scalars(visible(session, select(Requisition.requested_by), user))))


# ---------------------------------------------------------------- detalle de un documento
def _line_requisition(session: Session, ln: StockMovementLine) -> str:
    """Requisición del renglón: la de la salida o, en una entrada por OC, la que originó la línea de la OC."""
    if ln.requisition_line is not None:
        return ln.requisition_line.requisition.reference
    if ln.po_line_id:
        pol = session.get(PurchaseOrderLine, ln.po_line_id)
        if pol is not None and pol.requisition_line is not None:
            return pol.requisition_line.requisition.reference
    return ""


def movement_detail(session: Session, mv: StockMovement) -> pd.DataFrame:
    locs = _loc_paths(session)
    rows = []
    for ln in mv.lines:
        row = {"Código": ln.part.IPN or "", "Artículo": ln.part.name, "Ubicación": locs.get(ln.location_id, ""),
               "Cantidad": float(ln.quantity), "Unidad": ln.part.units}
        if mv.is_entry:
            row.update({"Precio facturado": float(ln.list_price) if ln.list_price is not None else None,
                        "Descuento %": float(ln.discount_pct or 0), "Descuento": float(ln.discount_amount)})
        row.update({"Costo unitario neto": float(ln.unit_cost), "Subtotal": float(ln.subtotal),
                    "IVA %": float(ln.tax_rate), "IVA": float(ln.tax_amount), "Total": float(ln.total),
                    "Valor en inventario": float(ln.value),
                    "Base contable": ("con IVA" if ln.tax_in_value else "antes de IVA") if ln.quantity > 0 else "",
                    "Requisición": _line_requisition(session, ln),
                    "Ítem": f"#{ln.stock_item_id}" if ln.stock_item_id else ""})
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- exportación
def _fmt_cell(v) -> str:
    if v is None or v is pd.NaT or (isinstance(v, float) and pd.isna(v)):
        return ""
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.strftime("%Y-%m-%d %H:%M") if (v.hour or v.minute) else v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, (float, int, Decimal)) and not isinstance(v, bool):
        f = float(v)
        s = f"{f:,.0f}" if f == int(f) else f"{f:,.2f}"
        return s.replace(",", "X").replace(".", ",").replace("X", ".")
    return str(v)


def to_excel(sheets: dict[str, pd.DataFrame], title: str = "", filters: str = "") -> bytes:
    """Excel con una hoja por tabla, encabezado en negrita, filtros y anchos de columna ajustados."""
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            sheet = (name or "Datos")[:31]
            start = 3 if title else 0
            (df if not df.empty else pd.DataFrame({"Sin datos": []})).to_excel(xw, index=False, sheet_name=sheet,
                                                                                startrow=start)
            ws = xw.sheets[sheet]
            if title:
                ws.cell(row=1, column=1, value=title).font = Font(bold=True, size=13)
                ws.cell(row=2, column=1, value=filters or f"Generado {datetime.now():%Y-%m-%d %H:%M}")
            hdr = start + 1
            for i, col in enumerate(df.columns, 1):
                c = ws.cell(row=hdr, column=i)
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="1C7ED6")
                width = max([len(str(col))] + [len(_fmt_cell(v)) for v in df[col].head(200)])
                ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 45)
            if not df.empty:
                ws.auto_filter.ref = f"A{hdr}:{get_column_letter(len(df.columns))}{hdr + len(df)}"
                ws.freeze_panes = ws.cell(row=hdr + 1, column=1)
    return buf.getvalue()


def _latin1(text: str) -> str:
    rep = {"→": "->", "—": "-", "–": "-", "≥": ">=", "≤": "<=", "·": "-", "…": "...", "“": '"', "”": '"', "’": "'"}
    for a, b in rep.items():
        text = text.replace(a, b)
    return text.encode("latin-1", "replace").decode("latin-1")


def to_pdf(df: pd.DataFrame, title: str, filters: str = "", totals: dict[str, str] | None = None) -> bytes:
    """PDF horizontal con la tabla (encabezado repetido en cada página)."""
    from fpdf import FPDF

    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.set_margins(10, 10, 10)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 13)
    pdf.cell(0, 7, _latin1(title), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8)
    pdf.cell(0, 5, _latin1(filters or ""), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5, _latin1(f"Generado {datetime.now():%Y-%m-%d %H:%M} · {len(df)} registros"),
             new_x="LMARGIN", new_y="NEXT")
    if totals:
        pdf.set_font("Helvetica", "B", 8)
        pdf.cell(0, 5, _latin1("   ".join(f"{k}: {v}" for k, v in totals.items())), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    if df.empty:
        pdf.set_font("Helvetica", "I", 9)
        pdf.cell(0, 6, "Sin datos para los filtros seleccionados.")
        return bytes(pdf.output())
    cols = list(df.columns)
    data = [[_latin1(_fmt_cell(v)) for v in row] for row in df.itertuples(index=False)]
    font = 7 if len(cols) <= 12 else 6
    pdf.set_font("Helvetica", "", font)
    avail = pdf.w - pdf.l_margin - pdf.r_margin
    natural = [max([pdf.get_string_width(_latin1(str(c))) + 2] + [pdf.get_string_width(r[i]) + 2 for r in data[:300]])
               for i, c in enumerate(cols)]
    natural = [min(max(w, 10), 70) for w in natural]
    if sum(natural) < avail * 0.6:  # pocas columnas angostas: no estirarlas en exceso
        avail = sum(natural) / 0.6
    scale = avail / sum(natural)  # ajusta al ancho de la página (reduce o amplía)
    widths = [w * scale for w in natural]
    numeric = [pd.api.types.is_numeric_dtype(df[c]) for c in cols]

    def header():
        pdf.set_font("Helvetica", "B", font)
        pdf.set_fill_color(28, 126, 214)
        pdf.set_text_color(255, 255, 255)
        for c, w in zip(cols, widths):
            pdf.cell(w, 6, _fit(pdf, _latin1(str(c)), w), border=0, fill=True)
        pdf.ln()
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "", font)

    header()
    for n, row in enumerate(data):
        if pdf.get_y() > pdf.h - 18:
            pdf.add_page()
            header()
        pdf.set_fill_color(241, 245, 250)
        for v, w, isnum in zip(row, widths, numeric):
            pdf.cell(w, 5, _fit(pdf, v, w), border=0, fill=n % 2 == 1, align="R" if isnum else "L")
        pdf.ln()
    return bytes(pdf.output())


def _fit(pdf, text: str, width: float) -> str:
    if pdf.get_string_width(text) <= width - 1:
        return text
    while text and pdf.get_string_width(text + "...") > width - 1:
        text = text[:-1]
    return text + "..."

