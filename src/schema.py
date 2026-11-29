"""Contratos de las 12 tablas del Data Warehouse v2.0.

Una sola definicion manda sobre el Parquet, las vistas DuckDB, las validaciones
y la auditoria: si un tipo o una PK cambia aqui, cambia en todo el proyecto.
"""

from __future__ import annotations

from dataclasses import dataclass

# Tipos DuckDB admitidos por el DW.
TIPOS = ("VARCHAR", "INTEGER", "BIGINT", "DOUBLE", "BOOLEAN", "DATE", "TIMESTAMP")

CAPAS = ("DIMENSION", "HECHO", "GOBIERNO")


@dataclass(frozen=True)
class Columna:
    nombre: str
    tipo: str
    nullable: bool = True
    descripcion: str = ""

    def __post_init__(self) -> None:
        if self.tipo not in TIPOS:
            raise ValueError(f"Tipo no soportado {self.tipo!r} en columna {self.nombre!r}")


@dataclass(frozen=True)
class Tabla:
    nombre: str
    capa: str
    pk: tuple[str, ...]
    columnas: tuple[Columna, ...]
    fks: tuple[tuple[str, str], ...] = ()
    descripcion: str = ""

    def __post_init__(self) -> None:
        if self.capa not in CAPAS:
            raise ValueError(f"Capa no soportada {self.capa!r} en tabla {self.nombre!r}")
        nombres = [c.nombre for c in self.columnas]
        if len(nombres) != len(set(nombres)):
            raise ValueError(f"Columnas duplicadas en {self.nombre}")
        for col in self.pk:
            if col not in nombres:
                raise ValueError(f"PK {col!r} inexistente en {self.nombre}")
        for col, _destino in self.fks:
            if col not in nombres:
                raise ValueError(f"FK {col!r} inexistente en {self.nombre}")
        for col in self.pk:
            if self.columna(col).nullable:
                raise ValueError(f"Columna de PK {self.nombre}.{col} no puede ser nullable")

    @property
    def nombres(self) -> tuple[str, ...]:
        return tuple(c.nombre for c in self.columnas)

    def columna(self, nombre: str) -> Columna:
        for col in self.columnas:
            if col.nombre == nombre:
                return col
        raise KeyError(f"{self.nombre} no tiene columna {nombre!r}")

    @property
    def columnas_obligatorias(self) -> tuple[str, ...]:
        return tuple(c.nombre for c in self.columnas if not c.nullable)


def _c(nombre: str, tipo: str, nullable: bool = True, descripcion: str = "") -> Columna:
    return Columna(nombre, tipo, nullable, descripcion)


# ---------------------------------------------------------------------------
# Dimensiones
# ---------------------------------------------------------------------------

ESTADIOS = Tabla(
    nombre="estadios",
    capa="DIMENSION",
    pk=("estadio_id",),
    descripcion="Recintos deportivos; una fila por estadio canonico.",
    columnas=(
        _c("estadio_id", "VARCHAR", False, "PK canonica STD_XXXXXXXX"),
        _c("nombre", "VARCHAR", False, "Nombre publicado del recinto"),
        _c("nombre_normalizado", "VARCHAR", True, "Clave de matching sin acentos ni sufijos"),
        _c("ciudad", "VARCHAR", True),
        _c("pais", "VARCHAR", True),
        _c("capacidad", "INTEGER", True, "Aforo sentado declarado por el club"),
        _c("fuente_origen", "VARCHAR", False),
        _c("created_at", "TIMESTAMP", False),
    ),
)

EQUIPOS = Tabla(
    nombre="equipos",
    capa="DIMENSION",
    pk=("equipo_id",),
    descripcion="Clubes; una fila por equipo canonico de la temporada piloto.",
    fks=(("estadio_id", "estadios"),),
    columnas=(
        _c("equipo_id", "VARCHAR", False, "PK canonica TM_XXXXXXXX"),
        _c("nombre", "VARCHAR", False),
        _c("nombre_normalizado", "VARCHAR", True),
        _c("nombre_corto", "VARCHAR", True),
        _c("ciudad", "VARCHAR", True),
        _c("pais", "VARCHAR", True),
        _c("estadio_id", "VARCHAR", True, "FK al estadio habitual"),
        _c("fuente_origen", "VARCHAR", False),
        _c("created_at", "TIMESTAMP", False),
    ),
)

