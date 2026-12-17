"""TypeScript types for the web app, generated from the API's OpenAPI schema (`casewarden-openapi`).

Each schema component becomes one exported type. The generator covers what the API's Pydantic models produce:
references, objects with required and optional properties, unions (`anyOf`), literal values (`const`, `enum`),
arrays and primitives. A schema that says nothing about its value (only a title) is any value, `unknown`, and an
object with no listed properties is `Record<string, unknown>`; FastAPI's own validation-error body has both.
Anything else is refused rather than typed loosely, so a new kind of field shows up here.
"""

from __future__ import annotations

import json
import re
from typing import Any

HEADER = (
    "// Generated from openapi.json by `casewarden-openapi`; do not edit. The agent service's response models\n"
    "// (services/agent/src/casewarden/api_models.py) are the source.\n"
)
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    if "anyOf" in schema:
        return " | ".join(dict.fromkeys(_type(s) for s in schema["anyOf"]))
    if "const" in schema:
        return json.dumps(schema["const"])
    if "enum" in schema:
        return " | ".join(json.dumps(v) for v in schema["enum"])
    kind = schema.get("type")
    if kind == "null":
        return "null"
    if kind == "string":
        return "string"
    if kind in ("integer", "number"):
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "array":
        item = _type(schema["items"])
        return f"({item})[]" if " " in item else f"{item}[]"
    if kind == "object":
        return _object(schema) if "properties" in schema else "Record<string, unknown>"
    if kind is None and not set(schema) - {"title", "description"}:
        return "unknown"
    raise ValueError(f"no TypeScript type for schema {schema}")


def _object(schema: dict[str, Any]) -> str:
    required = set(schema.get("required", []))
    fields = []
    for name, prop in schema["properties"].items():
        if not _NAME.match(name):
            raise ValueError(f"property name {name!r} is not a plain identifier")
        fields.append(f"  {name}{'' if name in required else '?'}: {_type(prop)};")
    return "{\n" + "\n".join(fields) + "\n}"


def typescript(openapi: dict[str, Any]) -> str:
    """One exported type per schema component, in name order."""
    types = [
        f"export type {name} = {_type(schema)};"
        for name, schema in sorted(openapi.get("components", {}).get("schemas", {}).items())
    ]
    return HEADER + "\n" + "\n\n".join(types) + "\n"
