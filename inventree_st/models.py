"""Modelos de datos (SQLAlchemy 2.0).

Inspirados en los modelos de InvenTree (apps part, stock, company, order, build, users) pero
reducidos a los campos necesarios para los flujos implementados. Los nombres en inglés se
conservan para que la correspondencia con el original sea evidente.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .status import (
    PurchaseOrderStatus,
    RequisitionStatus,
    Role,
    StockStatus,
)

QTY = Numeric(18, 5)
MONEY = Numeric(18, 4)


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


# ---------------------------------------------------------------- usuarios
class User(TimestampMixin, Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    full_name: Mapped[str] = mapped_column(String(128), default="")
    department: Mapped[str] = mapped_column(String(128), default="")  # texto anterior; ahora se copia del área
    job_title: Mapped[str] = mapped_column(String(100), default="", server_default="")  # cargo
    role: Mapped[str] = mapped_column(String(20), default=Role.VIEWER)
    password_hash: Mapped[str] = mapped_column(String(256))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # área a la que pertenece (centro de costo de tipo «área»): define quién aprueba sus requisiciones
    area_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id", name="fk_users_area_id_cost_center"),
                                                index=True)

    area: Mapped[CostCenter | None] = relationship(foreign_keys=[area_id])

    @property
    def display(self) -> str:
        return self.full_name or self.username


# ---------------------------------------------------------------- partes
class PartCategory(TimestampMixin, Base):
    __tablename__ = "part_category"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(250), default="")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("part_category.id"))
    structural: Mapped[bool] = mapped_column(Boolean, default=False)
    default_location_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"))
    default_keywords: Mapped[str] = mapped_column(String(250), default="")

    parent: Mapped[PartCategory | None] = relationship(remote_side="PartCategory.id", back_populates="children")
    children: Mapped[list[PartCategory]] = relationship(back_populates="parent")
    parts: Mapped[list[Part]] = relationship(back_populates="category")
    __table_args__ = (UniqueConstraint("parent_id", "name", name="uq_category_name_per_parent"),)

    @property
    def pathstring(self) -> str:
        names, node, seen = [], self, set()
        while node is not None and node.id not in seen:
            seen.add(node.id)
            names.append(node.name)
            node = node.parent
        return " / ".join(reversed(names))


class Part(TimestampMixin, Base):
    __tablename__ = "part"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    IPN: Mapped[str | None] = mapped_column(String(100), unique=True)  # referencia interna
    revision: Mapped[str] = mapped_column(String(100), default="")
    description: Mapped[str] = mapped_column(String(250), default="")
    keywords: Mapped[str] = mapped_column(String(250), default="")
    category_id: Mapped[int | None] = mapped_column(ForeignKey("part_category.id"))
    units: Mapped[str] = mapped_column(String(20), default="und")
    minimum_stock: Mapped[Decimal] = mapped_column(QTY, default=0)
    default_location_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"))
    link: Mapped[str] = mapped_column(String(250), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    assembly: Mapped[bool] = mapped_column(Boolean, default=False)
    component: Mapped[bool] = mapped_column(Boolean, default=True)
    trackable: Mapped[bool] = mapped_column(Boolean, default=False)
    purchaseable: Mapped[bool] = mapped_column(Boolean, default=True)
    salable: Mapped[bool] = mapped_column(Boolean, default=False)
    virtual: Mapped[bool] = mapped_column(Boolean, default=False)
    # Datos del maestro de artículos (sugeridos o informativos; no cambian existencias ni costos)
    tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))  # IVA % habitual: se sugiere en las entradas
    tax_exempt: Mapped[bool] = mapped_column(Boolean, default=False)  # exento de IVA
    product_line: Mapped[str] = mapped_column(String(100), default="")  # línea o marca: SCANIA, IVECO, MULTIMARCA…
    bin_code: Mapped[str] = mapped_column(String(50), default="")  # ubicación física (estante) del ERP anterior
    legacy_id: Mapped[str] = mapped_column(String(50), default="")  # Id interno en el ERP anterior
    legacy_class_seq: Mapped[str] = mapped_column(String(10), default="")  # consecutivo dentro de la clase (ERP)
    legacy_created: Mapped[date | None] = mapped_column(Date)  # fecha de creación en el ERP anterior

    category: Mapped[PartCategory | None] = relationship(back_populates="parts")
    default_location: Mapped[StockLocation | None] = relationship()
    stock_items: Mapped[list[StockItem]] = relationship(back_populates="part")
    supplier_parts: Mapped[list[SupplierPart]] = relationship(back_populates="part")
    # Como InvenTree: nombre + IPN + revisión. El maestro del ERP trae nombres repetidos con códigos distintos.
    __table_args__ = (UniqueConstraint("name", "IPN", "revision", name="uq_part_name_ipn_revision"),)

    @property
    def full_name(self) -> str:
        parts = [self.IPN] if self.IPN else []
        parts.append(self.name)
        if self.revision:
            parts.append(f"rev. {self.revision}")
        return " | ".join(parts)


# ---------------------------------------------------------------- ubicaciones y stock
class StockLocation(TimestampMixin, Base):
    __tablename__ = "stock_location"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    description: Mapped[str] = mapped_column(String(250), default="")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"))
    structural: Mapped[bool] = mapped_column(Boolean, default=False)
    external: Mapped[bool] = mapped_column(Boolean, default=False)
    # Bodega: unidad de control de existencias. Sus sububicaciones (estantes, zonas) pertenecen a ella.
    is_warehouse: Mapped[bool] = mapped_column(Boolean, default=False)
    # Bodega en consignación: la mercancía es del proveedor indicado; entra y sale a costo cero y no suma al
    # valor del inventario de la empresa. Solo se define en una bodega y la heredan sus sububicaciones.
    consignment_supplier_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    # Empresa propia dueña de la bodega (también de una de consignación: la que la tiene en sus instalaciones).
    # Solo se define en una bodega y la heredan sus sububicaciones.
    owner_company_id: Mapped[int | None] = mapped_column(ForeignKey("own_company.id"), index=True)

    parent: Mapped[StockLocation | None] = relationship(remote_side="StockLocation.id", back_populates="children")
    children: Mapped[list[StockLocation]] = relationship(back_populates="parent")
    consignment_supplier: Mapped[Company | None] = relationship()
    owner_company: Mapped[OwnCompany | None] = relationship()
    __table_args__ = (UniqueConstraint("parent_id", "name", name="uq_location_name_per_parent"),)

    @property
    def pathstring(self) -> str:
        names, node, seen = [], self, set()
        while node is not None and node.id not in seen:
            seen.add(node.id)
            names.append(node.name)
            node = node.parent
        return " / ".join(reversed(names))


class StockItem(TimestampMixin, Base):
    __tablename__ = "stock_item"
    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY, default=0)
    serial: Mapped[str | None] = mapped_column(String(100))
    batch: Mapped[str] = mapped_column(String(100), default="", index=True)
    status: Mapped[int] = mapped_column(Integer, default=StockStatus.OK)
    expiry_date: Mapped[date | None] = mapped_column(Date)
    purchase_price: Mapped[Decimal | None] = mapped_column(MONEY)
    packaging: Mapped[str] = mapped_column(String(50), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("stock_item.id"))
    supplier_part_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_part.id"))
    purchase_order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order.id"))

    part: Mapped[Part] = relationship(back_populates="stock_items")
    location: Mapped[StockLocation | None] = relationship()
    parent: Mapped[StockItem | None] = relationship(remote_side="StockItem.id", back_populates="children")
    children: Mapped[list[StockItem]] = relationship(back_populates="parent")
    supplier_part: Mapped[SupplierPart | None] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    tracking: Mapped[list[StockItemTracking]] = relationship(
        back_populates="item", order_by="StockItemTracking.id", cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("part_id", "serial", name="uq_serial_per_part"),)

    @property
    def in_stock(self) -> bool:
        return (self.quantity or 0) > 0


class StockItemTracking(Base):
    """Historial de trazabilidad (equivale a stock.StockItemTracking)."""

    __tablename__ = "stock_item_tracking"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("stock_item.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    code: Mapped[int] = mapped_column(Integer)
    date: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    user: Mapped[str] = mapped_column(String(64), default="sistema")
    notes: Mapped[str] = mapped_column(Text, default="")
    deltas: Mapped[dict] = mapped_column(JSON, default=dict)

    item: Mapped[StockItem] = relationship(back_populates="tracking")


# ---------------------------------------------------------------- empresas propias
class OwnCompany(TimestampMixin, Base):
    """Empresa propia (persona jurídica dueña de bodegas): Área Limpia D.C. (AL) y A.L. Servicios Medioambientales
    (ALSM). No confundir con ``Company`` (proveedores). Decisión de Área Limpia (21-dic-2026): cada bodega es de una
    empresa; el costo promedio se lleva por artículo y empresa y no hay traslados entre empresas."""

    __tablename__ = "own_company"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)  # AL, ALSM
    name: Mapped[str] = mapped_column(String(200), unique=True)  # nombre compuesto largo del ERP
    tax_id: Mapped[str] = mapped_column(String(50), default="")  # NIT
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    def __str__(self) -> str:
        return self.name


# ---------------------------------------------------------------- empresas (proveedores)
class Company(TimestampMixin, Base):
    __tablename__ = "company"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(String(500), default="")
    tax_id: Mapped[str] = mapped_column(String(50), default="")  # NIT
    website: Mapped[str] = mapped_column(String(250), default="")
    phone: Mapped[str] = mapped_column(String(50), default="")
    email: Mapped[str] = mapped_column(String(250), default="")
    contact: Mapped[str] = mapped_column(String(100), default="")
    address: Mapped[str] = mapped_column(String(250), default="")
    currency: Mapped[str] = mapped_column(String(3), default="COP")
    is_supplier: Mapped[bool] = mapped_column(Boolean, default=True)
    is_customer: Mapped[bool] = mapped_column(Boolean, default=False)
    is_manufacturer: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    legacy_created: Mapped[date | None] = mapped_column(Date)  # fecha de creación en el ERP anterior

    supplied_parts: Mapped[list[SupplierPart]] = relationship(back_populates="supplier")


class SupplierPart(TimestampMixin, Base):
    __tablename__ = "supplier_part"
    id: Mapped[int] = mapped_column(primary_key=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"))
    supplier_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    SKU: Mapped[str] = mapped_column(String(100))
    manufacturer: Mapped[str] = mapped_column(String(100), default="")
    MPN: Mapped[str] = mapped_column(String(100), default="")
    description: Mapped[str] = mapped_column(String(250), default="")
    packaging: Mapped[str] = mapped_column(String(50), default="")
    pack_quantity: Mapped[Decimal] = mapped_column(QTY, default=1)  # unidades base por empaque
    base_cost: Mapped[Decimal | None] = mapped_column(MONEY)  # precio por empaque
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    primary: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    link: Mapped[str] = mapped_column(String(250), default="")

    part: Mapped[Part] = relationship(back_populates="supplier_parts")
    supplier: Mapped[Company] = relationship(back_populates="supplied_parts")
    __table_args__ = (UniqueConstraint("supplier_id", "SKU", name="uq_supplier_sku"),)

    @property
    def label(self) -> str:
        return f"{self.supplier.name} · {self.SKU} ({self.part.full_name})"


# ---------------------------------------------------------------- centros de costo (propio)
class CostCenter(TimestampMixin, Base):
    """Centro de costo al que se carga un consumo: un área, un vehículo (placa) u otro destino.

    Un vehículo puede pertenecer a un área (`area_id`), para agrupar consumos por dependencia.
    """

    __tablename__ = "cost_center"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)  # p. ej. DB010504 o la placa FUZ198
    name: Mapped[str] = mapped_column(String(150))
    kind: Mapped[str] = mapped_column(String(20), default="area")  # area | vehiculo | otro
    area_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # centro de costo contable (DB0105…) al que Contabilidad lleva el consumo; vacío = el del área
    accounting_code: Mapped[str] = mapped_column(String(32), default="")
    # solo en áreas: gerente o responsable que aprueba el primer nivel de las requisiciones de sus usuarios.
    # Se guarda en el área (no en cada usuario): si cambia el gerente se actualiza en un solo lugar.
    approver_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", use_alter=True, name="fk_cost_center_approver_id_users"))  # ciclo usuarios ↔ áreas

    area: Mapped[CostCenter | None] = relationship(remote_side="CostCenter.id")
    approver: Mapped[User | None] = relationship(foreign_keys=[approver_id])

    @property
    def label(self) -> str:
        return f"[{self.code}] {self.name}"

    @property
    def accounting_center(self) -> str:
        """Centro contable efectivo: el propio o, si no tiene, el de su área. No se adivina: puede quedar vacío."""
        return self.accounting_code or (self.area.accounting_code if self.area is not None else "") or ""


# ---------------------------------------------------------------- compras
class PurchaseOrder(TimestampMixin, Base):
    __tablename__ = "purchase_order"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(64), unique=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("company.id"))
    supplier_reference: Mapped[str] = mapped_column(String(64), default="")
    description: Mapped[str] = mapped_column(String(250), default="")
    status: Mapped[int] = mapped_column(Integer, default=PurchaseOrderStatus.PENDING)
    destination_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"))
    issue_date: Mapped[date | None] = mapped_column(Date)
    target_date: Mapped[date | None] = mapped_column(Date)
    complete_date: Mapped[date | None] = mapped_column(Date)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    purchase_type: Mapped[str] = mapped_column(String(16), default="estrategica")  # solo clasificación (supuesto)
    order_type: Mapped[str] = mapped_column(String(16), default="compra")  # compra (OC) | servicio (OS)
    # empresa propia que compra: la de sus requisiciones (una OC no mezcla empresas)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("own_company.id"), index=True)

    supplier: Mapped[Company] = relationship()
    company: Mapped[OwnCompany | None] = relationship()
    destination: Mapped[StockLocation | None] = relationship()
    lines: Mapped[list[PurchaseOrderLine]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="PurchaseOrderLine.id")


class PurchaseOrderLine(TimestampMixin, Base):
    __tablename__ = "purchase_order_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("purchase_order.id"))
    supplier_part_id: Mapped[int] = mapped_column(ForeignKey("supplier_part.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)  # en empaques del proveedor
    received: Mapped[Decimal] = mapped_column(QTY, default=0)
    purchase_price: Mapped[Decimal | None] = mapped_column(MONEY)  # por empaque
    destination_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"))
    requisition_line_id: Mapped[int | None] = mapped_column(ForeignKey("requisition_line.id"))
    notes: Mapped[str] = mapped_column(String(250), default="")

    order: Mapped[PurchaseOrder] = relationship(back_populates="lines")
    supplier_part: Mapped[SupplierPart] = relationship()
    destination: Mapped[StockLocation | None] = relationship()
    requisition_line: Mapped[RequisitionLine | None] = relationship(back_populates="po_lines")

    @property
    def pending(self) -> Decimal:
        return max(Decimal(self.quantity) - Decimal(self.received or 0), Decimal(0))


# ---------------------------------------------------------------- requisiciones (propio)
class Requisition(TimestampMixin, Base):
    __tablename__ = "requisition"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(64), unique=True)
    department: Mapped[str] = mapped_column(String(128))
    requested_by: Mapped[str] = mapped_column(String(64))
    justification: Mapped[str] = mapped_column(Text, default="")
    needed_by: Mapped[date | None] = mapped_column(Date)
    status: Mapped[int] = mapped_column(Integer, default=RequisitionStatus.DRAFT)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(64))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_notes: Mapped[str] = mapped_column(Text, default="")
    cost_center_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"), index=True)
    work_order: Mapped[str] = mapped_column(String(64), default="")  # OT (opcional mientras se define)
    kind: Mapped[str] = mapped_column(String(16), default="elementos")  # elementos | servicios
    # encabezado como en el ERP actual (pestaña «Información general»)
    agency: Mapped[str] = mapped_column(String(128), default="")
    # empresa propia que requiere (reemplaza a la agencia en texto; `agency` guarda su nombre para consulta)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("own_company.id"), index=True)
    purchase_type: Mapped[str] = mapped_column(String(16), default="estrategica")  # pasa a la OC al convertir
    area_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"))  # área que requiere (maestro)
    budgeted: Mapped[bool] = mapped_column(Boolean, default=False)  # ¿presupuestado?
    delivery_deadline: Mapped[date | None] = mapped_column(Date)  # plazo de entrega límite
    # aprobación en dos niveles (fase 4): quién aprobó cada nivel y cuándo. decided_* = última decisión.
    area_approved_by: Mapped[str | None] = mapped_column(String(64))
    area_approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    general_approved_by: Mapped[str | None] = mapped_column(String(64))
    general_approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancelled_by: Mapped[str | None] = mapped_column(String(64))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime)
    cancel_reason: Mapped[str] = mapped_column(Text, default="", server_default="")

    cost_center: Mapped[CostCenter | None] = relationship(foreign_keys=[cost_center_id])
    area: Mapped[CostCenter | None] = relationship(foreign_keys=[area_id])
    company: Mapped[OwnCompany | None] = relationship()
    lines: Mapped[list[RequisitionLine]] = relationship(
        back_populates="requisition", cascade="all, delete-orphan", order_by="RequisitionLine.id")
    events: Mapped[list[RequisitionEvent]] = relationship(
        back_populates="requisition", cascade="all, delete-orphan", order_by="RequisitionEvent.id")
    attachments: Mapped[list[RequisitionAttachment]] = relationship(
        back_populates="requisition", cascade="all, delete-orphan", order_by="RequisitionAttachment.id")


class RequisitionAttachment(Base):
    """Archivo de soporte de una requisición (cotización, ficha técnica, foto…). Se guarda en la BD."""

    __tablename__ = "requisition_attachment"
    id: Mapped[int] = mapped_column(primary_key=True)
    requisition_id: Mapped[int] = mapped_column(ForeignKey("requisition.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    description: Mapped[str] = mapped_column(String(250), default="")
    uploaded_by: Mapped[str] = mapped_column(String(64), default="sistema")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    requisition: Mapped[Requisition] = relationship(back_populates="attachments")


class RequisitionEvent(Base):
    """Bitácora de estados de la requisición: quién la llevó a cada estado y cuándo."""

    __tablename__ = "requisition_event"
    id: Mapped[int] = mapped_column(primary_key=True)
    requisition_id: Mapped[int] = mapped_column(ForeignKey("requisition.id"), index=True)
    status: Mapped[int] = mapped_column(Integer)
    at: Mapped[datetime] = mapped_column(DateTime)
    user: Mapped[str] = mapped_column(String(64), default="sistema")
    notes: Mapped[str] = mapped_column(Text, default="")
    # crear, radicar, aprobar_area, omitir_area, aprobar_general, devolver, anular, cantidad, orden, entrega…
    # (vacío en los registros anteriores a la fase 4)
    action: Mapped[str] = mapped_column(String(20), default="", server_default="")

    requisition: Mapped[Requisition] = relationship(back_populates="events")


class RequisitionLine(TimestampMixin, Base):
    __tablename__ = "requisition_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    requisition_id: Mapped[int] = mapped_column(ForeignKey("requisition.id"))
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)  # solicitada, en unidades de la parte
    # aprobada: la fijan los aprobadores (solo a la baja; 0 excluye la línea). Vacía = aún no aprobada → se usa la
    # solicitada. Compras y bodega trabajan sobre `effective_quantity`.
    approved_quantity: Mapped[Decimal | None] = mapped_column(QTY)
    supplier_part_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_part.id"))
    notes: Mapped[str] = mapped_column(String(250), default="")
    # existencia disponible cuando se agregó la línea (foto para trazabilidad; la actual sale del libro)
    stock_at_request: Mapped[Decimal | None] = mapped_column(QTY)

    requisition: Mapped[Requisition] = relationship(back_populates="lines")
    part: Mapped[Part] = relationship()
    supplier_part: Mapped[SupplierPart | None] = relationship()
    po_lines: Mapped[list[PurchaseOrderLine]] = relationship(back_populates="requisition_line")

    @property
    def effective_quantity(self) -> Decimal:
        return Decimal(self.quantity if self.approved_quantity is None else self.approved_quantity)


# ---------------------------------------------------------------- libro de movimientos (propio)
class StockMovement(TimestampMixin, Base):
    """Documento de movimiento (entrada, salida, ajuste, traslado...). Su identificador es `reference`.

    Junto con `StockMovementLine` es la fuente única de kardex, valoración y reportes. Las cantidades de
    `StockItem` son el saldo operativo y se modifican solo en las mismas funciones que escriben este libro.
    """

    __tablename__ = "stock_movement"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True)
    type: Mapped[int] = mapped_column(Integer, index=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    created_by: Mapped[str] = mapped_column(String(64), default="sistema")
    notes: Mapped[str] = mapped_column(Text, default="")
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("company.id"))
    purchase_order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order.id"), index=True)
    invoice_number: Mapped[str] = mapped_column(String(64), default="")
    invoice_date: Mapped[date | None] = mapped_column(Date)
    requisition_id: Mapped[int | None] = mapped_column(ForeignKey("requisition.id"), index=True)
    delivered_by: Mapped[str] = mapped_column(String(128), default="")
    received_by: Mapped[str] = mapped_column(String(128), default="")
    cost_center_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"), index=True)
    work_order: Mapped[str] = mapped_column(String(64), default="")

    supplier: Mapped[Company | None] = relationship()
    cost_center: Mapped[CostCenter | None] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    requisition: Mapped[Requisition | None] = relationship()
    lines: Mapped[list[StockMovementLine]] = relationship(
        back_populates="movement", cascade="all, delete-orphan", order_by="StockMovementLine.id")
    attachments: Mapped[list[MovementAttachment]] = relationship(
        back_populates="movement", cascade="all, delete-orphan", order_by="MovementAttachment.id")

    @property
    def subtotal(self) -> Decimal:
        return sum((ln.subtotal for ln in self.lines), Decimal(0))

    @property
    def tax_total(self) -> Decimal:
        return sum((Decimal(ln.tax_amount or 0) for ln in self.lines), Decimal(0))

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.tax_total

    @property
    def is_entry(self) -> bool:
        return self.type in (10, 11)


class StockMovementLine(Base):
    """Renglón del libro: cantidad con signo (+ entra, − sale) de una parte en una ubicación."""

    __tablename__ = "stock_movement_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movement.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("stock_location.id"), index=True)
    stock_item_id: Mapped[int | None] = mapped_column(ForeignKey("stock_item.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)  # con signo, en unidades de la parte
    unit_cost: Mapped[Decimal] = mapped_column(MONEY, default=0)  # costo unitario neto de descuento, antes de IVA
    list_price: Mapped[Decimal | None] = mapped_column(MONEY)  # precio unitario facturado antes de descuento
    discount_pct: Mapped[Decimal] = mapped_column(Numeric(9, 6), default=0)  # % de descuento comercial
    tax_in_value: Mapped[bool] = mapped_column(Boolean, default=False)  # ¿`value` incluye el IVA? (base contable)
    value: Mapped[Decimal] = mapped_column(MONEY, default=0)  # quantity × costo (con signo): valoración
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)  # % de IVA (solo entradas)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    requisition_line_id: Mapped[int | None] = mapped_column(ForeignKey("requisition_line.id"), index=True)
    po_line_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order_line.id"))
    notes: Mapped[str] = mapped_column(String(250), default="")

    movement: Mapped[StockMovement] = relationship(back_populates="lines")
    part: Mapped[Part] = relationship()
    location: Mapped[StockLocation | None] = relationship()
    requisition_line: Mapped[RequisitionLine | None] = relationship()

    @property
    def subtotal(self) -> Decimal:
        return abs(Decimal(self.quantity)) * Decimal(self.unit_cost or 0)

    @property
    def total(self) -> Decimal:
        return self.subtotal + Decimal(self.tax_amount or 0)

    @property
    def discount_amount(self) -> Decimal:
        if self.list_price is None:
            return Decimal(0)
        return abs(Decimal(self.quantity)) * (Decimal(self.list_price) - Decimal(self.unit_cost or 0))


class ConsignmentSettlement(TimestampMixin, Base):
    """Legalización mensual de la consignación (LEG-…): la factura del proveedor que da costo a lo consumido.

    Como en el SISPO de Área Limpia (tipos 10 y 11): lo consumido en el mes desde la bodega en consignación se
    factura y su costo se carga a cada centro de costo o placa. No mueve existencias ni el valor del inventario
    propio: la mercancía ya salió a costo cero.
    """

    __tablename__ = "consignment_settlement"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("company.id"), index=True)
    period: Mapped[str] = mapped_column(String(7), index=True)  # AAAA-MM
    invoice_number: Mapped[str] = mapped_column(String(64))
    invoice_date: Mapped[date] = mapped_column(Date)
    purchase_order_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order.id"))
    created_by: Mapped[str] = mapped_column(String(64), default="")
    notes: Mapped[str] = mapped_column(Text, default="")

    supplier: Mapped[Company] = relationship()
    purchase_order: Mapped[PurchaseOrder | None] = relationship()
    lines: Mapped[list[ConsignmentSettlementLine]] = relationship(
        back_populates="settlement", cascade="all, delete-orphan", order_by="ConsignmentSettlementLine.id")

    @property
    def subtotal(self) -> Decimal:
        return sum((Decimal(ln.quantity) * Decimal(ln.unit_cost) for ln in self.lines), Decimal(0))

    @property
    def tax_total(self) -> Decimal:
        return sum((Decimal(ln.tax_amount) for ln in self.lines), Decimal(0))


class ConsignmentSettlementLine(Base):
    __tablename__ = "consignment_settlement_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    settlement_id: Mapped[int] = mapped_column(ForeignKey("consignment_settlement.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    cost_center_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    list_price: Mapped[Decimal] = mapped_column(MONEY)  # precio facturado antes de descuento
    discount_pct: Mapped[Decimal] = mapped_column(Numeric(9, 6), default=0)
    unit_cost: Mapped[Decimal] = mapped_column(MONEY)  # neto antes de IVA
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=0)
    tax_amount: Mapped[Decimal] = mapped_column(MONEY, default=0)
    value: Mapped[Decimal] = mapped_column(MONEY)  # valor contable cargado al centro de costo
    tax_in_value: Mapped[bool] = mapped_column(Boolean, default=True)

    settlement: Mapped[ConsignmentSettlement] = relationship(back_populates="lines")
    part: Mapped[Part] = relationship()
    cost_center: Mapped[CostCenter | None] = relationship()


class ServiceReceipt(Base):
    """Recibido a satisfacción de una línea de orden de servicio. No mueve inventario."""

    __tablename__ = "service_receipt"
    id: Mapped[int] = mapped_column(primary_key=True)
    po_line_id: Mapped[int] = mapped_column(ForeignKey("purchase_order_line.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    received_on: Mapped[date] = mapped_column(Date)
    received_by: Mapped[str] = mapped_column(String(128))  # quien recibe a satisfacción
    cost_center_id: Mapped[int | None] = mapped_column(ForeignKey("cost_center.id"), index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    po_line: Mapped[PurchaseOrderLine] = relationship()
    cost_center: Mapped[CostCenter | None] = relationship()


class MovementAttachment(Base):
    """Soporte documental (OC, factura...). Se guarda en la BD: Streamlit Cloud no tiene disco persistente."""

    __tablename__ = "movement_attachment"
    id: Mapped[int] = mapped_column(primary_key=True)
    movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movement.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # orden_compra | factura | otro
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100), default="application/octet-stream")
    size: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_by: Mapped[str] = mapped_column(String(64), default="sistema")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    movement: Mapped[StockMovement] = relationship(back_populates="attachments")


# ---------------------------------------------------------------- documentos de almacén (propios)
class WarehouseTransfer(TimestampMixin, Base):
    """Traslado entre bodegas (TB-…): se graba en estado Creado y al procesarse escribe un movimiento TRA-….

    Mueve de una bodega propia (con sus estantes) a otra bodega propia o a una ubicación dentro de ella. El costo
    viaja con la mercancía, así que el valor del inventario no cambia.
    """

    __tablename__ = "warehouse_transfer"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True)
    agency: Mapped[str] = mapped_column(String(128), default="")
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("stock_location.id"))
    destination_id: Mapped[int] = mapped_column(ForeignKey("stock_location.id"))
    status: Mapped[int] = mapped_column(Integer, default=10, index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    processed_by: Mapped[str] = mapped_column(String(64), default="")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    movement_id: Mapped[int | None] = mapped_column(ForeignKey("stock_movement.id"))

    source: Mapped[StockLocation] = relationship(foreign_keys=[source_id])
    destination: Mapped[StockLocation] = relationship(foreign_keys=[destination_id])
    movement: Mapped[StockMovement | None] = relationship()
    lines: Mapped[list[WarehouseTransferLine]] = relationship(
        back_populates="transfer", cascade="all, delete-orphan", order_by="WarehouseTransferLine.id")


class WarehouseTransferLine(Base):
    __tablename__ = "warehouse_transfer_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("warehouse_transfer.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)

    transfer: Mapped[WarehouseTransfer] = relationship(back_populates="lines")
    part: Mapped[Part] = relationship()


class WarehouseReturn(TimestampMixin, Base):
    """Devolución a almacén (DV-…) de lo entregado en una salida. Al procesarse escribe un movimiento DEV-….

    La mercancía vuelve a existencias en la bodega destino de cada renglón, al costo con que salió.
    """

    __tablename__ = "warehouse_return"
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(32), unique=True)
    agency: Mapped[str] = mapped_column(String(128), default="")
    return_type: Mapped[str] = mapped_column(String(32), default="no_consumo")
    exit_movement_id: Mapped[int] = mapped_column(ForeignKey("stock_movement.id"), index=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[int] = mapped_column(Integer, default=10, index=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(64), default="")
    processed_by: Mapped[str] = mapped_column(String(64), default="")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime)
    movement_id: Mapped[int | None] = mapped_column(ForeignKey("stock_movement.id"))

    exit_movement: Mapped[StockMovement] = relationship(foreign_keys=[exit_movement_id])
    movement: Mapped[StockMovement | None] = relationship(foreign_keys=[movement_id])
    lines: Mapped[list[WarehouseReturnLine]] = relationship(
        back_populates="ret", cascade="all, delete-orphan", order_by="WarehouseReturnLine.id")


class WarehouseReturnLine(Base):
    __tablename__ = "warehouse_return_line"
    id: Mapped[int] = mapped_column(primary_key=True)
    return_id: Mapped[int] = mapped_column(ForeignKey("warehouse_return.id"), index=True)
    part_id: Mapped[int] = mapped_column(ForeignKey("part.id"), index=True)
    quantity: Mapped[Decimal] = mapped_column(QTY)  # cantidad que vuelve (0 = no se devuelve este artículo)
    location_id: Mapped[int] = mapped_column(ForeignKey("stock_location.id"))  # bodega o ubicación destino

    ret: Mapped[WarehouseReturn] = relationship(back_populates="lines")
    part: Mapped[Part] = relationship()
    location: Mapped[StockLocation] = relationship()
