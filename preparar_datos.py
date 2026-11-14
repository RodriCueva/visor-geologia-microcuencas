from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent

GPKG = (
    BASE
    / "03_Resultados"
    / "ETAPA_2_CARACTERIZACION_SIMPLE"
    / "GEOLOGIA_MICROCUENCAS.gpkg"
)

def preparar_datos():
    if GPKG.exists() and GPKG.stat().st_size > 100_000_000:
        return

    print("Recuperando GeoPackage desde Git LFS...")

    subprocess.run(
        [
            "git", "lfs", "pull",
            "--include",
            "03_Resultados/ETAPA_2_CARACTERIZACION_SIMPLE/GEOLOGIA_MICROCUENCAS.gpkg"
        ],
        cwd=BASE,
        check=True
    )

    if not GPKG.exists() or GPKG.stat().st_size < 100_000_000:
        raise RuntimeError(
            "No se pudo recuperar el GeoPackage completo."
        )

if __name__ == "__main__":
    preparar_datos()
