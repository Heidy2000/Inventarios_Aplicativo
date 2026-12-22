# Etapa 1 · Análisis de InvenTree y matriz de adaptación a Streamlit

Fuente analizada: repositorio oficial [inventree/InvenTree](https://github.com/inventree/InvenTree), rama `master`,
commit `83cf4770` (30-nov-2026), versión de software `1.8.0 dev`, versión de API 585. Licencia MIT
(© 2017 InvenTree Developers).

> Lo que sigue son **hechos verificados** leyendo el código (nombres de apps, modelos, campos, códigos de estado,
> dependencias) salvo donde se indica *interpretación* o *recomendación*.

## 1. Arquitectura del original

| Capa | Tecnología | Tamaño aproximado |
|---|---|---|
| Backend | Django 5 + Django REST Framework, ~182 000 líneas de Python (sin migraciones) | `src/backend/InvenTree` |
| Frontend | React 19 + Mantine 9 + Vite + TypeScript, 459 archivos `.tsx` | `src/frontend` |
| Base de datos | PostgreSQL, MySQL o SQLite vía ORM de Django; árboles con `django-mptt` | |
| Tareas en segundo plano | `django-q2` (worker aparte) + Redis opcional | `*/tasks.py` en 11 apps |
| Otros | `django-money` (monedas), `pint` (unidades), `weasyprint` (PDF), `django-allauth` (SSO/MFA), `django-auditlog`, OpenTelemetry, sistema de plugins | |

El frontend **no** accede a la base de datos: todo pasa por la API REST (más de 200 rutas solo en
`part`, `stock`, `order`, `company` y `build`). La lógica de negocio vive en los métodos de los modelos Django
(por ejemplo `StockItem.move()`, `StockItem.take_stock()`, `PurchaseOrder.receive_line_items()`).

## 2. Mapa de módulos (apps Django)

| App | Modelos principales | Función |
|---|---|---|
| `part` | `PartCategory`, `Part`, `BomItem`, `BomItemSubstitute`, `PartTestTemplate`, `PartRelated`, `PartStocktake` | Catálogo de partes/productos: categorías jerárquicas, IPN (referencia interna), revisiones, variantes, unidades, BOM |
| `stock` | `StockLocation`, `StockLocationType`, `StockItem`, `StockItemTracking`, `StockItemTestResult` | Bodegas jerárquicas, existencias con lote/serie/estado, historial de movimientos |
| `company` | `Company`, `Contact`, `Address`, `ManufacturerPart`, `SupplierPart`, `SupplierPriceBreak` | Proveedores, clientes, fabricantes y referencias de proveedor |
| `order` | `PurchaseOrder`, `SalesOrder`, `ReturnOrder`, `TransferOrder` + líneas, envíos y asignaciones | Compras, ventas, devoluciones y traslados |
| `build` | `Build`, `BuildLine`, `BuildItem` | Órdenes de fabricación que consumen componentes según BOM |
| `pricing` | `PartPricing`, `PartSellPriceBreak`, `PartInternalPriceBreak` | Cálculo de costos y precios (en segundo plano) |
| `users` | `RuleSet`, `Owner`, `UserProfile`, `ApiToken` | Permisos por rol y grupo, tokens de API |
| `common` | Ajustes, unidades personalizadas, adjuntos, parámetros, notificaciones, webhooks, códigos de proyecto | Infraestructura transversal |
| `report` | Plantillas de reportes y etiquetas | PDF con WeasyPrint |
| `importer`, `data_exporter` | Sesiones de importación, exportación | Carga masiva CSV/XLSX |
| `plugin`, `machine` | Configuración de plugins y máquinas (impresoras) | Extensibilidad |
| `audit`, `scim` | Auditoría, aprovisionamiento SCIM | Empresa / seguridad |

Códigos clave que se reutilizan con los mismos valores numéricos (para facilitar una migración futura):
`StockStatus` (OK=10, Atención=50, Dañado=55, Destruido=60, Rechazado=65, Perdido=70, Cuarentena=75,
Devuelto=85), `StockHistoryCode` (Creado=1, Conteo=10, Agregado=11, Retirado=12, Movido=20,
División=40/42, Recibido contra OC=70, Enviado contra OV=60, Consumo en construcción=57, etc.),
`PurchaseOrderStatus` (Pendiente=10, Emitida=20, En espera=25, Completa=30, Cancelada=40).

## 3. Restricciones de Streamlit que condicionan el diseño

| Restricción | Efecto | Cómo se resuelve |
|---|---|---|
| Se re-ejecuta todo el script en cada clic | No hay estado de servidor por petición; riesgo de doble envío | Lógica en una capa de servicios con transacciones; `st.form` para escrituras; `st.cache_resource` para el motor de BD |
| No expone API REST | Integraciones (lectores, otros sistemas) no pueden escribir | Capa de servicios en Python plano, reutilizable más adelante desde FastAPI |
| Sin usuarios/permisos nativos multiusuario | No hay `RuleSet` ni `Owner` | Autenticación propia básica con 3 roles (admin, editor, lector) |
| Sin tareas en segundo plano | Precios, notificaciones, reportes programados no corren solos | Se calculan al vuelo o quedan pendientes |
| Disco efímero en Streamlit Community Cloud | SQLite se pierde al reiniciar | URL de Postgres en `st.secrets`; SQLite solo como respaldo local |

## 4. Matriz de adaptación

Leyenda: **A** = se adapta bien (implementado), **M** = requiere cambios importantes (implementado con
simplificaciones), **P** = pendiente / no recomendable en Streamlit.

| Funcionalidad InvenTree | Nivel | Decisión en esta réplica |
|---|---|---|
| Categorías de partes jerárquicas | A | Árbol por `parent_id`; ruta completa calculada; validación de ciclos |
| Partes: IPN, revisión, unidades, mínimos, banderas (ensamble, componente, rastreable, comprable, vendible, virtual) | A | Implementado |
| Variantes/plantillas de partes, parámetros, partes relacionadas, imágenes, adjuntos | M | Pendiente |
| Conversión de unidades con `pint` y unidades personalizadas | M | Unidad como texto de una lista controlada; conversión por "cantidad por paquete" en partes de proveedor |
| Ubicaciones/bodegas jerárquicas, ubicaciones estructurales y externas | A | Implementado (estructural impide guardar stock) |
| Existencias con lote, serie, estado, vencimiento, precio de compra | A | Implementado |
| Operaciones de stock: agregar, retirar, contar, mover, dividir, cambiar estado, serializar | A | Implementado con historial |
| Fusión de existencias, instalar en ensamble, convertir a variante | M | Pendiente |
| Historial de trazabilidad (`StockItemTracking`) | A | Implementado con los mismos códigos; búsqueda por serie/lote; árbol padre/hijos |
| Proveedores, clientes, fabricantes, partes de proveedor (SKU, MPN, empaque) | A | Implementado (fabricante como texto, sin `ManufacturerPart` separado) |
| Escalas de precio por cantidad, monedas y conversión | M | Un solo precio base y moneda por empresa; sin conversión |
| Órdenes de compra: ciclo de estados, líneas, recepción parcial que genera stock | A | Implementado; auto-completa al recibir todo |
| Órdenes de venta con asignación y envío desde stock | M | Retirado: Área Limpia no vende (pantallas quitadas el 10-dic-2026, tablas eliminadas el 15-dic-2026, migración 0005) |
| Devoluciones y órdenes de traslado | M | Pendiente (traslado ≈ mover stock) |
| BOM y órdenes de construcción | M | Retirado: Área Limpia no fabrica (pantallas quitadas el 10-dic-2026, tablas eliminadas el 15-dic-2026, migración 0005) |
| Pruebas de calidad por ítem | M | Pendiente |
| Precios/costeo automático | P | Pendiente (en el original corre en segundo plano) |
| Reportes PDF y etiquetas | P | Pendiente; exportación CSV desde tablas sí disponible |
| Códigos de barras / escáner | M | Pendiente (posible con `st.camera_input` + librería de lectura) |
| Importador CSV/XLSX | M | Pendiente |
| Usuarios, grupos, permisos por módulo, SSO/MFA | M | 3 roles fijos; sin SSO ni MFA |
| API REST, tokens, webhooks, plugins, máquinas, notificaciones, SCIM | P | No aplica a Streamlit; la capa de servicios permite añadir API después |

## 5. Recomendación de diseño (aplicada)

No se copia código de Django: no se ejecutaría en Streamlit y arrastraría dependencias (Redis, worker,
WeasyPrint) inútiles aquí. Se **reimplementa la lógica de negocio** en Python plano con SQLAlchemy, en tres
capas: `models.py` (tablas), `services/` (reglas y validaciones, sin Streamlit) y `ui/` (presentación).
Así la interfaz puede cambiarse más adelante (por ejemplo a FastAPI + React) sin reescribir las reglas.

**Riesgo principal (interpretación):** esta réplica sirve para evaluar flujos y modelo de datos, no como
ERP productivo. Para producción con varios usuarios concurrentes, API e integraciones, conviene evaluar
también desplegar el InvenTree original (Docker) y comparar.
