"""Pipeline piloto: Premier League 2019-2020.

Combina cuotas y resultados de football-data.co.uk con xG de Understat y, si
esta disponible, alineaciones de Sofascore. Construye las 12 tablas, valida la
integridad en memoria, escribe Parquet y vuelve a validar lo persistido.

Uso:
    python -m src.etl_pilot
    python -m src.etl_pilot --raiz /content/drive/MyDrive/futbol_dw --temporada 2019-2020
    python -m src.etl_pilot --sin-understat --max-partidos-jugadores 0
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
import time
import traceback
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from . import rules, schema, validations
from .config import (
    DIVISION_FOOTBALL_DATA,
    LIGA_PILOTO,
    TEMPORADA_PILOTO,
    configurar_logging,
    ruta_repo,
)
from .crosswalk import ResolutorEntidades, normalizar
from .init_dw import inicializar
from .sources import football_data, sofascore, understat
from .storage import AlmacenDW

LOG = logging.getLogger(__name__)

COLUMNAS_CATALOGO_EQUIPOS = ("club", "alias", "nombre_corto", "ciudad", "estadio", "capacidad")
COLUMNAS_CATALOGO_ENTRENADORES = ("club", "entrenador", "desde", "hasta")


class ErrorETL(RuntimeError):
    """El piloto no pudo completarse."""


@dataclass
class InformeETL:
    raiz: str
    temporada: str
    duracion_s: float
    filas: dict[str, int]
    fuentes: dict[str, dict[str, Any]]
    crosswalk: dict[str, Any]
    chequeos: list[dict[str, Any]] = field(default_factory=list)

    @property
    def valido(self) -> bool:
        return all(c["estado"] == "OK" for c in self.chequeos)


# ---------------------------------------------------------------------------
# Catalogos semilla
# ---------------------------------------------------------------------------


def _leer_catalogo(nombre: str, obligatorias: tuple[str, ...]) -> pd.DataFrame:
    ruta = ruta_repo() / "resources" / nombre
    if not ruta.exists():
        raise ErrorETL(f"Falta el catalogo semilla {ruta}")
    datos = pd.read_csv(ruta, encoding="utf-8")
    faltantes = [c for c in obligatorias if c not in datos.columns]
    if faltantes:
        raise ErrorETL(f"{nombre} no tiene las columnas {faltantes}")
    return datos


def cargar_catalogos() -> tuple[pd.DataFrame, pd.DataFrame]:
    equipos = _leer_catalogo("equipos_pl_2019_20.csv", COLUMNAS_CATALOGO_EQUIPOS)
    entrenadores = _leer_catalogo("entrenadores_pl_2019_20.csv", COLUMNAS_CATALOGO_ENTRENADORES)
    for columna in ("desde", "hasta"):
        entrenadores[columna] = pd.to_datetime(entrenadores[columna]).dt.date
    equipos["capacidad"] = pd.to_numeric(equipos["capacidad"], errors="coerce").astype("Int64")
    return equipos, entrenadores


# ---------------------------------------------------------------------------
# Dimensiones
# ---------------------------------------------------------------------------


def _construir_dimensiones_equipos(
    resolutor: ResolutorEntidades,
    catalogo: pd.DataFrame,
    ahora: dt.datetime,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, dict[str, Any]]]:
    """Estadios y equipos desde el catalogo semilla, mas los equipos inesperados."""
    estadios: dict[str, dict[str, Any]] = {}
    equipos: dict[str, dict[str, Any]] = {}
    info: dict[str, dict[str, Any]] = {}
    fuente = "SEED_CATALOG_2019_20"

    for fila in catalogo.to_dict("records"):
        club = str(fila["club"]).strip()
        estadio = str(fila["estadio"]).strip()
        alias = [a.strip() for a in str(fila.get("alias") or "").split("|") if a.strip()]

        estadio_id = resolutor.registrar_canonico(
            "ESTADIO", estadio, fuente=fuente, id_fuente=estadio
        )
        equipo_id = resolutor.registrar_canonico(
            "EQUIPO", club, alias=alias, fuente=fuente, id_fuente=club
        )

        estadios[estadio_id] = {
            "estadio_id": estadio_id,
            "nombre": estadio,
            "nombre_normalizado": normalizar(estadio),
            "ciudad": fila.get("ciudad"),
            "pais": "Inglaterra",
            "capacidad": None if pd.isna(fila.get("capacidad")) else int(fila["capacidad"]),
            "fuente_origen": fuente,
            "created_at": ahora,
        }
        equipos[equipo_id] = {
            "equipo_id": equipo_id,
            "nombre": club,
            "nombre_normalizado": normalizar(club),
            "nombre_corto": fila.get("nombre_corto"),
            "ciudad": fila.get("ciudad"),
            "pais": "Inglaterra",
            "estadio_id": estadio_id,
            "fuente_origen": fuente,
            "created_at": ahora,
        }
        info[equipo_id] = {
            "club": club,
            "club_normalizado": normalizar(club),
            "estadio_id": estadio_id,
            "ciudad": fila.get("ciudad"),
        }

    return pd.DataFrame(estadios.values()), pd.DataFrame(equipos.values()), info


def _completar_equipos_desconocidos(
    resolutor: ResolutorEntidades,
    equipos: pd.DataFrame,
    info: dict[str, dict[str, Any]],
    nombres: list[str],
    ahora: dt.datetime,
) -> pd.DataFrame:
    """Registra equipos que la fuente trae y el catalogo no cubre, sin inventar estadio."""
    filas = equipos.to_dict("records")
    conocidos = {f["equipo_id"] for f in filas}
    for nombre in nombres:
        resolucion = resolutor.resolver("EQUIPO", nombre, "FOOTBALL_DATA", nombre)
        if resolucion.id_canonico in conocidos:
            continue
        LOG.warning("Equipo no catalogado: %s -> %s", nombre, resolucion.id_canonico)
        filas.append(
            {
                "equipo_id": resolucion.id_canonico,
                "nombre": resolucion.nombre_canonico,
                "nombre_normalizado": normalizar(resolucion.nombre_canonico),
                "nombre_corto": None,
                "ciudad": None,
                "pais": "Inglaterra",
                "estadio_id": None,
                "fuente_origen": "FOOTBALL_DATA",
                "created_at": ahora,
            }
        )
        info[resolucion.id_canonico] = {
            "club": resolucion.nombre_canonico,
            "club_normalizado": normalizar(resolucion.nombre_canonico),
            "estadio_id": None,
            "ciudad": None,
        }
        conocidos.add(resolucion.id_canonico)
    return pd.DataFrame(filas)


# ---------------------------------------------------------------------------
# Partidos
# ---------------------------------------------------------------------------


def _elegir_metricas(
    candidatos: list[dict[str, Any]],
    fecha_local: dt.date,
    usados: set[str],
) -> dict[str, Any] | None:
    """Cruce por equipos con tolerancia de +-1 dia entre fecha local y UTC."""
    validos = []
    for candidato in candidatos:
        if candidato["understat_id"] in usados:
            continue
        desfase = abs((candidato["kickoff_utc"].date() - fecha_local).days)
        if desfase <= 1:
            validos.append((desfase, candidato["kickoff_utc"], candidato))
    if not validos:
        return None
    return min(validos, key=lambda item: (item[0], item[1]))[2]


def construir_partidos(
    base: pd.DataFrame,
    metricas: pd.DataFrame,
    ids_local: list[str],
    ids_visitante: list[str],
    temporada: str = TEMPORADA_PILOTO,
) -> tuple[pd.DataFrame, dict[str, dict[str, Any]]]:
    """Une resultados y cuotas con las metricas y fija el partido_id en UTC."""
    indice: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    if not metricas.empty:
        for fila in metricas.to_dict("records"):
            indice[(fila["local_id"], fila["visitante_id"])].append(fila)

    usados: set[str] = set()
    registros: list[dict[str, Any]] = []
    mapeo: dict[str, dict[str, Any]] = {}
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)

    for posicion, fila in enumerate(base.to_dict("records")):
        local_id = ids_local[posicion]
        visitante_id = ids_visitante[posicion]
        candidato = _elegir_metricas(
            indice.get((local_id, visitante_id), []), fila["fecha"], usados
        )
        if candidato is not None:
            usados.add(candidato["understat_id"])

        kickoff, estimada = rules.resolver_kickoff_utc(
            fila["fecha"],
            fila.get("hora"),
            candidato["kickoff_utc"] if candidato else None,
        )
        partido_id = rules.construir_match_id(kickoff, local_id, visitante_id)

        xg_local = candidato.get("xg_local") if candidato else None
        xg_visitante = candidato.get("xg_visitante") if candidato else None
        tiene_xg = xg_local is not None and xg_visitante is not None

        registros.append(
            {
                "partido_id": partido_id,
                "temporada": temporada,
                "liga": LIGA_PILOTO,
                "fecha": fila["fecha"],
                "hora_kickoff_utc": kickoff,
                "hora_estimada": estimada,
                "local_team_id": local_id,
                "visitante_team_id": visitante_id,
                "estadio_id": None,
                "arbitro_id": None,
                "goles_local": _entero(fila.get("goles_local")),
                "goles_visitante": _entero(fila.get("goles_visitante")),
                "resultado": fila.get("resultado") or None,
                "estado_partido": "FINALIZADO",
                "fuente_resultado": "FOOTBALL_DATA",
                "fuente_metricas": "UNDERSTAT" if tiene_xg else "FOOTBALL_DATA",
                "estado_metricas": "PARCIAL" if tiene_xg else "SIN_METRICAS",
                "xg_local": xg_local,
                "xg_visitante": xg_visitante,
                "npxg_local": None,
                "npxg_visitante": None,
                "xa_local": None,
                "xa_visitante": None,
                "sca_local": None,
                "sca_visitante": None,
                "gca_local": None,
                "gca_visitante": None,
                "gk_psxg_local": None,
                "gk_psxg_visitante": None,
                "posesion_local": None,
                "posesion_visitante": None,
                "tiros_local": _entero(fila.get("tiros_local")),
                "tiros_visitante": _entero(fila.get("tiros_visitante")),
                "tiros_a_puerta_local": _entero(fila.get("tiros_a_puerta_local")),
                "tiros_a_puerta_visitante": _entero(fila.get("tiros_a_puerta_visitante")),
                "updated_at": ahora,
            }
        )
        mapeo[partido_id] = {
            "understat_id": candidato["understat_id"] if candidato else None,
            "fecha": fila["fecha"],
            "local_id": local_id,
            "visitante_id": visitante_id,
        }

    partidos = pd.DataFrame(registros)
    if partidos["partido_id"].duplicated().any():
        duplicados = partidos.loc[partidos["partido_id"].duplicated(), "partido_id"].tolist()
        raise ErrorETL(f"partido_id duplicado antes de validar: {duplicados[:5]}")
    return partidos, mapeo


def _entero(valor: Any) -> int | None:
    if valor is None:
        return None
    try:
        if pd.isna(valor):
            return None
    except (TypeError, ValueError):
        return None
    return int(valor)


# ---------------------------------------------------------------------------
# Arbitros y entrenadores
# ---------------------------------------------------------------------------


def construir_dim_arbitros(
    resolutor: ResolutorEntidades,
    base: pd.DataFrame,
    ahora: dt.datetime,
) -> tuple[pd.DataFrame, dict[str, str]]:
    """Dimension de arbitros y mapa nombre de fuente -> ID canonico."""
    nombres = sorted({str(n).strip() for n in base["arbitro"].dropna() if str(n).strip()})
    dim: dict[str, dict[str, Any]] = {}
    por_nombre: dict[str, str] = {}
    for nombre in nombres:
        resolucion = resolutor.resolver("ARBITRO", nombre, "FOOTBALL_DATA", nombre)
        dim[resolucion.id_canonico] = {
            "arbitro_id": resolucion.id_canonico,
            "nombre": nombre,
            "nombre_normalizado": normalizar(nombre),
            "pais": "Inglaterra",
            "fuente_origen": "FOOTBALL_DATA",
            "created_at": ahora,
        }
        por_nombre[nombre] = resolucion.id_canonico
    columnas = [c.nombre for c in schema.ARBITROS.columnas]
    return pd.DataFrame(dim.values()).reindex(columns=columnas), por_nombre


def construir_designaciones(
    base: pd.DataFrame,
    partidos: pd.DataFrame,
    arbitro_por_nombre: dict[str, str],
) -> pd.DataFrame:
    """Una designacion por partido; las tarjetas son el total del encuentro."""
    if len(base) != len(partidos):
        raise ErrorETL("Base y partidos deben estar alineados para las designaciones")
    filas = []
    for fila, partido_id in zip(base.to_dict("records"), partidos["partido_id"]):
        nombre = fila.get("arbitro")
        if not nombre:
            continue
        arbitro_id = arbitro_por_nombre.get(str(nombre).strip())
        if arbitro_id is None:
            continue
        amarillas = (_entero(fila.get("amarillas_local")) or 0) + (
            _entero(fila.get("amarillas_visitante")) or 0
        )
        rojas = (_entero(fila.get("rojas_local")) or 0) + (
            _entero(fila.get("rojas_visitante")) or 0
        )
        filas.append(
            {
                "partido_id": partido_id,
                "arbitro_id": arbitro_id,
                "rol": "PRINCIPAL",
                "tarjetas_amarillas": amarillas,
                "tarjetas_rojas": rojas,
            }
        )
    columnas = [c.nombre for c in schema.ARBITRO_PARTIDOS.columnas]
    return pd.DataFrame(filas).reindex(columns=columnas)


def construir_entrenadores(
    resolutor: ResolutorEntidades,
    catalogo: pd.DataFrame,
    partidos: pd.DataFrame,
    info_equipos: dict[str, dict[str, Any]],
    ahora: dt.datetime,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    fuente = "SEED_CATALOG_2019_20"
    dim: dict[str, dict[str, Any]] = {}
    rangos: dict[str, list[tuple[dt.date, dt.date, str]]] = defaultdict(list)
    club_a_equipo: dict[str, str] = {
        info["club_normalizado"]: equipo_id for equipo_id, info in info_equipos.items()
    }

    for fila in catalogo.to_dict("records"):
        nombre = str(fila["entrenador"]).strip()
        resolucion = resolutor.registrar_canonico(
            "ENTRENADOR", nombre, fuente=fuente, id_fuente=nombre
        )
        dim[resolucion] = {
            "entrenador_id": resolucion,
            "nombre": nombre,
            "nombre_normalizado": normalizar(nombre),
            "fecha_nacimiento": None,
            "nacionalidad": None,
            "fuente_origen": fuente,
            "created_at": ahora,
        }
        equipo_id = club_a_equipo.get(normalizar(str(fila["club"])))
        if equipo_id is None:
            LOG.warning("Entrenador %s sin equipo catalogado (%s)", nombre, fila["club"])
            continue
        rangos[equipo_id].append((fila["desde"], fila["hasta"], resolucion))

    asignaciones = []
    cubiertos = 0
    for partido in partidos.to_dict("records"):
        for lado, equipo_id in (("LOCAL", partido["local_team_id"]), ("VISITANTE", partido["visitante_team_id"])):
            for desde, hasta, entrenador_id in rangos.get(equipo_id, []):
                if desde <= partido["fecha"] < hasta:
                    asignaciones.append(
                        {
                            "partido_id": partido["partido_id"],
                            "equipo_id": equipo_id,
                            "entrenador_id": entrenador_id,
                            "rol": "PRINCIPAL",
                        }
                    )
                    cubiertos += 1
                    break
    esperados = len(partidos) * 2
    if cubiertos < esperados:
        LOG.warning(
            "Entrenador: %s de %s designaciones cubiertas (faltan %s)",
            cubiertos,
            esperados,
            esperados - cubiertos,
        )
    return pd.DataFrame(dim.values()), pd.DataFrame(asignaciones)


# ---------------------------------------------------------------------------
# Jugadores
# ---------------------------------------------------------------------------


def construir_jugadores(
    resolutor: ResolutorEntidades,
    partidos: pd.DataFrame,
    mapeo: dict[str, dict[str, Any]],
    max_partidos: int,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Ingesta por jugador desde Understat, con corte por numero de partidos."""
    columnas_dim = [c.nombre for c in schema.JUGADORES.columnas]
    if max_partidos <= 0:
        return pd.DataFrame(columns=columnas_dim), pd.DataFrame(), {"estado": "omitido", "partidos": 0}

    candidatos = [
        (partido["partido_id"], mapeo[partido["partido_id"]]["understat_id"])
        for partido in partidos.to_dict("records")
        if mapeo.get(partido["partido_id"], {}).get("understat_id")
    ]
    candidatos.sort(key=lambda par: mapeo[par[0]]["fecha"])
    seleccion = candidatos[:max_partidos]

    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    dim: dict[str, dict[str, Any]] = {}
    filas_partido: list[dict[str, Any]] = []
    fallos = 0
    procesados = 0

    for partido_id, understat_id in seleccion:
        try:
            tabla = understat.descargar_jugadores_partido(str(understat_id))
        except Exception as exc:
            fallos += 1
            LOG.warning("Understat: sin jugadores para %s (%s)", understat_id, exc)
            if fallos >= 3:
                LOG.warning("Understat: se abandona la ingesta por jugador tras %s fallos", fallos)
                break
            continue
        fallos = 0
        procesados += 1
        for jugador in tabla.to_dict("records"):
            nombre = str(jugador.get("nombre") or "").strip()
            if not nombre:
                continue
            resolucion = resolutor.resolver(
                "JUGADOR", nombre, "UNDERSTAT", str(jugador.get("understat_id"))
            )
            jugador_id = resolucion.id_canonico
            equipo_res = resolutor.resolver(
                "EQUIPO", str(jugador.get("equipo") or ""), "UNDERSTAT", str(jugador.get("equipo"))
            )
            if jugador_id not in dim:
                dim[jugador_id] = {
                    "jugador_id": jugador_id,
                    "nombre": nombre,
                    "nombre_normalizado": normalizar(nombre),
                    "nombre_completo": nombre,
                    "fecha_nacimiento": None,
                    "nacionalidad": None,
                    "posicion": jugador.get("posicion"),
                    "pie": None,
                    "altura_cm": None,
                    "equipo_actual_id": equipo_res.id_canonico,
                    "fuente_origen": "UNDERSTAT",
                    "created_at": ahora,
                }
            filas_partido.append(
                {
                    "partido_id": partido_id,
                    "jugador_id": jugador_id,
                    "equipo_id": equipo_res.id_canonico,
                    "titular": None,
                    "minutos": jugador.get("minutos"),
                    "posicion": jugador.get("posicion"),
                    "goles": jugador.get("goles"),
                    "asistencias": jugador.get("asistencias"),
                    "tiros": jugador.get("tiros"),
                    "tiros_a_puerta": None,
                    "pases_clave": jugador.get("pases_clave"),
                    "xg": jugador.get("xg"),
                    "npxg": jugador.get("npxg"),
                    "xa": jugador.get("xa"),
                    "sca": None,
                    "gca": None,
                    "gk_psxg": None,
                    "tarjetas_amarillas": jugador.get("amarillas"),
                    "tarjetas_rojas": jugador.get("rojas"),
                    "rating": None,
                    "fuente_metricas": "UNDERSTAT",
                }
            )

    jugador_partidos = pd.DataFrame(filas_partido)
    if not jugador_partidos.empty:
        jugador_partidos = jugador_partidos.drop_duplicates(subset=["partido_id", "jugador_id"])
    estado = {
        "estado": "ok" if procesados else "sin_datos",
        "partidos": procesados,
        "solicitados": len(seleccion),
        "jugadores": len(dim),
    }
    return pd.DataFrame(dim.values()).reindex(columns=columnas_dim), jugador_partidos, estado


