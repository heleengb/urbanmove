"""Lectura de la tabla `urbanmove-datamarts` (la escribe la Lambda `datamart-builder`).

Clave: `mart` (HASH) + `bucket` (RANGE). En los marts por franja horaria el `bucket` empieza por
la hora (`YYYY-MM-DDTHH#zona#tipo`), así que un rango de fechas es un rango de claves.
`bucket = "summary"` es la fila resumen de la ventana; `mart = meta` guarda la última ejecución.
"""

from typing import Any

from boto3.dynamodb.conditions import Key

from urbanmove_common.dynamo import from_dynamo

SUMMARY = "summary"
META = "meta"
BUILDER = "datamart-builder"
# Atributos internos que no se devuelven en la API.
INTERNAL = ("mart", "expires_at")


def _clean(item: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in from_dynamo(item).items() if k not in INTERNAL}


class DatamartsRepository:
    def __init__(self, table) -> None:
        self.table = table

    def rows(
        self, mart: str, date_from: str | None = None, date_to: str | None = None
    ) -> list[dict[str, Any]]:
        """Filas de un mart (sin la fila resumen), opcionalmente entre dos horas (ISO 8601)."""
        condition = Key("mart").eq(mart)
        if date_from or date_to:
            # "2026-12-03T10:15:00+00:00" -> "2026-12-03T10"; "~" ordena detrás de "#zona#tipo".
            low = (date_from or "0")[:13]
            high = (date_to or "9")[:13] + "~"
            condition &= Key("bucket").between(low, high)
        kwargs: dict[str, Any] = {"KeyConditionExpression": condition}
        items: list[dict[str, Any]] = []
        while True:
            page = self.table.query(**kwargs)
            items += page.get("Items", [])
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return [_clean(i) for i in items if i["bucket"] != SUMMARY]

    def get(self, mart: str, bucket: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"mart": mart, "bucket": bucket}).get("Item")
        return _clean(item) if item else None

    def summary(self, mart: str) -> dict[str, Any] | None:
        summary = self.get(mart, SUMMARY)
        if summary:
            summary.pop("bucket", None)
        return summary

    def last_build(self) -> dict[str, Any] | None:
        return self.get(META, BUILDER)

    def ping(self) -> None:
        self.table.load()
