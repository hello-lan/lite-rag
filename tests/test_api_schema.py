"""schema → pydantic 快照：请求/命中模型的字段与校验必须跟着 schema.yaml 走。"""

from __future__ import annotations

import typing
import unittest

import pydantic

from app import schemas


def field_names(model: type[pydantic.BaseModel]) -> set[str]:
    return set(model.model_fields)


def literal_values(annotation: object) -> set[str]:
    values: set[str] = set()
    for arg in typing.get_args(annotation):
        values.update(str(item) for item in typing.get_args(arg) or (arg,))
    values.discard("<class 'NoneType'>")
    return values


class QueryModelTests(unittest.TestCase):
    def test_scope_models_cover_schema(self) -> None:
        self.assertEqual(
            set(schemas.SCOPE_MODELS), {"financial_report", "investor_materials", "knowledge"}
        )

    def test_filing_request_fields(self) -> None:
        model = schemas.FilingQueryRequest
        self.assertEqual(
            field_names(model),
            {
                "question",
                "mode",
                "top_k",
                "hit_fields",
                "output",
                "doc_type",
                "stock_name",
                "stock_code",
                "period",
                "section",
                "entity",
            },
        )
        self.assertEqual(
            literal_values(model.model_fields["section"].annotation),
            {"profile", "mda", "material", "governance", "financials", "notes", "other"},
        )

    def test_knowledge_request_has_figure_and_occasion(self) -> None:
        model = schemas.KnowledgeQueryRequest
        names = field_names(model)
        self.assertTrue({"year", "figure", "occasion", "doc_type"} <= names)
        self.assertNotIn("stock_name", names)
        self.assertEqual(
            literal_values(model.model_fields["figure"].annotation),
            {"唐朝", "buffett", "munger"},
        )

    def test_investor_request_does_not_accept_filing_filters(self) -> None:
        with self.assertRaises(pydantic.ValidationError):
            schemas.InvestorMaterialsQueryRequest(question="问", period="2024")

    def test_pattern_and_range_are_enforced(self) -> None:
        with self.assertRaises(pydantic.ValidationError):
            schemas.FilingQueryRequest(question="问", stock_code="60051")
        with self.assertRaises(pydantic.ValidationError):
            schemas.InvestorMaterialsQueryRequest(question="问", year=1800)
        ok = schemas.InvestorMaterialsQueryRequest(question="问", year=2024)
        self.assertEqual(ok.year, 2024)

    def test_hit_model_fields_match_schema(self) -> None:
        model = schemas.KnowledgeHit
        names = field_names(model)
        for expected in ("rank", "id", "chunk_text", "score", "scope", "doc_type", "title"):
            self.assertIn(expected, names)
        for expected in ("year", "figure", "occasion", "published_on"):
            self.assertIn(expected, names)
        self.assertEqual(schemas.KNOWLEDGE_HIT_KEYS, tuple(model.model_fields))

    def test_hit_fields_validator_rejects_unknown(self) -> None:
        with self.assertRaises(pydantic.ValidationError):
            schemas.FilingQueryRequest(question="问", hit_fields=["nope"])
        ok = schemas.FilingQueryRequest(question="问", hit_fields=["chunk_text", "chunk_text"])
        self.assertEqual(ok.hit_fields, ["chunk_text"])


if __name__ == "__main__":
    unittest.main()
