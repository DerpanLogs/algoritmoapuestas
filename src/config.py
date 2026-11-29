"""Rutas, constantes y logging compartidos por todo el DW.

La raiz de datos es configurable en tres niveles, de mas especifico a mas
generico: argumento `--raiz`, variable de entorno FUTBOL_DW_ROOT, y deteccion
automatica (Google Drive en Colab, ./data en local).
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

RUTA_COLAB = "/content/drive/MyDrive/futbol_dw"
RUTA_LOCAL = "./data"
VARIABLE_ENTORNO = "FUTBOL_DW_ROOT"

TEMPORADA_PILOTO = "2019-2020"
LIGA_PILOTO = "Premier League"
DIVISION_FOOTBALL_DATA = "E0"
CODIGO_TEMPORADA_FOOTBALL_DATA = "1920"
TEMPORADA_UNDERSTAT = "2019"
LIGA_UNDERSTAT = "EPL"

ZONA_HORARIA_FUENTE = "Europe/London"

AGENTE_USUARIO = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

TIMEOUT_SEGUNDOS = 60
REINTENTOS = 3


def en_colab() -> bool:
    """True cuando el interprete corre dentro de Google Colab."""
    if "google.colab" in sys.modules:
        return True
    if os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU"):
        return True
    return Path("/content/drive").is_dir() and sys.platform != "win32"


def ruta_raiz(raiz: str | Path | None = None) -> Path:
    """Resuelve la raiz del DW sin crearla."""
    if raiz:
        return Path(raiz).expanduser().resolve()
    desde_entorno = os.environ.get(VARIABLE_ENTORNO)
    if desde_entorno:
        return Path(desde_entorno).expanduser().resolve()
    return Path(RUTA_COLAB if en_colab() else RUTA_LOCAL).expanduser().resolve()


@dataclass(frozen=True)
class Rutas:
    """Arbol de carpetas del DW. `crear()` es el unico punto que escribe."""

    raiz: Path

    @property
    def parquet(self) -> Path:
        return self.raiz / "parquet"

    @property
    def duckdb(self) -> Path:
        return self.raiz / "duckdb"

    @property
    def raw(self) -> Path:
        return self.raiz / "raw"

    @property
    def logs(self) -> Path:
        return self.raiz / "logs"

    @property
    def cuarentena(self) -> Path:
        return self.raiz / "cuarentena"

    @property
    def base_duckdb(self) -> Path:
        return self.duckdb / "futbol_dw.duckdb"

    def archivo_parquet(self, tabla: str) -> Path:
        return self.parquet / f"{tabla}.parquet"

    def crear(self) -> None:
        for carpeta in (self.parquet, self.duckdb, self.raw, self.logs, self.cuarentena):
            carpeta.mkdir(parents=True, exist_ok=True)

    def a_diccionario(self) -> dict[str, str]:
        return {
            "raiz": str(self.raiz),
            "parquet": str(self.parquet),
            "duckdb": str(self.duckdb),
            "raw": str(self.raw),
            "logs": str(self.logs),
            "cuarentena": str(self.cuarentena),
        }


def configurar_logging(nivel: str = "INFO") -> None:
    """Logging idempotente, legible en consola y en Colab."""
    raiz_logger = logging.getLogger()
    if getattr(raiz_logger, "_dw_configurado", False):
        raiz_logger.setLevel(getattr(logging, nivel.upper(), logging.INFO))
        return
    manejador = logging.StreamHandler(sys.stderr)
    manejador.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s", "%H:%M:%S")
    )
    raiz_logger.addHandler(manejador)
    raiz_logger.setLevel(getattr(logging, nivel.upper(), logging.INFO))
    raiz_logger._dw_configurado = True  # type: ignore[attr-defined]


def ruta_repo() -> Path:
    """Raiz del repositorio (donde vive requirements.txt)."""
    actual = Path(__file__).resolve().parent.parent
    return actual if (actual / "requirements.txt").exists() else actual
