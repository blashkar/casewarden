"""The TypeScript generator for the web app's API types (casewarden/openapi_ts.py), on small schemas."""

from __future__ import annotations

import pytest

from casewarden.openapi_ts import typescript


def ts(schemas: dict) -> str:
    return typescript({"components": {"schemas": schemas}})


def test_objects_mark_optional_fields_and_follow_references():
    out = ts(
        {
            "Run": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "draft": {"$ref": "#/components/schemas/Draft"}},
                "required": ["id"],
            },
            "Draft": {"type": "object", "properties": {"version": {"type": "integer"}}, "required": ["version"]},
        }
    )
    assert "export type Draft = {\n  version: number;\n};" in out
    assert "export type Run = {\n  id: string;\n  draft?: Draft;\n};" in out
    assert out.index("export type Draft") < out.index("export type Run")  # name order


def test_literals_unions_and_nulls():
    out = ts(
        {
            "Pick": {
                "type": "object",
                "properties": {
                    "kind": {"enum": ["a", "b"]},
                    "verified": {"const": False},
                    "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                },
                "required": ["kind", "verified", "note"],
            }
        }
    )
    assert '  kind: "a" | "b";\n  verified: false;\n  note: string | null;' in out


def test_an_array_of_a_union_is_parenthesised():
    out = ts({"List": {"type": "array", "items": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}})
    assert "export type List = (string | number)[];" in out


def test_a_schema_with_no_type_is_unknown_and_an_open_object_is_a_record():
    out = ts({"Any": {"title": "Input"}, "Bag": {"type": "object"}})
    assert "export type Any = unknown;" in out and "export type Bag = Record<string, unknown>;" in out


def test_a_schema_it_cannot_type_exactly_is_refused():
    with pytest.raises(ValueError, match="no TypeScript type"):
        ts({"Odd": {"oneOf": [{"type": "string"}]}})


def test_a_property_that_is_not_a_plain_identifier_is_refused():
    with pytest.raises(ValueError, match="not a plain identifier"):
        ts({"Odd": {"type": "object", "properties": {"two words": {"type": "string"}}}})
