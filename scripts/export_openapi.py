"""Exporta el contrato OpenAPI de cada microservicio a `docs/api/openapi/<servicio>.json`.

Importa la app FastAPI de cada servicio (`<servicio>.main:app`) y vuelca `app.openapi()`; no
levanta servidores ni necesita AWS. Se ejecuta en el CI con `--check`, que falla si algún
fichero versionado no coincide con el código (contrato desactualizado).

    uv run python scripts/export_openapi.py            # regenera los ficheros
    uv run python scripts/export_openapi.py --check    # solo comprueba (CI)
"""

import argparse
import importlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "api" / "openapi"


def services() -> list[str]:
    return sorted(
        p.name for p in (ROOT / "services").iterdir() if (p / p.name / "main.py").is_file()
    )


def render(service: str) -> str:
    app = importlib.import_module(f"{service}.main").app
    spec = app.openapi()
    return json.dumps(spec, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="no escribe; falla si hay cambios")
    args = parser.parse_args()

    # Importar las apps no toca AWS, pero algunos módulos leen el secreto al cargar.
    os.environ.setdefault("JWT_SECRET", "openapi-export-0123456789abcdef0123456789")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

    OUT.mkdir(parents=True, exist_ok=True)
    stale = []
    for service in services():
        content = render(service)
        path = OUT / f"{service}.json"
        # Sin distinguir CRLF/LF: en Windows git puede reescribir los saltos de línea al hacer checkout.
        current = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
        if current == content:
            print(f"  = {service}")
            continue
        stale.append(service)
        if args.check:
            print(f"  ✗ {service}: {path.relative_to(ROOT)} no coincide con el código")
        else:
            path.write_text(content, encoding="utf-8", newline="\n")
            print(f"  ✓ {service} -> {path.relative_to(ROOT)}")

    if args.check and stale:
        print("Ejecuta `uv run python scripts/export_openapi.py` y versiona el resultado.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
