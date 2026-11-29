"""Pruebas del crosswalk: umbrales, prefijos, cuarentena y estabilidad."""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import schema
from src.crosswalk import (
    PREFIJOS,
    UMBRAL_AUTO,
    UMBRAL_CUARENTENA,
    ResolutorEntidades,
    normalizar,
)


class TestNormalizacion(unittest.TestCase):
    def test_acentos_y_mayusculas(self):
        self.assertEqual(normalizar("Jürgen Klopp"), "jurgen klopp")
        self.assertEqual(normalizar("José Mourinho"), "jose mourinho")

    def test_puntuacion_y_ampersand(self):
        self.assertEqual(normalizar("Brighton & Hove Albion"), "brighton and hove albion")
        self.assertEqual(normalizar("St Mary's Stadium"), "st mary s stadium")


class TestResolucion(unittest.TestCase):
    def setUp(self):
        self.resolutor = ResolutorEntidades()
        self.resolutor.registrar_canonico("EQUIPO", "Manchester United", alias=["Man United"])
        self.resolutor.registrar_canonico("EQUIPO", "Manchester City", alias=["Man City"])
        self.resolutor.registrar_canonico("JUGADOR", "Roberto Firmino")

    def test_alias_exacto(self):
        resolucion = self.resolutor.resolver("EQUIPO", "Man United", "FOOTBALL_DATA")
        self.assertEqual(resolucion.metodo, "EXACTO")
        self.assertEqual(resolucion.similitud, 1.0)
        self.assertFalse(resolucion.needs_review)

    def test_fuzzy_auto_sobre_umbral(self):
        resolucion = self.resolutor.resolver("JUGADOR", "Roberto Firminho", "UNDERSTAT", "77")
        self.assertGreaterEqual(resolucion.similitud, UMBRAL_AUTO)
        self.assertEqual(resolucion.metodo, "FUZZY_AUTO")
        self.assertFalse(resolucion.needs_review)

    def test_cuarentena_entre_080_y_089(self):
        self.resolutor.registrar_canonico("ARBITRO", "G Scott", fuente="SEED", id_fuente="G Scott")
        resolucion = self.resolutor.resolver("ARBITRO", "S Scott", "FOOTBALL_DATA", "S Scott")
        self.assertGreaterEqual(resolucion.similitud, UMBRAL_CUARENTENA)
        self.assertLess(resolucion.similitud, UMBRAL_AUTO)
        self.assertTrue(resolucion.needs_review)
        self.assertFalse(resolucion.aprobado)
        self.assertEqual(resolucion.metodo, "FUZZY_CUARENTENA")

    def test_nombre_distinto_crea_entidad(self):
        atkinson = self.resolutor.resolver("ARBITRO", "M Atkinson", "FOOTBALL_DATA", "M Atkinson")
        resolucion = self.resolutor.resolver("ARBITRO", "M Dean", "FOOTBALL_DATA", "M Dean")
        self.assertEqual(resolucion.metodo, "NUEVO")
        self.assertFalse(resolucion.needs_review)
        self.assertNotEqual(resolucion.id_canonico, atkinson.id_canonico)

    def test_cuarentena_no_contamina_el_indice(self):
        self.resolutor.registrar_canonico("ARBITRO", "G Scott", fuente="SEED", id_fuente="G Scott")
        self.resolutor.resolver("ARBITRO", "S Scott", "FOOTBALL_DATA", "S Scott")
        otra_vez = self.resolutor.resolver("ARBITRO", "S Scott", "OTRA_FUENTE", "S Scott")
        self.assertNotEqual(otra_vez.metodo, "EXACTO")
        self.assertTrue(otra_vez.needs_review)

    def test_prefijos_por_tipo(self):
        for tipo, prefijo in PREFIJOS.items():
            resolucion = self.resolutor.resolver(tipo, f"Entidad {tipo.title()}", "TEST")
            self.assertRegex(resolucion.id_canonico, rf"^{prefijo}_[0-9A-F]{{8}}$")

    def test_ids_estables_entre_resolutores(self):
        otro = ResolutorEntidades()
        uno = self.resolutor.resolver("JUGADOR", "Nuevo Jugador", "UNDERSTAT", "1").id_canonico
        dos = otro.resolver("JUGADOR", "Nuevo Jugador", "UNDERSTAT", "1").id_canonico
        self.assertEqual(uno, dos)

    def test_tipo_invalido(self):
        with self.assertRaises(ValueError):
            self.resolutor.resolver("ARBITRO_ASISTENTE", "X", "TEST")

    def test_nombre_vacio(self):
        with self.assertRaises(ValueError):
            self.resolutor.resolver("EQUIPO", "   ", "TEST")


class TestTablaCrosswalk(unittest.TestCase):
    def setUp(self):
        self.resolutor = ResolutorEntidades()
        self.resolutor.registrar_canonico("EQUIPO", "Liverpool")
        self.resolutor.resolver("EQUIPO", "Liverpool FC", "FOOTBALL_DATA")
        self.tabla = self.resolutor.tabla_crosswalk()

    def test_columnas_del_esquema(self):
        esperadas = [c.nombre for c in schema.ENTITY_CROSSWALK.columnas]
        self.assertEqual(list(self.tabla.columns), esperadas)

    def test_clave_fuente_unica(self):
        claves = self.tabla[["entidad_tipo", "fuente", "id_fuente"]].duplicated()
        self.assertFalse(claves.any())

    def test_metadatos_coherentes(self):
        for fila in self.tabla.to_dict("records"):
            self.assertEqual(fila["needs_review"], not fila["aprobado"])
            if fila["needs_review"]:
                self.assertGreaterEqual(fila["similitud"], UMBRAL_CUARENTENA)
                self.assertLess(fila["similitud"], UMBRAL_AUTO)

    def test_cuarentena_exportable(self):
        self.resolutor.registrar_canonico("ARBITRO", "G Scott", fuente="SEED", id_fuente="G Scott")
        self.resolutor.resolver("ARBITRO", "S Scott", "FOOTBALL_DATA", "S Scott")
        pendientes = self.resolutor.cuarentena()
        self.assertEqual(len(pendientes), 1)
        self.assertTrue(pendientes.iloc[0]["needs_review"])

    def test_aprobar_cuarentena(self):
        self.resolutor.registrar_canonico("ARBITRO", "G Scott", fuente="SEED", id_fuente="G Scott")
        resolucion = self.resolutor.resolver("ARBITRO", "S Scott", "FOOTBALL_DATA", "S Scott")
        fila = self.resolutor.cuarentena().iloc[0]
        self.assertTrue(self.resolutor.aprobar(str(fila["crosswalk_id"])))
        aprobada = self.resolutor.resolver("ARBITRO", "S Scott", "OTRA", "S Scott")
        self.assertEqual(aprobada.metodo, "EXACTO")
        self.assertEqual(aprobada.id_canonico, resolucion.id_canonico)


if __name__ == "__main__":
    unittest.main()
