"""Progress callbacks for embedding batches and BM25 rebuilds."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from lite_rag import store


class _Vector:
    def __init__(self, value: str) -> None:
        self.value = value

    def tolist(self) -> list[str]:
        return [self.value]


class _Model:
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def encode(self, payload, **_kwargs):
        self.batches.append(list(payload))
        return [_Vector(item) for item in payload]


class StoreProgressTests(unittest.TestCase):
    def test_embed_texts_reports_each_batch(self) -> None:
        model = _Model()
        events: list[tuple[float, str]] = []
        cfg = {"embedding": {"batch_size": 2, "normalize": True}}

        vectors = store.embed_texts(
            model,
            ["a", "b", "c"],
            cfg,
            on_progress=lambda ratio, message: events.append((ratio, message)),
        )

        self.assertEqual(model.batches, [["a", "b"], ["c"]])
        self.assertEqual(vectors, [["a"], ["b"], ["c"]])
        self.assertEqual([round(value, 4) for value, _ in events], [0.6667, 1.0])
        self.assertIn("2/3", events[0][1])

    def test_rebuild_all_bm25_reports_each_scope(self) -> None:
        events: list[tuple[float, str]] = []
        paths = {"financial_report": Path("financial.bm25"), "knowledge": Path("knowledge.bm25")}
        with (
            mock.patch.object(store, "bm25_paths", return_value=paths),
            mock.patch.object(store, "rebuild_bm25", side_effect=[1, 2]) as rebuild,
        ):
            total = store.rebuild_all_bm25(
                mock.sentinel.conn,
                {},
                on_progress=lambda ratio, message: events.append((ratio, message)),
            )

        self.assertEqual(total, 3)
        self.assertEqual(rebuild.call_count, 2)
        self.assertEqual([ratio for ratio, _ in events], [0.0, 0.5, 0.5, 1.0])


if __name__ == "__main__":
    unittest.main()