def construir_disponibilidad(
    resolutor: ResolutorEntidades,
    partidos: pd.DataFrame,
    limite_eventos: int,
    temporada: str = TEMPORADA_PILOTO,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Convocatorias de Sofascore, best-effort y nunca inventadas."""
    columnas = [c.nombre for c in schema.DISPONIBILIDAD_PARTIDOS.columnas]
    columnas_jugador = [c.nombre for c in schema.JUGADORES.columnas]
    vacio = (pd.DataFrame(columns=columnas), pd.DataFrame(columns=columnas_jugador))
    try:
        crudo = sofascore.descargar_disponibilidad(temporada, limite_eventos=limite_eventos)
    except Exception as exc:
        return vacio[0], vacio[1], {"estado": "no_disponible", "motivo": str(exc)[:300]}
    if crudo is None or crudo.empty:
        return vacio[0], vacio[1], {"estado": "sin_datos"}

    indice: dict[tuple[str, str, dt.date], str] = {}
    for partido in partidos.to_dict("records"):
        indice[(partido["local_team_id"], partido["visitante_team_id"], partido["fecha"])] = partido[
            "partido_id"
        ]

    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    filas = []
    jugadores: dict[str, dict[str, Any]] = {}
    for registro in crudo.to_dict("records"):
        local = resolutor.resolver("EQUIPO", str(registro["local"]), "SOFASCORE", str(registro["local"]))
        visitante = resolutor.resolver(
            "EQUIPO", str(registro["visitante"]), "SOFASCORE", str(registro["visitante"])
        )
        fecha = dt.datetime.fromtimestamp(int(registro["fecha_utc"]), tz=dt.timezone.utc).date()
        partido_id = indice.get((local.id_canonico, visitante.id_canonico, fecha))
        if partido_id is None:
            continue
        nombre_jugador = str(registro["jugador"] or "").strip()
        if not nombre_jugador:
            continue
        jugador = resolutor.resolver(
            "JUGADOR", nombre_jugador, "SOFASCORE", str(registro["id_fuente"])
        )
        equipo_id = local.id_canonico if registro["es_local"] else visitante.id_canonico
        if jugador.id_canonico not in jugadores:
            jugadores[jugador.id_canonico] = {
                "jugador_id": jugador.id_canonico,
                "nombre": nombre_jugador,
                "nombre_normalizado": normalizar(nombre_jugador),
                "nombre_completo": nombre_jugador,
                "fecha_nacimiento": None,
                "nacionalidad": None,
                "posicion": None,
                "pie": None,
                "altura_cm": None,
                "equipo_actual_id": equipo_id,
                "fuente_origen": "SOFASCORE",
                "created_at": ahora,
            }
        filas.append(
            {
                "partido_id": partido_id,
                "jugador_id": jugador.id_canonico,
                "equipo_id": equipo_id,
                "estado": "DISPONIBLE",
                "motivo": "ALINEACION_OFICIAL",
                "probabilidad_jugar": None,
                "fecha_actualizacion": ahora,
                "fuente": "SOFASCORE",
            }
        )
    return (
        pd.DataFrame(filas, columns=columnas),
        pd.DataFrame(jugadores.values()).reindex(columns=columnas_jugador),
        {"estado": "ok", "filas": len(filas)},
    )


# ---------------------------------------------------------------------------
# Orquestacion
# ---------------------------------------------------------------------------


def _vacia(nombre: str) -> pd.DataFrame:
    return pd.DataFrame(columns=[c.nombre for c in schema.tabla(nombre).columnas])


def _unir_jugadores(base: pd.DataFrame, extra: pd.DataFrame) -> pd.DataFrame:
    """Une dims de jugadores de varias fuentes sin duplicar el ID canonico."""
    if base is None or base.empty:
        return extra if extra is not None else _vacia("jugadores")
    if extra is None or extra.empty:
        return base
    unido = pd.concat([base, extra], ignore_index=True)
    return unido.drop_duplicates(subset=["jugador_id"], keep="first").reset_index(drop=True)


def _completar_equipos_faltantes(
    resolutor: ResolutorEntidades,
    equipos: pd.DataFrame,
    ids: list[str],
    ahora: dt.datetime,
) -> pd.DataFrame:
    """Cualquier equipo referenciado por un hecho debe existir en la dimension."""
    filas = equipos.to_dict("records")
    conocidos = {fila["equipo_id"] for fila in filas}
    for equipo_id in ids:
        if not equipo_id or equipo_id in conocidos:
            continue
        nombre = resolutor.nombre("EQUIPO", equipo_id) or str(equipo_id)
        LOG.warning("Equipo %s (%s) solo aparecia en hechos; se anade a la dimension", equipo_id, nombre)
        filas.append(
            {
                "equipo_id": equipo_id,
                "nombre": nombre,
                "nombre_normalizado": normalizar(nombre),
                "nombre_corto": None,
                "ciudad": None,
                "pais": None,
                "estadio_id": None,
                "fuente_origen": "UNDERSTAT",
                "created_at": ahora,
            }
        )
        conocidos.add(equipo_id)
    return pd.DataFrame(filas)


def ejecutar(
    raiz: str | Path | None = None,
    temporada: str = TEMPORADA_PILOTO,
    max_partidos_jugadores: int = 60,
    usar_understat: bool = True,
    usar_sofascore: bool = True,
    permitir_descarga: bool = True,
    forzar_descarga: bool = False,
    division: str = DIVISION_FOOTBALL_DATA,
) -> InformeETL:
    inicio = time.perf_counter()
    resultado_init = inicializar(raiz)
    almacen: AlmacenDW = resultado_init["almacen"]  # type: ignore[assignment]
    ahora = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    fuentes: dict[str, dict[str, Any]] = {}

    catalogo_equipos, catalogo_entrenadores = cargar_catalogos()
    resolutor = ResolutorEntidades.desde_almacen(almacen)

    LOG.info("Dimensiones: catalogo semilla de %s equipos", len(catalogo_equipos))
    estadios, equipos, info_equipos = _construir_dimensiones_equipos(
        resolutor, catalogo_equipos, ahora
    )

    ruta_csv = football_data.descargar_temporada(
        temporada,
        almacen.rutas,
        division=division,
        permitir_descarga=permitir_descarga,
        forzar=forzar_descarga,
    )
    base = football_data.leer_partidos(ruta_csv)
    fuentes["football_data"] = {
        "estado": "ok",
        "partidos": len(base),
        "archivo": str(ruta_csv),
    }

    equipos = _completar_equipos_desconocidos(
        resolutor,
        equipos,
        info_equipos,
        sorted(set(base["local"]) | set(base["visitante"])),
        ahora,
    )

    ids_local = [resolutor.resolver("EQUIPO", n, "FOOTBALL_DATA", n).id_canonico for n in base["local"]]
    ids_visitante = [
        resolutor.resolver("EQUIPO", n, "FOOTBALL_DATA", n).id_canonico for n in base["visitante"]
    ]

    metricas = pd.DataFrame()
    fuentes["understat"] = {"estado": "omitido"}
    if usar_understat:
        try:
            metricas = understat.descargar_liga(temporada.split("-")[0].strip())
            metricas["local_id"] = [
                resolutor.resolver("EQUIPO", n, "UNDERSTAT", n).id_canonico for n in metricas["local"]
            ]
            metricas["visitante_id"] = [
                resolutor.resolver("EQUIPO", n, "UNDERSTAT", n).id_canonico
                for n in metricas["visitante"]
            ]
            fuentes["understat"] = {"estado": "ok", "partidos": len(metricas)}
        except Exception as exc:
            LOG.warning("Understat no disponible: %s", exc)
            metricas = pd.DataFrame()
            fuentes["understat"] = {"estado": "no_disponible", "motivo": str(exc)[:300]}

    arbitros, arbitro_por_nombre = construir_dim_arbitros(resolutor, base, ahora)

    partidos, mapeo = construir_partidos(base, metricas, ids_local, ids_visitante, temporada)
    partidos["arbitro_id"] = [
        arbitro_por_nombre.get(str(nombre).strip()) if nombre else None for nombre in base["arbitro"]
    ]
    partidos["estadio_id"] = [
        info_equipos.get(equipo_id, {}).get("estadio_id") for equipo_id in partidos["local_team_id"]
    ]
    LOG.info("Partidos construidos: %s", len(partidos))

    mercado = football_data.construir_mercado_cuotas(
        base.assign(partido_id=partidos["partido_id"].tolist()), ahora
    )
    LOG.info("Cuotas construidas: %s", len(mercado))

    arbitro_partidos = construir_designaciones(base, partidos, arbitro_por_nombre)
    entrenadores, entrenador_partidos = construir_entrenadores(
        resolutor, catalogo_entrenadores, partidos, info_equipos, ahora
    )

    jugadores, jugador_partidos, estado_jugadores = construir_jugadores(
        resolutor, partidos, mapeo, max_partidos_jugadores
    )
    fuentes["understat"]["jugadores"] = estado_jugadores

    disponibilidad, jugadores_sofascore, estado_sofascore = (
        construir_disponibilidad(
            resolutor, partidos, limite_eventos=max_partidos_jugadores, temporada=temporada
        )
        if usar_sofascore and max_partidos_jugadores > 0
        else (
            _vacia("disponibilidad_partidos"),
            pd.DataFrame(columns=[c.nombre for c in schema.JUGADORES.columnas]),
            {"estado": "omitido"},
        )
    )
    fuentes["sofascore"] = estado_sofascore

    jugadores = _unir_jugadores(jugadores, jugadores_sofascore)
    equipos = _completar_equipos_faltantes(
        resolutor,
        equipos,
        sorted(set(jugador_partidos.get("equipo_id", pd.Series(dtype=object)).dropna())),
        ahora,
    )

    datos: dict[str, pd.DataFrame] = {
        "estadios": estadios,
        "equipos": equipos,
        "jugadores": jugadores,
        "entrenadores": entrenadores,
        "arbitros": arbitros,
        "partidos": partidos,
        "mercado_cuotas": mercado,
        "jugador_partidos": jugador_partidos if not jugador_partidos.empty else _vacia("jugador_partidos"),
        "disponibilidad_partidos": disponibilidad,
        "entrenador_partidos": entrenador_partidos
        if not entrenador_partidos.empty
        else _vacia("entrenador_partidos"),
        "arbitro_partidos": arbitro_partidos
        if not arbitro_partidos.empty
        else _vacia("arbitro_partidos"),
        "entity_crosswalk": resolutor.tabla_crosswalk(),
    }

    datos["partidos"], datos["jugador_partidos"] = rules.aplicar_regla_corte_fbref(
        datos["partidos"], datos["jugador_partidos"]
    )

    LOG.info("Validacion en memoria de las 12 tablas")
    con_memoria = duckdb.connect()
    try:
        chequeos_memoria = validations.ejecutar_en_memoria(con_memoria, datos)
    finally:
        con_memoria.close()
    validations.exigir(chequeos_memoria)

    LOG.info("Escritura Parquet")
    conteos_previstos = {nombre: len(datos[nombre]) for nombre in schema.ORDEN_CARGA}
    almacen.escribir_todo(datos)

    con = almacen.conectar()
    try:
        almacen.registrar_metadatos(con)
        chequeos = validations.ejecutar(con, almacen.referencia)
        conteos = {nombre: almacen.contar(con, nombre) for nombre in schema.ORDEN_CARGA}
    finally:
        con.close()

    chequeos += validations.comparar_totales(conteos_previstos, conteos)
    validations.exigir(chequeos)

    pendientes = resolutor.exportar_cuarentena(almacen)
    LOG.info("Crosswalk: %s registros, %s en cuarentena", len(datos["entity_crosswalk"]), pendientes)

    duracion = time.perf_counter() - inicio
    informe = InformeETL(
        raiz=str(almacen.rutas.raiz),
        temporada=temporada,
        duracion_s=round(duracion, 2),
        filas=conteos,
        fuentes=fuentes,
        crosswalk=resolutor.resumen(),
        chequeos=[
            {"chequeo": c.nombre, "tabla": c.tabla, "estado": "OK" if c.ok else "FALLA"}
            for c in chequeos
        ],
    )
    _guardar_informe(almacen, informe)
    return informe


def _guardar_informe(almacen: AlmacenDW, informe: InformeETL) -> Path:
    destino = almacen.rutas.logs / f"etl_pilot_{dt.datetime.now():%Y%m%d_%H%M%S}.json"
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(
        json.dumps(asdict(informe), indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return destino


def imprimir_informe(informe: InformeETL) -> None:
    print(f"\nPiloto {informe.temporada} en {informe.raiz} ({informe.duracion_s:.1f} s)")
    print("\nFuentes:")
    for nombre, estado in informe.fuentes.items():
        print(f"  {nombre:<14} {estado}")

    print("\nFilas por tabla:")
    filas = []
    for nombre, t in schema.TABLAS.items():
        filas.append({"tabla": nombre, "capa": t.capa, "filas": informe.filas.get(nombre, 0)})
    print(pd.DataFrame(filas).to_string(index=False))

    total = sum(informe.filas.values())
    fallas = [c for c in informe.chequeos if c["estado"] != "OK"]
    print(f"\nValidaciones: {len(informe.chequeos) - len(fallas)}/{len(informe.chequeos)} OK")
    print(f"Crosswalk: {informe.crosswalk.get('registros', 0)} registros, "
          f"{informe.crosswalk.get('cuarentena', 0)} en cuarentena")
    print(f"Filas totales: {total}")
    if fallas:
        print("\nChequeos fallidos:")
        for falla in fallas:
            print(f"  - {falla['chequeo']} ({falla['tabla']})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Piloto Premier League 2019-2020 del DW v2.0")
    parser.add_argument("--raiz", default=None)
    parser.add_argument("--temporada", default=TEMPORADA_PILOTO)
    parser.add_argument("--division", default=DIVISION_FOOTBALL_DATA)
    parser.add_argument(
        "--max-partidos-jugadores",
        type=int,
        default=60,
        help="Cuantos partidos se consultan para estadisticas por jugador (0 desactiva)",
    )
    parser.add_argument("--sin-understat", action="store_true")
    parser.add_argument("--sin-sofascore", action="store_true")
    parser.add_argument("--sin-descarga", action="store_true", help="Solo usa cache local")
    parser.add_argument("--forzar-descarga", action="store_true")
    parser.add_argument("--log", default="INFO")
    args = parser.parse_args(argv)

    configurar_logging(args.log)
    try:
        informe = ejecutar(
            raiz=args.raiz,
            temporada=args.temporada,
            max_partidos_jugadores=args.max_partidos_jugadores,
            usar_understat=not args.sin_understat,
            usar_sofascore=not args.sin_sofascore,
            permitir_descarga=not args.sin_descarga,
            forzar_descarga=args.forzar_descarga,
            division=args.division,
        )
    except validations.ErrorIntegridadDW as exc:
        LOG.error("El DW no paso las validaciones y no se publica:\n%s", exc)
        return 2
    except Exception:
        traceback.print_exc()
        return 1

    imprimir_informe(informe)
    return 0 if informe.valido else 2


if __name__ == "__main__":
    sys.exit(main())
