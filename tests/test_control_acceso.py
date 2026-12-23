"""Control de acceso por rol (pedido de Área Limpia, 16-dic-2026): qué módulos abre cada rol y qué operaciones puede
ejecutar. Las páginas se filtran con services/access.page_allowed y las operaciones las rechazan los servicios, así
que estas pruebas no dependen del menú. La visibilidad de requisiciones está en test_visibilidad_requisiciones.py."""

import pandas as pd
import pytest
from sqlalchemy import select

from inventree_st.models import Requisition
from inventree_st.services import access
from inventree_st.services import companies as csvc
from inventree_st.services import masterdata as md
from inventree_st.services import movements as msvc
from inventree_st.services import parts as psvc
from inventree_st.services import procurement as prc
from inventree_st.services import purchasing as posvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services.common import PermissionDenied, ValidationError, can
from inventree_st.status import RequisitionStatus as R
from inventree_st.status import Role

ALL_PAGES = set(access.PAGE_PERMS)
ACCOUNT = {"cuenta", "cerrar-sesion"}
REQUESTS = ACCOUNT | {"inicio", "reportes", "requisiciones", "requisiciones-servicios"}
PURCHASING = {"compras", "empresas"}
STOCK_READ = {"existencias", "partes", "categorias", "trazabilidad", "movimiento", "ubicaciones", "centros-costo"}
STOCK_WRITE = {"entradas", "salidas", "traslados", "devoluciones", "legalizacion", "carga-masiva"}


def _pages(session, user):
    return {p for p in ALL_PAGES if access.page_allowed(session, user, p)}


def _approved_req(session, base, people, qty=5):
    req = rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=qty)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    rsvc.approve_requisition(session, req, user=people["manager"])
    rsvc.approve_requisition(session, req, user=people["approver"])
    return req


def test_modulos_por_rol(session, people):
    """Pedido de Área Limpia (22-dic): cada perfil abre solo su módulo."""
    assert _pages(session, people["buyer"]) == ACCOUNT | PURCHASING
    assert _pages(session, people["operator"]) == ACCOUNT | STOCK_READ | STOCK_WRITE
    assert _pages(session, people["viewer"]) == ACCOUNT | {"reportes"}
    assert _pages(session, people["requester"]) == REQUESTS
    assert _pages(session, people["manager"]) == REQUESTS | {"aprobaciones"}
    assert _pages(session, people["approver"]) == REQUESTS | {"aprobaciones"} | PURCHASING | STOCK_READ
    assert _pages(session, people["admin"]) == ALL_PAGES
    # una página nueva sin permiso declarado no queda abierta por olvido
    assert not access.page_allowed(session, people["operator"], "pagina-nueva")
    assert access.page_allowed(session, people["admin"], "pagina-nueva")
    # todos entran a una página que pueden abrir
    landing = {who: access.landing_page(session, people[who]) for who in ("admin", "buyer", "operator", "viewer")}
    assert landing == {"admin": "inicio", "buyer": "compras", "operator": "existencias", "viewer": "reportes"}


def test_tabla_de_permisos_sale_de_las_reglas():
    rows = {r["Rol"]: r for r in access.role_matrix()}
    assert list(rows) == [Role.LABELS[r] for r in Role.ALL]
    buyer, operator = rows["Compras"], rows["Operador de inventario"]
    assert (buyer["Compras"], buyer["Almacén"], buyer["Reportes"]) == ("Registra", "", "")
    assert (operator["Compras"], operator["Almacén"], operator["Requisiciones"]) == ("", "Registra", "")
    assert rows["Aprobador general"]["Requisiciones"] == "Consulta"  # no crea
    assert rows["Aprobador general"]["Compras"] == "Consulta"  # la tabla anterior decía que registraba


