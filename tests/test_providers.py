import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "ingest"))
import providers  # noqa: E402
import retrieval  # noqa: E402

BANK = [{"id": "a", "shape": "record", "question": "apple", "sql": "s"},
        {"id": "b", "shape": "wins", "question": "banana", "sql": "s"},
        {"id": "c", "shape": "wins", "question": "cherry", "sql": "s"}]
VECTORS = {"apple": [1.0, 0.0], "banana": [0.0, 1.0], "cherry": [0.1, 1.0], "q-apple": [0.9, 0.1]}


class ProviderTest(unittest.TestCase):
    def test_gemini_is_the_default_and_llm_provider_picks_another(self):
        with patch.dict(os.environ, {"LLM_PROVIDER": ""}):
            self.assertEqual(providers.get().name, "gemini")
        with patch.dict(os.environ, {"LLM_PROVIDER": "ollama"}):
            self.assertEqual(providers.get().name, "ollama")
            self.assertTrue(providers.get().local)
        with patch.dict(os.environ, {"LLM_PROVIDER": "openai"}):
            with self.assertRaises(ValueError):
                providers.get()

    def test_one_gemini_model_by_its_id(self):
        pinned = providers.get("gemini:gemini-3.1-flash-lite")
        self.assertEqual((pinned.name, pinned.model["model"]), ("gemini-3.1-flash-lite", "gemini-3.1-flash-lite"))
        self.assertEqual(pinned.needs, ("GEMINI_API_KEY",))
        with self.assertRaises(ValueError):
            providers.get("mistral")

    def test_what_each_needs(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "x"}):
            self.assertEqual(providers.get("gemini").missing(), ["GEMINI_API_KEY"])
            self.assertEqual(providers.get("anthropic").missing(), [])
        self.assertTrue(providers.get("anthropic").paid)
        self.assertFalse(providers.get("gemini").paid)

    def test_embedding_follows_ollama_unless_set(self):
        with patch.dict(os.environ, {"RETRIEVAL_EMBED": "", "OLLAMA_BASE_URL": "http://x"}):
            self.assertEqual(providers.embedding(), "ollama")
        with patch.dict(os.environ, {"RETRIEVAL_EMBED": "", "OLLAMA_BASE_URL": ""}):
            self.assertEqual(providers.embedding(), "gemini")
        with patch.dict(os.environ, {"RETRIEVAL_EMBED": "gemini", "OLLAMA_BASE_URL": "http://x"}):
            self.assertEqual(providers.embedding(), "gemini")


class MemoryRetrieverTest(unittest.TestCase):
    def test_retrieves_above_the_threshold_and_caches_the_bank(self):
        calls = []

        def embed(texts):
            calls.append(list(texts))
            return [VECTORS[t] for t in texts]
        with tempfile.TemporaryDirectory() as folder:
            r = retrieval.MemoryRetriever(embed, "fake", 0.5, examples=BANK, cache=folder)
            found = r.retrieve("q-apple")
            self.assertEqual([e["id"] for e in found["examples"]], ["a"])
            self.assertEqual((found["threshold"], found["candidates"]), (0.5, 1))
            self.assertEqual(len(r.retrieve("q-apple", threshold=0.0)["examples"]), 3)
            again = retrieval.MemoryRetriever(embed, "fake", 0.5, examples=BANK, cache=folder)
            self.assertEqual(again.vectors, r.vectors)
        self.assertEqual(sum(len(c) for c in calls if "apple" in c), 3)  # the bank was embedded once


if __name__ == "__main__":
    unittest.main()
