"""Resolucion de entidades con IDs subrogados canonicos.

Regla de aprobacion:
    similitud >= 0.90  -> se aprueba y se registra el alias
    0.80 <= s < 0.90   -> cuarentena (needs_review = True, sin alias)
    s < 0.80           -> entidad nueva, con ID derivado del nombre normalizado

Los IDs son estables entre corridas porque salen de un hash del nombre y porque
el crosswalk persistido se recarga antes de resolver.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Mapping

import pandas as pd
from rapidfuzz import fuzz, process

from . import schema
from .storage import AlmacenDW

LOG = logging.getLogger(__name__)

UMBRAL_AUTO = 0.90
UMBRAL_CUARENTENA = 0.80

PREFIJOS: dict[str, str] = {
    "JUGADOR": "PLY",
    "EQUIPO": "TM",
    "ESTADIO": "STD",
    "ENTRENADOR": "MGR",
    "ARBITRO": "REF",
}

_SIN_ACENTOS = re.compile(r"[^a-z0-9 ]+")

# Sufijos societarios que no distinguen entidades ("Liverpool FC" = "Liverpool").
_SUFIJOS_SOCIETARIOS = ("football club", "fc", "afc", "cf", "club")


def normalizar(texto: str | None) -> str:
    """Clave de matching: sin acentos, sin puntuacion, sin sufijo societario."""
    if texto is None:
        return ""
    cadena = unicodedata.normalize("NFKD", str(texto))
    cadena = "".join(c for c in cadena if not unicodedata.combining(c))
    cadena = cadena.lower().replace("&", " and ")
    cadena = _SIN_ACENTOS.sub(" ", cadena)
    tokens = re.sub(r"\s+", " ", cadena).strip().split()
    for sufijo in _SUFIJOS_SOCIETARIOS:
        partes = sufijo.split()
        if len(tokens) > len(partes) and tokens[-len(partes) :] == partes:
            tokens = tokens[: -len(partes)]
            break
    return " ".join(tokens)


@dataclass(frozen=True)
class Resolucion:
    id_canonico: str
    nombre_canonico: str
    similitud: float
    metodo: str
    needs_review: bool

    @property
    def aprobado(self) -> bool:
        return not self.needs_review


@dataclass
class _Entidad:
    id_canonico: str
    nombre: str
    alias: set[str] = field(default_factory=set)


class ResolutorEntidades:
    """Crosswalk en memoria con persistencia opcional en la tabla de gobierno."""

    def __init__(
        self,
        umbral_auto: float = UMBRAL_AUTO,
        umbral_cuarentena: float = UMBRAL_CUARENTENA,
        ahora: dt.datetime | None = None,
    ) -> None:
        if not 0.0 < umbral_cuarentena <= umbral_auto <= 1.0:
            raise ValueError("Los umbrales deben cumplir 0 < cuarentena <= auto <= 1")
        self.umbral_auto = umbral_auto
        self.umbral_cuarentena = umbral_cuarentena
        self.ahora = ahora or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        self._entidades: dict[str, dict[str, _Entidad]] = {t: {} for t in PREFIJOS}
        self._indice: dict[str, dict[str, str]] = {t: {} for t in PREFIJOS}
        self._por_fuente: dict[tuple[str, str, str], str] = {}
        self._registros: dict[str, dict[str, object]] = {}

    # -- construccion -----------------------------------------------------
    @classmethod
    def desde_almacen(cls, almacen: AlmacenDW) -> ResolutorEntidades:
        resolutor = cls()
        if not almacen.existe("entity_crosswalk"):
            return resolutor
        tabla = almacen.leer("entity_crosswalk")
        if tabla.height == 0:
            return resolutor
        for fila in tabla.to_dicts():
            resolutor._hidratar(fila)
        return resolutor

    def _hidratar(self, fila: Mapping[str, object]) -> None:
        tipo = str(fila["entidad_tipo"])
        if tipo not in PREFIJOS:
            return
        id_canonico = str(fila["id_canonico"])
        nombre_canonico = str(fila.get("nombre_canonico") or fila.get("nombre_fuente") or id_canonico)
        entidad = self._entidades[tipo].get(id_canonico)
        if entidad is None:
            entidad = _Entidad(id_canonico, nombre_canonico)
            self._entidades[tipo][id_canonico] = entidad
        for alias in (nombre_canonico, fila.get("nombre_fuente")):
            clave = normalizar(str(alias) if alias else "")
            if clave and clave not in self._indice[tipo]:
                entidad.alias.add(clave)
                self._indice[tipo][clave] = id_canonico
        clave_fuente = (tipo, str(fila["fuente"]), str(fila["id_fuente"]))
        self._por_fuente[clave_fuente] = str(fila["crosswalk_id"])
        self._registros[str(fila["crosswalk_id"])] = dict(fila)

    # -- ids --------------------------------------------------------------
    def _nuevo_id(self, tipo: str, nombre: str) -> str:
        prefijo = PREFIJOS[tipo]
        base = normalizar(nombre) or str(nombre)
        for intento in range(0, 1000):
            semilla = base if intento == 0 else f"{base}#{intento}"
            digest = hashlib.sha1(f"{tipo}|{semilla}".encode("utf-8")).hexdigest()[:8].upper()
            candidato = f"{prefijo}_{digest}"
            if candidato not in self._entidades[tipo]:
                return candidato
        raise RuntimeError(f"No se pudo generar un ID unico para {nombre!r}")

    @staticmethod
    def _id_crosswalk(tipo: str, fuente: str, id_fuente: str) -> str:
        digest = hashlib.sha1(f"{tipo}|{fuente}|{id_fuente}".encode("utf-8")).hexdigest()[:16].upper()
        return f"XW_{digest}"

    # -- registro ---------------------------------------------------------
    def _crear(self, tipo: str, nombre: str) -> _Entidad:
        entidad = _Entidad(self._nuevo_id(tipo, nombre), nombre)
        self._entidades[tipo][entidad.id_canonico] = entidad
        self._agregar_alias(tipo, entidad, nombre)
        return entidad

    def _agregar_alias(self, tipo: str, entidad: _Entidad, nombre: str) -> None:
        clave = normalizar(nombre)
        if not clave:
            return
        existente = self._indice[tipo].get(clave)
        if existente is not None and existente != entidad.id_canonico:
            LOG.debug("Alias %r ya pertenece a %s; se ignora para %s", nombre, existente, entidad.id_canonico)
            return
        entidad.alias.add(clave)
        self._indice[tipo][clave] = entidad.id_canonico

    def _anotar(
        self,
        tipo: str,
        fuente: str,
        id_fuente: str,
        nombre_fuente: str,
        entidad: _Entidad,
        similitud: float,
        metodo: str,
        needs_review: bool,
    ) -> Resolucion:
        crosswalk_id = self._id_crosswalk(tipo, fuente, id_fuente)
        self._registros[crosswalk_id] = {
            "crosswalk_id": crosswalk_id,
            "entidad_tipo": tipo,
            "id_canonico": entidad.id_canonico,
            "fuente": fuente,
            "id_fuente": id_fuente,
            "nombre_fuente": nombre_fuente,
            "nombre_canonico": entidad.nombre,
            "similitud": round(float(similitud), 4),
            "metodo": metodo,
            "needs_review": bool(needs_review),
            "aprobado": not needs_review,
            "fecha_registro": self.ahora,
        }
        self._por_fuente[(tipo, fuente, id_fuente)] = crosswalk_id
        return Resolucion(entidad.id_canonico, entidad.nombre, float(similitud), metodo, needs_review)

    # -- API publica ------------------------------------------------------
    def registrar_canonico(
        self,
        tipo: str,
        nombre: str,
        alias: Iterable[str] = (),
        fuente: str = "SEED_CATALOG",
        id_fuente: str | None = None,
    ) -> str:
        """Alta controlada de una entidad semilla, sin fuzzy contra otras semillas."""
        self._validar_tipo(tipo)
        id_fuente = str(id_fuente or nombre)
        clave = normalizar(nombre)
        existente = self._indice[tipo].get(clave)
        if existente is not None:
            entidad = self._entidades[tipo][existente]
            for extra in alias:
                self._agregar_alias(tipo, entidad, extra)
            if (tipo, fuente, id_fuente) not in self._por_fuente:
                self._anotar(tipo, fuente, id_fuente, nombre, entidad, 1.0, "EXACTO", False)
            return entidad.id_canonico

        entidad = self._crear(tipo, nombre)
        for extra in alias:
            self._agregar_alias(tipo, entidad, extra)
        self._anotar(tipo, fuente, id_fuente, nombre, entidad, 1.0, "NUEVO", False)
        return entidad.id_canonico

    def resolver(
        self,
        tipo: str,
        nombre: str,
        fuente: str,
        id_fuente: str | None = None,
    ) -> Resolucion:
        """Resuelve un nombre de fuente a un ID canonico aplicando los umbrales."""
        self._validar_tipo(tipo)
        nombre = (nombre or "").strip()
        if not nombre:
            raise ValueError(f"{tipo}: nombre vacio no resoluble")
        id_fuente = str(id_fuente or nombre)

        previo = self._por_fuente.get((tipo, fuente, id_fuente))
        if previo is not None:
            fila = self._registros[previo]
            return Resolucion(
                str(fila["id_canonico"]),
                str(fila["nombre_canonico"]),
                float(fila["similitud"]),  # type: ignore[arg-type]
                str(fila["metodo"]),
                bool(fila["needs_review"]),
            )

        clave = normalizar(nombre)
        exacto = self._indice[tipo].get(clave)
        if exacto is not None:
            entidad = self._entidades[tipo][exacto]
            return self._anotar(tipo, fuente, id_fuente, nombre, entidad, 1.0, "EXACTO", False)

        candidatos = self._indice[tipo]
        mejor_id: str | None = None
        mejor_score = 0.0
        if candidatos:
            # WRatio infla nombres cortos ("M Dean" vs "M Atkinson"); se compara
            # con ratio puro y token_sort, y se toma el mejor de los dos.
            hallados = process.extract(
                clave, list(candidatos.keys()), scorer=fuzz.ratio, limit=min(5, len(candidatos))
            )
            for clave_candidata, puntaje, _ in hallados:
                combinado = max(float(puntaje), float(fuzz.token_sort_ratio(clave, clave_candidata)))
                if combinado / 100.0 > mejor_score:
                    mejor_score = combinado / 100.0
                    mejor_id = candidatos[str(clave_candidata)]

        if mejor_id is not None and mejor_score >= self.umbral_auto:
            entidad = self._entidades[tipo][mejor_id]
            self._agregar_alias(tipo, entidad, nombre)
            return self._anotar(tipo, fuente, id_fuente, nombre, entidad, mejor_score, "FUZZY_AUTO", False)

        if mejor_id is not None and mejor_score >= self.umbral_cuarentena:
            entidad = self._entidades[tipo][mejor_id]
            return self._anotar(
                tipo, fuente, id_fuente, nombre, entidad, mejor_score, "FUZZY_CUARENTENA", True
            )

        entidad = self._crear(tipo, nombre)
        return self._anotar(tipo, fuente, id_fuente, nombre, entidad, mejor_score, "NUEVO", False)

    def resolver_lote(self, tipo: str, filas: Iterable[Mapping[str, str]]) -> list[Resolucion]:
        return [
            self.resolver(tipo, str(f["nombre"]), str(f["fuente"]), f.get("id_fuente"))
            for f in filas
        ]

    # -- gobierno ---------------------------------------------------------
    def tabla_crosswalk(self) -> pd.DataFrame:
        columnas = [c.nombre for c in schema.ENTITY_CROSSWALK.columnas]
        if not self._registros:
            return pd.DataFrame(columns=columnas)
        return pd.DataFrame(list(self._registros.values()))[columnas]

    def cuarentena(self) -> pd.DataFrame:
        tabla = self.tabla_crosswalk()
        if tabla.empty:
            return tabla
        return tabla[tabla["needs_review"]].reset_index(drop=True)

    def aprobar(self, crosswalk_id: str) -> bool:
        fila = self._registros.get(crosswalk_id)
        if fila is None:
            return False
        tipo = str(fila["entidad_tipo"])
        entidad = self._entidades[tipo].get(str(fila["id_canonico"]))
        if entidad is None:
            return False
        self._agregar_alias(tipo, entidad, str(fila["nombre_fuente"]))
        fila["needs_review"] = False
        fila["aprobado"] = True
        fila["metodo"] = "MANUAL"
        return True

    def rechazar(self, crosswalk_id: str) -> bool:
        """Deshace un match en cuarentena y crea una entidad nueva para la fuente."""
        fila = self._registros.get(crosswalk_id)
        if fila is None:
            return False
        tipo = str(fila["entidad_tipo"])
        entidad = self._crear(tipo, str(fila["nombre_fuente"]))
        fila["id_canonico"] = entidad.id_canonico
        fila["nombre_canonico"] = entidad.nombre
        fila["needs_review"] = False
        fila["aprobado"] = True
        fila["metodo"] = "MANUAL"
        return True

    def exportar_cuarentena(self, almacen: AlmacenDW) -> int:
        pendientes = self.cuarentena()
        if pendientes.empty:
            return 0
        destino = almacen.rutas.cuarentena / "entity_crosswalk_cuarentena.csv"
        destino.parent.mkdir(parents=True, exist_ok=True)
        pendientes.to_csv(destino, index=False, encoding="utf-8")
        return len(pendientes)

    def nombre(self, tipo: str, id_canonico: str) -> str | None:
        """Nombre canonico de un ID, util para completar dimensiones."""
        entidad = self._entidades.get(tipo, {}).get(id_canonico)
        return entidad.nombre if entidad else None

    def resumen(self) -> dict[str, object]:
        tabla = self.tabla_crosswalk()
        if tabla.empty:
            return {"registros": 0, "auto": 0, "cuarentena": 0, "nuevas": 0, "por_tipo": {}}
        por_tipo = tabla.groupby(["entidad_tipo", "metodo"]).size().unstack(fill_value=0)
        return {
            "registros": len(tabla),
            "auto": int((tabla["metodo"].isin(["EXACTO", "FUZZY_AUTO"])).sum()),
            "cuarentena": int(tabla["needs_review"].sum()),
            "nuevas": int((tabla["metodo"] == "NUEVO").sum()),
            "por_tipo": por_tipo.to_dict(),
        }

    @staticmethod
    def _validar_tipo(tipo: str) -> None:
        if tipo not in PREFIJOS:
            raise ValueError(f"Tipo de entidad no soportado: {tipo!r}")
