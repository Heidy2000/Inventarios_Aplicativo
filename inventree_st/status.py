"""Códigos de estado.

Los valores numéricos replican los de InvenTree (stock/status_codes.py, order/status_codes.py,
build/status_codes.py) para facilitar una futura migración de datos entre ambos sistemas.
Los estados de requisición son propios de esta aplicación (InvenTree no tiene requisiciones).
"""

from enum import IntEnum


class LabeledEnum(IntEnum):
    """IntEnum con etiqueta en español."""

    @property
    def label(self) -> str:
        return self._labels().get(self.value, self.name)

    @classmethod
    def _labels(cls) -> dict[int, str]:
        return {}

    @classmethod
    def choices(cls) -> dict[int, str]:
        return {m.value: m.label for m in cls}

    @classmethod
    def label_of(cls, value) -> str:
        try:
            return cls(value).label
        except ValueError:
            return str(value)


class StockStatus(LabeledEnum):
    OK = 10
    ATTENTION = 50
    DAMAGED = 55
    DESTROYED = 60
    REJECTED = 65
    LOST = 70
    QUARANTINED = 75
    RETURNED = 85

    @classmethod
    def _labels(cls):
        return {10: "OK", 50: "Requiere atención", 55: "Dañado", 60: "Destruido",
                65: "Rechazado", 70: "Perdido", 75: "En cuarentena", 85: "Devuelto"}


# Igual que StockStatusGroups.AVAILABLE_CODES en InvenTree
AVAILABLE_STOCK_CODES = [StockStatus.OK, StockStatus.ATTENTION, StockStatus.DAMAGED, StockStatus.RETURNED]


class StockHistoryCode(LabeledEnum):
    CREATED = 1
    EDITED = 5
    ASSIGNED_SERIAL = 6
    STOCK_COUNT = 10
    STOCK_ADD = 11
    STOCK_REMOVE = 12
    STOCK_SERIALIZED = 13
    STOCK_MOVE = 20
    STOCK_UPDATE = 25
    SPLIT_FROM_PARENT = 40
    SPLIT_CHILD_ITEM = 42
    BUILD_OUTPUT_COMPLETED = 55
    BUILD_CONSUMED = 57
    SHIPPED_AGAINST_SALES_ORDER = 60
    RECEIVED_AGAINST_PURCHASE_ORDER = 70
    SENT_TO_CUSTOMER = 100

    @classmethod
    def _labels(cls):
        return {
            1: "Ítem creado", 5: "Ítem editado", 6: "Número de serie asignado",
            10: "Conteo de inventario", 11: "Entrada manual", 12: "Salida manual",
            13: "Serializado", 20: "Cambio de ubicación", 25: "Estado actualizado",
            40: "Dividido desde ítem padre", 42: "Ítem hijo separado",
            55: "Producido por orden de construcción", 57: "Consumido por orden de construcción",
            60: "Despachado contra orden de venta", 70: "Recibido contra orden de compra",
            100: "Enviado al cliente",
        }


class PurchaseOrderStatus(LabeledEnum):
    PENDING = 10
    PLACED = 20
    ON_HOLD = 25
    COMPLETE = 30
    CANCELLED = 40

    @classmethod
    def _labels(cls):
        return {10: "Pendiente", 20: "Emitida", 25: "En espera", 30: "Completa", 40: "Cancelada"}


OPEN_PO_CODES = [PurchaseOrderStatus.PENDING, PurchaseOrderStatus.PLACED, PurchaseOrderStatus.ON_HOLD]


class RequisitionStatus(LabeledEnum):
    """Propio de esta aplicación.

    Flujo de dos niveles (fase 4, confirmado por Área Limpia el 14-dic-2026): Creada → En aprobación del área
    (gerente del área del solicitante) → En aprobación general → Aprobada (en compras) → … → Cerrada.
    Cualquiera de los dos niveles puede devolver (vuelve al solicitante: Devuelta) o anular.
    Los valores numéricos antiguos se conservan para no alterar el historial: 20 «Pendiente de aprobación» pasa a
    significar el primer nivel; 40 «Rechazada» queda solo para registros históricos (ahora se anula).
    """

    DRAFT = 10
    RETURNED = 15
    SUBMITTED = 20  # en aprobación del área (nivel 1)
    GENERAL = 25  # en aprobación general (nivel 2)
    APPROVED = 30
    REJECTED = 40  # histórico
    ORDERED = 50  # en compras, con parte de lo aprobado ya en órdenes
    PARTIAL = 55
    CANCELLED = 60
    FULFILLED = 70
    CLOSED = 80  # todo lo aprobado quedó en órdenes o entregado: sale de Compras (Bodega aún puede entregar)

    @classmethod
    def _labels(cls):
        return {10: "Creada", 15: "Devuelta", 20: "En aprobación del área", 25: "En aprobación general",
                30: "Aprobada", 40: "Rechazada", 50: "En compras con OC parcial", 55: "Atendida parcialmente",
                60: "Anulada", 70: "Atendida", 80: "Cerrada (en OC)"}


