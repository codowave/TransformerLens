"""
聖句モード（/api/verse）のテスト。

実際の Claude API は呼ばない。読解生成は client_ai をモックに差し替えて検証する。
"""

import inspect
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


class _RecordingStream:
    """messages.stream() の呼び出し引数を記録し、イベントを返さずに終わる。"""

    def __init__(self, sink: list, kwargs: dict):
        sink.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def _record_stream_calls(app_module, monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(
        app_module.client_ai.messages, "stream", lambda **kw: _RecordingStream(calls, kw)
    )
    return calls


class TestSdkCompatibility:
    """requirements.txt で固定した anthropic が、呼び出し引数を受け付けることを固定する。

    anthropic==0.40.0 では messages.stream() に thinking 引数が無く、
    リクエストの時点で TypeError になっていた。
    """

    @staticmethod
    def _assert_accepted_by_sdk(kwargs: dict):
        from anthropic.resources.messages import AsyncMessages

        # 実際の SDK のシグネチャに束縛できれば、未知のキーワード引数は無い
        inspect.signature(AsyncMessages.stream).bind(None, **kwargs)

    def test_verse_stream_arguments_match_sdk(self, client, app_module, monkeypatch):
        calls = _record_stream_calls(app_module, monkeypatch)
        client.post("/api/verse", json={"verse_text": "光あれ"})
        assert len(calls) == 1
        self._assert_accepted_by_sdk(calls[0])
        assert calls[0]["thinking"] == {"type": "adaptive"}

    def test_chat_stream_arguments_match_sdk(self, client, app_module, monkeypatch):
        calls = _record_stream_calls(app_module, monkeypatch)
        client.post("/api/chat", json={"message": "水の内意は", "history": []})
        assert len(calls) == 1
        self._assert_accepted_by_sdk(calls[0])
        assert calls[0]["thinking"] == {"type": "adaptive"}


class TestVersePromptGuardrails:
    """聖句用プロンプトが、辞典に無いものを断定しない決まりを持つことを固定する。"""

    def _system_text(self, client, app_module, monkeypatch, verse_text: str) -> str:
        calls = _record_stream_calls(app_module, monkeypatch)
        client.post("/api/verse", json={"verse_text": verse_text})
        return calls[0]["system"][0]["text"]

    def test_base_prompt_keeps_required_instructions(self, app_module):
        # 指定された読解の順序・典拠の引用・圧縮一行の指示は維持する
        assert "字義→内意→価値変換" in app_module.VERSE_SYSTEM
        assert "AC/HH/DLW/AE" in app_module.VERSE_SYSTEM
        assert "圧縮一行" in app_module.VERSE_SYSTEM

    def test_base_prompt_forbids_asserting_what_dictionary_lacks(self, app_module):
        text = app_module.VERSE_SYSTEM
        assert "記憶で番号を補ってはならない" in text
        assert "辞典に該当なし" in text
        # 「辞典に無い」と「言及していない」を区別する（対話側と同じ原則）
        assert "「辞典に見つからない」と「スウェーデンボルグが言及していない」は異なる" in text

    def test_matched_words_are_given_as_the_only_source_of_citations(self, client, app_module, monkeypatch):
        system = self._system_text(client, app_module, monkeypatch, "水")
        assert "【該当する辞典データ】" in system
        assert "典拠=AC 680" in system

    def test_no_match_prompt_forbids_citation_numbers(self, client, app_module, monkeypatch):
        system = self._system_text(client, app_module, monkeypatch, "太初に言があった。")
        assert "【該当する辞典データ】" not in system
        assert "典拠番号は挙げないでください" in system