JUGADORES = Tabla(
    nombre="jugadores",
    capa="DIMENSION",
    pk=("jugador_id",),
    fks=(("equipo_actual_id", "equipos"),),
    descripcion="Futbolistas; fecha_nacimiento nullable porque el piloto no la trae.",
    columnas=(
        _c("jugador_id", "VARCHAR", False, "PK canonica PLY_XXXXXXXX"),
        _c("nombre", "VARCHAR", False),
        _c("nombre_normalizado", "VARCHAR", True),
        _c("nombre_completo", "VARCHAR", True),
        _c("fecha_nacimiento", "DATE", True, "Nullable por diseno"),
        _c("nacionalidad", "VARCHAR", True),
        _c("posicion", "VARCHAR", True),
        _c("pie", "VARCHAR", True),
        _c("altura_cm", "INTEGER", True),
        _c("equipo_actual_id", "VARCHAR", True),
        _c("fuente_origen", "VARCHAR", False),
        _c("created_at", "TIMESTAMP", False),
    ),
)

ENTRENADORES = Tabla(
    nombre="entrenadores",
    capa="DIMENSION",
    pk=("entrenador_id",),
    descripcion="Cuerpo tecnico principal; una fila por persona canonicalizada.",
    columnas=(
        _c("entrenador_id", "VARCHAR", False, "PK canonica MGR_XXXXXXXX"),
        _c("nombre", "VARCHAR", False),
        _c("nombre_normalizado", "VARCHAR", True),
        _c("fecha_nacimiento", "DATE", True),
        _c("nacionalidad", "VARCHAR", True),
        _c("fuente_origen", "VARCHAR", False),
        _c("created_at", "TIMESTAMP", False),
    ),
)

ARBITROS = Tabla(
    nombre="arbitros",
    capa="DIMENSION",
    pk=("arbitro_id",),
    descripcion="Arbitros principales que aparecen en la fuente de resultados.",
    columnas=(
        _c("arbitro_id", "VARCHAR", False, "PK canonica REF_XXXXXXXX"),
        _c("nombre", "VARCHAR", False),
        _c("nombre_normalizado", "VARCHAR", True),
        _c("pais", "VARCHAR", True),
        _c("fuente_origen", "VARCHAR", False),
        _c("created_at", "TIMESTAMP", False),
    ),
)


# ---------------------------------------------------------------------------
# Hechos y tablas de union
# ---------------------------------------------------------------------------

PARTIDOS = Tabla(
    nombre="partidos",
    capa="HECHO",
    pk=("partido_id",),
    fks=(
        ("local_team_id", "equipos"),
        ("visitante_team_id", "equipos"),
        ("estadio_id", "estadios"),
        ("arbitro_id", "arbitros"),
    ),
    descripcion="Granularidad partido. partido_id determinista en UTC estricto.",
    columnas=(
        _c("partido_id", "VARCHAR", False, "YYYYMMDD_home_team_id_away_team_id"),
        _c("temporada", "VARCHAR", False, "Formato 2019-2020"),
        _c("liga", "VARCHAR", False),
        _c("fecha", "DATE", False, "Fecha local de la fuente de resultados"),
        _c("hora_kickoff_utc", "TIMESTAMP", False, "UTC naive, fuente de verdad del partido_id"),
        _c("hora_estimada", "BOOLEAN", False, "True cuando la fuente solo trae fecha"),
        _c("local_team_id", "VARCHAR", False),
        _c("visitante_team_id", "VARCHAR", False),
        _c("estadio_id", "VARCHAR", True),
        _c("arbitro_id", "VARCHAR", True),
        _c("goles_local", "INTEGER", True),
        _c("goles_visitante", "INTEGER", True),
        _c("resultado", "VARCHAR", True, "H, D o A"),
        _c("estado_partido", "VARCHAR", True),
        _c("fuente_resultado", "VARCHAR", True),
        _c("fuente_metricas", "VARCHAR", True, "UNDERSTAT, FBREF_HIST, SOFASCORE, FPL_CSV o FOOTBALL_DATA"),
        _c("estado_metricas", "VARCHAR", True, "COMPLETE, PARCIAL, BASIC_ONLY o SIN_METRICAS"),
        _c("xg_local", "DOUBLE", True),
        _c("xg_visitante", "DOUBLE", True),
        _c("npxg_local", "DOUBLE", True),
        _c("npxg_visitante", "DOUBLE", True),
        _c("xa_local", "DOUBLE", True),
        _c("xa_visitante", "DOUBLE", True),
        _c("sca_local", "DOUBLE", True),
        _c("sca_visitante", "DOUBLE", True),
        _c("gca_local", "DOUBLE", True),
        _c("gca_visitante", "DOUBLE", True),
        _c("gk_psxg_local", "DOUBLE", True),
        _c("gk_psxg_visitante", "DOUBLE", True),
        _c("posesion_local", "DOUBLE", True),
        _c("posesion_visitante", "DOUBLE", True),
        _c("tiros_local", "INTEGER", True),
        _c("tiros_visitante", "INTEGER", True),
        _c("tiros_a_puerta_local", "INTEGER", True),
        _c("tiros_a_puerta_visitante", "INTEGER", True),
        _c("updated_at", "TIMESTAMP", False),
    ),
)

