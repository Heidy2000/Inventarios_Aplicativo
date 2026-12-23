"""Datos de ejemplo para explorar la aplicación. Se cargan solo si la base no tiene partes."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Part, User
from .services import companies as csvc
from .services import costcenters as ccsvc
from .services import parts as psvc
from .services import purchasing as posvc
from .services import requisitions as rsvc
from .services import stock as stsvc
from .services import users as usvc
from .status import RequisitionStatus, Role

DEMO_PASSWORD = "demo12345"
DEMO_USERS = [
    ("aprobador", "Laura Gómez", "Compras", Role.APPROVER),  # aprobación general
    ("gerente", "Marta Díaz", "Mantenimiento", Role.AREA_APPROVER),  # aprueba el nivel del área de Mantenimiento
    ("compras", "Paula Torres", "Compras", Role.BUYER),
    ("operador", "Carlos Ruiz", "Bodega", Role.OPERATOR),
    ("solicitante", "Andrés Pérez", "Mantenimiento", Role.REQUESTER),
    ("lector", "Auditoría", "Control interno", Role.VIEWER),
]


def has_data(session: Session) -> bool:
    return bool(session.scalar(select(func.count(Part.id))))


def load_demo_data(session: Session, with_demo_users: bool = False) -> None:
    if has_data(session):
        raise ValueError("La base ya tiene partes; los datos de ejemplo solo se cargan en una base vacía.")

    users = {}
    if with_demo_users:
        for username, name, dept, role in DEMO_USERS:
            existing = session.scalars(select(User).where(User.username == username)).first()
            users[username] = existing or usvc.create_user(session, username, DEMO_PASSWORD, role, name, dept)

    # ubicaciones
    L = {}
    L["principal"] = stsvc.create_location(session, "Bodega Principal", structural=True,
                                           description="Edificio principal", is_warehouse=True)
    L["A"] = stsvc.create_location(session, "Estante A", L["principal"].id, "Tornillería y eléctricos")
    L["B"] = stsvc.create_location(session, "Estante B", L["principal"].id, "Materiales voluminosos")
    L["recepcion"] = stsvc.create_location(session, "Recepción", L["principal"].id, "Muelle de recepción")
    L["prod"] = stsvc.create_location(session, "Bodega de Mantenimiento", description="Insumos de taller",
                                      is_warehouse=True)
    L["cuarentena"] = stsvc.create_location(session, "Cuarentena", description="Material retenido por calidad")

    # categorías
    C = {}
    C["mp"] = psvc.create_category(session, "Materias primas", structural=True)
    C["torn"] = psvc.create_category(session, "Tornillería", C["mp"].id, default_location_id=L["A"].id)
    C["elec"] = psvc.create_category(session, "Eléctricos", C["mp"].id, default_location_id=L["A"].id)
    C["lam"] = psvc.create_category(session, "Láminas y perfiles", C["mp"].id, default_location_id=L["B"].id)
    C["ins"] = psvc.create_category(session, "Insumos y consumibles")

    P = {}

    def part(key, **kw):
        P[key] = psvc.create_part(session, **kw)

    part("tornillo", name="Tornillo hexagonal M6x20", IPN="TOR-M6-20", category_id=C["torn"].id, units="und",
         minimum_stock=500, description="Acero galvanizado")
    part("tuerca", name="Tuerca M6", IPN="TUE-M6", category_id=C["torn"].id, units="und", minimum_stock=500)
    part("cable", name="Cable eléctrico 12 AWG", IPN="CAB-12", category_id=C["elec"].id, units="m",
         minimum_stock=200)
    part("motor", name="Motor eléctrico 1 HP", IPN="MOT-1HP", category_id=C["elec"].id, units="und",
         minimum_stock=5, trackable=True, description="Monofásico 110 V; se controla por número de serie")
    part("lamina", name="Lámina de acero 1,2 mm", IPN="LAM-12", category_id=C["lam"].id, units="und",
         minimum_stock=20)
    part("pintura", name="Pintura electrostática gris", IPN="PIN-GR", category_id=C["ins"].id, units="kg",
         minimum_stock=25, description="Vence a los 12 meses")
    part("guantes", name="Guantes de nitrilo", IPN="EPP-GUA", category_id=C["ins"].id, units="par",
         minimum_stock=50, component=False)

    # empresas
    E = {}
    E["ferre"] = csvc.create_company(session, name="Ferretería Industrial S.A.S.", tax_id="900123456-1",
                                     email="ventas@ferreind.example", phone="+57 601 555 0101", is_supplier=True)
    E["elec"] = csvc.create_company(session, name="Eléctricos del Norte Ltda.", tax_id="800987654-2",
                                    is_supplier=True)
    E["aceros"] = csvc.create_company(session, name="Aceros y Láminas S.A.", tax_id="860555444-3", is_supplier=True)

    # bodega en consignación: la mercancía es del proveedor y está a costo cero
    L["consig"] = stsvc.create_location(session, "Consignación Eléctricos del Norte", is_warehouse=True,
                                        consignment_supplier_id=E["elec"].id,
                                        description="Se factura mensualmente lo consumido")

    # centros de costo: áreas y vehículos (placas)
    CC = {}
    CC["mant"] = ccsvc.create_cost_center(session, "MANT", "Mantenimiento", "area")
    CC["ops"] = ccsvc.create_cost_center(session, "OPER", "Operaciones", "area")
    CC["veh"] = ccsvc.create_cost_center(session, "ABC123", "Compactador ABC123", "vehiculo", area_id=CC["ops"].id)
    # áreas de los usuarios de ejemplo y aprobador del primer nivel de cada área
    area_by_name = {"Mantenimiento": CC["mant"], "Bodega": CC["ops"], "Compras": CC["ops"]}
    for u in users.values():
        if u.area_id is None and u.department in area_by_name:
            usvc.update_user(session, u, area_id=area_by_name[u.department].id)
    if "gerente" in users:
        usvc.set_area_approver(session, CC["mant"], users["gerente"].id)
    if "aprobador" in users:  # área cuyo aprobador es también el general: una sola aprobación cubre los dos niveles
        usvc.set_area_approver(session, CC["ops"], users["aprobador"].id)

    SP = {}
    SP["tornillo"] = csvc.create_supplier_part(session, P["tornillo"], E["ferre"], "FI-T620", pack_quantity=100,
                                               base_cost=18000, packaging="Caja x100", primary=True)
    SP["tuerca"] = csvc.create_supplier_part(session, P["tuerca"], E["ferre"], "FI-TU6", pack_quantity=100,
                                             base_cost=9000, packaging="Caja x100")
    SP["guantes"] = csvc.create_supplier_part(session, P["guantes"], E["ferre"], "FI-GN", pack_quantity=50,
                                              base_cost=60000, packaging="Caja x50")
    SP["cable"] = csvc.create_supplier_part(session, P["cable"], E["elec"], "EN-C12", pack_quantity=100,
                                            base_cost=250000, packaging="Rollo 100 m")
    SP["motor"] = csvc.create_supplier_part(session, P["motor"], E["elec"], "EN-M1HP", pack_quantity=1,
                                            base_cost=480000)
    SP["lamina"] = csvc.create_supplier_part(session, P["lamina"], E["aceros"], "AL-L12", pack_quantity=1,
                                             base_cost=95000)
    SP["pintura"] = csvc.create_supplier_part(session, P["pintura"], E["aceros"], "AL-PG", pack_quantity=20,
                                              base_cost=520000, packaging="Bulto 20 kg")

    # existencias iniciales
    stsvc.create_stock(session, P["tornillo"], 1200, L["A"].id, batch="L2026-10", purchase_price=180)
    stsvc.create_stock(session, P["tuerca"], 300, L["A"].id, batch="L2026-10", purchase_price=95)
    stsvc.create_stock(session, P["cable"], 450, L["A"].id, purchase_price=2400)
    stsvc.create_stock(session, P["lamina"], 40, L["B"].id, purchase_price=85000)
    stsvc.create_stock(session, P["pintura"], 40, L["B"].id, batch="PG-0926", purchase_price=32000,
                       expiry_date=date.today() + timedelta(days=300))
    stsvc.create_stock(session, P["motor"], 4, L["A"].id, serials="1001-1004", purchase_price=450000)
    stsvc.create_stock(session, P["guantes"], 30, L["prod"].id, purchase_price=3200)
    stsvc.create_stock(session, P["cable"], 200, L["consig"].id)

    # Toda OC sale de una requisición aprobada. Requisición de compras ya aprobada (datos de ejemplo: la aprobación
    # se registra a nombre del sistema) con lo que luego se pide a dos proveedores.
    buy = rsvc.create_requisition_with_lines(
        session, "Mantenimiento", [dict(part_id=P["motor"].id, quantity=6),
                                   dict(part_id=P["cable"].id, quantity=SP["cable"].pack_quantity * 2),
                                   dict(part_id=P["tuerca"].id, quantity=SP["tuerca"].pack_quantity * 5)],
        justification="Reposición de motores, cable y tornillería", cost_center_id=CC["mant"].id, area_id=CC["mant"].id)
    buy.status, buy.decided_by, buy.decided_at = int(RequisitionStatus.APPROVED), "sistema", datetime.now()
    buy.area_approved_by = buy.general_approved_by = "sistema"
    buy.area_approved_at = buy.general_approved_at = buy.decided_at
    rsvc.log_event(session, buy, None, "Aprobada (datos de ejemplo)")
    rl = {ln.part_id: ln.id for ln in buy.lines}

    # OC emitida y recibida parcialmente
    po = rsvc.create_order_from_requisition_lines(
        session, E["elec"].id, [dict(requisition_line_id=rl[P["motor"].id], supplier_part_id=SP["motor"].id),
                                dict(requisition_line_id=rl[P["cable"].id], supplier_part_id=SP["cable"].id)],
        description="Reposición motores y cable", destination_id=L["recepcion"].id,
        target_date=date.today() + timedelta(days=7))
    l_motor = next(ln for ln in po.lines if ln.supplier_part_id == SP["motor"].id)
    posvc.place_order(session, po)
    posvc.receive_line(session, l_motor, 2, serials="1005-1006", notes="Primera entrega")

    rsvc.create_order_from_requisition_lines(
        session, E["ferre"].id, [dict(requisition_line_id=rl[P["tuerca"].id], supplier_part_id=SP["tuerca"].id)],
        description="Tornillería mensual")

    # requisición pendiente de aprobación
    requester = users.get("solicitante")
    req = rsvc.create_requisition(session, "Mantenimiento", justification="Reposición de EPP para el turno noche",
                                  needed_by=date.today() + timedelta(days=5), user=requester,
                                  cost_center_id=CC["mant"].id, area_id=CC["mant"].id)
    rsvc.add_requisition_line(session, req, P["guantes"], 100, user=requester)
    rsvc.add_requisition_line(session, req, P["tornillo"], 250, user=requester)
    if rsvc.area_approver(session, req) is not None:  # sin usuarios de ejemplo no hay quién apruebe: queda Creada
        rsvc.submit_requisition(session, req, user=requester)

    session.flush()
