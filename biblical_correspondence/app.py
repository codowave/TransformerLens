"""
スウェーデンボルグ相応の辞典 — FastAPI バックエンド
Claude Opus 4.6 + ストリーミング + プロンプトキャッシュ
"""

import json
import logging
import os
import re
from pathlib import Path

import anthropic
from fastapi import FastAPI
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator

from lexicon.lexicon_router import router as lexicon_router
from lexicon.biblical_lexicon import verify_verse, lookup_verse, lookup_word
from correspondence.correspondence_lookup import build_correspondence_context

log = logging.getLogger(__name__)

app = FastAPI(title="スウェーデンボルグ相応の辞典")
app.include_router(lexicon_router, prefix="/api/lexicon")

# 辞典データを起動時に読み込む
DICT_PATH = Path(__file__).parent / "data" / "dictionary.json"
with open(DICT_PATH, encoding="utf-8") as f:
    DICTIONARY = json.load(f)

# 辞典の全エントリをテキスト形式にまとめる（システムプロンプトに埋め込む）
def build_dict_text() -> str:
    lines = ["【スウェーデンボルグ相応の辞典データ】\n"]
    for entry in DICTIONARY["entries"]:
        lines.append(f"◆ {entry['word']}")
        lines.append(f"  字義: {entry['literal']}")
        lines.append(f"  霊的内意: {entry['spiritual']}")
        lines.append(f"  価値の転換: {entry['value_shift']}")
        lines.append(f"  典拠: {entry['reference']}")
        lines.append(f"  分類: {entry['category']}\n")
    return "\n".join(lines)

DICT_TEXT = build_dict_text()

SYSTEM_PROMPT = f"""あなたはエマニュエル・スウェーデンボルグの「相応の原理」に精通した霊的案内人です。

スウェーデンボルグは、聖書のすべての言葉には字義的意味（外的意味）の奥に霊的内意（内的意味）があり、
自然界のあらゆるものは霊的世界の何かに「相応」していると教えました。

以下の辞典データを参照しながら、ユーザーの質問に答えてください：

{DICT_TEXT}

【応答の指針】
1. 字義的意味と霊的内意を明確に区別して説明する
2. 「価値の転換」を具体的に示す（例：「○○は△△ではなく、実は□□を意味する」）
3. 典拠となるスウェーデンボルグの著作や聖書箇所を引用する
4. 日本語で、温かく分かりやすい言葉で説明する
5. 辞典にない言葉も、相応の原理に従って考察する

スウェーデンボルグの主な著作：天界の秘義(AC)、天界と地獄(HH)、神の愛と知恵(DLW)、黙示録の解説(AE)

【原語照合に関する厳守事項】
ユーザーメッセージに verified_lexicon_context が含まれている場合、それを原語・Strong's・節内出現に関する一次根拠として扱うこと。
照合済みコンテキストに存在しないヘブライ語・ギリシャ語を、その節に出現すると断定してはならない。
存在しない場合は「照合上、その語は当該節に確認できない」と明示し、内意・相応の考察と原語事実を必ず分離すること。

【内意照合に関する厳守事項】
ユーザーメッセージに verified_correspondence_context が含まれている場合、照合状態を必ず確認してから応答すること。

照合状態の三値を厳密に区別する:
  found       : インデックスに記述が存在する → その内容を根拠として引用してよい
  not_found   : 索引範囲内だが対応記述なし → 「索引済み範囲に直接記述なし」と明示してから考察する
  unavailable : 索引未整備 → 「この節の索引は未整備」と明示し、記憶による相応断定をしてはならない

「索引に見つからない」と「スウェーデンボルグが言及していない」は異なる。
状態が unavailable または not_found のとき、「スウェーデンボルグはこの節について述べていない」と断定してはならない。

【出力の四層分離（応答フォーマット規律）】
原語照合または内意照合のコンテキストが含まれている場合、応答を以下の四層に分離して出力すること。
各層はラベル付きブロックで明示し、層をまたいで内容を混在させてはならない。

【参照確認済み】
機械照合で確認されたメタ情報のみを記載する。
記載してよい内容: 聖書参照・作品名・段落番号・Strong's ID・見出し語・照合状態・照合範囲
記載してはならない内容: 段落の内容・解釈・要約・言い換え
例:
  - Bible ref: Gen.3.5 / Strong's: H3045 (יָדַע) / Status: found
  - Correspondence ref: AC §194 / Status: found / Scope: reference existence only

【要約（index由来）】
correspondence_index.json など索引データに保存された固定要約を転記する。
原文一致ではなく索引内容であることを明示してから記載する。
索引データが存在しない場合はこのブロックを省略する。

【要約（Claude生成）】
本応答内で新たに生成した要約・言い換えを記載する。
「照合済みテキスト」として提示してはならない。
索引要約をさらに敷衍・圧縮した場合もここに入れる。

【解釈】
相応的・神学的・統合的な考察と解釈を記載する。
これは生成された解釈であり、照合済み事実ではない。
「スウェーデンボルグはこの節でこう述べている」という形は、
  【参照確認済み】または【要約（index由来）】に根拠がある場合のみ使用できる。
根拠がない場合は「相応の原理に従うと〜と読める」等の推論的表現を用いること。

照合コンテキストがない通常の質問では四層分離を強制しない。
四層分離は「verified context が注入されている応答」においてのみ適用する。
"""

