"""Validaciones de integridad del DW.

Todo se expresa como SQL que devuelve el numero de violaciones; 0 significa
tabla sana. Las mismas consultas corren contra DataFrames en memoria (antes de
escribir) y contra las vistas Parquet (despues de escribir), de modo que no hay
dos definiciones de "integro" que puedan divergir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

import duckdb
import pandas as pd

from . import rules, schema
from .storage import tabla_arrow

LOG = logging.getLogger(__name__)

FECHA_CORTE_SQL = f"DATE '{rules.FECHA_CORTE_FBREF.isoformat()}'"
TIPOS_METRICAS = ("UNDERSTAT", "FBREF_HIST", "SOFASCORE", "FPL_CSV", "FOOTBALL_DATA")
TIPOS_ENTIDAD = ("JUGADOR", "EQUIPO", "ESTADIO", "ENTRENADOR", "ARBITRO")


class ErrorIntegridadDW(RuntimeError):
    """El DW no cumple las reglas de integridad y no debe publicarse."""

    def __init__(self, chequeos: Iterable["Chequeo"]) -> None:
        self.chequeos = [c for c in chequeos if not c.ok]
        detalle = "\n".join(
            f"  - {c.nombre} ({c.tabla}): {c.violaciones} violaciones. {c.regla}"
            for c in self.chequeos
        )
        super().__init__(f"Validacion de integridad fallida\n{detalle}")


@dataclass(frozen=True)
class Chequeo:
    nombre: str
    tabla: str
    regla: str
    severidad: str
    violaciones: int
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.violaciones == 0


def _ref(nombre: str) -> str:
    return f"{{{nombre}}}"


def _checks_estructurales() -> list[tuple[str, str, str, str, str]]:
    """(nombre, tabla, sql, severidad, regla) derivados del esquema."""
    checks: list[tuple[str, str, str, str, str]] = []
    for nombre, t in schema.TABLAS.items():
        checks.append(
            (
                f"pk_unica__{nombre}",
                nombre,
                f"SELECT count(*) FROM (SELECT 1 FROM {_ref(nombre)} "
                f"GROUP BY {', '.join(t.pk)} HAVING count(*) > 1) AS duplicados",
                "ERROR",
                f"PK ({', '.join(t.pk)}) sin duplicados",
            )
        )
        for col in t.columnas_obligatorias:
            checks.append(
                (
                    f"not_null__{nombre}__{col}",
                    nombre,
                    f"SELECT count(*) FROM {_ref(nombre)} WHERE {col} IS NULL",
                    "ERROR",
                    f"{col} es obligatoria",
                )
            )
        for col, destino in t.fks:
            objetivo = schema.TABLAS[destino]
            checks.append(
                (
                    f"fk_huerfana__{nombre}__{col}",
                    nombre,
                    f"SELECT count(*) FROM {_ref(nombre)} h "
                    f"WHERE h.{col} IS NOT NULL AND NOT EXISTS ("
                    f"SELECT 1 FROM {_ref(destino)} p WHERE p.{objetivo.pk[0]} = h.{col})",
                    "ERROR",
                    f"{col} debe existir en {destino}",
                )
            )
    return checks


def _checks_reglas() -> list[tuple[str, str, str, str, str]]:
    metricas_partidos = [c for c in rules.METRICAS_POR_TABLA["partidos"] if c in schema.PARTIDOS.nombres]
    metricas_jugador = [c for c in rules.METRICAS_POR_TABLA["jugador_partidos"] if c in schema.JUGADOR_PARTIDOS.nombres]
    or_partidos = " OR ".join(f"{c} IS NOT NULL" for c in metricas_partidos) or "FALSE"
    or_jugador = " OR ".join(f"jp.{c} IS NOT NULL" for c in metricas_jugador) or "FALSE"

    return [
        (
            "partido_id_formato",
            "partidos",
            r"SELECT count(*) FROM {partidos} WHERE NOT regexp_matches("
            r"partido_id, '^[0-9]{8}_TM_[0-9A-F]{8}_TM_[0-9A-F]{8}$')",
            "ERROR",
            "partido_id = YYYYMMDD_home_team_id_away_team_id",
        ),
        (
            "partido_id_derivado_de_utc",
            "partidos",
            "SELECT count(*) FROM {partidos} WHERE partido_id <> "
            "strftime(hora_kickoff_utc, '%Y%m%d') || '_' || local_team_id || '_' || visitante_team_id",
            "ERROR",
            "partido_id se deriva siempre de hora_kickoff_utc",
        ),
        (
            "partido_fecha_coherente_con_utc",
            "partidos",
            "SELECT count(*) FROM {partidos} "
            "WHERE abs(date_diff('day', CAST(hora_kickoff_utc AS DATE), fecha)) > 1",
            "ERROR",
            "fecha local y hora UTC no pueden separarse mas de un dia",
        ),
        (
            "partido_equipos_distintos",
            "partidos",
            "SELECT count(*) FROM {partidos} WHERE local_team_id = visitante_team_id",
            "ERROR",
            "local y visitante deben ser equipos distintos",
        ),
        (
            "partido_goles_no_negativos",
            "partidos",
            "SELECT count(*) FROM {partidos} "
            "WHERE COALESCE(goles_local, 0) < 0 OR COALESCE(goles_visitante, 0) < 0",
            "ERROR",
            "los goles no pueden ser negativos",
        ),
        (
            "partido_fuente_metricas_dominio",
            "partidos",
            f"SELECT count(*) FROM {{partidos}} WHERE fuente_metricas IS NOT NULL "
            f"AND fuente_metricas NOT IN ({', '.join(repr(v) for v in TIPOS_METRICAS)})",
            "ERROR",
            f"fuente_metricas solo admite {', '.join(TIPOS_METRICAS)}",
        ),
        (
            "partido_estado_metricas_dominio",
            "partidos",
            "SELECT count(*) FROM {partidos} WHERE estado_metricas IS NOT NULL AND "
            "estado_metricas NOT IN ('COMPLETE', 'PARCIAL', 'BASIC_ONLY', 'SIN_METRICAS')",
            "ERROR",
            "estado_metricas solo admite COMPLETE, PARCIAL, BASIC_ONLY o SIN_METRICAS",
        ),
        (
            "partido_sin_metricas_no_inventa_valores",
            "partidos",
            "SELECT count(*) FROM {partidos} WHERE estado_metricas = 'SIN_METRICAS' AND ("
            + or_partidos
            + ")",
            "ERROR",
            "un partido sin metricas no puede traer valores avanzados",
        ),
        (
            "mercado_linea_centinela_1x2",
            "mercado_cuotas",
            "SELECT count(*) FROM {mercado_cuotas} WHERE mercado = '1X2' AND linea <> -999.0",
            "ERROR",
            "mercado 1X2 exige linea = -999.0",
        ),
        (
            "mercado_linea_real_en_ou_y_ah",
            "mercado_cuotas",
            "SELECT count(*) FROM {mercado_cuotas} "
            "WHERE mercado IN ('OU', 'AH') AND linea = -999.0",
            "ERROR",
            "mercados con linea explicita no pueden usar el centinela",
        ),
        (
            "mercado_cuota_mayor_que_uno",
            "mercado_cuotas",
            "SELECT count(*) FROM {mercado_cuotas} WHERE cuota <= 1.0",
            "ERROR",
            "una cuota decimal siempre es mayor que 1",
        ),
        (
            "fbref_corte_partidos",
            "partidos",
            f"SELECT count(*) FROM {{partidos}} WHERE fuente_metricas = 'FBREF_HIST' "
            f"AND fecha >= {FECHA_CORTE_SQL} "
            f"AND (COALESCE(estado_metricas, '') <> 'BASIC_ONLY' OR {or_partidos})",
            "ERROR",
            "FBREF_HIST desde 2026-01-01 debe ser BASIC_ONLY sin metricas avanzadas",
        ),
        (
            "fbref_corte_jugador_partidos",
            "jugador_partidos",
            f"SELECT count(*) FROM {{jugador_partidos}} jp "
            f"WHERE jp.fuente_metricas = 'FBREF_HIST' AND EXISTS ("
            f"SELECT 1 FROM {{partidos}} p WHERE p.partido_id = jp.partido_id AND p.fecha >= {FECHA_CORTE_SQL}) "
            f"AND ({or_jugador})",
            "ERROR",
            "el detalle por jugador tambien respeta el corte FBref",
        ),
        (
            "basico_sin_metricas_avanzadas",
            "partidos",
            "SELECT count(*) FROM {partidos} WHERE estado_metricas = 'BASIC_ONLY' AND ("
            + or_partidos
            + ")",
            "ERROR",
            "BASIC_ONLY implica metricas avanzadas nulas",
        ),
        (
            "crosswalk_clave_unica",
            "entity_crosswalk",
            "SELECT count(*) FROM (SELECT 1 FROM {entity_crosswalk} "
            "GROUP BY entidad_tipo, fuente, id_fuente HAVING count(*) > 1) AS duplicados",
            "ERROR",
            "una sola fila por (entidad_tipo, fuente, id_fuente)",
        ),
        (
            "crosswalk_cuarentena_en_rango",
            "entity_crosswalk",
            "SELECT count(*) FROM {entity_crosswalk} "
            "WHERE needs_review = TRUE AND (similitud < 0.80 OR similitud >= 0.90)",
            "ERROR",
            "solo se revisa el rango 0.80 <= similitud < 0.90",
        ),
        (
            "crosswalk_estado_coherente",
            "entity_crosswalk",
            "SELECT count(*) FROM {entity_crosswalk} "
            "WHERE needs_review = TRUE AND aprobado = TRUE",
            "ERROR",
            "una fila en revision no puede estar aprobada",
        ),
        (
            "crosswalk_tipo_dominio",
            "entity_crosswalk",
            "SELECT count(*) FROM {entity_crosswalk} WHERE entidad_tipo NOT IN ("
            + ", ".join(repr(v) for v in TIPOS_ENTIDAD)
            + ")",
            "ERROR",
            "entidad_tipo limitado a los cinco tipos canonicos",
        ),
        (
            "estadio_capacidad_positiva",
            "estadios",
            "SELECT count(*) FROM {estadios} WHERE capacidad IS NOT NULL AND capacidad <= 0",
            "ERROR",
            "la capacidad debe ser positiva",
        ),
    ]


ESPECIFICACIONES = _checks_estructurales() + _checks_reglas()


def ejecutar(con: duckdb.DuckDBPyConnection, referencia: Callable[[str], str]) -> list[Chequeo]:
    """Corre todas las consultas contra las tablas que indique `referencia`."""
    resultados: list[Chequeo] = []
    for nombre, tabla, sql, severidad, regla in ESPECIFICACIONES:
        consulta = sql
        for t in schema.TABLAS:
            consulta = consulta.replace(f"{{{t}}}", referencia(t))
        try:
            violaciones = int(con.execute(consulta).fetchone()[0])
            resultados.append(Chequeo(nombre, tabla, regla, severidad, violaciones))
        except duckdb.Error as exc:  # una consulta rota tambien invalida el DW
            LOG.error("Chequeo %s no pudo ejecutarse: %s", nombre, exc)
            resultados.append(Chequeo(nombre, tabla, regla, severidad, 0, str(exc)))
    return resultados


def ejecutar_en_memoria(
    con: duckdb.DuckDBPyConnection, datos: Mapping[str, pd.DataFrame]
) -> list[Chequeo]:
    """Valida DataFrames ya construidos, antes de tocar el Parquet."""
    for nombre, df in datos.items():
        con.register(f"_mem_{nombre}", tabla_arrow(df, nombre))
    return ejecutar(con, lambda nombre: f"_mem_{nombre}")


def validar_almacen(almacen) -> list[Chequeo]:
    """Valida el DW persistido abriendo la base DuckDB del proyecto."""
    con = almacen.conectar()
    try:
        almacen.registrar_metadatos(con)
        return ejecutar(con, almacen.referencia)
    finally:
        con.close()


def resumen(chequeos: Iterable[Chequeo]) -> pd.DataFrame:
    filas = [
        {
            "chequeo": c.nombre,
            "tabla": c.tabla,
            "severidad": c.severidad,
            "violaciones": c.violaciones if c.error is None else -1,
            "estado": "OK" if c.ok else "FALLA",
            "error": c.error or "",
        }
        for c in chequeos
    ]
    return pd.DataFrame(filas)


def exigir(chequeos: Iterable[Chequeo]) -> None:
    fallidos = [c for c in chequeos if not c.ok]
    if fallidos:
        raise ErrorIntegridadDW(fallidos)


def comparar_totales(
    antes: Mapping[str, int], despues: Mapping[str, int]
) -> list[Chequeo]:
    """Las filas escritas deben coincidir con las filas construidas."""
    chequeos: list[Chequeo] = []
    for nombre in schema.ORDEN_CARGA:
        if nombre not in antes:
            continue
        esperado = int(antes[nombre])
        obtenido = int(despues.get(nombre, -1))
        chequeos.append(
            Chequeo(
                nombre=f"filas_escritas__{nombre}",
                tabla=nombre,
                regla=f"se esperaban {esperado} filas y hay {obtenido}",
                severidad="ERROR",
                violaciones=0 if esperado == obtenido else 1,
            )
        )
    return chequeos


def detalle_chequeo(almacen, nombre_chequeo: str) -> pd.DataFrame:
    """Filas que disparan un chequeo concreto, para depurar una falla."""
    plantilla = next((s for n, _t, s, _sev, _r in ESPECIFICACIONES if n == nombre_chequeo), None)
    if plantilla is None:
        return pd.DataFrame()
    sql = plantilla.replace("SELECT count(*)", "SELECT *", 1)
    for t in schema.TABLAS:
        sql = sql.replace(f"{{{t}}}", almacen.referencia(t))
    con = almacen.conectar()
    try:
        return con.execute(f"SELECT * FROM ({sql}) AS violaciones LIMIT 20").df()
    except duckdb.Error as exc:
        LOG.warning("No se pudo mostrar el detalle de %s: %s", nombre_chequeo, exc)
        return pd.DataFrame()
    finally:
        con.close()