MERCADO_CUOTAS = Tabla(
    nombre="mercado_cuotas",
    capa="HECHO",
    pk=("partido_id", "casa_apuestas", "mercado", "seleccion", "linea"),
    fks=(("partido_id", "partidos"),),
    descripcion="Cuotas por casa, mercado y seleccion. linea nunca nula: -999.0 cuando no aplica.",
    columnas=(
        _c("partido_id", "VARCHAR", False),
        _c("casa_apuestas", "VARCHAR", False),
        _c("mercado", "VARCHAR", False, "1X2, OU o AH"),
        _c("seleccion", "VARCHAR", False, "LOCAL, EMPATE, VISITANTE, OVER o UNDER"),
        _c("linea", "DOUBLE", False, "Centinela -999.0 para mercados sin linea"),
        _c("cuota", "DOUBLE", False),
        _c("cuota_apertura", "DOUBLE", True),
        _c("cuota_cierre", "DOUBLE", True),
        _c("probabilidad_implicita", "DOUBLE", True),
        _c("margen", "DOUBLE", True, "Overround del mercado en esa casa"),
        _c("timestamp_captura", "TIMESTAMP", False),
        _c("fuente", "VARCHAR", False),
    ),
)

JUGADOR_PARTIDOS = Tabla(
    nombre="jugador_partidos",
    capa="HECHO",
    pk=("partido_id", "jugador_id"),
    fks=(
        ("partido_id", "partidos"),
        ("jugador_id", "jugadores"),
        ("equipo_id", "equipos"),
    ),
    descripcion="Rendimiento por jugador y partido; alberga las metricas avanzadas.",
    columnas=(
        _c("partido_id", "VARCHAR", False),
        _c("jugador_id", "VARCHAR", False),
        _c("equipo_id", "VARCHAR", False),
        _c("titular", "BOOLEAN", True),
        _c("minutos", "INTEGER", True),
        _c("posicion", "VARCHAR", True),
        _c("goles", "INTEGER", True),
        _c("asistencias", "INTEGER", True),
        _c("tiros", "INTEGER", True),
        _c("tiros_a_puerta", "INTEGER", True),
        _c("pases_clave", "INTEGER", True),
        _c("xg", "DOUBLE", True),
        _c("npxg", "DOUBLE", True),
        _c("xa", "DOUBLE", True),
        _c("sca", "DOUBLE", True),
        _c("gca", "DOUBLE", True),
        _c("gk_psxg", "DOUBLE", True),
        _c("tarjetas_amarillas", "INTEGER", True),
        _c("tarjetas_rojas", "INTEGER", True),
        _c("rating", "DOUBLE", True),
        _c("fuente_metricas", "VARCHAR", False),
    ),
)

DISPONIBILIDAD_PARTIDOS = Tabla(
    nombre="disponibilidad_partidos",
    capa="HECHO",
    pk=("partido_id", "jugador_id"),
    fks=(
        ("partido_id", "partidos"),
        ("jugador_id", "jugadores"),
        ("equipo_id", "equipos"),
    ),
    descripcion="Estado de disponibilidad por jugador y partido (lesion, sancion, duda).",
    columnas=(
        _c("partido_id", "VARCHAR", False),
        _c("jugador_id", "VARCHAR", False),
        _c("equipo_id", "VARCHAR", True),
        _c("estado", "VARCHAR", False, "DISPONIBLE, DUDA, LESIONADO, SANCIONADO o NO_CONVOCADO"),
        _c("motivo", "VARCHAR", True),
        _c("probabilidad_jugar", "DOUBLE", True),
        _c("fecha_actualizacion", "TIMESTAMP", True),
        _c("fuente", "VARCHAR", False),
    ),
)

ENTRENADOR_PARTIDOS = Tabla(
    nombre="entrenador_partidos",
    capa="HECHO",
    pk=("partido_id", "equipo_id"),
    fks=(
        ("partido_id", "partidos"),
        ("equipo_id", "equipos"),
        ("entrenador_id", "entrenadores"),
    ),
    descripcion="Entrenador principal por equipo y partido.",
    columnas=(
        _c("partido_id", "VARCHAR", False),
        _c("equipo_id", "VARCHAR", False),
        _c("entrenador_id", "VARCHAR", False),
        _c("rol", "VARCHAR", False),
    ),
)

