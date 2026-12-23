"""Traslados entre bodegas (TB-…).

Reglas propuestas a Área Limpia el 14-dic-2026 (como el ERP actual, «TrasladoBodegas»):
- El documento se graba en estado Creado con agencia, fecha, bodega origen, bodega destino, renglones (artículo y
  cantidad) y observación. Mientras está Creado se edita y no mueve existencias.
- Procesar escribe un movimiento TRA-… en el libro: por cada renglón, sale de la bodega origen (y sus estantes, los
  lotes más antiguos primero) y entra en el destino. No requiere aprobación.
- El costo viaja con la mercancía (promedio vigente): el valor total del inventario no cambia.
- Nunca se traslada más de lo disponible en la bodega origen; se revisa al agregar y otra vez al procesar.
- Solo entre bodegas propias: hacia o desde consignación cambia el dueño y el valor, no es un traslado.
- Solo dentro de la misma empresa propia (AL / ALSM, 21-dic-2026): cada una lleva su inventario y su costo.
- Sin anulación de lo procesado (pregunta I pendiente): se corrige con un traslado inverso. Un documento Creado se
  puede anular porque nunca movió nada.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Part, StockLocation, User, WarehouseTransfer, WarehouseTransferLine
from ..status import MovementType
from ..status import WarehouseDocStatus as W
from . import ledger
from .common import ValidationError, actor_name, next_reference, positive, require
from .locks import lock
from .movements import plan_fifo
from .stock import available_items_fifo, move_stock
from .warehouses import warehouse_of

PREFIX = "TB"


def _warehouse(session: Session, location_id: int | None, label: str) -> StockLocation:
    loc = session.get(StockLocation, location_id) if location_id else None
    if loc is None:
        raise ValidationError(f"Elija la {label}.")
    wh = warehouse_of(session, loc.id)
    if wh is not None and wh.consignment_supplier_id:
        raise ValidationError(f"«{wh.pathstring}» es de consignación: los traslados son solo entre bodegas propias "
                              "(mover mercancía en consignación cambia su dueño y su valor).")
    return wh or loc


def _check_header(session: Session, source_id: int | None, destination_id: int | None,
                  date: datetime | None) -> datetime:
    src = _warehouse(session, source_id, "bodega origen")
    dst = _warehouse(session, destination_id, "bodega destino")
    loc = session.get(StockLocation, destination_id)
    if loc.structural:
        raise ValidationError(f"«{loc.pathstring}» es estructural: elija una ubicación de esa bodega que guarde "
                              "existencias.")
    if src.owner_company_id != dst.owner_company_id:
        raise ValidationError(f"«{src.pathstring}» y «{dst.pathstring}» son de empresas distintas: los traslados son "
                              "solo entre bodegas de la misma empresa.")
    if src.id == dst.id:
        raise ValidationError("Origen y destino son la misma bodega. Para cambiar de estante dentro de una bodega use "
                              "Existencias › Mover.")
    when = date or datetime.now()
    if when > datetime.now():
        raise ValidationError("La fecha del traslado no puede ser futura.")
    return when


def _editable(tr: WarehouseTransfer) -> None:
    if tr.status != W.CREATED:
        raise ValidationError(f"{tr.reference} está «{W.label_of(tr.status)}»: ya no se puede modificar.")


def available(session: Session, part_id: int, location_id: int | None) -> Decimal:
    """Disponible de un artículo en una bodega o ubicación (incluye sus estantes)."""
    if not part_id or not location_id:
        return Decimal(0)
    return sum((Decimal(i.quantity) for i in available_items_fifo(session, part_id, location_id)), Decimal(0))


def create_transfer(session: Session, *, source_id: int | None, destination_id: int | None,
                    date: datetime | None = None, agency: str = "", notes: str = "",
                    user: User | None = None) -> WarehouseTransfer:
    require(user, "stock")
    when = _check_header(session, source_id, destination_id, date)
    tr = WarehouseTransfer(reference=next_reference(session, WarehouseTransfer, PREFIX), agency=(agency or "")[:128],
                           date=when, source_id=source_id, destination_id=destination_id, status=int(W.CREATED),
                           notes=notes or "", created_by=actor_name(user))
    session.add(tr)
    session.flush()
    return tr


def update_transfer(session: Session, tr: WarehouseTransfer, *, source_id: int | None, destination_id: int | None,
                    date: datetime | None = None, agency: str = "", notes: str = "",
                    user: User | None = None) -> WarehouseTransfer:
    require(user, "stock")
    lock(session, rows=[tr])
    _editable(tr)
    tr.date = _check_header(session, source_id, destination_id, date)
    tr.source_id, tr.destination_id = source_id, destination_id
    tr.agency, tr.notes = (agency or "")[:128], notes or ""
    session.flush()
    return tr


def add_line(session: Session, tr: WarehouseTransfer, part_id: int | None, quantity,
             user: User | None = None) -> WarehouseTransferLine:
    """Agrega un artículo. Si ya estaba, suma la cantidad (un renglón por artículo)."""
    require(user, "stock")
    lock(session, rows=[tr])
    _editable(tr)
    part = session.get(Part, part_id) if part_id else None
    if part is None:
        raise ValidationError("Elija el artículo a trasladar.")
    if part.virtual:
        raise ValidationError(f"«{part.name}» es un servicio: no tiene existencias.")
    qty = positive(quantity, "cantidad a trasladar")
    line = next((ln for ln in tr.lines if ln.part_id == part.id), None)
    total = qty + (Decimal(line.quantity) if line else 0)
    have = available(session, part.id, tr.source_id)
    if total > have:
        raise ValidationError(f"«{part.name}»: se quieren trasladar {total} {part.units} y la bodega origen tiene "
                              f"{have} disponibles.")
    if line is None:
        line = WarehouseTransferLine(part_id=part.id, quantity=qty)
        tr.lines.append(line)
    else:
        line.quantity = total
    session.flush()
    return line


def remove_line(session: Session, tr: WarehouseTransfer, line_id: int, user: User | None = None) -> None:
    require(user, "stock")
    lock(session, rows=[tr])
    _editable(tr)
    line = next((ln for ln in tr.lines if ln.id == line_id), None)
    if line is None:
        raise ValidationError("El renglón no pertenece a este traslado.")
    tr.lines.remove(line)
    session.flush()


def process_transfer(session: Session, tr: WarehouseTransfer, user: User | None = None) -> WarehouseTransfer:
    """Mueve las existencias y escribe el movimiento TRA-…. Todo o nada: si un renglón no alcanza, no mueve nada."""
    require(user, "stock")
    lock(session, rows=[tr], parts=[ln.part_id for ln in tr.lines])
    _editable(tr)
    if not tr.lines:
        raise ValidationError("Agregue al menos un artículo antes de procesar el traslado.")
    _check_header(session, tr.source_id, tr.destination_id, tr.date)
    # 1) validar todo con los saldos de este momento
    plans, short = [], []
    for ln in tr.lines:
        plan, left = plan_fifo(available_items_fifo(session, ln.part_id, tr.source_id), Decimal(ln.quantity))
        if left > 0:
            short.append(f"«{ln.part.name}»: a trasladar {q_(ln.quantity)}, disponible "
                         f"{q_(Decimal(ln.quantity) - left)} {ln.part.units}")
        plans.append(plan)
    if short:
        raise ValidationError("Existencia insuficiente en la bodega origen. " + "; ".join(short))
    # 2) mover: un solo movimiento TRA-… con todos los renglones
    src, dst = tr.source, tr.destination
    notes = f"{tr.reference} · {src.pathstring} → {dst.pathstring}"
    mv = ledger.start_movement(session, MovementType.TRANSFER, user, date=tr.date, notes=notes)
    for plan in plans:
        for it, take in plan:
            move_stock(session, it, tr.destination_id, take, notes, user, movement=mv)
    tr.status = int(W.PROCESSED)
    tr.processed_by = actor_name(user)
    tr.processed_at = datetime.now()
    tr.movement = mv
    session.flush()
    return tr


def cancel_transfer(session: Session, tr: WarehouseTransfer, user: User | None = None) -> WarehouseTransfer:
    """Anula un traslado que aún no se procesó (nunca movió existencias)."""
    require(user, "stock")
    lock(session, rows=[tr])
    _editable(tr)
    tr.status = int(W.CANCELLED)
    session.flush()
    return tr


def list_transfers(session: Session) -> list[WarehouseTransfer]:
    return list(session.scalars(select(WarehouseTransfer).order_by(WarehouseTransfer.id.desc())))


def q_(d) -> str:
    """Cantidad sin ceros sobrantes para los mensajes (70.00000 → 70)."""
    txt = format(Decimal(d), "f")
    return txt.rstrip("0").rstrip(".") if "." in txt else txt
