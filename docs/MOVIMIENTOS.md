# Etapa 2 · Libro de movimientos, entradas, salidas, carga masiva y reportes

## 1. Problema que resuelve (diagnóstico del código anterior)

| Hallazgo | Consecuencia |
|---|---|
| La existencia era solo un saldo en `stock_item.quantity` | No había forma de reconstruir la existencia o el valor en una fecha pasada |
| `stock_item_tracking` es un historial por ítem con detalles en JSON; al dividir un ítem se **copia** el historial del padre al hijo | Sumar ese historial duplica movimientos: no sirve como kardex |
| Despachos de venta y consumos de producción no registraban la cantidad que salía | Las salidas no se podían cuantificar |
| Cuatro caminos distintos cambiaban existencias (manual, OC, venta, producción) | Cada reporte habría tenido que calcular por su lado |
| Las requisiciones solo terminaban en OC | No se podía atender una requisición desde bodega ni medir lo entregado |

## 2. Diseño: una sola fuente de verdad

```
            requisición ──┐                      ┌── kardex
   orden de compra ──┐    │                      ├── inventario actual / mensual
                     ▼    ▼                      ├── histórico de movimientos
 entradas · salidas · ajustes · traslados ──► stock_movement + stock_movement_line ──┼── análisis de existencias
 carga masiva · ventas · producción               (documento)     (libro)           └── requisiciones atendidas
                     │
                     └──► stock_item.quantity (saldo operativo por lote/serial/ubicación)
```

Tablas nuevas:

| Tabla | Propósito | Campos clave |
|---|---|---|
| `stock_movement` | Documento con identificador único por tipo | `reference` (ENT-000001, SAL-…, DEV-…, AJU-…, TRA-…, CAR-…, INI-…, PRD-…), `type`, `date`, `created_by`, proveedor, OC, factura (número y fecha), requisición, `delivered_by`, `received_by`, notas |
| `stock_movement_line` | Renglón del libro | parte, ubicación, ítem, **cantidad con signo**, costo unitario antes de IVA, `value` (cantidad × costo, con signo), % IVA e IVA, línea de requisición, línea de OC |
| `movement_attachment` | Soportes (OC, factura, otros) | archivo en la BD (Streamlit Cloud no tiene disco persistente), máx. 5 MB, formatos permitidos |
| `requisition_event` | Bitácora de estados de cada requisición | estado, fecha y hora, usuario, detalle |

Columna nueva: `requisition_line.stock_at_request` (foto de la existencia al solicitar). Se agrega sola al
arrancar en bases existentes (`db.ADDED_COLUMNS`).

Reglas de integridad:

- **Toda** función que cambia cantidades escribe el libro en la misma transacción: `create_stock`, `add_stock`,
  `remove_stock`, `count_stock`, `move_stock`, `receive_line`, `ship_line`, `complete_build_output`, entradas,
  salidas y carga masiva. Dividir y serializar no cambian cantidades por ubicación y no escriben libro.
- `ledger.reconcile()` compara libro vs. saldos por parte y ubicación. Se ejecuta al final de **cada** prueba
  automática y desde *Administración → Datos → Verificar ahora*.
- Bases creadas antes de esta etapa: al arrancar se genera un documento **INI** con el saldo inicial (una sola vez).
- Las salidas validan todo antes de modificar: nunca superan lo disponible (estados disponibles, FEFO/FIFO) y,
  con requisición, nunca superan lo pendiente de cada línea.
- La misma factura no se puede registrar dos veces para el mismo proveedor.

## 3. Valoración

- **Costo promedio ponderado móvil**, global por parte: `Σ valor / Σ cantidad` del libro.
- **Provisional**: el método definitivo (PEPS o promedio) está pendiente de Contabilidad.
- Entradas por compra (fase 3, Área Limpia): solo a bodega propia, contra una OC emitida y con número y fecha de
  factura. Cada renglón guarda el **precio facturado antes de descuento**, el **% de descuento** (6 decimales), el
  **costo neto antes de IVA** y el **IVA**. El precio lo escribe quien registra: no se toma de la OC ni del promedio.