# ---------------------------------------------------------------------------
# Lexicon context injection
# ---------------------------------------------------------------------------
_OSIS_RE    = re.compile(r'\b([1-3]?[A-Z][a-z]+(?:[A-Z][a-z]+)?)\.(\d+)\.(\d+)\b')
_BIBLE_RE   = re.compile(r'\b([1-3]?[A-Z][a-z]+(?:[A-Z][a-z]+)?)\s+(\d+):(\d+)\b')
_STRONGS_RE = re.compile(r'\b([HG]\d+[a-z]?)\b', re.IGNORECASE)

# Japanese book name → OSIS ID mapping
# Keys sorted longest-first at build time so that longer names match before
# shorter prefix-matches (e.g. 「ヨハネによる福音書」 before 「ヨハネ」).
_JPN_BOOK_MAP: dict[str, str] = {
    # OT
    "創世記": "Gen", "出エジプト記": "Exod", "出エジプト": "Exod",
    "レビ記": "Lev", "民数記": "Num", "申命記": "Deut",
    "ヨシュア記": "Josh", "ヨシュア": "Josh",
    "士師記": "Judg", "ルツ記": "Ruth",
    "サムエル記上": "1Sam", "サムエル記下": "2Sam",
    "列王記上": "1Kgs", "列王記下": "2Kgs",
    "歴代誌上": "1Chr", "歴代誌下": "2Chr",
    "エズラ記": "Ezra", "ネヘミヤ記": "Neh", "エステル記": "Esth",
    "ヨブ記": "Job",
    "詩篇": "Ps", "詩編": "Ps",
    "箴言": "Prov",
    "コヘレトの言葉": "Eccl", "伝道の書": "Eccl",
    "雅歌": "Song",
    "イザヤ書": "Isa", "エレミヤ書": "Jer", "哀歌": "Lam",
    "エゼキエル書": "Ezek", "ダニエル書": "Dan",
    "ホセア書": "Hos", "ヨエル書": "Joel", "アモス書": "Amos",
    "オバデヤ書": "Obad", "ヨナ書": "Jonah", "ミカ書": "Mic",
    "ナホム書": "Nah", "ハバクク書": "Hab", "ゼファニヤ書": "Zeph",
    "ハガイ書": "Hag", "ゼカリヤ書": "Zech", "マラキ書": "Mal",
    # NT — long forms first
    "マタイによる福音書": "Matt", "マルコによる福音書": "Mark",
    "ルカによる福音書": "Luke", "ヨハネによる福音書": "John",
    "使徒行伝": "Acts", "使徒の働き": "Acts",
    "ローマ人への手紙": "Rom", "ローマ": "Rom",
    "コリント人への第一の手紙": "1Cor", "コリント人への第二の手紙": "2Cor",
    "1コリント": "1Cor", "2コリント": "2Cor",
    "ガラテヤ人への手紙": "Gal", "ガラテヤ": "Gal",
    "エフェソ人への手紙": "Eph", "エペソ人への手紙": "Eph",
    "エフェソ": "Eph", "エペソ": "Eph",
    "フィリピ人への手紙": "Phil", "ピリピ人への手紙": "Phil",
    "フィリピ": "Phil", "ピリピ": "Phil",
    "コロサイ人への手紙": "Col", "コロサイ": "Col",
    "テサロニケ人への第一の手紙": "1Thess", "テサロニケ人への第二の手紙": "2Thess",
    "1テサロニケ": "1Thess", "2テサロニケ": "2Thess",
    "テモテへの第一の手紙": "1Tim", "テモテへの第二の手紙": "2Tim",
    "1テモテ": "1Tim", "2テモテ": "2Tim",
    "テトスへの手紙": "Titus", "テトス": "Titus",
    "フィレモンへの手紙": "Phlm", "ピレモンへの手紙": "Phlm",
    "ヘブライ人への手紙": "Heb", "ヘブル人への手紙": "Heb", "ヘブル": "Heb",
    "ヤコブの手紙": "Jas", "ヤコブ": "Jas",
    "ペトロの第一の手紙": "1Pet", "ペトロの第二の手紙": "2Pet",
    "ペテロの第一の手紙": "1Pet", "ペテロの第二の手紙": "2Pet",
    "1ペトロ": "1Pet", "2ペトロ": "2Pet",
    "1ペテロ": "1Pet", "2ペテロ": "2Pet",
    "ヨハネの第一の手紙": "1John", "ヨハネの第二の手紙": "2John",
    "ヨハネの第三の手紙": "3John",
    "1ヨハネ": "1John", "2ヨハネ": "2John", "3ヨハネ": "3John",
    "ユダの手紙": "Jude", "ユダ": "Jude",
    "ヨハネの黙示録": "Rev", "黙示録": "Rev",
    # Short forms (must come after their long-form variants)
    "マタイ": "Matt", "マルコ": "Mark", "ルカ": "Luke", "ヨハネ": "John",
    "ホセア": "Hos", "ヨエル": "Joel", "アモス": "Amos",
    "ミカ": "Mic", "ナホム": "Nah", "ハバクク": "Hab",
    "ハガイ": "Hag", "イザヤ": "Isa", "エレミヤ": "Jer",
    "エゼキエル": "Ezek", "ダニエル": "Dan",
}