ARBITRO_PARTIDOS = Tabla(
    nombre="arbitro_partidos",
    capa="HECHO",
    pk=("partido_id", "arbitro_id"),
    fks=(("partido_id", "partidos"), ("arbitro_id", "arbitros")),
    descripcion="Designacion arbitral por partido con el balance de tarjetas del encuentro.",
    columnas=(
        _c("partido_id", "VARCHAR", False),
        _c("arbitro_id", "VARCHAR", False),
        _c("rol", "VARCHAR", False),
        _c("tarjetas_amarillas", "INTEGER", True),
        _c("tarjetas_rojas", "INTEGER", True),
    ),
)


# ---------------------------------------------------------------------------
# Gobierno
# ---------------------------------------------------------------------------

ENTITY_CROSSWALK = Tabla(
    nombre="entity_crosswalk",
    capa="GOBIERNO",
    pk=("crosswalk_id",),
    descripcion="Mapa fuente -> ID canonico con similitud y bandera de revision humana.",
    columnas=(
        _c("crosswalk_id", "VARCHAR", False),
        _c("entidad_tipo", "VARCHAR", False, "JUGADOR, EQUIPO, ESTADIO, ENTRENADOR o ARBITRO"),
        _c("id_canonico", "VARCHAR", False),
        _c("fuente", "VARCHAR", False),
        _c("id_fuente", "VARCHAR", False),
        _c("nombre_fuente", "VARCHAR", True),
        _c("nombre_canonico", "VARCHAR", True),
        _c("similitud", "DOUBLE", True),
        _c("metodo", "VARCHAR", False, "EXACTO, FUZZY_AUTO, FUZZY_CUARENTENA, NUEVO o MANUAL"),
        _c("needs_review", "BOOLEAN", False),
        _c("aprobado", "BOOLEAN", False),
        _c("fecha_registro", "TIMESTAMP", False),
    ),
)


TABLAS: dict[str, Tabla] = {
    tabla.nombre: tabla
    for tabla in (
        ESTADIOS,
        EQUIPOS,
        JUGADORES,
        ENTRENADORES,
        ARBITROS,
        PARTIDOS,
        MERCADO_CUOTAS,
        JUGADOR_PARTIDOS,
        DISPONIBILIDAD_PARTIDOS,
        ENTRENADOR_PARTIDOS,
        ARBITRO_PARTIDOS,
        ENTITY_CROSSWALK,
    )
}

DIMENSIONES = tuple(t.nombre for t in TABLAS.values() if t.capa == "DIMENSION")
HECHOS = tuple(t.nombre for t in TABLAS.values() if t.capa == "HECHO")
GOBIERNO = tuple(t.nombre for t in TABLAS.values() if t.capa == "GOBIERNO")

# Orden de escritura: padres antes que hijos para que las FK existan.
ORDEN_CARGA = (
    "estadios",
    "equipos",
    "jugadores",
    "entrenadores",
    "arbitros",
    "partidos",
    "mercado_cuotas",
    "jugador_partidos",
    "disponibilidad_partidos",
    "entrenador_partidos",
    "arbitro_partidos",
    "entity_crosswalk",
)


def tabla(nombre: str) -> Tabla:
    try:
        return TABLAS[nombre]
    except KeyError as exc:
        raise KeyError(f"Tabla desconocida {nombre!r}") from exc


def _verificar_referencias() -> None:
    for t in TABLAS.values():
        for col, destino in t.fks:
            if destino not in TABLAS:
                raise ValueError(f"{t.nombre}.{col} apunta a tabla desconocida {destino!r}")
            objetivo = TABLAS[destino]
            if len(objetivo.pk) != 1:
                raise ValueError(f"{t.nombre}.{col} apunta a una PK compuesta")
            if t.columna(col).tipo != objetivo.columna(objetivo.pk[0]).tipo:
                raise ValueError(f"{t.nombre}.{col} y {destino}.{objetivo.pk[0]} difieren en tipo")
        faltantes = set(t.pk) - set(t.nombres)
        if faltantes:
            raise ValueError(f"PK incompleta en {t.nombre}: {faltantes}")


_verificar_referencias()


def resumen_esquema() -> list[dict[str, object]]:
    """Vista compacta para la auditoria y el README."""
    return [
        {
            "tabla": t.nombre,
            "capa": t.capa,
            "columnas": len(t.columnas),
            "pk": " + ".join(t.pk),
            "fks": ", ".join(f"{c}->{d}" for c, d in t.fks) or "",
        }
        for t in TABLAS.values()
    ]
