"""Carga masiva de existencias desde Excel o CSV.

Dos modos:
- ``conteo``: el archivo indica la existencia REAL por artículo y ubicación. Se registra un ajuste por la
  diferencia con lo que hay en el sistema (positiva o negativa).
- ``entrada``: el archivo indica cantidades que INGRESAN y se suman a lo existente.

En ambos casos se genera un único documento CAR-… en el libro de movimientos. La aplicación vuelve a validar el
archivo contra el estado actual de la base (puede haber cambiado desde la vista previa) y solo aplica las filas
válidas; las demás se reportan en el resumen. Los códigos que no existen son errores: no se crean artículos.
"""

from __future__ import annotations

import io
import unicodedata
from decimal import Decimal, InvalidOperation

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Part, StockItem, StockLocation, StockMovement, User
from ..status import MovementType
from . import ledger
from .common import ValidationError, require
from .locks import is_postgres, lock
from .stock import create_stock, remove_stock

MODES = {"conteo": "Conteo (el archivo fija la existencia)", "entrada": "Entrada (el archivo suma a la existencia)"}
REQUIRED = ("codigo", "cantidad")
OPTIONAL = ("ubicacion", "costo_unitario", "lote")
ALIASES = {
    "codigo": {"codigo", "code", "ipn", "referencia", "ref", "sku_interno", "codigo_articulo"},
    "cantidad": {"cantidad", "cant", "qty", "stock", "existencia", "existencias", "saldo"},
    "ubicacion": {"ubicacion", "bodega", "location", "almacen"},
    "costo_unitario": {"costo_unitario", "costo", "unit_cost", "precio", "costo_sin_iva", "valor_unitario"},
    "lote": {"lote", "batch"},
}
MAX_ROWS = 5000
NEW, UPDATE, SAME, ERROR = "Nuevo", "Actualización", "Sin cambio", "Error"


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().strip().lower()
    return "_".join(t.replace("-", " ").replace(".", " ").split())


def read_file(filename: str, data: bytes) -> pd.DataFrame:
    """Lee CSV (coma o punto y coma, UTF-8 o Latin-1) o Excel (primera hoja) como texto."""
    name = (filename or "").lower()
    if not data:
        raise ValidationError("El archivo está vacío.")
    try:
        if name.endswith((".xlsx", ".xlsm")):
            df = pd.read_excel(io.BytesIO(data), dtype=str, engine="openpyxl")
        elif name.endswith(".csv") or name.endswith(".txt"):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("latin-1")
            df = pd.read_csv(io.StringIO(text), dtype=str, sep=None, engine="python")
        else:
            raise ValidationError("Formato no soportado: use .xlsx o .csv.")
    except ValidationError:
        raise
    except Exception as e:  # archivo corrupto o mal formado
        raise ValidationError(f"No se pudo leer el archivo: {e}") from None
    df = df.dropna(how="all")
    rename = {}
    for col in df.columns:
        key = _norm(col)
        for canon, names in ALIASES.items():
            if key in names:
                if canon in rename.values():
                    raise ValidationError(f"Hay dos columnas que corresponden a «{canon}».")
                rename[col] = canon
    df = df.rename(columns=rename)
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValidationError(f"Faltan columnas obligatorias: {', '.join(missing)}. Columnas encontradas: "
                              f"{', '.join(map(str, df.columns))}. Descargue la plantilla.")
    if df.empty:
        raise ValidationError("El archivo no tiene filas de datos.")
    if len(df) > MAX_ROWS:
        raise ValidationError(f"El archivo tiene {len(df)} filas; el máximo por carga es {MAX_ROWS}.")
    for c in OPTIONAL:
        if c not in df.columns:
            df[c] = None
    df = df[list(REQUIRED) + list(OPTIONAL)].copy()
    df.insert(0, "fila", [i + 2 for i in range(len(df))])  # fila 1 = encabezados
    return df.reset_index(drop=True)