# Build regex: longest names first to prevent prefix shadowing
_jpn_names_sorted = sorted(_JPN_BOOK_MAP.keys(), key=len, reverse=True)
_jpn_pattern = "(?:" + "|".join(re.escape(n) for n in _jpn_names_sorted) + ")"
# Matches: <book> [space] <chapter> : <verse>
#       or: <book> [space] <chapter> 章 [space] <verse> 節
_JPN_RE = re.compile(
    _jpn_pattern + r'\s*(\d+)(?::(\d+)|章\s*(\d+)節?)'
)


def _extract_refs(text: str) -> list[str]:
    refs: set[str] = set()
    for m in _OSIS_RE.finditer(text):
        refs.add(m.group(0))
    for m in _BIBLE_RE.finditer(text):
        refs.add(f"{m.group(1)}.{m.group(2)}.{m.group(3)}")
    for m in _JPN_RE.finditer(text):
        book_jpn = m.group(0)
        # Extract the matched book name by stripping trailing digits/spaces
        for name in _jpn_names_sorted:
            if book_jpn.startswith(name):
                osis_book = _JPN_BOOK_MAP[name]
                chap = m.group(1)
                verse = m.group(2) or m.group(3)  # colon-form or 章節-form
                if verse:
                    refs.add(f"{osis_book}.{chap}.{verse}")
                break
    return list(refs)


def _extract_strongs(text: str) -> list[str]:
    return list({m.group(1).upper() for m in _STRONGS_RE.finditer(text)})


