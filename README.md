# Data Warehouse v2.0 para modelado predictivo deportivo

Pipeline ETL en Python que persiste un data warehouse de fútbol en **Apache Parquet** sobre Google
Drive y lo consulta con **DuckDB**. El piloto incluido ingesta la temporada completa de la Premier
League 2019-2020 cruzando cuotas de football-data.co.uk con métricas de Understat, resuelve
entidades con `rapidfuzz` y valida la integridad antes de publicar. Todos los accesos de red usan
`curl_cffi` con huella de Chrome y, cuando Understat bloquea la IP de la nube, entra un respaldo
por CSV abiertos que no depende de scraping.

Repositorio: <https://github.com/derpanlogs/algoritmoapuestas>

## Estado de la última corrida

Corrida local del piloto (Understat bloqueado por IP, respaldo FPL activo, Sofascore con 403;
ver [Fuentes](#fuentes-y-disponibilidad)):

| Tabla | Capa | Filas |
|---|---|---:|
| estadios | Dimensión | 20 |
| equipos | Dimensión | 20 |
| jugadores | Dimensión | 663 |
| entrenadores | Dimensión | 28 |
| árbitros | Dimensión | 21 |
| partidos | Hecho | 380 |
| mercado_cuotas | Hecho | 16 240 |
| jugador_partidos | Hecho | 10 580 |
| disponibilidad_partidos | Hecho | 0 |
| entrenador_partidos | Hecho | 759 |
| arbitro_partidos | Hecho | 380 |
| entity_crosswalk | Gobierno | 806 |

**122 validaciones superadas, 0 huérfanos de FK, 0 duplicados de PK.**

## Inicio rápido en Google Colab

1. Abre `notebooks/run_colab.ipynb` en Colab.
2. Ejecuta las celdas en orden. El notebook monta Google Drive, resuelve el repositorio, instala
   las dependencias que falten, ejecuta `init_dw` y `etl_pilot`, y termina con la auditoría.

Ruta por defecto de los datos en Colab: `/content/drive/MyDrive/futbol_dw`.

## Inicio rápido en local

```bash
python -m pip install -r requirements.txt

python -m src.init_dw                         # estructura + 12 tablas vacías + DuckDB
python -m src.etl_pilot                       # piloto 2019-2020
python -m src.audit                           # filas y % de NULL por tabla
python -m unittest discover -s tests -t .     # 81 pruebas
```

En local los datos van a `./data` (ignorado por git). La ruta se puede fijar con `--raiz` o con la
variable `FUTBOL_DW_ROOT`.

## Estructura del proyecto

```
.
├── requirements.txt
├── notebooks/
│   └── run_colab.ipynb        # flujo completo para Colab
├── resources/
│   ├── equipos_pl_2019_20.csv # catálogo semilla de clubes y estadios
│   └── entrenadores_pl_2019_20.csv
├── src/
│   ├── schema.py              # contrato de las 12 tablas (tipos, PK, FK)
│   ├── rules.py               # match_id UTC, centinela, corte FBref
│   ├── storage.py             # Parquet tipado + vistas DuckDB
│   ├── crosswalk.py           # resolución de entidades con rapidfuzz
│   ├── validations.py         # 122 chequeos SQL de integridad
│   ├── init_dw.py             # inicialización del DW
│   ├── etl_pilot.py           # pipeline del piloto
│   ├── audit.py               # auditoría de filas y NULL
│   └── sources/
│       ├── football_data.py   # resultados y cuotas
│       ├── http.py            # curl_cffi con huella de Chrome y reintentos
│       ├── understat.py       # xG, jugadores y respaldo CSV de FPL
│       └── sofascore.py       # alineaciones (opcional)
└── tests/                     # 81 pruebas con unittest
```

## Las 12 tablas

| Tabla | Capa | PK | FK |
|---|---|---|---|
| `estadios` | Dimensión | `estadio_id` | |
| `equipos` | Dimensión | `equipo_id` | `estadio_id` |
| `jugadores` | Dimensión | `jugador_id` | `equipo_actual_id` |
| `entrenadores` | Dimensión | `entrenador_id` | |
| `arbitros` | Dimensión | `arbitro_id` | |
| `partidos` | Hecho | `partido_id` | `local_team_id`, `visitante_team_id`, `estadio_id`, `arbitro_id` |
| `mercado_cuotas` | Hecho | `partido_id`, `casa_apuestas`, `mercado`, `seleccion`, `linea` | `partido_id` |
| `jugador_partidos` | Hecho | `partido_id`, `jugador_id` | `partido_id`, `jugador_id`, `equipo_id` |
| `disponibilidad_partidos` | Hecho | `partido_id`, `jugador_id` | `partido_id`, `jugador_id`, `equipo_id` |
| `entrenador_partidos` | Hecho | `partido_id`, `equipo_id` | `partido_id`, `equipo_id`, `entrenador_id` |
| `arbitro_partidos` | Hecho | `partido_id`, `arbitro_id` | `partido_id`, `arbitro_id` |
| `entity_crosswalk` | Gobierno | `crosswalk_id` | |

El detalle de columnas, tipos y nulabilidad vive en `src/schema.py` y se publica como manifiesto en
`logs/esquema_dw.json` en cada inicialización.

## Reglas críticas de integridad

### 1. `partido_id` determinista en UTC estricto

```
partido_id = "{YYYYMMDD}_{home_team_id}_{away_team_id}"
```

El segmento de fecha sale **siempre** de `hora_kickoff_utc`, nunca de la fecha local. Prioridad de
la hora:

1. Hora exacta de Understat (UTC).
2. Hora del CSV de cuotas interpretada como `Europe/London` y convertida a UTC.
3. Si no hay hora, mediodía UTC de la fecha local con `hora_estimada = TRUE`.

El cruce entre fuentes acepta un desfase de **±1 día** entre la fecha local y la fecha UTC, que es
lo que ocurre cuando el CSV de cuotas no trae hora o cuando un partido nocturno cae en otro día UTC.
Un chequeo compara el `partido_id` guardado contra la fórmula aplicada a `hora_kickoff_utc` y falla
si alguien lo escribe a mano.

### 2. Centinela `-999.0` en `mercado_cuotas.linea`

`linea` participa en la PK compuesta y **no puede ser NULL**. Los mercados sin línea cotizada
(`1X2`, y por coherencia `BTTS` y `DC`) usan `-999.0`. Los mercados `OU` y `AH` exigen línea real;
si falta, el cargador descarta la fila en lugar de inventar un valor.

En `AH`, cuando la línea se mueve entre apertura y cierre, se emiten dos filas (una por línea)
porque emparejar cuotas de cierre con el hándicap de apertura sería un error de datos.

### 3. Corte FBref

Si `fuente_metricas = 'FBREF_HIST'` y `fecha >= '2026-01-01'`, las columnas avanzadas
`xg`, `npxg`, `xa`, `sca`, `gca`, `gk_psxg` (y sus variantes `_local` / `_visitante` en `partidos`)
se fuerzan a NULL y el partido queda con `estado_metricas = 'BASIC_ONLY'`.

Se implementa en `rules.aplicar_regla_corte_fbref`, se aplica antes de escribir y se verifica con
tres chequeos independientes sobre el Parquet.

### 4. Resolución de entidades

`src/crosswalk.py` asigna IDs canónicos con prefijo por tipo:

| Tipo | Prefijo |
|---|---|
| Jugador | `PLY_` |
| Equipo | `TM_` |
| Estadio | `STD_` |
| Entrenador | `MGR_` |
| Árbitro | `REF_` |

El ID es `PREFIJO_` más 8 dígitos hexadecimales derivados de SHA-1 del nombre normalizado, así que
es estable entre corridas y entre máquinas. Reglas de aprobación:

* coincidencia exacta de alias: se aprueba con similitud 1.0;
* similitud `>= 0.90`: aprobación automática y el alias se incorpora al índice;
* `0.80 <= similitud < 0.90`: cuarentena con `needs_review = TRUE`, sin incorporar el alias;
* similitud `< 0.80`: entidad nueva.

La cuarentena se exporta a `cuarentena/entity_crosswalk_cuarentena.csv`, se puede aprobar o rechazar
desde `ResolutorEntidades`, y el crosswalk completo se persiste en la tabla de gobierno para que la
siguiente corrida reutilice los IDs.

## Validaciones

`src/validations.py` define 122 chequeos SQL. Las mismas consultas se ejecutan dos veces: sobre los
DataFrames en memoria (antes de escribir) y sobre las vistas Parquet (después de escribir). Si algo
falla, el pipeline lanza `ErrorIntegridadDW` y no publica.

* PK: sin duplicados en las 12 tablas compuestas o simples.
* FK: sin huérfanos en las 9 relaciones declaradas.
* Columnas obligatorias sin NULL.
* `partido_id`: formato, derivación desde UTC y coherencia de fecha con `hora_kickoff_utc`.
* `mercado_cuotas`: centinela en `1X2`, línea real en `OU` y `AH`, cuota mayor que 1.
* Corte FBref y coherencia de `estado_metricas`.
* Crosswalk: clave única por fuente, rango de cuarentena, estado coherente, tipos válidos.
* Filas escritas iguales a filas construidas.

## Fuentes y disponibilidad

| Fuente | Aporta | Estado en la corrida local |
|---|---|---|
| football-data.co.uk | Resultados, cuotas de 8 casas, árbitro, tiros y tarjetas | OK, 380 partidos y 16 240 cuotas |
| Understat | xG por partido y estadísticas por jugador | Bloqueado por IP desde esta máquina |
| Fantasy-Premier-League (CSV) | Respaldo de jugadores, minutos, goles y xG de equipo | OK, 663 jugadores y 10 580 filas jugador-partido |
| Sofascore | Alineaciones para disponibilidad | HTTP 403 (API no documentada) |

Cuando Understat responde, cada partido cruzado queda con `fuente_metricas = 'UNDERSTAT'` y
`estado_metricas = 'PARCIAL'`, porque la liga solo publica xG a nivel de partido. Con el respaldo,
el partido queda con `fuente_metricas = 'FPL_CSV'` y el mismo `PARCIAL`. `COMPLETE` queda reservado
para cuando estén todas las métricas avanzadas de la tabla.

## Conectores de red

`curl_cffi` reproduce el handshake TLS y HTTP/2 de Chrome. Eso resuelve el filtro por cliente, que
es la parte que un script puede controlar; no resuelve el bloqueo por rango de IP, que es lo que
sufre Google Colab con Understat. Por eso cada conector hostil tiene dos caminos:

* `src/sources/http.py` centraliza la sesión `Session(impersonate="chrome")`, las cabeceras de
  navegador y los reintentos con espera exponencial y jitter. Un 403 o un 429 se reintenta pocas
  veces y luego se propaga `ErrorHTTP`.
* `src/sources/understat.py` extrae `datesData`, `teamsData`, `playersData` y `rostersData` del
  HTML. Si el muro anti-bot aparece, `descargar_respaldo` baja los CSV de
  `vaastav/Fantasy-Premier-League` desde raw.githubusercontent.com: `teams.csv`, `players_raw.csv`,
  `fixtures.csv`, `gws/merged_gw.csv` y los 20 `understat_<Equipo>.csv` con xG por partido.
* `src/sources/sofascore.py` usa la misma sesión con cabeceras JSON y reintentos.

El respaldo no inventa xG por jugador: la fuente publica xG de equipo por partido y xG de jugador
solo por temporada, así que `jugador_partidos.xg` queda en NULL en modo respaldo y se declara en el
informe del ETL. Repartir el total de temporada entre partidos sería un dato fabricado.

La dependencia `understatapi` se retiró: fijaba `certifi` a una versión que rompe la instalación en
Python 3.13 y ya no se usa.

## Catálogos semilla

Ni football-data ni Understat publican estadio ni entrenador, así que el piloto arranca con dos
catálogos editados a mano y marcados como `SEED_CATALOG_2019_20`:

* `resources/equipos_pl_2019_20.csv`: 20 clubes, ciudad, estadio y capacidad.
* `resources/entrenadores_pl_2019_20.csv`: entrenador por club con rango `desde`/`hasta` (exclusivo).

Las capacidades son las cifras publicadas por los clubes en esa temporada y conviene revisarlas
antes de usarlas para modelado. Los rangos de entrenador dejan **una** designación sin cubrir
(Watford, diciembre de 2019, entre la salida de Sánchez Flores y la llegada de Pearson): preferimos
un hueco a una fecha inventada.

## Configuración

| Parámetro | Valor |
|---|---|
| Ruta por defecto en Colab | `/content/drive/MyDrive/futbol_dw` |
| Ruta por defecto en local | `./data` |
| Variable de entorno | `FUTBOL_DW_ROOT` |
| Argumento | `--raiz` |

Opciones útiles de `etl_pilot`:

```bash
python -m src.etl_pilot --max-partidos-jugadores 380   # temporada completa de Understat
python -m src.etl_pilot --sin-understat                # solo football-data y respaldo
python -m src.etl_pilot --sin-respaldo                 # no usa los CSV de FPL
python -m src.etl_pilot --sin-descarga                 # usa la caché de raw/
```

## Limitaciones conocidas

* **Disponibilidad vacía sin Sofascore.** La tabla existe y se valida, pero queda en 0 filas hasta
  que haya un feed de lesiones y sanciones accesible.
* **xG por jugador en NULL cuando se usa el respaldo.** El respaldo trae xG de equipo por partido y
  la participación por jugador, pero no xG individual por partido. Con Understat accesible sí se
  puebla.
* **Una temporada por corrida.** El piloto reescribe las 12 tablas completas en cada ejecución; no
  hay particionado por temporada ni MERGE incremental todavía.
* **DuckDB sobre Google Drive.** El archivo `.duckdb` puede fallar por bloqueo del sistema de
  archivos de Drive. El Parquet es la fuente de verdad y las vistas se reconstruyen al conectar.
* **Capacidad de estadios y entrenadores** provienen de los catálogos semilla, no de una API.

## Siguientes pasos

1. Particionar Parquet por `temporada` y añadir MERGE incremental.
2. Incorporar un feed de disponibilidad (lesiones y sanciones) para completar el hecho.
3. Añadir FBref histórico con `soccerdata` para ejercitar el corte de 2026 con datos reales.

## Datos y uso

Los datos pertenecen a sus fuentes (football-data.co.uk, Understat, Sofascore). Este repositorio es
material educativo y de investigación: respeta los términos de uso de cada sitio y no publiques
datos que no puedas redistribuir.
