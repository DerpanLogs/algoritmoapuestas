"""Metricas avanzadas: Understat con respaldo por CSV abiertos.

Understat incrusta sus datos como JSON dentro del HTML. El acceso usa `curl_cffi`
con huella de Chrome, que resuelve el filtro por cliente, pero no el bloqueo por
rango de IP de Google Colab. Cuando eso pasa, `descargar_respaldo` baja los CSV
abiertos de `vaastav/Fantasy-Premier-League` en raw.githubusercontent.com y
puebla jugadores, minutos, goles, asistencias y xG por equipo y partido sin
scraping.

Limite conocido del respaldo: la fuente publica xG de equipo por partido y xG de
jugador solo por temporada, asi que `jugador_partidos.xg` queda en NULL cuando se
usa el respaldo. No se reparte el total de temporada entre partidos.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import io
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

import pandas as pd

from ..config import LIGA_UNDERSTAT, TIMEOUT_SEGUNDOS, Rutas
from . import http

LOG = logging.getLogger(__name__)

BASE = "https://understat.com"
URL_LIGA = BASE + "/league/{liga}/{temporada}"
URL_PARTIDO = BASE + "/match/{partido}"

URL_FPL = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{carpeta}/"
CARPETAS_FPL = {"2019-20": "2019-20", "2019-2020": "2019-20"}

VARIABLES_LIGA = ("datesData", "teamsData")
VARIABLES_PARTIDO = ("playersData", "rostersData")

# Titulo de Understat por club canonico del DW. Solo cubre el piloto 2019-20.
EQUIPOS_PL_2019_20: dict[str, str] = {
    "Arsenal": "Arsenal",
    "Aston Villa": "Aston Villa",
    "Bournemouth": "Bournemouth",
    "Brighton & Hove Albion": "Brighton",
    "Burnley": "Burnley",
    "Chelsea": "Chelsea",
    "Crystal Palace": "Crystal Palace",
    "Everton": "Everton",
    "Leicester City": "Leicester",
    "Liverpool": "Liverpool",
    "Manchester City": "Manchester City",
    "Manchester United": "Manchester United",
    "Newcastle United": "Newcastle United",
    "Norwich City": "Norwich",
    "Sheffield United": "Sheffield United",
    "Southampton": "Southampton",
    "Tottenham Hotspur": "Tottenham",
    "Watford": "Watford",
    "West Ham United": "West Ham",
    "Wolverhampton Wanderers": "Wolverhampton Wanderers",
}

POSICIONES_FPL = {1: "GK", 2: "DEF", 3: "MID", 4: "FWD"}

_SESION: Any | None = None


class ErrorFuente(RuntimeError):
    """La fuente no entrego datos utilizables."""


# ---------------------------------------------------------------------------
# Acceso HTML
# ---------------------------------------------------------------------------


def _sesion() -> Any:
    global _SESION
    if _SESION is None:
        _SESION = http.sesion_navegador()
    return _SESION


def _descargar(url: str) -> str:
    respuesta = http.obtener(url, sesion=_sesion(), timeout=TIMEOUT_SEGUNDOS)
    return respuesta.text


def _es_muro_anti_bot(contenido: str) -> bool:
    return "errors.css" in contenido and not any(f"var {v}" in contenido for v in VARIABLES_LIGA + VARIABLES_PARTIDO)


def _extraer_json(contenido: str, variable: str) -> Any:
    patron = re.compile(r"var\s+" + variable + r"\s*=\s*JSON\.parse\('(.*?)'\)", re.S)
    coincidencia = patron.search(contenido)
    if not coincidencia:
        if _es_muro_anti_bot(contenido):
            raise ErrorFuente(
                "Understat devolvio su muro anti-bot (sin datos embebidos). "
                "Se activa el respaldo de CSV abiertos."
            )
        raise ErrorFuente(f"Understat no expone la variable {variable} en la pagina")
    crudo = coincidencia.group(1)
    try:
        return json.loads(crudo)
    except json.JSONDecodeError:
        pass
    try:
        return json.loads(crudo.encode("utf-8").decode("unicode_escape"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ErrorFuente(f"No se pudo decodificar {variable}: {exc}") from exc


def extraer_variables(contenido: str, variables: Iterable[str]) -> dict[str, Any]:
    """Devuelve solo las variables presentes, sin fallar por las ausentes."""
    encontradas: dict[str, Any] = {}
    for variable in variables:
        try:
            encontradas[variable] = _extraer_json(contenido, variable)
        except ErrorFuente as exc:
            LOG.debug("Understat sin %s: %s", variable, exc)
    return encontradas


def _numero(valor: Any) -> float | None:
    if valor is None or valor == "":
        return None
    try:
        return float(valor)
    except (TypeError, ValueError):
        return None


def _entero(valor: Any) -> int | None:
    numero = _numero(valor)
    return int(numero) if numero is not None else None


def _nombre(valor: Any) -> str:
    return html_lib.unescape(str(valor or "")).strip()


def _fecha_utc(valor: Any) -> dt.datetime | None:
    if not valor:
        return None
    texto = str(valor).strip().replace("Z", "")
    for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(texto, formato)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# Liga y equipos
# ---------------------------------------------------------------------------


def descargar_liga(temporada: str = "2019", liga: str = LIGA_UNDERSTAT) -> pd.DataFrame:
    """Una fila por partido jugado con sus xG de equipo."""
    contenido = _descargar(URL_LIGA.format(liga=liga, temporada=temporada))
    crudo = _extraer_json(contenido, "datesData")

    registros: list[dict[str, Any]] = []
    for partido in crudo:
        if not partido.get("isResult"):
            continue
        kickoff = _fecha_utc(partido.get("datetime"))
        if kickoff is None:
            continue
        goles = partido.get("goals") or {}
        xg = partido.get("xG") or {}
        local = partido.get("h") or {}
        visitante = partido.get("a") or {}
        registros.append(
            {
                "understat_id": str(partido.get("id")),
                "kickoff_utc": kickoff,
                "local": _nombre(local.get("title")),
                "visitante": _nombre(visitante.get("title")),
                "goles_local": _entero(goles.get("h")),
                "goles_visitante": _entero(goles.get("a")),
                "xg_local": _numero(xg.get("h")),
                "xg_visitante": _numero(xg.get("a")),
            }
        )

    tabla = pd.DataFrame(registros)
    if tabla.empty:
        raise ErrorFuente("Understat no devolvio partidos con resultado")
    LOG.info("Understat: %s partidos de liga", len(tabla))
    return tabla


def descargar_equipos_liga(temporada: str = "2019", liga: str = LIGA_UNDERSTAT) -> pd.DataFrame:
    """Serie por equipo y partido desde `teamsData` (date, h_a, xG, xGA, npxG)."""
    contenido = _descargar(URL_LIGA.format(liga=liga, temporada=temporada))
    equipos = _extraer_json(contenido, "teamsData")
    if not isinstance(equipos, Mapping):
        raise ErrorFuente("teamsData no es un objeto por equipo")

    registros: list[dict[str, Any]] = []
    for clave, equipo in equipos.items():
        if not isinstance(equipo, Mapping):
            continue
        titulo = _nombre(equipo.get("title")) or str(clave)
        for partido in equipo.get("history", []) or []:
            if not isinstance(partido, Mapping):
                continue
            fecha = _fecha_utc(partido.get("date"))
            if fecha is None:
                continue
            registros.append(
                {
                    "equipo": titulo,
                    "kickoff_utc": fecha,
                    "es_local": str(partido.get("h_a", "")).lower() == "h",
                    "xg": _numero(partido.get("xG")),
                    "xga": _numero(partido.get("xGA")),
                    "npxg": _numero(partido.get("npxG")),
                    "npxga": _numero(partido.get("npxGA")),
                    "goles": _entero(partido.get("scored")),
                    "goles_contra": _entero(partido.get("missed")),
                }
            )
    tabla = pd.DataFrame(registros)
    if tabla.empty:
        raise ErrorFuente("teamsData no aporto historia por partido")
    return tabla


# ---------------------------------------------------------------------------
# Detalle por jugador
# ---------------------------------------------------------------------------


def _columnas_jugador() -> list[str]:
    return [
        "understat_id",
        "nombre",
        "equipo",
        "es_local",
        "posicion",
        "minutos",
        "goles",
        "asistencias",
        "tiros",
        "pases_clave",
        "xg",
        "xa",
        "npxg",
        "xg_chain",
        "xg_buildup",
        "amarillas",
        "rojas",
    ]


def _jugadores_desde_players(datos: list[Mapping[str, Any]]) -> pd.DataFrame:
    registros = []
    for jugador in datos:
        registros.append(
            {
                "understat_id": str(jugador.get("id")),
                "nombre": _nombre(jugador.get("player")),
                "equipo": _nombre(jugador.get("team")),
                "es_local": str(jugador.get("h_a", "")).lower() == "h",
                "posicion": _nombre(jugador.get("position")) or None,
                "minutos": _entero(jugador.get("time")),
                "goles": _entero(jugador.get("goals")),
                "asistencias": _entero(jugador.get("assists")),
                "tiros": _entero(jugador.get("shots")),
                "pases_clave": _entero(jugador.get("key_passes")),
                "xg": _numero(jugador.get("xG")),
                "xa": _numero(jugador.get("xA")),
                "npxg": _numero(jugador.get("npxG")),
                "xg_chain": _numero(jugador.get("xGChain")),
                "xg_buildup": _numero(jugador.get("xGBuildup")),
                "amarillas": _entero(jugador.get("yellow_card")),
                "rojas": _entero(jugador.get("red_card")),
            }
        )
    return pd.DataFrame(registros, columns=_columnas_jugador())


def _jugadores_desde_rosters(rosters: Mapping[str, Any]) -> pd.DataFrame:
    """Convocados del partido cuando `playersData` no esta disponible."""
    registros = []
    for lado, es_local in (("h", True), ("a", False)):
        bloque = rosters.get(lado) or {}
        if not isinstance(bloque, Mapping):
            continue
        equipo = _nombre(bloque.get("title"))
        for jugador in bloque.get("players", []) or []:
            if not isinstance(jugador, Mapping):
                continue
            registros.append(
                {
                    "understat_id": str(jugador.get("player_id") or jugador.get("id") or ""),
                    "nombre": _nombre(jugador.get("player_name") or jugador.get("player")),
                    "equipo": equipo,
                    "es_local": es_local,
                    "posicion": _nombre(jugador.get("position")) or None,
                    "minutos": _entero(jugador.get("time")),
                    "goles": _entero(jugador.get("goals")),
                    "asistencias": _entero(jugador.get("assists")),
                    "tiros": None,
                    "pases_clave": None,
                    "xg": None,
                    "xa": None,
                    "npxg": None,
                    "xg_chain": None,
                    "xg_buildup": None,
                    "amarillas": _entero(jugador.get("yellow_card")),
                    "rojas": _entero(jugador.get("red_card")),
                }
            )
    tabla = pd.DataFrame(registros, columns=_columnas_jugador())
    return tabla[tabla["nombre"].astype(str).str.len() > 0].reset_index(drop=True)


def descargar_jugadores_partido(partido_id: str) -> pd.DataFrame:
    """Estadisticas por jugador de un partido; cae a `rostersData` si falta."""
    contenido = _descargar(URL_PARTIDO.format(partido=partido_id))
    if _es_muro_anti_bot(contenido):
        raise ErrorFuente("Understat devolvio su muro anti-bot en el detalle del partido")

    variables = extraer_variables(contenido, VARIABLES_PARTIDO)
    if "playersData" in variables:
        return _jugadores_desde_players(variables["playersData"])
    if "rostersData" in variables:
        LOG.info("Understat: partido %s sin playersData, se usa rostersData", partido_id)
        return _jugadores_desde_rosters(variables["rostersData"])
    raise ErrorFuente(f"Understat no expone datos de jugadores para {partido_id}")


def disponible() -> tuple[bool, str]:
    """Prueba rapida de alcance, para decidir antes de lanzar 380 peticiones."""
    try:
        contenido = _descargar(URL_LIGA.format(liga=LIGA_UNDERSTAT, temporada="2019"))
        _extraer_json(contenido, "datesData")
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Respaldo por CSV abiertos (vaastav/Fantasy-Premier-League)
# ---------------------------------------------------------------------------


@dataclass
class RespaldoFPL:
    """Datos historicos sin scraping listos para que el ETL los mapee."""

    jugadores: pd.DataFrame
    partidos_jugador: pd.DataFrame
    equipos_xg: pd.DataFrame
    origen: str = "FPL_CSV"
    avisos: list[str] = field(default_factory=list)

    @property
    def vacio(self) -> bool:
        return self.jugadores.empty and self.partidos_jugador.empty and self.equipos_xg.empty


def carpeta_fpl(temporada: str) -> str:
    """'2019-2020' o '2019-20' -> carpeta del repositorio ('2019-20')."""
    if temporada in CARPETAS_FPL:
        return CARPETAS_FPL[temporada]
    texto = temporada.replace("/", "-").strip()
    inicio = texto.split("-")[0]
    try:
        anio = int(inicio)
    except ValueError as exc:
        raise ValueError(f"Temporada no interpretable para el respaldo: {temporada!r}") from exc
    return f"{anio}-{(anio + 1) % 100:02d}"


def _a_entero(serie: pd.Series) -> pd.Series:
    return pd.to_numeric(serie, errors="coerce")


def _a_texto(valor: Any) -> str:
    if valor is None or (isinstance(valor, float) and pd.isna(valor)):
        return ""
    return str(valor).strip()


def construir_respaldo(
    equipos: pd.DataFrame,
    jugadores: pd.DataFrame,
    fixtures: pd.DataFrame,
    merged: pd.DataFrame,
    xg_equipos: pd.DataFrame,
) -> RespaldoFPL:
    """Normaliza los CSV crudos de FPL a las columnas que consume el ETL.

    Es una funcion pura para poder probarla con DataFrames pequenos. El equipo
    de cada fila jugador-partido sale de `fixtures.csv`, no del equipo actual del
    jugador, para no romper a quien cambio de club a mitad de temporada.
    """
    avisos: list[str] = []
    if equipos.empty or jugadores.empty or merged.empty or fixtures.empty:
        raise ErrorFuente("El respaldo FPL llego incompleto")

    mapa_equipos = {
        int(fila["id"]): _a_texto(fila["name"]) for _, fila in equipos.iterrows() if pd.notna(fila.get("id"))
    }
    mapa_fixtures: dict[int, tuple[int, int]] = {}
    for fila in fixtures.to_dict("records"):
        try:
            mapa_fixtures[int(fila["id"])] = (int(fila["team_h"]), int(fila["team_a"]))
        except (KeyError, TypeError, ValueError):
            continue

    base = jugadores.copy()
    base["fpl_id"] = _a_entero(base["id"]).astype("Int64")
    base["primer_nombre"] = base["first_name"].map(_a_texto)
    base["segundo_nombre"] = base["second_name"].map(_a_texto)
    base["apodo"] = base["web_name"].map(_a_texto)
    base["nombre"] = (base["primer_nombre"] + " " + base["segundo_nombre"]).str.strip()
    vacios = base["nombre"].str.len() == 0
    base.loc[vacios, "nombre"] = base.loc[vacios, "apodo"]
    base["equipo"] = _a_entero(base["team"]).map(lambda valor: mapa_equipos.get(int(valor)) if pd.notna(valor) else None)
    base["posicion"] = _a_entero(base["element_type"]).map(lambda v: POSICIONES_FPL.get(int(v)) if pd.notna(v) else None)
    base = base[base["nombre"].str.len() > 0]

    jugadores_dim = base[["fpl_id", "nombre", "equipo", "posicion"]].copy()
    jugadores_dim = jugadores_dim[jugadores_dim["equipo"].notna()]

    gw = merged.copy()
    gw["element"] = _a_entero(gw["element"])
    gw["fixture"] = _a_entero(gw["fixture"])
    gw["minutos"] = _a_entero(gw["minutes"])
    gw = gw[gw["minutos"].fillna(0) > 0]
    gw = gw.merge(jugadores_dim[["fpl_id", "nombre", "posicion"]], left_on="element", right_on="fpl_id", how="inner")

    gw["es_local"] = gw["was_home"].astype(str).str.lower().isin(("true", "1"))
    parejas = gw["fixture"].map(lambda valor: mapa_fixtures.get(int(valor)) if pd.notna(valor) else None)
    gw["equipo"] = [
        mapa_equipos.get(pareja[0] if local else pareja[1]) if pareja else None
        for pareja, local in zip(parejas, gw["es_local"])
    ]
    gw["rival"] = [
        mapa_equipos.get(pareja[1] if local else pareja[0]) if pareja else None
        for pareja, local in zip(parejas, gw["es_local"])
    ]
    gw["kickoff_utc"] = pd.to_datetime(gw["kickoff_time"], utc=True, errors="coerce").dt.tz_convert(None)

    columnas_gw = {
        "yellow_cards": "tarjetas_amarillas",
        "red_cards": "tarjetas_rojas",
        "goals_conceded": "goles_concedidos",
        "saves": "paradas",
        "bps": "bps",
        "bonus": "bonus",
        "total_points": "puntos",
    }
    for origen, destino in columnas_gw.items():
        gw[destino] = _a_entero(gw[origen]) if origen in gw.columns else None

    partidos_jugador = pd.DataFrame(
        {
            "fpl_id": gw["fpl_id"],
            "nombre": gw["nombre"],
            "equipo": gw["equipo"],
            "rival": gw["rival"],
            "posicion": gw["posicion"],
            "es_local": gw["es_local"],
            "kickoff_utc": gw["kickoff_utc"],
            "minutos": gw["minutos"],
            "goles": _a_entero(gw["goals_scored"]) if "goals_scored" in gw.columns else None,
            "asistencias": _a_entero(gw["assists"]) if "assists" in gw.columns else None,
            "tarjetas_amarillas": gw["tarjetas_amarillas"],
            "tarjetas_rojas": gw["tarjetas_rojas"],
            "goles_concedidos": gw["goles_concedidos"],
            "paradas": gw["paradas"],
            "bonus": gw["bonus"],
            "bps": gw["bps"],
            "puntos": gw["puntos"],
        }
    )
    partidos_jugador = partidos_jugador.dropna(subset=["kickoff_utc", "rival", "equipo"])
    partidos_jugador = partidos_jugador.drop_duplicates(subset=["fpl_id", "kickoff_utc", "equipo"])

    if xg_equipos is None or xg_equipos.empty:
        equipos_xg = pd.DataFrame(columns=["equipo", "fecha", "es_local", "xg", "xga", "npxg", "npxga"])
        avisos.append("sin CSV de Understat por equipo: no hay xG de partido")
    else:
        xg = xg_equipos.copy()
        xg["fecha"] = pd.to_datetime(xg["date"], errors="coerce").dt.date
        xg["es_local"] = xg["h_a"].astype(str).str.lower().eq("h")
        xg["xg"] = _a_entero(xg["xG"]) if "xG" in xg.columns else None
        xg["xga"] = _a_entero(xg["xGA"]) if "xGA" in xg.columns else None
        xg["npxg"] = _a_entero(xg["npxG"]) if "npxG" in xg.columns else None
        xg["npxga"] = _a_entero(xg["npxGA"]) if "npxGA" in xg.columns else None
        equipos_xg = (
            xg[["equipo", "fecha", "es_local", "xg", "xga", "npxg", "npxga"]]
            .dropna(subset=["fecha"])
            .reset_index(drop=True)
        )

    LOG.info(
        "Respaldo FPL: %s jugadores, %s filas jugador-partido, %s filas de xG",
        len(jugadores_dim),
        len(partidos_jugador),
        len(equipos_xg),
    )
    return RespaldoFPL(
        jugadores=jugadores_dim.reset_index(drop=True),
        partidos_jugador=partidos_jugador.reset_index(drop=True),
        equipos_xg=equipos_xg,
        avisos=avisos,
    )


def _leer_csv_fpl(
    relativa: str,
    carpeta: str,
    cache: Path | None,
    forzar: bool,
) -> pd.DataFrame:
    destino = (cache / relativa) if cache else None
    if destino is not None and destino.exists() and not forzar:
        LOG.debug("FPL: cache %s", destino)
        return pd.read_csv(destino, encoding="utf-8")

    texto = _descargar(URL_FPL.format(carpeta=carpeta) + relativa)
    if destino is not None:
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_text(texto, encoding="utf-8")
    return pd.read_csv(io.StringIO(texto))


def descargar_respaldo(
    temporada: str = "2019-2020",
    rutas: Rutas | None = None,
    forzar: bool = False,
) -> RespaldoFPL:
    """Baja los CSV abiertos del repositorio FPL y devuelve el respaldo normalizado."""
    carpeta = carpeta_fpl(temporada)
    cache = (rutas.raw / "fpl" / carpeta) if rutas is not None else None
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)

    LOG.info("Respaldo FPL: descargando temporada %s", carpeta)
    equipos = _leer_csv_fpl("teams.csv", carpeta, cache, forzar)
    jugadores = _leer_csv_fpl("players_raw.csv", carpeta, cache, forzar)
    fixtures = _leer_csv_fpl("fixtures.csv", carpeta, cache, forzar)
    merged = _leer_csv_fpl("gws/merged_gw.csv", carpeta, cache, forzar)

    avisos: list[str] = []
    marcos = []
    for club, titulo in EQUIPOS_PL_2019_20.items():
        relativa = f"understat/understat_{titulo.replace(' ', '_')}.csv"
        try:
            tabla = _leer_csv_fpl(relativa, carpeta, cache, forzar)
        except Exception as exc:
            avisos.append(f"sin xG para {club}: {exc}")
            LOG.warning("Respaldo FPL sin %s (%s)", relativa, exc)
            continue
        if tabla.empty or "xG" not in tabla.columns:
            avisos.append(f"CSV de {club} sin columna xG")
            continue
        tabla = tabla.copy()
        tabla["equipo"] = club
        marcos.append(tabla)

    xg_equipos = pd.concat(marcos, ignore_index=True) if marcos else pd.DataFrame()
    respaldo = construir_respaldo(equipos, jugadores, fixtures, merged, xg_equipos)
    respaldo.avisos = avisos + respaldo.avisos
    return respaldo
