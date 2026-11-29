"""Fuente de metricas avanzadas: Understat.

Se intenta primero la libreria oficial (`understatapi`) y, si no esta o falla,
se parsea el JSON que Understat incrusta en su HTML. Cuando el sitio responde
con su muro anti-bot se lanza `ErrorFuente` y el pipeline sigue sin metricas en
lugar de inventarlas.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import json
import logging
import re
from typing import Any

from ..config import AGENTE_USUARIO, LIGA_UNDERSTAT, TEMPORADA_UNDERSTAT, TIMEOUT_SEGUNDOS

LOG = logging.getLogger(__name__)

URL_LIGA = "https://understat.com/league/{liga}/{temporada}"
URL_PARTIDO = "https://understat.com/match/{partido}"


class ErrorFuente(RuntimeError):
    """Understat no entrego datos utilizables."""


def _sesion():
    import requests

    sesion = requests.Session()
    sesion.headers.update(
        {
            "User-Agent": AGENTE_USUARIO,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return sesion


def _descargar(url: str) -> str:
    respuesta = _sesion().get(url, timeout=TIMEOUT_SEGUNDOS)
    if respuesta.status_code != 200:
        raise ErrorFuente(f"Understat respondio {respuesta.status_code} en {url}")
    return respuesta.text


def _es_muro_anti_bot(contenido: str) -> bool:
    return "datesData" not in contenido and "playersData" not in contenido and "errors.css" in contenido


def _extraer_json(contenido: str, variable: str) -> Any:
    patron = re.compile(r"var\s+" + variable + r"\s*=\s*JSON\.parse\('(.*?)'\)", re.S)
    coincidencia = patron.search(contenido)
    if not coincidencia:
        if _es_muro_anti_bot(contenido):
            raise ErrorFuente(
                "Understat devolvio su muro anti-bot (sin datos embebidos). "
                "Ejecuta el piloto en Colab o introduce otra fuente de metricas."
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


def _desde_libreria_liga(temporada: str) -> list[dict[str, Any]]:
    from understatapi import UnderstatClient

    with UnderstatClient() as cliente:
        return cliente.league(league=LIGA_UNDERSTAT).get_match_data(season=temporada)


def descargar_liga(
    temporada: str = TEMPORADA_UNDERSTAT,
    liga: str = LIGA_UNDERSTAT,
    usar_libreria: bool = True,
) -> "object":
    """Devuelve un DataFrame con una fila por partido jugado y sus xG.

    Columnas: understat_id, kickoff_utc, local, visitante, goles_local,
    goles_visitante, xg_local, xg_visitante.
    """
    import pandas as pd

    registros: list[dict[str, Any]] = []
    crudo: list[dict[str, Any]] | None = None

    if usar_libreria:
        try:
            crudo = _desde_libreria_liga(temporada)
            LOG.info("Understat: %s partidos via understatapi", len(crudo))
        except Exception as exc:  # la libreria puede fallar por red o por bloqueo
            LOG.warning("understatapi no disponible (%s); se intenta parseo directo", exc)
            crudo = None

    if crudo is None:
        contenido = _descargar(URL_LIGA.format(liga=liga, temporada=temporada))
        crudo = _extraer_json(contenido, "datesData")
        LOG.info("Understat: %s partidos via HTML", len(crudo))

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
    return tabla


def descargar_jugadores_partido(partido_id: str) -> "object":
    """Estadisticas por jugador de un partido de Understat."""
    import pandas as pd

    contenido = _descargar(URL_PARTIDO.format(partido=partido_id))
    crudo = _extraer_json(contenido, "playersData")

    registros: list[dict[str, Any]] = []
    for jugador in crudo:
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
    return pd.DataFrame(registros)


def disponible() -> tuple[bool, str]:
    """Prueba rapida de alcance, para decidir antes de lanzar 380 peticiones."""
    try:
        contenido = _descargar(URL_LIGA.format(liga=LIGA_UNDERSTAT, temporada=TEMPORADA_UNDERSTAT))
        _extraer_json(contenido, "datesData")
        return True, "ok"
    except Exception as exc:
        return False, str(exc)
