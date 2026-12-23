# Sistema de Inventarios ALDC

Aplicación web para gestionar el almacén, las compras y las requisiciones de **Área Limpia Distrito Capital**.
Está construida en Python con **Streamlit** (interfaz) y **SQLAlchemy** (base de datos), y guarda la información
en **PostgreSQL**.

Cubre el ciclo completo de un artículo: alguien lo **solicita** con una requisición, un aprobador la **aprueba**,
el almacén la **atiende** con lo que hay en bodega o se **compra** con una orden de compra; la mercancía **entra**
con su factura y **sale** hacia un centro de costo o una placa. Todo queda en un único libro de movimientos que
alimenta el kardex y los reportes.

> **Estado: en evaluación.** Tiene persistencia real, validaciones, permisos y trazabilidad, pero aún no está
> lista para reemplazar el ERP actual. Ver [Pendientes](#pendientes) y [Limitaciones](#limitaciones-y-riesgos).

## Contenido

- [Módulos](#módulos)
- [Flujo de requisiciones](#flujo-de-requisiciones)
- [Roles y permisos](#roles-y-permisos)
- [Ejecutar en local](#ejecutar-en-local)
- [Despliegue en Streamlit Community Cloud](#despliegue-en-streamlit-community-cloud)
- [Pruebas](#pruebas)
- [Estructura del código](#estructura-del-código)
- [Pendientes](#pendientes)
- [Limitaciones y riesgos](#limitaciones-y-riesgos)
- [Origen y licencia](#origen-y-licencia)

## Módulos

El menú es una barra superior con un desplegable por módulo. En pantallas angostas se convierte en menú
lateral. Cada persona ve solo las opciones que su rol le permite usar.

### Inicio

Lo que requiere atención hoy: artículos bajo el mínimo (descontando lo ya pedido), requisiciones pendientes de
aprobación, órdenes de compra por recibir y últimos movimientos.

### Requisiciones

- **Requisiciones de elementos** y **Requisiciones de servicios**: se crean y se consultan por separado. Cada
  requisición tiene encabezado (área, centro de costo o placa obligatorio, OT opcional, justificación, fecha
  requerida) y dos pestañas: *Información general* (encabezado) y *Suministro* (referencias y cantidades, con la
  trazabilidad de la requisición al final).
- **Aprobaciones**: bandeja de cada aprobador (del área o general) con lo que espera su decisión: aprobar
  (pudiendo bajar la cantidad aprobada), devolver al solicitante o anular. Lo ven los roles Aprobador de área y
  Aprobador general; el Administrador la ve para devolver o anular atascadas.

### Compras

- **Órdenes de compra** (un solo ítem con dos pestañas): *Requisiciones por comprar* (lo aprobado que falta pedir,
  de donde salen todas las órdenes) y *Órdenes de compra*: OC-… para elementos que entran al almacén y OS-… para
  servicios, que se reciben "a satisfacción" sin mover inventario. Estados: Pendiente → Emitida → Completa, En
  espera o Cancelada. Cada orden lleva tipo de compra (Especializada, Estratégica, Urgente, Otros). La mercancía de una OC se recibe únicamente en
  **Almacén → Entradas**, con su factura.
- **Empresas**: proveedores, con sus referencias de proveedor (SKU, empaque, costo).

### Almacén

| Grupo | Opción | Qué permite |
|---|---|---|
| Movimientos | **Entradas** (ENT-…) | Ingreso a bodega propia con orden de compra emitida, número y fecha de factura y precio facturado. Guarda precio antes de descuento, % de descuento, costo neto e IVA. En bodegas de consignación la entrada no lleva OC y entra a costo cero. Admite soportes adjuntos. |
| | **Salidas** (SAL-…) | Entrega de bodega ligada a una requisición aprobada, con quien entrega, quien recibe y centro de costo o placa. Nunca supera lo disponible. |
| | **Traslados entre bodegas** (TB-…) | Documento con agencia, fecha, bodega origen y destino y artículos. Se graba *Creado* (editable) y al *Procesar* mueve las existencias con un movimiento TRA-…; el costo viaja con la mercancía. Solo entre bodegas propias y nunca más de lo disponible en el origen. Sin aprobación; lo procesado se corrige con un traslado inverso. |
| | **Devoluciones a almacén** (DV-…) | Reingreso de lo entregado en una salida (SAL-…): por artículo muestra lo entregado, lo ya devuelto y la cantidad a devolver, con bodega destino del mismo dueño. Al *Procesar* vuelve a existencias al costo con que salió (movimiento DEV-…) y descuenta el consumo del centro de costo de la salida. |
| | **Legalizar consignación** (LEG-…) | Cierre mensual de lo consumido de las bodegas en consignación: registra la factura del proveedor por centro de costo. No mueve existencias ni el valor del inventario propio. |
| Inventario | **Existencias** | Saldos por artículo, bodega y ubicación; lotes, seriales, vencimiento y estado de calidad; traslados, ajustes y conteos. Exporta a CSV. |
| | **Partes** | Catálogo de artículos: código interno, unidad, mínimo, categoría, proveedores e historial. Los artículos marcados como servicio (*virtual*) se usan en requisiciones de servicios. |
| | **Categorías** | Árbol de categorías del catálogo, con importación masiva. |
| Consultas | **Trazabilidad** | Recorrido de un ítem por serial o lote: origen (OC, entrada), movimientos y destino. |
| | **Consultar movimiento** | Detalle de cualquier documento por su identificador, con descarga de soportes. |
| Configuración | **Bodegas y ubicaciones** | Bodegas y sus sububicaciones. Cada bodega es de una **empresa propia** (AL o ALSM) y puede marcarse como **consignación** de un proveedor. |
| | **Centros de costo** | Lista maestra de áreas, vehículos (placas) y otros destinos, con su centro de costo contable. |
| | **Carga masiva** | Excel o CSV de bodegas, categorías, empresas, artículos, referencias de proveedor y existencias. Crea o actualiza por clave, con plantilla, vista previa de errores y resumen. Los artículos guardan además los datos del maestro del ERP anterior: IVA % (se sugiere en las entradas), exento de IVA, línea/marca, ubicación física, Id, consecutivo de clase y fecha de creación; las empresas, su fecha de creación. Máximo 5.000 filas por hoja. |

### Reportes

Kardex por artículo, inventario actual, inventario mensual (cierres), histórico de movimientos, análisis de
existencias (stock bajo, agotados, rotación), consumo por centro de costo, consumo en consignación, requisiciones,
requisiciones por aprobar y tiempos de aprobación. Todos se descargan en Excel y PDF.

**Rotación y antigüedad a 12 meses** (`services/rotation.py`): mismo método del tablero Inventarios ALDC
(rotación = costo de lo consumido ÷ inventario promedio valorizado; días de rotación = días de la ventana ÷ rotación;
antigüedad en rangos 0–3, 4–6, 7–12 y más de 12 meses). Una sola función alimenta la ficha del artículo y la lista
de la requisición, la bandeja *Requisiciones por comprar* y el análisis de existencias. Un artículo sin inventario
valorizado ni consumo sale «Sin movimientos». Con menos de 12 meses de historia el resultado es orientativo.

### Config y Mi cuenta

- **Administración** (solo administradores): usuarios (rol, cargo y área obligatoria), **áreas y aprobadores** (crear
  áreas y definir quién aprueba el primer nivel de cada una), carga de datos de ejemplo y estado de la base de datos.
- **Mi cuenta** (menú con el nombre del usuario): cambio de contraseña y cierre de sesión.

### Una sola fuente de información

Entradas, salidas, ajustes, traslados, devoluciones, cargas masivas y recepciones escriben el mismo **libro de movimientos**.
Las existencias, lo entregado en cada requisición y todos los reportes se calculan desde ese libro, y las pruebas
verifican que el libro cuadre con las existencias. El diseño, la valoración y sus supuestos están en
[docs/MOVIMIENTOS.md](docs/MOVIMIENTOS.md).

## Empresas propias (AL y ALSM)

Área Limpia D.C. (AL) y A.L. Servicios Medioambientales (ALSM) comparten el aplicativo (decisión del 21-dic-2026),
con este alcance:

- Cada **bodega** es de una empresa (Config → Administración → Empresas propias; Almacén → Bodegas). Sus estantes
  la heredan. Con empresas registradas, toda bodega nueva exige empresa, y no se cambia mientras tenga existencias.
- El **costo promedio** se lleva por artículo **y empresa**: una salida de AL se valora con lo que costó en AL.
- **No hay traslados ni devoluciones entre empresas.**
- Cada **requisición** lleva su empresa (reemplaza a «Agencia») y solo se atiende desde bodegas de esa empresa.
  Cada **orden de compra** es de una sola empresa (la de sus requisiciones) y se recibe en bodegas de esa empresa.
- Los reportes de inventario, kardex y consumos muestran la columna **Empresa** y se filtran por ella.
- Comunes a las dos: usuarios, áreas, centros de costo, artículos, proveedores y consecutivos.

Sin empresas registradas, todo funciona como antes. La carga única de las dos empresas, sus 41 bodegas y el saldo
inicial está en `scripts/empresas_bodegas.py`.

## Flujo de requisiciones

Aprobación en **dos niveles, en orden** (confirmado por Área Limpia el 14-dic-2026):

1. Un usuario con rol *Solicitante*, *Aprobador de área* o *Administrador* crea la requisición (**Creada**). El **área** es la de su usuario
   (no se elige); el gasto se carga al **centro de costo** o placa, que sí se elige. Tipo de compra obligatorio:
   Especializada, Estratégica, Urgente u Otros. Consecutivo único REQ-0001…
2. La **envía a aprobación**. Pasa a **En aprobación del área**: la decide el **aprobador asignado al área**
   (Config → Administración → Áreas y aprobadores). Si cambia el gerente, las pendientes pasan al nuevo.
3. Aprobada por el área, pasa a **En aprobación general**: la decide solo un usuario con rol *Aprobador
   general* (de cualquier área; el administrador no). Aprobada, queda **En compras**. Si el aprobador del área es
   también Aprobador general (caso de Financiera), aprueba una sola vez y quedan registrados los dos niveles.
4. Cada nivel puede **aprobar** (y bajar la cantidad aprobada por línea, nunca subirla; 0 excluye la línea),
   **devolver** al solicitante (observación obligatoria; queda *Devuelta*, se corrige y al reenviarla vuelve a
   empezar en el área) o **anular** (motivo obligatorio). Nada se borra.
5. Segregación de funciones: nadie decide su propia requisición y, fuera del caso anterior, quien aprobó el nivel
   del área no aprueba el general. Si quien solicita es el aprobador de su área, ese nivel queda registrado como omitido y decide el
   aprobador general.
6. **Compras → Órdenes de compra**, pestaña *Requisiciones por comprar*, reúne las líneas aprobadas con algo pendiente (aprobado − entregado
   desde bodega − ya pedido) y crea una orden con líneas de una o varias requisiciones. Una requisición puede
   quedar en varias órdenes; cada línea de orden guarda su línea de requisición. Bodega también puede atender lo
   aprobado con una Salida.
7. La requisición pasa a **Cerrada** cuando todo lo aprobado quedó en órdenes o entregado (no basta con tener una
   línea en una OC). Si se cancela una orden, vuelve a Compras. Bodega sigue entregando lo que llegue; con todo
   entregado queda *Atendida*.

Estados agrupados que se muestran: **Creada**, **Devuelta**, **En aprobaciones**, **En compras**, **Cerrada** y
**Anulada**, junto a la etapa detallada, quién tiene pendiente la acción y la última decisión. El historial guarda
quién hizo cada acción, cuándo, con qué observación y los cambios de cantidad aprobada.

## Roles y permisos

Revisado con Área Limpia el 22-dic-2026: cada perfil abre solo su módulo. La tabla de permisos está en
`services/common.py` (PERMISSIONS) y la de páginas en `services/access.py` (PAGE_PERMS): una página que no aparece en
el menú tampoco se abre escribiendo su dirección, y cada operación se vuelve a validar en los servicios. La tabla de
**Config → Administración → Usuarios** se calcula de esas mismas reglas.

| Rol | Inicio | Requisiciones | Aprobaciones | Compras | Almacén | Reportes | Administrar |
|---|---|---|---|---|---|---|---|
| Administrador | ✔ | Todas | Solo vigila: devuelve o anula atascadas, no aprueba | Registra | Registra | Todos | ✔ |
| Aprobador general | ✔ | Consulta las que le corresponden; no crea | Nivel general (y el del área que tenga asignada) | Consulta | Consulta | Todos | |
| Aprobador de área | ✔ | Las suyas y las de su área | Nivel del área que tenga asignada | | | Solo de requisiciones | |
| Compras | | | | Registra | | | |
| Operador de inventario | | | | | Registra | | |
| Solicitante | ✔ | Las suyas | | | | Solo de requisiciones | |
| Solo lectura | | | | | | Todos | |

- **Compras y Operador de inventario** eran un solo rol hasta el 22-dic-2026. Los usuarios que tenían el rol combinado
  (`operador`) quedan como Operador de inventario: a quien compre hay que darle el rol Compras. Quien compra no recibe
  la mercancía, y ninguno de los dos crea requisiciones.
- **Carga masiva**: el Operador no carga empresas ni referencias de proveedor (son de Compras, que las importa desde
  *Compras → Empresas*).
- **Aprobador de área** es un rol y además necesita un área asignada en *Áreas y aprobadores*. Los asignados antes de
  que existiera el rol siguen aprobando y la pantalla avisa para que se les cambie.
- **Aprobador general**: decide el segundo nivel. Ni el administrador lo reemplaza (16-dic-2026). Si es también el
  aprobador de un área, su aprobación cubre los dos niveles. Aprueba y consulta, pero no registra órdenes, entradas ni
  salidas. Tampoco crea requisiciones, porque nadie decide las suyas: las de su área las crea otra persona. Las que
  haya creado antes las aprueba otro aprobador general, o se anulan y se crean con otro usuario.
- Todo usuario activo debe tener área: no se crea ni se modifica un usuario sin ella, y uno sin área (por ejemplo, el
  primer administrador) no puede crear requisiciones hasta que se le asigne.

### Qué requisiciones ve cada usuario

Regla única en `services/requisitions.visible_requisitions_filter` (pedida por Área Limpia el 15-dic-2026). La
aplican las listas de requisiciones, la apertura de una requisición, Aprobaciones, Inicio y los reportes de
requisiciones (incluidas sus exportaciones y las listas de Área y Solicitante).

| Usuario | Ve |
|---|---|
| Cualquiera | Las que creó y aquellas en las que tomó una decisión (aprobar, devolver, anular) |
| Aprobador de un área | Además, las de su área ya enviadas a aprobación (no los borradores) |
| Rol Aprobador general | Además, las que esperan la aprobación general |
| Compras y Operador de inventario | Además, las aprobadas en adelante y las anuladas después de aprobarse (para atenderlas) |
| Administrador y Lector | Todas |

Los permisos se validan en la **capa de servicios** (`inventree_st/services/common.py`), no solo ocultando
opciones del menú: aunque alguien llegue a una pantalla, la operación se rechaza si su rol no la permite.

## Ejecutar en local

Requisitos: Python 3.12 o superior (ver [versiones probadas](#pruebas)) y Git.

```bash
git clone https://github.com/Heidy2000/inventarios_aplicativo.git
cd inventarios_aplicativo
python -m venv .venv
source .venv/bin/activate          # En Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

La app abre en <http://localhost:8501>. La primera vez pide crear el usuario administrador. Luego, en
**Config → Administración → Datos**, se pueden cargar datos de ejemplo y, si se quiere, usuarios de demostración
(`aprobador`, `gerente`, `compras`, `operador`, `solicitante`, `lector`, con contraseña `demo12345`; `gerente` aprueba el
área Mantenimiento; `aprobador` hace la aprobación general y también es el aprobador del área Operaciones).

**Base de datos.** La app busca la conexión en este orden:

1. `[database] url` en `.streamlit/secrets.toml` (copia [.streamlit/secrets.toml.example](.streamlit/secrets.toml.example)).
2. La variable de entorno `DATABASE_URL`.
3. Si no hay ninguna, usa SQLite en `data/inventree.db`. Sirve para probar en local; cada página muestra un aviso
   mientras se use SQLite.

Al arrancar, la app lleva la base a la última versión del esquema con Alembic (ver
[Cambios en las tablas](#cambios-en-las-tablas-migraciones)). **Nunca subas `secrets.toml` a GitHub**: ya está en `.gitignore`.

### Probar en local con PostgreSQL (recomendado)

SQLite sirve para mirar la app, pero producción usa PostgreSQL y hay diferencias entre los dos motores. Para probar
con el mismo motor, el repositorio trae un Postgres propio en Docker
([docker-compose.yml](docker-compose.yml), puerto `55460` solo en tu equipo). Requisito: Docker Desktop.

```bash
docker compose up -d --wait db      # crea las bases inventarios_local (app) e inventarios_test (pruebas)
```

Apunta la app a esa base, con **una** de estas dos opciones:

- En `.streamlit/secrets.toml`: `url = "postgresql://inventarios:solo-local@127.0.0.1:55460/inventarios_local"`.
- En la terminal, antes de `streamlit run app.py`:
  - PowerShell: `$env:DATABASE_URL = "postgresql://inventarios:solo-local@127.0.0.1:55460/inventarios_local"`
  - Bash: `export DATABASE_URL="postgresql://inventarios:solo-local@127.0.0.1:55460/inventarios_local"`

Para llenarla sin pasar por la pantalla: `python scripts/semilla.py`. Crea el usuario `admin` (clave
`[auth] admin_password` de `secrets.toml` o, si no hay, `admin12345`), los usuarios de demostración y los datos de
ejemplo. Se niega a correr contra una base que no esté en tu equipo.

`docker compose down` apaga el contenedor y conserva los datos; `docker compose down -v` los borra.

## Despliegue en Streamlit Community Cloud

Streamlit Community Cloud **no conserva archivos**: cada reinicio o redespliegue borra el disco. Si la app usa
SQLite allí, **se pierden todos los datos**. Por eso en la nube siempre se conecta a un PostgreSQL administrado,
como **Neon** o **Supabase** (ambos tienen plan gratuito).

**1. Crear la base de datos**

- **Neon**: en <https://neon.tech> → *Create project* → elige la región más cercana → en *Connection details*
  copia la cadena de conexión, del tipo
  `postgresql://usuario:clave@ep-xxxx.us-east-1.aws.neon.tech/neondb?sslmode=require`.
- **Supabase**: *New project* → *Project Settings → Database → Connection string → URI*. Usa la del
  **Session pooler** (puerto 5432) y reemplaza `[YOUR-PASSWORD]` por la clave del proyecto.

**2. Desplegar la app**

1. Entra a <https://share.streamlit.io> con tu cuenta de GitHub.
2. *Create app* → repositorio `Heidy2000/inventarios_aplicativo`, rama `main`, archivo `app.py`.
3. En *Advanced settings* elige Python 3.12 o superior y pega en **Secrets**:

   ```toml
   [database]
   url = "postgresql://usuario:clave@host/base?sslmode=require"

   [auth]
   admin_username = "admin"
   admin_password = "una-clave-larga-y-privada"
   ```

4. *Deploy*. En el primer arranque se crean las tablas y el administrador definido en `[auth]`.

Recomendaciones:

- Define siempre `[auth]` en una app pública. Sin él, el primer visitante podría crear el administrador.
- Antes de borrar y volver a crear la app en Streamlit Cloud, **copia los Secrets**: se pierden al borrarla.
  Los datos no se pierden, porque están en Postgres.
- Si la app muestra "Error al ejecutar la aplicación" sin más detalle, el error real está en
  *Manage app → Logs*.
- La URL de la app depende del nombre del repositorio. Si algún día se renombra el repositorio en GitHub, hay que
  volver a vincular la app en Streamlit Cloud.

### Datos iniciales

`datos_iniciales/paquete.json.gz` trae artículos, categorías, proveedores, bodegas, centros de costo y las existencias de
AL al 30-nov-2026. Un administrador lo carga una sola vez en **Config → Administración → Datos → Cargar datos iniciales**,
mientras el kardex esté vacío. El repositorio es público: el paquete no lleva usuarios, los contactos de proveedores son
ficticios y no incluye el número de identificación de personas. Se regenera con `python scripts/exportar_paquete.py`.

## Pruebas

```bash
pip install -r requirements-dev.txt
python scripts/verificar.py               # ruff + pruebas con SQLite + pruebas con el Postgres de Docker
python scripts/verificar.py sqlite        # solo ruff + SQLite (sin Docker)
pytest                                    # solo las pruebas, con SQLite en memoria
```

Las pruebas cubren la capa de servicios: libro de movimientos y costo promedio, entradas con factura, descuento
e IVA, salidas que no superan lo disponible, consignación y su legalización, bodegas y centros de costo,
requisiciones de elementos y servicios, aprobaciones, órdenes de compra y de servicio, carga masiva, reportes y
usuarios. En todas se verifica al final que el libro cuadre con las existencias.

En cada *push* y *pull request*, GitHub Actions ([.github/workflows/tests.yml](.github/workflows/tests.yml))
revisa errores con `ruff` y corre las pruebas con SQLite y con PostgreSQL 16, en Python 3.12.

**Verificado (11-dic-2026):** las 90 pruebas pasan con Python 3.13, y en otras revisiones del mismo día la app
de `main` arrancó y abrió sus páginas sin error con Python 3.12, 3.13 y 3.14.
**No verificado:** concurrencia de varios usuarios a la vez y volúmenes grandes de datos.

## Cambios en las tablas (migraciones)

El esquema se versiona con **Alembic**. Cada cambio de tablas es un archivo en `inventree_st/migrations/versions/`,
y la app aplica los que falten cada vez que arranca, también en Streamlit Cloud.

Para cambiar una tabla:

1. Cambia `inventree_st/models.py`.
2. Con el Postgres local levantado, genera la migración:
   `alembic -x url=postgresql://inventarios:solo-local@127.0.0.1:55460/inventarios_local revision --autogenerate -m "qué cambia"`.
3. **Revisa el archivo generado.** Alembic no detecta todo: por ejemplo, un cambio de nombre lo ve como borrar y
   crear, y eso pierde datos.
4. `python scripts/verificar.py`. La prueba `test_migraciones_igual_a_modelos` falla si `models.py` y las
   migraciones no coinciden.

Las bases creadas antes de Alembic, como la de Neon, se adoptan solas la primera vez que arranca esta versión. La app
completa las columnas e índices que les falten, las marca con la revisión base `0001` y no toca los datos. En
Postgres todo ocurre en una transacción: si algo falla, la base queda como estaba. **Antes de desplegar esta versión
en producción, saca un respaldo de la base.** En Neon se hace con *Branches → Create branch*.

## Estructura del código

```
app.py                       Punto de entrada: conexión, inicio de sesión y menú por rol
inventree_st/
  models.py                  Tablas (SQLAlchemy 2.0)
  status.py                  Estados, tipos de movimiento y roles
  db.py                      Conexión (secrets → DATABASE_URL → SQLite), migración al arrancar y transacciones
  migrations/versions/       Migraciones de Alembic (una por cambio de tablas)
  seed.py                    Datos de ejemplo
  services/                  Reglas de negocio, sin Streamlit
    ledger.py                Libro de movimientos, costo promedio y conciliación
    movements.py             Entradas y salidas
    requisitions.py          Requisiciones, aprobación en dos niveles y órdenes desde requisiciones
    purchasing.py            Órdenes de compra y de servicio
    consignment.py           Legalización de consignación
    warehouses.py            Bodegas, consignación y empresa dueña
    own_companies.py         Empresas propias (AL, ALSM)
    costcenters.py           Centros de costo
    masterdata.py bulk.py    Carga masiva de datos maestros y de existencias
    reports.py               Reportes y exportación a Excel/PDF
    parts.py stock.py companies.py users.py common.py
  ui/                        Pantallas de Streamlit (solo presentación)
    theme.py                 Colores, tipografía, íconos y estilos del menú
tests/                       Pruebas de la capa de servicios y de las migraciones (pytest)
scripts/                     verificar.py (lo mismo que la CI) y semilla.py (datos de ejemplo)
docker-compose.yml           Postgres local para pruebas
docs/MOVIMIENTOS.md          Diseño del libro de movimientos, valoración y supuestos
docs/ANALISIS.md             Análisis del sistema de referencia y matriz de adaptación
.streamlit/config.toml       Tema de la interfaz
```

Decisiones de diseño:

- **Streamlit vuelve a ejecutar el script en cada clic.** Por eso cada acción es una función de servicio que corre
  en una transacción: si una regla falla, se revierte todo y se muestra el error.
- **Las reglas viven en `services/`, no en las pantallas.** Así se pueden probar sin interfaz y, en el futuro,
  exponer por una API.
- **Los ítems que llegan a cero no se borran**, para no romper la trazabilidad.
- **No se recibe más de lo pedido** en una orden, salvo autorización expresa.

## Pendientes

Confirmados pero aún no programados:

- Decisiones abiertas con Contabilidad y Almacén: método de valoración (hoy costo promedio ponderado; falta
  confirmar si se requiere PEPS), cierre de requisiciones parciales que ya no se van a completar,
  OT obligatoria, anulaciones (también de traslados y devoluciones procesados) y cierres de inventario.

Fuera del alcance actual:

- Anulación de documentos (hoy se corrige con un movimiento contrario).
- Etiquetas y códigos de barras, conversión de unidades, múltiples monedas.
- API REST, notificaciones por correo, inicio de sesión único (SSO) y doble factor.

## Limitaciones y riesgos

- **Concurrencia**: si dos usuarios modifican el mismo ítem al mismo tiempo, gana el último en guardar.
- **Rendimiento**: las tablas cargan todos los registros filtrados en cada interacción; con decenas de miles de
  ítems habrá que paginar.
- **Seguridad**: autenticación propia básica (contraseñas con PBKDF2), sin bloqueo por intentos fallidos ni doble
  factor.
- **Disponibilidad**: el plan gratuito de Streamlit Community Cloud duerme la app tras un tiempo sin uso y no
  ofrece garantías de servicio. Para operación diaria conviene un servidor propio o un plan con soporte.

## Origen y licencia

El diseño funcional parte de **[InvenTree](https://github.com/inventree/InvenTree)** (© 2017 InvenTree Developers,
licencia MIT), un sistema de inventarios de código abierto. No se copió su código: la lógica se reimplementó en
Python porque el original depende de Django y React, que no corren dentro de Streamlit. Se conservaron los
nombres de varias entidades y los valores numéricos de los códigos de estado para facilitar una eventual migración
de datos. Requisiciones, aprobaciones, entradas y salidas como documento, consignación, centros de costo y
reportes son desarrollos propios. Ver [LICENSE](LICENSE) y [docs/ANALISIS.md](docs/ANALISIS.md).