def _num(value) -> Decimal | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    s = str(value).strip().replace(" ", "")
    if s == "" or s.lower() == "nan":
        return None
    if "," in s and "." in s:  # 1.234,5 o 1,234.5: el último separador es el decimal
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(str(value)) from None
    if not d.is_finite():
        raise ValueError(str(value))
    return d


def _text(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


def _physical_items(session: Session, part_id: int, location_id: int) -> list[StockItem]:
    return list(session.scalars(select(StockItem).where(
        StockItem.part_id == part_id, StockItem.location_id == location_id, StockItem.quantity > 0).order_by(StockItem.id)))


def analyze(session: Session, df: pd.DataFrame, mode: str, default_location_id: int | None = None) -> list[dict]:
    """Valida cada fila y la clasifica en Nuevo / Actualización / Sin cambio / Error, sin modificar nada."""
    if mode not in MODES:
        raise ValidationError("Modo de carga inválido.")
    parts_by_code = {p.IPN.lower(): p for p in session.scalars(select(Part).where(Part.IPN.is_not(None)))}
    locs = session.scalars(select(StockLocation)).all()
    by_path = {loc.pathstring.lower(): loc for loc in locs}
    by_name: dict[str, list[StockLocation]] = {}
    for loc in locs:
        by_name.setdefault(loc.name.lower(), []).append(loc)
    default_loc = session.get(StockLocation, default_location_id) if default_location_id else None
    seen: dict[tuple[int, int], int] = {}
    out = []
    for r in df.to_dict("records"):
        row = {"Fila": r["fila"], "Código": _text(r["codigo"]), "Artículo": "", "Ubicación": "",
               "Cantidad archivo": None, "Existencia actual": None, "Movimiento": None, "Costo unitario": None,
               "Lote": _text(r["lote"]), "Resultado": ERROR, "Detalle": "", "_part_id": None, "_location_id": None}
        out.append(row)
        errors = []
        part = parts_by_code.get(row["Código"].lower()) if row["Código"] else None
        if not row["Código"]:
            errors.append("Código vacío")
        elif part is None:
            errors.append("Código no existe en el catálogo")
        else:
            row["Artículo"] = part.name
            if not part.active:
                errors.append("Artículo inactivo")
            if part.virtual:
                errors.append("Artículo virtual (no maneja existencias)")
            if part.trackable:
                errors.append("Artículo serializado: regístrelo por Entradas indicando los seriales")
        # ubicación
        loc = None
        loc_text = _text(r["ubicacion"])
        if loc_text:
            loc = by_path.get(loc_text.lower())
            if loc is None:
                cands = by_name.get(loc_text.lower(), [])
                if len(cands) == 1:
                    loc = cands[0]
                elif len(cands) > 1:
                    errors.append(f"Ubicación «{loc_text}» ambigua: use la ruta completa")
                else:
                    errors.append(f"Ubicación «{loc_text}» no existe")
        else:
            loc = default_loc or (part.default_location if part is not None else None)
            if loc is None:
                errors.append("Sin ubicación (ni en el archivo, ni por defecto)")
        if loc is not None:
            row["Ubicación"] = loc.pathstring
            if loc.structural:
                errors.append("Ubicación estructural: no guarda existencias")
        # números
        qty = cost = None
        try:
            qty = _num(r["cantidad"])
            if qty is None:
                errors.append("Cantidad vacía")
            elif mode == "conteo" and qty < 0:
                errors.append("La cantidad no puede ser negativa")
            elif mode == "entrada" and qty <= 0:
                errors.append("La cantidad debe ser mayor que cero")
        except ValueError:
            errors.append(f"Cantidad no numérica: «{r['cantidad']}»")
        try:
            cost = _num(r["costo_unitario"])
            if cost is not None and cost < 0:
                errors.append("El costo no puede ser negativo")
        except ValueError:
            errors.append(f"Costo no numérico: «{r['costo_unitario']}»")
        row["Cantidad archivo"], row["Costo unitario"] = qty, cost
        if part is not None and loc is not None:
            key = (part.id, loc.id)
            if key in seen:
                errors.append(f"Repetido: el mismo artículo y ubicación ya está en la fila {seen[key]}")
            else:
                seen[key] = row["Fila"]
            current = sum((Decimal(i.quantity) for i in _physical_items(session, part.id, loc.id)), Decimal(0))
            row["Existencia actual"] = current
            if qty is not None and not errors:
                move = qty - current if mode == "conteo" else qty
                row["Movimiento"] = move
                if move < 0 and any(i.serial for i in _physical_items(session, part.id, loc.id)):
                    errors.append("Hay ítems serializados en la ubicación: ajústelos individualmente")
                if move > 0 and cost is None:
                    row["Detalle"] = "Sin costo: se usa el costo promedio vigente"
                row["Resultado"] = SAME if move == 0 else (NEW if current == 0 else UPDATE)
        row["_part_id"] = part.id if part is not None else None
        row["_location_id"] = loc.id if loc is not None else None
        if errors:
            row["Resultado"], row["Movimiento"] = ERROR, None
            row["Detalle"] = "; ".join(errors)
    return out


def summarize(rows: list[dict]) -> dict[str, int]:
    out = {NEW: 0, UPDATE: 0, SAME: 0, ERROR: 0}
    for r in rows:
        out[r["Resultado"]] += 1
    return out


def apply(session: Session, df: pd.DataFrame, mode: str, default_location_id: int | None = None, notes: str = "",
          user: User | None = None) -> tuple[StockMovement, list[dict]]:
    """Revalida y aplica las filas válidas en un documento CAR-…. Devuelve (documento, filas con resultado)."""
    require(user, "stock")
    rows = analyze(session, df, mode, default_location_id)
    if is_postgres(session):  # bloquea los artículos del archivo y recalcula con los saldos de ese momento
        lock(session, parts=[r["_part_id"] for r in rows])
        rows = analyze(session, df, mode, default_location_id)
    valid = [r for r in rows if r["Resultado"] in (NEW, UPDATE)]
    if not valid:
        raise ValidationError("No hay filas válidas con cambios para cargar.")
    mv = ledger.start_movement(session, MovementType.BULK_LOAD, user,
                               notes=notes or f"Carga masiva · modo {mode} · {len(valid)} filas")
    for r in valid:
        part = session.get(Part, r["_part_id"])
        move = Decimal(r["Movimiento"])
        if move > 0:
            create_stock(session, part, move, r["_location_id"], batch=r["Lote"], purchase_price=r["Costo unitario"],
                         tracking_notes=f"{mv.reference} fila {r['Fila']}", movement=mv, user=user, _skip_perm=True)
        else:
            left = -move
            for it in _physical_items(session, part.id, r["_location_id"]):
                if left <= 0:
                    break
                take = min(Decimal(it.quantity), left)
                remove_stock(session, it, take, f"{mv.reference} fila {r['Fila']}", user=user, _skip_perm=True,
                             movement=mv)
                left -= take
        r["Detalle"] = (r["Detalle"] + "; " if r["Detalle"] else "") + f"Aplicado en {mv.reference}"
    session.flush()
    return mv, rows


def template_bytes() -> bytes:
    df = pd.DataFrame([
        {"codigo": "T-1", "cantidad": 120, "ubicacion": "Bodega Principal / Estante A", "costo_unitario": 85.5,
         "lote": "L-2026-01"},
        {"codigo": "M-1", "cantidad": 4, "ubicacion": "", "costo_unitario": "", "lote": ""},
    ])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="existencias")
        pd.DataFrame({"columna": ["codigo", "cantidad", "ubicacion", "costo_unitario", "lote"],
                      "obligatoria": ["sí", "sí", "no", "no", "no"],
                      "descripción": ["Referencia interna (IPN) del artículo",
                                      "Conteo: existencia real. Entrada: cantidad que ingresa",
                                      "Ruta completa o nombre único. Vacío = ubicación elegida o la del artículo",
                                      "Costo por unidad antes de IVA. Vacío = costo promedio vigente",
                                      "Lote de las unidades que ingresan"]}).to_excel(
            xw, index=False, sheet_name="instrucciones")
    return buf.getvalue()