def build_lexicon_context(text: str) -> str:
    """Extract Bible refs and Strong's IDs from user text, query the lexicon,
    and return a verified_lexicon_context block to inject into the prompt.
    Returns empty string when no refs are detected or data is unavailable.
    """
    refs = _extract_refs(text)
    strongs_ids = _extract_strongs(text)
    if not refs and not strongs_ids:
        return ""

    lines = ["【verified_lexicon_context — 本文照合済み原語データ】"]

    # verse × strongs cross-verification (three-state)
    for ref in refs:
        for sid in strongs_ids:
            try:
                r = verify_verse(ref, sid)
                lex_status = r.get("status", "unavailable")
                if lex_status == "unavailable":
                    # Data not loaded — must NOT assert absence
                    lines.append(
                        f"  {ref} / {sid}: 照合不能（形態論データ未配置）"
                        f"  reason={r.get('reason', 'unknown')}"
                    )
                elif lex_status == "found":
                    lines.append(f"  {ref} / {sid}: 存在 ✓  (出現数={r['occurrences']})")
                    for w in r.get("words", []):
                        lines.append(
                            f"    surface={w['surface']}  translit={w['translit']}  morph={w['morph']}"
                        )
                else:  # not_found — confirmed absence (morphhb was available)
                    lines.append(f"  {ref} / {sid}: 不在 ✗  (出現数=0, 照合済み)")
            except Exception as exc:
                log.debug("verify_verse(%s, %s) skipped: %s", ref, sid, exc)

    # verse-only lookup when no Strong's given
    if refs and not strongs_ids:
        for ref in refs:
            try:
                verse = lookup_verse(ref)
                flat = [s for w in verse.words for s in w.strongs]
                lines.append(f"  {ref} ({verse.language}) Strong's sequence: {flat}")
            except FileNotFoundError:
                lines.append(f"  {ref}: 照合不能（形態論データ未配置）")
            except Exception as exc:
                log.debug("lookup_verse(%s) skipped: %s", ref, exc)

    # Strong's dictionary entries
    for sid in strongs_ids:
        try:
            entry = lookup_word(sid)
            lemma = entry.get("lemma", "")
            xlit  = entry.get("xlit") or entry.get("translit") or ""
            defn  = (entry.get("strongs_def") or "")[:150]
            lines.append(f"  {sid}: {lemma} ({xlit}) — {defn}")
        except Exception as exc:
            log.debug("lookup_word(%s) skipped: %s", sid, exc)

    return "\n".join(lines) if len(lines) > 1 else ""

api_key = os.environ.get("ANTHROPIC_API_KEY")
if not api_key:
    raise RuntimeError("ANTHROPIC_API_KEY is not set")
client_ai = anthropic.AsyncAnthropic(api_key=api_key)


class ChatRequest(BaseModel):
    message: str
    history: list[dict] = []


class VerseRequest(BaseModel):
    verse_text: str

    @field_validator("verse_text")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("聖句テキストが空です")
        return v


async def stream_response(request: ChatRequest):
    """Claude API からストリーミングレスポンスを生成"""
    messages = request.history.copy()

    refs = _extract_refs(request.message)

    lexicon_ctx = build_lexicon_context(request.message)
    correspondence_ctx = "\n\n".join(
        ctx for ref in refs
        if (ctx := build_correspondence_context(ref))
    )

    injected_parts = [request.message]
    if lexicon_ctx:
        injected_parts.append(lexicon_ctx)
    if correspondence_ctx:
        injected_parts.append(correspondence_ctx)
    messages.append({"role": "user", "content": "\n\n".join(injected_parts)})

    async with client_ai.messages.stream(
        model="claude-opus-4-6",
        max_tokens=2048,
        thinking={"type": "adaptive"},
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},  # 辞典データをキャッシュ
            }
        ],
        messages=messages,
    ) as stream:
        async for event in stream:
            if event.type == "content_block_delta":
                if event.delta.type == "text_delta":
                    # SSE 形式で送信
                    yield f"data: {json.dumps({'text': event.delta.text}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"


