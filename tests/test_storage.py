"""Pruebas del almacen: Parquet tipado, vistas DuckDB y metadatos."""

import shutil
import sys
import unittest
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pyarrow.parquet as pq

from src import schema, validations
from src.init_dw import inicializar
from src.storage import AlmacenDW, ErrorEsquema, arrow_schema, tabla_arrow
from tests import fixtures


def _carpeta_temporal() -> Path:
    """Directorio de trabajo dentro del repo: el sandbox no permite usar %TEMP%."""
    base = Path.cwd() / "_dwtest"
    base.mkdir(parents=True, exist_ok=True)
    ruta = base / f"dw_{uuid4().hex[:8]}"
    ruta.mkdir()
    return ruta


class TestInicializacion(unittest.TestCase):
    def setUp(self):
        self.raiz = _carpeta_temporal()

    def tearDown(self):
        shutil.rmtree(self.raiz, ignore_errors=True)

    def test_crea_las_12_tablas_con_esquema(self):
        resultado = inicializar(self.raiz)
        self.assertEqual(len(resultado["creadas"]), 12)
        for nombre in schema.ORDEN_CARGA:
            ruta = self.raiz / "parquet" / f"{nombre}.parquet"
            self.assertTrue(ruta.exists(), f"falta {nombre}.parquet")
            esquema_archivo = pq.read_schema(ruta)
            self.assertEqual(esquema_archivo.names, list(arrow_schema(nombre).names))

    def test_vistas_y_registro(self):
        inicializar(self.raiz)
        almacen = AlmacenDW(self.raiz)
        con = almacen.conectar()
        try:
            for nombre in schema.ORDEN_CARGA:
                self.assertEqual(almacen.contar(con, nombre), 0)
            registros = con.execute("SELECT count(*) FROM dw_registro").fetchone()[0]
            self.assertEqual(registros, 12)
        finally:
            con.close()

    def test_escribir_y_leer_todo(self):
        inicializar(self.raiz)
        almacen = AlmacenDW(self.raiz)
        conteos = almacen.escribir_todo(fixtures.dataset_minimo())
        self.assertEqual(set(conteos), set(schema.ORDEN_CARGA))

        con = almacen.conectar()
        try:
            self.assertEqual(almacen.contar(con, "partidos"), 1)
            almacen.registrar_metadatos(con)
        finally:
            con.close()

        chequeos = validations.validar_almacen(almacen)
        self.assertEqual([c.nombre for c in chequeos if not c.ok], [])

        partidos = almacen.leer("partidos")
        self.assertEqual(partidos.height, 1)
        self.assertEqual(str(partidos.schema["fecha"]), "Date")
        self.assertTrue(str(partidos.schema["hora_kickoff_utc"]).startswith("Datetime"))

    def test_escritura_es_idempotente(self):
        inicializar(self.raiz)
        almacen = AlmacenDW(self.raiz)
        almacen.escribir_todo(fixtures.dataset_minimo())
        almacen.escribir_todo(fixtures.dataset_minimo())
        con = almacen.conectar()
        try:
            self.assertEqual(almacen.contar(con, "equipos"), 2)
        finally:
            con.close()


class TestContratoDeTipos(unittest.TestCase):
    def test_falta_columna_obligatoria(self):
        with self.assertRaises(ErrorEsquema):
            tabla_arrow({"partido_id": ["x"]}, "partidos")

    def test_columna_extra_se_ignora(self):
        tabla = tabla_arrow(
            {
                "estadio_id": ["STD_1"],
                "nombre": ["A"],
                "fuente_origen": ["TEST"],
                "created_at": [fixtures.AHORA],
                "_aux": [1],
            },
            "estadios",
        )
        self.assertNotIn("_aux", tabla.schema.names)

    def test_nullable_se_rellena_con_nulos(self):
        tabla = tabla_arrow(
            {
                "estadio_id": ["STD_1"],
                "nombre": ["A"],
                "fuente_origen": ["TEST"],
                "created_at": [fixtures.AHORA],
            },
            "estadios",
        )
        self.assertEqual(tabla.num_rows, 1)
        self.assertTrue(tabla.column("capacidad").null_count == 1)

    def test_tabla_vacia_con_esquema(self):
        tabla = tabla_arrow({}, "entity_crosswalk")
        self.assertEqual(tabla.num_rows, 0)
        self.assertEqual(tabla.schema.names, list(arrow_schema("entity_crosswalk").names))


if __name__ == "__main__":
    unittest.main()