- El **valor contable** es **con IVA** por defecto, como contabiliza hoy Área Limpia. Para valorar antes de IVA:
  `[inventario] iva_en_costo = false` en *secrets* (o `IVA_EN_COSTO=0`). Cada renglón guarda en `tax_in_value`
  la base que usó; cambiar la opción con movimientos registrados mezcla bases en el promedio.
- Entradas a bodegas de consignación: del proveedor dueño de la bodega, sin OC y a costo cero.
- Salidas, consumos y traslados se valoran al promedio vigente; cuando una salida deja la parte en cero, el valor
  queda en cero exacto (sin residuos de redondeo).
- Devoluciones a almacén (DEV-…): lo devuelto vuelve al **costo con que salió** en esa salida, no al promedio
  vigente; si se completa lo entregado, el valor devuelto es exactamente el de la salida. El movimiento lleva el
  centro de costo, la OT y la requisición de la salida, y los reportes de consumo lo restan (consumo neto).
  No reabre lo pendiente de la requisición: si se vuelve a necesitar, se crea una requisición nueva (Hei, 14-dic).
- Traslados entre bodegas (documento TB-…, movimiento TRA-…): un renglón sale del origen y otro entra al destino
  por el mismo valor; el valor total no cambia. Solo entre bodegas propias.
- Producción (retirada en dic-2026): en bases antiguas, el producto terminado entró con el costo de los componentes consumidos.

## 4. Requisiciones

Estados: Borrador → Pendiente de aprobación → Aprobada / Rechazada → (Convertida en OC) → Atendida parcialmente →
Atendida. Una requisición aprobada puede atenderse desde bodega con **Salidas** y/o convertir lo pendiente en OC.
Lo entregado por línea se calcula del libro (renglones enlazados a la línea), no se guarda aparte.

**No existe un paso de «revisión» separado de la aprobación.** Los tiempos se miden como creación → radicación →
decisión → atención completa. Si se necesita una revisión previa (p. ej. jefe de área y luego compras), es un
cambio de flujo que conviene decidir aparte.

## 5. Supuestos tomados (verificar)

1. Costo promedio ponderado y valoración antes de IVA (configurable).
2. Carga masiva de existencias en dos modos: *conteo* (fija la existencia y ajusta la diferencia) y *entrada*
   (suma). Los artículos nuevos se crean con la carga de datos maestros (hoja `articulos`), que se procesa antes
   que las existencias en el mismo libro. Artículos serializados se registran por Entradas.
3. «Órdenes por aprobar» = requisiciones pendientes (las OC no tienen aprobación en el sistema).
4. Las fechas de movimiento no pueden ser futuras; sí anteriores (registro tardío).

## 6. Limitaciones conocidas

- El cambio de estado de un ítem (p. ej. a «Perdido») no es un movimiento: la unidad sigue en el libro hasta que
  se retire con una salida o ajuste. El reporte de inventario muestra «Existencia» (libro) y «Disponible».
- Sin bloqueo de concurrencia: dos salidas simultáneas del mismo ítem pueden competir (el último en guardar gana
  la validación). Aceptable para evaluación; para operación intensiva se requiere bloqueo de filas.
- Sin anulación de documentos: un error se corrige con un movimiento contrario (ajuste), que también queda trazado.
- Las fechas de `created_at` las pone el servidor de BD y las de eventos la aplicación: si sus zonas horarias
  difieren, los tiempos de aprobación pueden desplazarse. En Streamlit Cloud + Neon/Supabase ambos usan UTC.

## 7. Carga masiva de datos maestros

`services/masterdata.py`. Hojas reconocidas y su clave: `ubicaciones` (ruta), `categorias` (ruta), `empresas`
(nombre), `articulos` (código IPN), `proveedores` (proveedor + SKU) y `existencias` (código + ubicación). Se
procesan en ese orden. Si la clave existe se actualiza, si no se crea; las celdas vacías no cambian nada. Cada fila
usa las mismas funciones de servicio que las pantallas y corre en su propio *savepoint*: una fila con error se
revierte sin afectar a las demás. La vista previa ejecuta todo y lo revierte al final, así que muestra exactamente
el resultado. Volver a cargar el mismo archivo da «Sin cambio» (es idempotente).