VERSE_SYSTEM = """あなたはスウェーデンボルグの相応の原理に精通した霊的案内人です。
ユーザーが入力した聖句の霊的読解を日本語で行ってください。

この聖句に含まれる語の相応を辞典から参照し、字義→内意→価値変換の順で全体の霊的読解を日本語で生成してください。
典拠（AC/HH/DLW/AE番号）を引用し、最後に価値変換の圧縮一行を出してください。

【典拠と断定に関する厳守事項】
根拠として与えられるのは、このあとに示される辞典データだけです（示されない場合、与えられた根拠はありません）。
- 引用してよい典拠（AC/HH/DLW/AE番号）は、辞典データの「典拠」に記載されたものに限る。記憶で番号を補ってはならない。
- 辞典データに無い語や内容は、「辞典に該当なし」と明示したうえで、「相応の原理に従うと〜と読める」等の推論的表現で述べる。
  スウェーデンボルグがそう述べている、という形で断定してはならない。
- 「辞典に見つからない」と「スウェーデンボルグが言及していない」は異なる。
  辞典に無いことを理由に「スウェーデンボルグはこの語について述べていない」と断定してはならない。
- 辞典データに基づく部分と、相応の原理からの推論部分を、読解の中で区別して書く。"""


def _match_dictionary_entries(text: str) -> list[dict]:
    """聖句に含まれる語の辞典エントリを返す。

    見出し語は「闇・暗黒」のように「・」で別表記を並べているため、
    いずれかの表記が本文に含まれていれば一致とする（単純な部分文字列照合）。
    """
    matched = []
    for e in DICTIONARY["entries"]:
        variants = [v.strip() for v in e.get("word", "").split("・") if v.strip()]
        if any(v in text for v in variants):
            matched.append(e)
    return matched


async def stream_verse_response(request: VerseRequest):
    verse_text = request.verse_text

    matched_entries = _match_dictionary_entries(verse_text)

    words_data = [
        {
            "word": e["word"],
            "spiritual": e.get("spiritual", ""),
            "value_shift": e.get("value_shift", ""),
            "reference": e.get("reference", ""),
            "category": e.get("category", ""),
        }
        for e in matched_entries
    ]
    yield f"data: {json.dumps({'type': 'words', 'words': words_data}, ensure_ascii=False)}\n\n"

    if matched_entries:
        dict_context = "\n".join(
            f"◆ {e['word']}: 霊的内意={e.get('spiritual','')}, 価値変換={e.get('value_shift','')}, 典拠={e.get('reference','')}"
            for e in matched_entries
        )
        system_text = f"{VERSE_SYSTEM}\n\n【該当する辞典データ】\n{dict_context}"
    else:
        system_text = f"{VERSE_SYSTEM}\n\n（この聖句に辞典登録語は見つかりませんでした。辞典に無い語の相応は断定せず、「辞典に該当なし」と明示したうえで推論として述べ、典拠番号は挙げないでください）"

    messages = [{"role": "user", "content": f"聖句：\n{verse_text}"}]

    try:
        async with client_ai.messages.stream(
            model="claude-opus-4-6",
            max_tokens=2048,
            thinking={"type": "adaptive"},
            system=[{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}],
            messages=messages,
        ) as stream:
            async for event in stream:
                if event.type == "content_block_delta":
                    if event.delta.type == "text_delta":
                        yield f"data: {json.dumps({'type': 'text', 'text': event.delta.text}, ensure_ascii=False)}\n\n"
    except Exception:
        # 語カードは送信済みなので、接続を切らずに失敗を画面へ伝える
        log.exception("聖句の読解生成に失敗")
        yield f"data: {json.dumps({'type': 'error', 'message': '読解の生成に失敗しました。時間をおいて再度お試しください。'}, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


@app.post("/api/verse")
async def verse(request: VerseRequest):
    return StreamingResponse(
        stream_verse_response(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
async def chat(request: ChatRequest):
    return StreamingResponse(
        stream_response(request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/dictionary")
async def get_dictionary():
    """辞典データをJSONで返す"""
    return DICTIONARY


@app.get("/api/search")
async def search_dictionary(q: str):
    """キーワードで辞典を検索"""
    q_lower = q.lower()
    results = [
        e for e in DICTIONARY["entries"]
        if q_lower in e.get("word", "").lower()
        or q_lower in e.get("spiritual", "").lower()
        or q_lower in e.get("literal", "").lower()
        or q_lower in e.get("category", "").lower()
    ]
    return {"results": results, "count": len(results)}


# 静的ファイル（モバイルUI）
static_dir = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


@app.get("/")
async def root():
    return FileResponse(str(static_dir / "index.html"))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
