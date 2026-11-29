"""Data Warehouse v2.0 para modelado predictivo deportivo.

Persistencia en Parquet sobre Google Drive, consulta con DuckDB y resolucion
de entidades con rapidfuzz. Punto de entrada del piloto:

    python -m src.init_dw --raiz /content/drive/MyDrive/futbol_dw
    python -m src.etl_pilot --raiz /content/drive/MyDrive/futbol_dw
"""

__version__ = "2.0.0"
