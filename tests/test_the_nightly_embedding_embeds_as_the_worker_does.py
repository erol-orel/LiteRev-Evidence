"""The root crontab's `embed_corpus.py` embeds a chunk exactly as the API's worker does
(api/documents._embed_one_call): the configured embedding model (`EMBEDDING_MODEL`, through
`llm_usage.model_for`), the text as it is, cut at the same length. It wrote
text-embedding-3-small in hard and replaced the newlines, so a chunk it reached before the worker
did had another vector, and a hard threshold sits on the cosine.
"""
import importlib
import sys
from types import SimpleNamespace


def _script(monkeypatch):
    monkeypatch.setenv("DB_URL", "postgresql+psycopg://nobody@127.0.0.1:1/none")   # read, never used
    sys.modules.pop("embed_corpus", None)
    return importlib.import_module("embed_corpus")


class _Client:
    def __init__(self):
        self.calls: list[dict] = []
        self.embeddings = self

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(data=[SimpleNamespace(index=0, embedding=[0.5] * 1536)])


def test_the_script_uses_the_apis_embedding_model_and_text(monkeypatch):
    script = _script(monkeypatch)
    monkeypatch.setenv("EMBEDDING_MODEL", "embedding-model-of-the-api")
    client = _Client()
    script.generate_embedding(client, "Title\n\nAbstract on two lines.\n")
    sent = client.calls[0]
    assert sent["model"] == "embedding-model-of-the-api"
    assert sent["input"] == ["Title\n\nAbstract on two lines.\n"], "the text as the worker sends it"


def test_the_script_cuts_where_the_worker_cuts(monkeypatch):
    from api import documents
    script = _script(monkeypatch)
    long_text = "avian influenza in poultry workers " * 4000
    assert script.truncate_text(long_text) == documents._truncate_to_tokens(long_text)
    assert script.truncate_text("short\ntext") == documents._truncate_to_tokens("short\ntext")