def test_compras_y_almacen_no_se_cruzan(session, base, people):
    """La separación la aplican los servicios, no solo el menú."""
    req = _approved_req(session, base, people)
    items = [dict(requisition_line_id=req.lines[0].id, supplier_part_id=base["sp_unit"].id)]
    with pytest.raises(PermissionDenied):
        rsvc.create_order_from_requisition_lines(session, base["sup"].id, items, user=people["operator"])
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id, items, user=people["buyer"])
    with pytest.raises(PermissionDenied):
        posvc.place_order(session, po, user=people["operator"])
    posvc.place_order(session, po, user=people["buyer"])
    with pytest.raises(PermissionDenied):  # quien compra no recibe la mercancía
        posvc.receive_line(session, po.lines[0], 5, base["a"].id, user=people["buyer"])
    with pytest.raises(PermissionDenied):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["a"].id)],
                           received_by="X", user=people["buyer"])
    with pytest.raises(PermissionDenied):
        psvc.create_part(session, user=people["buyer"], name="Nueva")
    with pytest.raises(PermissionDenied):
        csvc.create_company(session, user=people["operator"], name="Proveedor X", is_supplier=True)
    for who in ("buyer", "operator", "viewer"):  # ninguno abre Requisiciones, así que tampoco las crea
        with pytest.raises(PermissionDenied):
            rsvc.create_requisition(session, user=people[who], cost_center_id=base["cc"].id)


def test_carga_masiva_respeta_el_modulo(session, people):
    parts = pd.DataFrame([{"codigo": "N-1", "nombre": "Nuevo"}])
    suppliers = pd.DataFrame([{"nombre": "Proveedor nuevo", "proveedor": "sí"}])
    with pytest.raises(PermissionDenied, match="Empresas"):
        md.run(session, {"articulos": parts, "empresas": suppliers}, commit=False, user=people["operator"])
    with pytest.raises(PermissionDenied):
        md.run(session, {"articulos": parts}, commit=False, user=people["buyer"])
    assert [r["Resultado"] for r in md.run(session, {"articulos": parts}, commit=True, user=people["operator"])] == [
        md.NEW]
    assert [r["Resultado"] for r in md.run(session, {"empresas": suppliers}, commit=True, user=people["buyer"])] == [
        md.NEW]


def test_solicitante_no_crea_ni_gestiona_ordenes_de_compra(session, base, people):
    """Validación 2, en los servicios (no solo en el menú)."""
    req = _approved_req(session, base, people)
    line = req.lines[0]
    with pytest.raises(PermissionDenied):
        rsvc.create_order_from_requisition_lines(session, base["sup"].id, [dict(requisition_line_id=line.id)],
                                                 user=people["requester"])
    with pytest.raises(PermissionDenied):
        posvc.create_purchase_order(session, base["sup"], user=people["requester"])
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id, [dict(requisition_line_id=line.id)],
                                                  user=people["buyer"])
    for action in (posvc.place_order, posvc.cancel_order, posvc.hold_order):
        with pytest.raises(PermissionDenied):
            action(session, po, user=people["requester"])
    assert not can(people["requester"], "inventory")  # tampoco ve costos ni compras


def test_aprobador_aprueba_pero_no_ejecuta(session, base, people):
    """Decisión de Hei (16-dic): el rol Aprobador solo aprueba y consulta; Compras y Bodega las registra el Operador."""
    req = _approved_req(session, base, people)
    with pytest.raises(PermissionDenied):
        rsvc.create_order_from_requisition_lines(session, base["sup"].id,
                                                 [dict(requisition_line_id=req.lines[0].id)], user=people["approver"])
    with pytest.raises(PermissionDenied):
        msvc.register_exit(session, [dict(part_id=base["screw"].id, quantity=1, location_id=base["a"].id)],
                           received_by="X", user=people["approver"])
    assert can(people["approver"], "approve") and can(people["approver"], "inventory")


