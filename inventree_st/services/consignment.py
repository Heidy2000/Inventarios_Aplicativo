"""Legalización mensual de la consignación (documento LEG-…).

Cómo lo hace hoy Área Limpia (SISPO de noviembre de 2026): al cierre del mes, lo consumido desde las bodegas en
consignación se factura; la factura entra con su OC y su costo, separada por centro de costo, y sale con el mismo
costo a cada centro de costo o placa. El aplicativo lo registra como un documento aparte que **no** mueve
existencias ni el valor del inventario propio (la mercancía ya salió a costo cero) y que sí da costo al consumo
de cada centro de costo.

SUPUESTOS (pregunta O del análisis, pendientes de confirmar):
- Se legaliza exactamente lo consumido en el mes según el aplicativo. Si la factura trae otra cantidad, la diferencia
  se aclara con el proveedor antes de legalizar: el sistema no acepta cantidades distintas a las consumidas.
- Un precio por artículo en cada factura (con su descuento y su IVA), igual para todos los centros de costo.
- La OC es opcional y, si se indica, debe ser del mismo proveedor.
- Base contable: la misma de las entradas (`ledger.tax_in_cost`, con IVA por defecto).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    Company, ConsignmentSettlement, ConsignmentSettlementLine, CostCenter, Part, PurchaseOrder, StockLocation,
    StockMovement, User,
)
from . import ledger
from .common import ValidationError, actor_name, next_reference, non_negative, require, require_text
from .locks import lock


def period_of(year: int, month: int) -> str:
    if not 1 <= int(month) <= 12:
        raise ValidationError("Mes inválido.")
    return f"{int(year):04d}-{int(month):02d}"


def period_range(period: str) -> tuple[date, date]:
    y, m = (int(x) for x in period.split("-"))
    start = date(y, m, 1)
    return start, (pd.Timestamp(start) + pd.offsets.MonthEnd(0)).date()


def consignment_suppliers(session: Session) -> dict[int, str]:
    locs = session.scalars(select(StockLocation).where(StockLocation.consignment_supplier_id.is_not(None))).all()
    return {loc.consignment_supplier_id: loc.consignment_supplier.name for loc in locs}


def _legalized(session: Session, supplier_id: int, period: str) -> dict[tuple[int, int | None], Decimal]:
    rows = session.execute(
        select(ConsignmentSettlementLine.part_id, ConsignmentSettlementLine.cost_center_id,
               ConsignmentSettlementLine.quantity)
        .join(ConsignmentSettlement, ConsignmentSettlementLine.settlement_id == ConsignmentSettlement.id)
        .where(ConsignmentSettlement.supplier_id == supplier_id, ConsignmentSettlement.period == period)).all()
    out: dict[tuple[int, int | None], Decimal] = defaultdict(Decimal)
    for pid, cc, qty in rows:
        out[(pid, cc)] += Decimal(str(qty))
    return out


def pending(session: Session, supplier_id: int, period: str) -> pd.DataFrame:
    """Consumo en consignación del mes, por artículo y centro de costo, menos lo ya legalizado."""
    from .reports import consumption_detail  # evita importación circular

    d1, d2 = period_range(period)
    det = consumption_detail(session, d1, d2, consignment_only=True, supplier_id=supplier_id)
    cols = ["part_id", "cost_center_id", "Código", "Artículo", "Unidad", "Centro de costo", "Centro contable",
            "Consumido", "Legalizado", "Pendiente"]
    if det.empty:
        return pd.DataFrame(columns=cols)
    parts = {p.IPN or "": p.id for p in session.scalars(select(Part))}
    ccs = {c.code: c for c in session.scalars(select(CostCenter))}
    g = det.groupby(["Código", "Artículo", "Unidad", "Centro de costo", "Centro contable"], dropna=False)["Cantidad"] \
        .sum().reset_index()
    done = _legalized(session, supplier_id, period)
    rows = []
    for r in g.itertuples():
        pid = parts.get(r[1] or "")
        if pid is None:  # artículo sin código: se busca por nombre
            pid = session.scalars(select(Part.id).where(Part.name == r[2], Part.IPN.is_(None))).first()
        cc = ccs.get(r[4]) if r[4] else None
        cons = Decimal(str(r.Cantidad))
        leg = done.get((pid, cc.id if cc else None), Decimal(0))
        rows.append({"part_id": pid, "cost_center_id": cc.id if cc else None, "Código": r[1], "Artículo": r[2],
                     "Unidad": r[3], "Centro de costo": r[4], "Centro contable": r[5], "Consumido": float(cons),
                     "Legalizado": float(leg), "Pendiente": float(cons - leg)})
    return pd.DataFrame(rows, columns=cols)


def register_settlement(session: Session, supplier_id: int, period: str, *, invoice_number: str,
                        invoice_date: date | None, prices: dict[int, dict], purchase_order_id: int | None = None,
                        notes: str = "", user: User | None = None) -> ConsignmentSettlement:
    """Legaliza todo lo pendiente del mes para el proveedor con la factura indicada.

    `prices` = {part_id: {list_price, discount_pct, tax_rate}}: precio facturado por unidad antes de descuento e IVA.
    """
    require(user, "stock")
    sup = session.get(Company, supplier_id)
    if sup is None or supplier_id not in consignment_suppliers(session):
        raise ValidationError("El proveedor no tiene bodegas de consignación.")
    invoice_number = require_text(invoice_number, "Número de factura")
    if invoice_date is None:
        raise ValidationError("Indique la fecha de la factura.")
    if invoice_date > date.today():
        raise ValidationError("La fecha de la factura no puede ser futura.")
    lock(session, keys=[f"legalizacion:{supplier_id}:{period}"])  # dos legalizaciones del mismo mes a la vez
    CS = ConsignmentSettlement
    dup = session.scalars(select(CS).where(CS.supplier_id == supplier_id, CS.invoice_number == invoice_number)).first()
    dup_mv = session.scalars(select(StockMovement).where(StockMovement.supplier_id == supplier_id,
                                                         StockMovement.invoice_number == invoice_number)).first()
    if dup is not None or dup_mv is not None:
        raise ValidationError(f"La factura {invoice_number} de este proveedor ya se registró en "
                              f"{(dup or dup_mv).reference}.")
    if purchase_order_id:
        po = session.get(PurchaseOrder, purchase_order_id)
        if po is None or po.supplier_id != supplier_id:
            raise ValidationError("La orden de compra no es de este proveedor.")
        if po.order_type != "conciliacion":
            raise ValidationError(f"{po.reference} no es una OC de conciliación de consignación.")
    todo = pending(session, supplier_id, period)
    todo = todo[todo["Pendiente"] > 0]
    if todo.empty:
        raise ValidationError(f"No hay consumo en consignación pendiente de legalizar en {period}.")
    if todo["part_id"].isna().any():
        raise ValidationError("Hay consumos de artículos que ya no existen; revíselos antes de legalizar.")
    computed = {}
    for pid in todo["part_id"].astype(int).unique():
        name = todo.loc[todo["part_id"] == pid, "Artículo"].iloc[0]
        pr = prices.get(int(pid)) or {}
        price = pr.get("list_price")
        if price in (None, "") or non_negative(price, f"precio de «{name}»") <= 0:
            raise ValidationError(f"Escriba el precio facturado de «{name}» (mayor que cero).")
        rate = non_negative(pr.get("tax_rate") or 0, "IVA")
        if rate > 100:
            raise ValidationError("La tasa de IVA debe estar entre 0 y 100.")
        pct = non_negative(pr.get("discount_pct") or 0, "descuento").quantize(ledger.PCT)
        computed[int(pid)] = (ledger._money(Decimal(str(price))), pct, ledger.net_cost(price, pct), rate)
    tax_in = ledger.tax_in_cost()
    st = ConsignmentSettlement(reference=next_reference(session, ConsignmentSettlement, "LEG"), supplier_id=supplier_id,
                               period=period, invoice_number=invoice_number, invoice_date=invoice_date,
                               purchase_order_id=purchase_order_id or None, created_by=actor_name(user),
                               notes=notes or "")
    for r in todo.itertuples():
        price, pct, net, rate = computed[int(r.part_id)]
        qty = Decimal(str(r.Pendiente))
        tax = ledger._money(qty * net * rate / 100)
        st.lines.append(ConsignmentSettlementLine(
            part_id=int(r.part_id), cost_center_id=int(r.cost_center_id) if pd.notna(r.cost_center_id) else None,
            quantity=qty, list_price=price, discount_pct=pct, unit_cost=net, tax_rate=rate, tax_amount=tax,
            value=ledger._money(qty * net + (tax if tax_in else 0)), tax_in_value=tax_in))
    session.add(st)
    session.flush()
    if not purchase_order_id:
        st.purchase_order_id = _conciliation_order(session, st, user).id
        session.flush()
    return st


def _conciliation_order(session: Session, st: ConsignmentSettlement, user: User | None) -> PurchaseOrder:
    """OC de conciliación del cierre mensual: lo consumido y legalizado, al costo neto facturado (antes de IVA).

    Es la única orden sin requisición (decisión de Área Limpia, 14-dic-2026). Queda Completa y recibida de una vez:
    la mercancía ya entró y salió de la bodega de consignación, así que no se recibe en Entradas. La crea la
    legalización, que ya validó el permiso de almacén: por eso no exige además el de compras.
    """
    from ..status import PurchaseOrderStatus
    from .purchasing import CONCILIATION, add_line, create_purchase_order, supplier_part_for

    from .warehouses import warehouse_map

    # empresa que tiene la consignación de este proveedor (si sus bodegas son de una sola)
    owners = {wh.owner_company_id for wh in warehouse_map(session).values()
              if wh is not None and wh.consignment_supplier_id == st.supplier_id}
    po = create_purchase_order(session, st.supplier, order_type=CONCILIATION, user=user, _skip_perm=True,
                               company_id=owners.pop() if len(owners) == 1 else None,
                               description=f"Conciliación consignación {st.period} · {st.reference}",
                               supplier_reference=st.invoice_number)
    by_part: dict[int, list] = {}
    for ln in st.lines:
        acc = by_part.setdefault(ln.part_id, [ln.part, Decimal(0), ln.unit_cost])
        acc[1] += Decimal(ln.quantity)
    for part, qty, cost in by_part.values():
        line = add_line(session, po, supplier_part_for(session, st.supplier, part, user=user, _skip_perm=True), qty,
                        purchase_price=cost, notes=st.reference, user=user, _skip_perm=True)
        line.received = qty
    po.status = int(PurchaseOrderStatus.COMPLETE)
    po.issue_date = po.complete_date = st.invoice_date
    session.flush()
    return po


def settlement_detail(st: ConsignmentSettlement) -> pd.DataFrame:
    return pd.DataFrame([{"Código": ln.part.IPN or "", "Artículo": ln.part.name, "Unidad": ln.part.units,
                          "Centro de costo": ln.cost_center.code if ln.cost_center else "",
                          "Centro contable": ln.cost_center.accounting_center if ln.cost_center else "",
                          "Cantidad": float(ln.quantity), "Precio facturado": float(ln.list_price),
                          "Descuento %": float(ln.discount_pct), "Costo neto": float(ln.unit_cost),
                          "IVA %": float(ln.tax_rate), "IVA": float(ln.tax_amount), "Valor cargado": float(ln.value)}
                         for ln in st.lines])


def legalized_by_cost_center(session: Session, date_from: date | None, date_to: date | None) -> dict[int | None, float]:
    """Valor legalizado por centro de costo para los meses que caen en el rango (por periodo de la legalización)."""
    CL, CS = ConsignmentSettlementLine, ConsignmentSettlement
    q = select(CL.cost_center_id, CL.value, CS.period).join(CS, CL.settlement_id == CS.id)
    out: dict[int | None, float] = defaultdict(float)
    lo = f"{date_from:%Y-%m}" if date_from else "0000-00"
    hi = f"{date_to:%Y-%m}" if date_to else "9999-99"
    for cc, val, per in session.execute(q):
        if lo <= per <= hi:
            out[cc] += float(val)
    return out
