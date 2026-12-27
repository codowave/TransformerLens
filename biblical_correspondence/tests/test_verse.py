"""
聖句モード（/api/verse）のテスト。

実際の Claude API は呼ばない。読解生成は client_ai をモックに差し替えて検証する。
"""

import json
import os
import sys
from pathlib import Path

import pytest

_BC_DIR = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def app_module():
    from fastapi.testclient import TestClient  # noqa: F401  (依存の存在確認)

    # ANTHROPIC_API_KEY がないと app.py がモジュールレベルで RuntimeError を上げるため、
    # テスト用にダミーキーを設定する（実際の API は呼ばれない）。
    os.environ["ANTHROPIC_API_KEY"] = os.environ.get("ANTHROPIC_API_KEY") or "sk-test-dummy-key-for-verse"
    if "app" in sys.modules:
        del sys.modules["app"]
    sys.path.insert(0, str(_BC_DIR))
    import app as _app
    return _app


@pytest.fixture()
def client(app_module):
    from fastapi.testclient import TestClient
    return TestClient(app_module.app)


def _parse_sse(body: str) -> list:
    events = []
    for block in body.split("\n\n"):
        if not block.startswith("data: "):
            continue
        data = block[len("data: "):]
        events.append("[DONE]" if data == "[DONE]" else json.loads(data))
    return events


class _FailingStream:
    """messages.stream() の代わりに、入った時点で失敗するコンテキストマネージャ。"""

    async def __aenter__(self):
        raise RuntimeError("upstream failure (test)")

    async def __aexit__(self, *exc):
        return False


class TestMatchDictionaryEntries:
    def test_single_word_heading_matches(self, app_module):
        words = [e["word"] for e in app_module._match_dictionary_entries("光は闇の中に輝いている")]
        assert "光" in words

    def test_compound_heading_matches_each_variant(self, app_module):
        # 見出しは「闇・暗黒」「岩・磐」「砂漠・荒野」のように別表記を「・」で並べている
        words = [e["word"] for e in app_module._match_dictionary_entries("荒野で岩から水が出た。闇が覆った。")]
        assert "砂漠・荒野" in words
        assert "岩・磐" in words
        assert "闇・暗黒" in words

    def test_no_match_returns_empty(self, app_module):
        assert app_module._match_dictionary_entries("太初に言があった。") == []

    def test_entry_is_returned_once_even_if_several_variants_match(self, app_module):
        matched = app_module._match_dictionary_entries("闇と暗黒")
        assert [e["word"] for e in matched].count("闇・暗黒") == 1


class TestVerseEndpoint:
    def test_blank_verse_text_is_rejected(self, client):
        assert client.post("/api/verse", json={"verse_text": "   "}).status_code == 422

    def test_missing_verse_text_is_rejected(self, client):
        assert client.post("/api/verse", json={}).status_code == 422

    def test_words_event_is_sent_first(self, client, app_module, monkeypatch):
        monkeypatch.setattr(app_module.client_ai.messages, "stream", lambda **kw: _FailingStream())
        resp = client.post("/api/verse", json={"verse_text": "荒野で岩から水が出た。"})
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        assert events[0]["type"] == "words"
        assert {w["word"] for w in events[0]["words"]} == {"水", "岩・磐", "砂漠・荒野"}

    def test_generation_failure_is_reported_as_error_event(self, client, app_module, monkeypatch):
        monkeypatch.setattr(app_module.client_ai.messages, "stream", lambda **kw: _FailingStream())
        resp = client.post("/api/verse", json={"verse_text": "光あれ"})
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        # 語カード → エラー通知 → 終端、の順で接続を切らずに終わる
        assert [e["type"] if isinstance(e, dict) else e for e in events] == ["words", "error", "[DONE]"]
        assert events[1]["message"]
