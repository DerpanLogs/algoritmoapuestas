"""Cliente HTTP con huella de navegador para fuentes hostiles.

`curl_cffi` reproduce el handshake TLS y HTTP/2 de Chrome, que es la parte del
bloqueo que se puede resolver desde el cliente. El bloqueo por rango de IP
(Google Colab usa rangos de nube) no se resuelve asi, y por eso cada conector
mantiene un respaldo por CSV abiertos.

Todas las peticiones del proyecto pasan por `obtener`, con reintentos y espera
exponencial con jitter. Un 403 o un 429 se reintenta pocas veces porque suele
ser un bloqueo estable, y luego se propaga `ErrorHTTP`.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Any, Mapping

from curl_cffi import requests as curl_requests

LOG = logging.getLogger(__name__)

IMPERSONAR = "chrome"
REINTENTOS = 3
ESPERA_BASE = 1.5
ESPERA_MAXIMA = 8.0
TIMEOUT = 60

CABECERAS_NAVEGADOR: dict[str, str] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9,es;q=0.8",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}

# 403 y 429 agotan los reintentos rapido: insistir empeora el bloqueo.
ESTADOS_REINTENTABLES = (403, 408, 425, 429, 500, 502, 503, 504)


class ErrorHTTP(RuntimeError):
    """La fuente no devolvio una respuesta utilizable."""

    def __init__(self, mensaje: str, estado: int | None = None) -> None:
        super().__init__(mensaje)
        self.estado = estado


def sesion_navegador(
    impersonate: str = IMPERSONAR,
    cabeceras: Mapping[str, str] | None = None,
) -> Any:
    """Sesion curl_cffi con huella de Chrome y cabeceras de navegador."""
    sesion = curl_requests.Session(impersonate=impersonate)
    sesion.headers.update(CABECERAS_NAVEGADOR)
    if cabeceras:
        sesion.headers.update(dict(cabeceras))
    return sesion


def obtener(
    url: str,
    *,
    sesion: Any | None = None,
    intentos: int = REINTENTOS,
    espera: float = ESPERA_BASE,
    timeout: int = TIMEOUT,
    cabeceras: Mapping[str, str] | None = None,
    impersonate: str = IMPERSONAR,
) -> Any:
    """GET con reintentos. Devuelve la respuesta 200 o lanza `ErrorHTTP`."""
    cliente = sesion or sesion_navegador(impersonate)
    ultimo_error: Exception | None = None

    for intento in range(1, max(intentos, 1) + 1):
        try:
            respuesta = cliente.get(url, headers=dict(cabeceras) if cabeceras else None, timeout=timeout)
            estado = int(respuesta.status_code)
            if estado == 200:
                return respuesta
            ultimo_error = ErrorHTTP(f"HTTP {estado} en {url}", estado)
            if estado not in ESTADOS_REINTENTABLES:
                raise ultimo_error
        except ErrorHTTP:
            raise
        except Exception as exc:  # red, TLS o timeout
            ultimo_error = ErrorHTTP(f"Fallo de red en {url}: {exc}")

        if intento < intentos:
            pausa = min(espera * (2 ** (intento - 1)), ESPERA_MAXIMA) + random.uniform(0.0, 0.5)
            LOG.warning(
                "Reintento %s/%s en %.1fs para %s (%s)",
                intento,
                intentos,
                pausa,
                url,
                ultimo_error,
            )
            time.sleep(pausa)

    estado = ultimo_error.estado if isinstance(ultimo_error, ErrorHTTP) else None
    raise ErrorHTTP(
        f"No se pudo descargar {url} tras {intentos} intentos: {ultimo_error}", estado
    )