def test_acciones_internas_respetan_el_rol(session, base, people):
    """Validación 6: aunque alguien llegue a una pantalla, el servicio rechaza lo que su rol no permite."""
    with pytest.raises(PermissionDenied):  # el lector no crea requisiciones
        rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=1)],
                                           user=people["viewer"], cost_center_id=base["cc"].id)
    req = rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=1)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    for intruder in ("operator", "viewer", "approver"):  # en el nivel del área solo decide el gerente
        with pytest.raises(ValidationError):
            rsvc.approve_requisition(session, req, user=people[intruder])
    rsvc.approve_requisition(session, req, user=people["manager"])
    for intruder in ("operator", "viewer", "manager"):  # la general solo la decide el rol Aprobador o el admin
        with pytest.raises(ValidationError):
            rsvc.approve_requisition(session, req, user=people[intruder])
    with pytest.raises(ValidationError):  # nadie modifica la requisición de otro
        rsvc.add_requisition_line(session, req, base["motor"], 1, user=people["operator"])


def test_aprobador_ve_las_pendientes_asignadas(session, base, people):
    """Validación 3."""
    req = rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=1)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    assert rsvc.pending_for_approval(session, people["manager"]) == [req]
    assert rsvc.can_view(session, req, people["manager"])
    rsvc.approve_requisition(session, req, user=people["manager"])
    assert rsvc.pending_for_approval(session, people["approver"]) == [req]
    assert rsvc.can_view(session, req, people["approver"])


def test_nueva_agencia():
    """Validación 7: la agencia nueva aparece junto a la existente, sin quitarla."""
    ags = rsvc.agencies()
    assert ags[0] == rsvc.DEFAULT_AGENCY and "Área Limpia Servicios Medioambientales" in ags


def test_flujo_completo_con_cada_rol(session, base, people):
    """Validación 8: la secuencia y las relaciones requisición ↔ aprobaciones ↔ orden de compra ↔ entrada siguen."""
    req = _approved_req(session, base, people, qty=5)
    assert req.status == R.APPROVED and req.area_approved_by == "gerente" and req.general_approved_by == "aprobador"
    line = req.lines[0]
    assert [ln.id for ln, _ in prc.purchasable_lines(session)] == [line.id]
    po = rsvc.create_order_from_requisition_lines(session, base["sup"].id,
                                                  [dict(requisition_line_id=line.id,
                                                        supplier_part_id=base["sp_unit"].id)],
                                                  user=people["buyer"])
    assert po.lines[0].requisition_line_id == line.id and req.status == R.CLOSED
    posvc.place_order(session, po, user=people["buyer"])
    posvc.receive_line(session, po.lines[0], 5, base["a"].id, user=people["operator"])
    assert po.lines[0].received == 5
    # cada quien sigue viendo la requisición según su participación
    for who in ("requester", "manager", "approver", "operator", "viewer", "admin"):
        assert rsvc.can_view(session, req, people[who]), who
    assert session.scalars(select(Requisition)).all() == [req]


def test_solo_el_aprobador_general_decide_el_segundo_nivel(session, base, people):
    """Pedido de Hei (16-dic): un perfil propio de aprobador general por el que pasa todo; el admin no lo reemplaza."""
    assert Role.LABELS[Role.APPROVER] == "Aprobador general"
    assert [u.username for u in rsvc.general_approvers(session)] == ["aprobador", "aprobador2"]
    req = rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=1)],
                                             submit=True, user=people["requester"], cost_center_id=base["cc"].id)
    rsvc.approve_requisition(session, req, user=people["manager"])
    assert req.status == R.GENERAL
    assert not rsvc.can_decide(session, req, people["admin"])
    with pytest.raises(ValidationError, match="Aprobador general"):
        rsvc.approve_requisition(session, req, user=people["admin"])
    # el admin sí puede devolver o anular una atascada, y entra a Aprobaciones a vigilarlas
    rsvc.return_requisition(session, req, "Falta cotización", user=people["admin"])
    assert req.status == R.RETURNED
    assert access.page_allowed(session, people["admin"], "aprobaciones")
    # aunque quien solicita sea el gerente del área (nivel del área omitido), la general la decide ese perfil
    own = rsvc.create_requisition_with_lines(session, "", [dict(part_id=base["screw"].id, quantity=1)],
                                             submit=True, user=people["manager"], cost_center_id=base["cc"].id)
    assert own.status == R.GENERAL
    rsvc.approve_requisition(session, own, user=people["approver"])
    assert own.status == R.APPROVED and own.general_approved_by == "aprobador"
