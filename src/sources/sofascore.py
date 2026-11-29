"""Fuente opcional de alineaciones: API publica no documentada de Sofascore.

El acceso usa `curl_cffi` con huella de Chrome, igual que el resto de fuentes
hostiles. La API responde 403 desde rangos de datacenter (Colab incluido), asi
que el conector es best-effort: si falla, `disponibilidad_partidos` queda vacia
y el informe del ETL lo declara. Nunca se rellena con datos inventados.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ..config import TIMEOUT_SEGUNDOS
from . import http

LOG = logging.getLogger(__name__)

BASE = "https://api.sofascore.com/api/v1"
TORNEO_PREMIER = 17

CABECERAS_API = {
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.sofascore.com/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

_SESION: Any | None = None


class ErrorFuente(RuntimeError):
    """Sofascore no entrego datos utilizables."""


def _sesion() -> Any:
    global _SESION
    if _SESION is None:
        _SESION = http.sesion_navegador(cabeceras=CABECERAS_API)
    return _SESION


def _get(ruta: str) -> dict[str, Any]:
    url = f"{BASE}/{ruta.lstrip('/')}"
    try:
        respuesta = http.obtener(
            url,
            sesion=_sesion(),
            timeout=TIMEOUT_SEGUNDOS,
            cabeceras=CABECERAS_API,
        )
    except http.ErrorHTTP as exc:
        if exc.estado == 403:
            raise ErrorFuente("Sofascore respondio 403 (bloqueo de la API)") from exc
        raise ErrorFuente(str(exc)) from exc
    try:
        return respuesta.json()
    except Exception as exc:
        raise ErrorFuente(f"Respuesta no JSON en {url}: {exc}") from exc


def disponible() -> tuple[bool, str]:
    try:
        _get(f"unique-tournament/{TORNEO_PREMIER}/seasons")
        return True, "ok"
    except Exception as exc:
        return False, str(exc)


def resolver_temporada(temporada: str) -> int:
    """'2019-2020' -> id interno de temporada en Sofascore."""
    inicio = temporada.split("-")[0].strip()
    corto = f"{inicio[-2:]}/{str(int(inicio) + 1)[-2:]}"
    datos = _get(f"unique-tournament/{TORNEO_PREMIER}/seasons")
    for estacion in datos.get("seasons", []):
        if str(estacion.get("year")) == corto:
            return int(estacion["id"])
    raise ErrorFuente(f"Sofascore no lista la temporada {corto}")


def descargar_eventos(temporada: str) -> "object":
    """Partidos de la temporada con su id de evento."""
    import pandas as pd

    temporada_id = resolver_temporada(temporada)
    datos = _get(f"unique-tournament/{TORNEO_PREMIER}/season/{temporada_id}/events")
    filas = []
    for evento in datos.get("events", []):
        local = evento.get("homeTeam") or {}
        visitante = evento.get("awayTeam") or {}
        filas.append(
            {
                "evento_id": int(evento["id"]),
                "fecha_utc": evento.get("startTimestamp"),
                "local": local.get("name"),
                "visitante": visitante.get("name"),
            }
        )
    return pd.DataFrame(filas)


def descargar_alineacion(evento_id: int) -> "object":
    """Titulares y suplentes convocados de un partido."""
    import pandas as pd

    datos = _get(f"event/{evento_id}/lineups")
    filas = []
    for lado in ("home", "away"):
        bloque = datos.get(lado) or {}
        for jugador in bloque.get("players", []) or []:
            persona = jugador.get("player") or {}
            filas.append(
                {
                    "evento_id": int(evento_id),
                    "jugador": persona.get("name"),
                    "id_fuente": persona.get("id"),
                    "es_local": lado == "home",
                    "titular": not bool(jugador.get("substitute")),
                }
            )
    return pd.DataFrame(filas)


def descargar_disponibilidad(temporada: str, limite_eventos: int = 20) -> "object":
    """Convocatorias observadas; se corta con un limite para no abusar de la API."""
    import pandas as pd

    if limite_eventos <= 0:
        return pd.DataFrame()
    eventos = descargar_eventos(temporada)
    if eventos.empty:
        return eventos
    seleccion = eventos.head(limite_eventos)
    partes = []
    for evento_id in seleccion["evento_id"]:
        try:
            partes.append(descargar_alineacion(int(evento_id)))
        except ErrorFuente as exc:
            LOG.warning("Sofascore: sin alineacion para %s (%s)", evento_id, exc)
            continue
        time.sleep(0.3)
    if not partes:
        return pd.DataFrame()
    alineaciones = pd.concat(partes, ignore_index=True)
    return alineaciones.merge(
        seleccion[["evento_id", "fecha_utc", "local", "visitante"]], on="evento_id", how="left"
    )