# Estado agrupado que se muestra a los usuarios (pedido por Área Limpia): el detallado sigue visible al lado.
REQ_GROUPS = {
    "Creada": [RequisitionStatus.DRAFT],
    "Devuelta": [RequisitionStatus.RETURNED],
    "En aprobaciones": [RequisitionStatus.SUBMITTED, RequisitionStatus.GENERAL],
    "En compras": [RequisitionStatus.APPROVED, RequisitionStatus.ORDERED, RequisitionStatus.PARTIAL],
    "Cerrada": [RequisitionStatus.CLOSED, RequisitionStatus.FULFILLED],
    "Anulada": [RequisitionStatus.CANCELLED, RequisitionStatus.REJECTED],
}


def req_group(status) -> str:
    return next((g for g, codes in REQ_GROUPS.items() if status in codes), str(status))


# Estados en los que el solicitante edita la requisición
EDITABLE_REQ_CODES = [RequisitionStatus.DRAFT, RequisitionStatus.RETURNED]
PENDING_APPROVAL_CODES = [RequisitionStatus.SUBMITTED, RequisitionStatus.GENERAL]

# Requisiciones que pueden atenderse con una salida de bodega (Cerrada = ya pedida toda: llega y se entrega)
DELIVERABLE_REQ_CODES = [RequisitionStatus.APPROVED, RequisitionStatus.ORDERED, RequisitionStatus.PARTIAL,
                         RequisitionStatus.CLOSED]


class MovementType(LabeledEnum):
    """Tipo de documento del libro de movimientos (propio de esta aplicación)."""

    OPENING = 1
    ENTRY = 10
    PO_RECEIPT = 11
    RETURN = 16
    EXIT = 20
    SO_SHIPMENT = 21
    ADJUSTMENT = 30
    BULK_LOAD = 31
    TRANSFER = 40
    BUILD = 50

    @classmethod
    def _labels(cls):
        return {1: "Saldo inicial", 10: "Entrada", 11: "Entrada por orden de compra",
                16: "Entrada por devolución a almacén", 20: "Salida",
                21: "Salida por venta", 30: "Ajuste", 31: "Carga masiva", 40: "Traslado",
                50: "Producción (consumo y salida)"}

    @property
    def prefix(self) -> str:
        return {1: "INI", 10: "ENT", 11: "ENT", 16: "DEV", 20: "SAL", 21: "SAL", 30: "AJU", 31: "CAR", 40: "TRA",
                50: "PRD"}[self.value]


ENTRY_TYPES = [MovementType.ENTRY, MovementType.PO_RECEIPT]


class WarehouseDocStatus(LabeledEnum):
    """Estado de los documentos de almacén que se graban antes de mover existencias (traslados, devoluciones).

    Creado: editable, no mueve nada. Procesado: ya escribió el libro de movimientos (no se edita). Anulado: se
    descartó antes de procesarse (nunca movió existencias).
    """

    CREATED = 10
    PROCESSED = 20
    CANCELLED = 30

    @classmethod
    def _labels(cls):
        return {10: "Creado", 20: "Procesado", 30: "Anulado"}
EXIT_TYPES = [MovementType.EXIT, MovementType.SO_SHIPMENT]


class Role:
    """Roles de usuario (simplificación de los RuleSet de InvenTree)."""

    ADMIN = "admin"
    APPROVER = "aprobador"
    AREA_APPROVER = "aprobador_area"
    BUYER = "compras"
    OPERATOR = "operador"
    REQUESTER = "solicitante"
    VIEWER = "lector"

    LABELS = {
        ADMIN: "Administrador",
        APPROVER: "Aprobador general",  # decide el segundo nivel (y el primero, si además tiene un área asignada)
        AREA_APPROVER: "Aprobador de área",  # decide el primer nivel de las áreas que se le asignen
        BUYER: "Compras",
        OPERATOR: "Operador de inventario",  # antes también compras; se separó el 22-dic-2026
        REQUESTER: "Solicitante (solo requisiciones)",
        VIEWER: "Solo lectura (reportes)",
    }
    ALL = list(LABELS)


UNITS = ["und", "kg", "g", "t", "l", "ml", "m", "cm", "mm", "m2", "m3", "caja", "paquete", "rollo",
         "par", "juego", "galón", "hora",
         # unidades del maestro de artículos del ERP anterior (dic-2026)
         "kit", "servicio", "mes", "lb", "cuarto", "bulto", "resma"]
