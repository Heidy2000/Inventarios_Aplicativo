"""Devoluciones a almacén (DV-…) de lo entregado en una salida.

Decisión de Área Limpia (14-dic-2026, reemplaza la del 10-dic): la devolución SÍ vuelve a existencias, como en el
ERP actual («Entrada de almacén por devoluciones a almacén», tipo 16 del kardex).
- Se crea desde una salida (SAL-…): trae un renglón por artículo con lo entregado, lo ya devuelto y la cantidad
  a devolver (empieza en 0), y la bodega destino (por defecto, la bodega de la que salió).
- Estados Creado (editable, no mueve nada) → Procesado (escribe un movimiento DEV-…) o Anulado (sin procesar).
- Lo que vuelve vale lo que salió: costo unitario de esa salida para ese artículo; si se completa lo entregado, el
  valor devuelto es exactamente el de la salida (sin residuos de redondeo).
- Nunca se devuelve más de lo entregado menos lo ya devuelto en devoluciones procesadas.
- La bodega destino debe tener el mismo dueño que la de salida: propia con propia, consignación con la del mismo
  proveedor (en consignación entra a costo cero, como salió).
- El movimiento DEV-… lleva el centro de costo, la OT y la requisición de la salida: el consumo del centro de costo
  queda neto de lo devuelto.

Confirmado por Hei (14-dic-2026): la devolución NO reabre lo pendiente de la requisición (lo entregado sigue
contando como atendido); si se vuelve a necesitar, se crea una requisición nueva.
Confirmado por Hei (14-dic-2026): el único tipo de devolución es «No consumo de elementos».
SUPUESTO (no confirmado): artículos con serial no se devuelven por aquí.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import (
    StockItem, StockLocation, StockMovement, StockMovementLine, User, WarehouseReturn, WarehouseReturnLine,
)
from ..status import MovementType, StockHistoryCode
from ..status import WarehouseDocStatus as W
from . import ledger
from .common import ValidationError, actor_name, next_reference, non_negative, require
from .locks import lock
from .stock import _check_location, create_stock
from .warehouses import warehouse_of

PREFIX = "DV"
RETURN_TYPES = {"no_consumo": "No consumo de elementos"}
CENT = Decimal("0.0001")


# ---------------------------------------------------------------- lectura de la salida
def exit_summary(session: Session, exit_mv: StockMovement) -> dict[int, dict]:
    """Por artículo: cantidad y valor entregados en la salida, bodega de origen y si lleva seriales."""
    out: dict[int, dict] = {}
    for ln in exit_mv.lines:
        if Decimal(ln.quantity) >= 0:
            continue
        d = out.setdefault(ln.part_id, {"part": ln.part, "qty": Decimal(0), "value": Decimal(0),
                                        "location_id": ln.location_id, "serial": False})
        d["qty"] += -Decimal(ln.quantity)
        d["value"] += -Decimal(ln.value)
        if ln.stock_item_id and (it := session.get(StockItem, ln.stock_item_id)) is not None and it.serial:
            d["serial"] = True
    return out


def returned(session: Session, exit_mv: StockMovement,
             exclude_id: int | None = None) -> dict[int, tuple[Decimal, Decimal]]:
    """Por artículo: (cantidad, valor) ya devueltos de esa salida en devoluciones procesadas."""
    q = (select(StockMovementLine.part_id, func.sum(StockMovementLine.quantity), func.sum(StockMovementLine.value))
         .join(WarehouseReturn, WarehouseReturn.movement_id == StockMovementLine.movement_id)
         .where(WarehouseReturn.exit_movement_id == exit_mv.id, WarehouseReturn.status == int(W.PROCESSED))
         .group_by(StockMovementLine.part_id))
    if exclude_id:
        q = q.where(WarehouseReturn.id != exclude_id)
    return {pid: (Decimal(str(qv)), Decimal(str(vv))) for pid, qv, vv in session.execute(q)}


def returnable_exits(session: Session) -> list[StockMovement]:
    """Salidas de almacén (no ventas) que tienen algo pendiente por devolver, las más recientes primero."""
    exits = session.scalars(select(StockMovement).where(StockMovement.type == int(MovementType.EXIT))
                            .order_by(StockMovement.id.desc())).all()
    out = []
    for mv in exits:
        done = returned(session, mv)
        if any(d["qty"] > done.get(pid, (Decimal(0), 0))[0] for pid, d in exit_summary(session, mv).items()):
            out.append(mv)
    return out


# ---------------------------------------------------------------- validaciones
def _exit(session: Session, exit_movement_id: int | None) -> StockMovement:
    mv = session.get(StockMovement, exit_movement_id) if exit_movement_id else None
    if mv is None or mv.type != int(MovementType.EXIT):
        raise ValidationError("Elija la salida de almacén (SAL-…) que se devuelve.")
    return mv


def _check_type(return_type: str) -> str:
    if return_type not in RETURN_TYPES:
        raise ValidationError("Tipo de devolución no válido.")
    return return_type


def _check_date(date: datetime | None, exit_mv: StockMovement) -> datetime:
    when = date or datetime.now()
    if when > datetime.now():
        raise ValidationError("La fecha de la devolución no puede ser futura.")
    if when < exit_mv.date:
        raise ValidationError(f"La devolución no puede tener fecha anterior a la salida {exit_mv.reference} "
                              f"({exit_mv.date:%d/%m/%Y %H:%M}).")
    return when


def _owner(session: Session, location_id: int | None) -> tuple[int | None, int | None]:
    """Dueño de la mercancía: (empresa propia, proveedor de consignación) de la bodega."""
    wh = warehouse_of(session, location_id)
    return (wh.owner_company_id, wh.consignment_supplier_id) if wh is not None else (None, None)


def _editable(ret: WarehouseReturn) -> None:
    if ret.status != W.CREATED:
        raise ValidationError(f"{ret.reference} está «{W.label_of(ret.status)}»: ya no se puede modificar.")


def _check_line(session: Session, ret: WarehouseReturn, part, qty, location_id: int | None, summary: dict,
                done: dict) -> Decimal:
    qty = non_negative(qty if qty not in (None, "") else 0, f"cantidad a devolver de «{part.name}»")
    if qty == 0:
        return qty
    d = summary.get(part.id)
    if d is None:
        raise ValidationError(f"«{part.name}» no salió en {ret.exit_movement.reference}.")
    if d["serial"]:
        raise ValidationError(f"«{part.name}» tiene número de serie: su devolución aún no se registra aquí.")
    pending = d["qty"] - done.get(part.id, (Decimal(0), 0))[0]
    if qty > pending:
        raise ValidationError(f"«{part.name}»: se quieren devolver {_q(qty)} y quedan {_q(pending)} "
                              f"por devolver de {ret.exit_movement.reference}.")
    loc = _check_location(session, location_id)
    if _owner(session, loc.id) != _owner(session, d["location_id"]):
        raise ValidationError(f"«{part.name}»: la bodega destino debe ser del mismo dueño que la bodega de "
                              "salida (misma empresa; propia con propia, consignación con la del mismo "
                              "proveedor).")
    return qty


# ---------------------------------------------------------------- operaciones
def create_return(session: Session, *, exit_movement_id: int | None, return_type: str = "no_consumo",
                  date: datetime | None = None, agency: str = "", notes: str = "",
                  user: User | None = None) -> WarehouseReturn:
    """Crea la devolución con un renglón por artículo de la salida, en cantidad 0 y destino = bodega de origen."""
    require(user, "stock")
    mv = _exit(session, exit_movement_id)
    summary = exit_summary(session, mv)
    done = returned(session, mv)
    if not any(d["qty"] > done.get(pid, (Decimal(0), 0))[0] for pid, d in summary.items()):
        raise ValidationError(f"{mv.reference} ya fue devuelta por completo.")
    ret = WarehouseReturn(reference=next_reference(session, WarehouseReturn, PREFIX), agency=(agency or "")[:128],
                          return_type=_check_type(return_type), exit_movement_id=mv.id, date=_check_date(date, mv),
                          status=int(W.CREATED), notes=notes or "", created_by=actor_name(user))
    for pid, d in summary.items():
        ret.lines.append(WarehouseReturnLine(part_id=pid, quantity=Decimal(0), location_id=d["location_id"]))
    session.add(ret)
    session.flush()
    return ret


def update_return(session: Session, ret: WarehouseReturn, *, return_type: str, date: datetime | None = None,
                  agency: str = "", notes: str = "", lines: dict[int, tuple] | None = None,
                  user: User | None = None) -> WarehouseReturn:
    """Actualiza encabezado y renglones. `lines` = {id del renglón: (cantidad a devolver, id de la bodega destino)}."""
    require(user, "stock")
    lock(session, rows=[ret])
    _editable(ret)
    rtype = _check_type(return_type)
    when = _check_date(date, ret.exit_movement)
    summary = exit_summary(session, ret.exit_movement)
    done = returned(session, ret.exit_movement, exclude_id=ret.id)
    by_id = {ln.id: ln for ln in ret.lines}
    changes = []
    for lid, (qty, loc_id) in (lines or {}).items():  # validar todo antes de cambiar nada
        ln = by_id.get(lid)
        if ln is None:
            raise ValidationError("Un renglón no pertenece a esta devolución.")
        changes.append((ln, _check_line(session, ret, ln.part, qty, loc_id, summary, done), loc_id))
    ret.return_type, ret.date = rtype, when
    ret.agency, ret.notes = (agency or "")[:128], notes or ""
    for ln, qty, loc_id in changes:
        ln.quantity = qty
        if loc_id:
            ln.location_id = loc_id
    session.flush()
    return ret


def process_return(session: Session, ret: WarehouseReturn, user: User | None = None) -> WarehouseReturn:
    """Reingresa lo devuelto a existencias y escribe el movimiento DEV-…. Todo o nada."""
    require(user, "stock")
    exit_mv = ret.exit_movement
    lock(session, rows=[ret, exit_mv], parts=[ln.part_id for ln in ret.lines])
    _editable(ret)
    summary = exit_summary(session, exit_mv)
    done = returned(session, exit_mv, exclude_id=ret.id)
    for ln in ret.lines:  # con los saldos de este momento: otra devolución pudo procesarse mientras tanto
        _check_line(session, ret, ln.part, ln.quantity, ln.location_id, summary, done)
    todo = [ln for ln in ret.lines if Decimal(ln.quantity) > 0]
    if not todo:
        raise ValidationError("Indique la cantidad a devolver de al menos un artículo.")
    _check_date(ret.date, exit_mv)
    notes = f"{ret.reference} · devolución de {exit_mv.reference} · {RETURN_TYPES[ret.return_type]}"
    mv = ledger.start_movement(session, MovementType.RETURN, user, date=ret.date, notes=notes,
                               requisition_id=exit_mv.requisition_id, cost_center_id=exit_mv.cost_center_id,
                               work_order=exit_mv.work_order, delivered_by=exit_mv.received_by,
                               received_by=actor_name(user))
    for ln in todo:
        d = summary[ln.part_id]
        qty = Decimal(ln.quantity)
        prev_q, prev_v = done.get(ln.part_id, (Decimal(0), Decimal(0)))
        if prev_q + qty == d["qty"]:
            value = d["value"] - prev_v  # se completa lo entregado: vuelve exactamente lo que salió
        else:
            value = (d["value"] * qty / d["qty"]).quantize(CENT)
        create_stock(session, ln.part, qty, ln.location_id, tracking_code=StockHistoryCode.STOCK_ADD,
                     tracking_notes=notes, user=user, _skip_perm=True, movement=mv, value=value)
    ret.status = int(W.PROCESSED)
    ret.processed_by = actor_name(user)
    ret.processed_at = datetime.now()
    ret.movement = mv
    session.flush()
    return ret


def cancel_return(session: Session, ret: WarehouseReturn, user: User | None = None) -> WarehouseReturn:
    """Anula una devolución que aún no se procesó (nunca movió existencias)."""
    require(user, "stock")
    lock(session, rows=[ret])
    _editable(ret)
    ret.status = int(W.CANCELLED)
    session.flush()
    return ret


def line_rows(session: Session, ret: WarehouseReturn) -> list[dict]:
    """Renglones con lo entregado, lo ya devuelto (otras devoluciones procesadas) y el costo unitario de salida."""
    summary = exit_summary(session, ret.exit_movement)
    done = returned(session, ret.exit_movement, exclude_id=ret.id)
    rows = []
    for ln in ret.lines:
        d = summary.get(ln.part_id, {"qty": Decimal(0), "value": Decimal(0), "location_id": None})
        unit = (d["value"] / d["qty"]).quantize(CENT) if d["qty"] else Decimal(0)
        origin = session.get(StockLocation, d["location_id"]) if d["location_id"] else None
        rows.append({"line": ln, "out": d["qty"], "returned": done.get(ln.part_id, (Decimal(0), 0))[0],
                     "unit_cost": unit, "origin": origin})
    return rows


def _q(d) -> str:
    txt = format(Decimal(d), "f")
    return txt.rstrip("0").rstrip(".") if "." in txt else txt


def list_returns(session: Session) -> list[WarehouseReturn]:
    return list(session.scalars(select(WarehouseReturn).order_by(WarehouseReturn.id.desc())))

