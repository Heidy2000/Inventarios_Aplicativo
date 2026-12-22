"""Requisición con encabezado tipo ERP: Grabar (pestaña REQ), proveedores recomendados y archivos."""

from datetime import date, timedelta

import pytest

from conftest import approve_both

from inventree_st.services import costcenters as ccsvc
from inventree_st.services import requisitions as rsvc
from inventree_st.services.common import ValidationError
from inventree_st.status import RequisitionStatus


def _header(base, **kw):
    data = dict(agency=rsvc.DEFAULT_AGENCY, purchase_type="urgente", area_id=base["cc"].id,
                cost_center_id=base["cc"].id, budgeted=True, needed_by=date.today(),
                delivery_deadline=date.today() + timedelta(days=5), justification="Para el mantenimiento preventivo")
    data.update(kw)
    return data


def test_save_header_creates_draft_and_validates(session, base, people):
    u = people["requester"]
    with pytest.raises(ValidationError, match="Especificaciones"):
        rsvc.save_requisition_header(session, **_header(base, justification="  "), user=u)
    with pytest.raises(ValidationError, match="plazo de entrega"):
        rsvc.save_requisition_header(session, **_header(base, delivery_deadline=None), user=u)
    with pytest.raises(ValidationError, match="anteriores"):
        rsvc.save_requisition_header(session, **_header(base, needed_by=date.today() - timedelta(days=1)), user=u)
    with pytest.raises(ValidationError, match="tipo de compra"):
        rsvc.save_requisition_header(session, **_header(base, purchase_type=""), user=u)
    veh = ccsvc.create_cost_center(session, "QNS217", "Motocarro", kind="vehiculo")
    # el área es la del usuario (decisión B): la que se mande se ignora; el gasto va al centro de costo
    req = rsvc.save_requisition_header(session, **_header(base, cost_center_id=veh.id, area_id=veh.id), user=u)
    assert req.status == RequisitionStatus.DRAFT and not req.lines
    assert req.purchase_type == "urgente" and req.budgeted and req.area_id == people["area"].id
    assert req.department == people["area"].name and req.cost_center_id == veh.id

    # se modifica mientras está en Creada; quien no la creó no puede
    rsvc.save_requisition_header(session, req, **_header(base, purchase_type="otros"), user=u)
    assert req.purchase_type == "otros" and req.cost_center_id == base["cc"].id
    with pytest.raises(ValidationError, match="Solo quien"):
        rsvc.save_requisition_header(session, req, **_header(base), user=people["operator"])


def test_recommended_supplier_and_purchase_type_reach_order(session, base, people):
    u = people["requester"]
    req = rsvc.save_requisition_header(session, **_header(base), user=u)
    line = rsvc.add_requisition_line(session, req, base["screw"], 3, user=u)
    rsvc.set_recommended_supplier(session, line, base["sp_unit"].id, user=u)
    assert line.supplier_part_id == base["sp_unit"].id
    rsvc.submit_requisition(session, req, user=u)
    with pytest.raises(ValidationError, match="Creada o Devuelta"):
        rsvc.set_recommended_supplier(session, line, None, user=u)
    approve_both(session, req, people)
    po = rsvc.create_order_from_requisition_lines(
        session, base["sup"].id, [dict(requisition_line_id=line.id, supplier_part_id=line.supplier_part_id)],
        user=people["operator"])
    assert po.purchase_type == "urgente"
    assert po.lines[0].supplier_part_id == base["sp_unit"].id


def test_requisition_attachments(session, base, people):
    u = people["requester"]
    req = rsvc.save_requisition_header(session, **_header(base), user=u)
    with pytest.raises(ValidationError, match="Formato"):
        rsvc.add_requisition_attachment(session, req, "virus.exe", b"x", user=u)
    with pytest.raises(ValidationError, match="vacío"):
        rsvc.add_requisition_attachment(session, req, "cot.pdf", b"", user=u)
    att = rsvc.add_requisition_attachment(session, req, "cotizacion.pdf", b"%PDF-1.4", "application/pdf",
                                          "Cotización", user=u)
    assert req.attachments == [att] and att.size == 8
    rsvc.add_requisition_line(session, req, base["screw"], 1, user=u)
    rsvc.submit_requisition(session, req, user=u)
    with pytest.raises(ValidationError, match="Creada o Devuelta"):
        rsvc.remove_requisition_attachment(session, att, user=u)
    rsvc.add_requisition_attachment(session, req, "ficha.png", b"png", user=u)  # radicada: aún admite soportes
    rsvc.cancel_requisition(session, req, "Duplicada", user=u)
    with pytest.raises(ValidationError, match="anulada"):
        rsvc.add_requisition_attachment(session, req, "otra.pdf", b"pdf", user=u)
