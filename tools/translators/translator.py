#!/usr/bin/env python3
"""
Translate zh-tw posts → en / jp / ko via the Claude API.

How a post is translated (see md_segments.py for the parsing half):

1. The body is split into source lines. Block structure (headings, list
   markers, quotes, blank lines, code fences, raw HTML, images, link URLs,
   kramdown `{:...}` attributes) stays on the script side and is written back
   byte-for-byte; only the inner text of each block is sent to the model.
2. One "brief" call reads the whole article and returns a summary, a style
   note (person / tense / tone) and a glossary of names and recurring terms.
3. Segments are sent in document-order batches as JSON. Every request carries
   the brief plus the article itself (or a window around the batch for very
   long posts), so each sentence is translated with its real context and
   consistent terminology — not as an isolated fragment.
4. Every returned segment is validated (link placeholders, inline code, URLs,
   HTML tags, table pipes, leftover Chinese…). Failures are retried one by one
   with the problem spelled out; a segment that still can't be translated
   safely is left in the source language and reported.

Skip rule: a post is translated when it is new (no destination file) or its
zh-tw text changed since the last translation (content_hash in the cache:
body + title + description; tags are left out because bin/unify-tags rewrites
them). Everything else is skipped with zero API calls. Re-translating a
changed post only sends its new or edited segments. Use --force (optionally
with slugs) to re-translate regardless.

Per-post cache at tools/translators/cache/{target}/{sub}/{filename}.json:
    {"version": 2, "source_hash": "...", "brief": {...},
     "translations": {"<source segment>": "<translated>"}}

Unchanged segments reuse prior output; only new / changed ones call Claude.

Usage:
    pip install -r tools/translators/requirements.txt
    CLAUDE_API_KEY=sk-ant-...        (repo-root .env or env var; ANTHROPIC_API_KEY also works)
    TRANSLATOR_MODEL=claude-opus-5-5 (optional override)
    TRANSLATOR_EFFORT=medium         (optional: low / medium / high / xhigh / max)
    python3 tools/translators/translator.py en
    python3 tools/translators/translator.py jp
    python3 tools/translators/translator.py en --force 0dfba5fca724 2cbc121a1b7c
    python3 tools/translators/translator.py en --force --no-cache 0dfba5fca724
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import threading
import time

import frontmatter
import anthropic

import md_segments as mds
from _env import load_dotenv

load_dotenv()  # local: pull CLAUDE_API_KEY etc. from repo-root .env (no-op in CI)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC_LANG = "zh-tw"
SUBDIRS = ["zmediumtomarkdown", "ai"]
# Sonnet 5.5 at low effort: blind A/B (2026-12) scored it ~8.0/10 vs Opus 5.5 ~8.6
# at ~40% of the cost; Haiku 5.5 hallucinated place names.
MODEL = os.getenv("TRANSLATOR_MODEL") or "claude-sonnet-5-5"
EFFORT = os.getenv("TRANSLATOR_EFFORT") or "low"
MAX_TOKENS = 16000
# On a safety-classifier decline, the API re-runs the request on a fallback
# model it picks per refusal category (server-side, same call).
FALLBACK_BETA = "server-side-fallback-2026-07-01"
CACHE_ROOT = os.path.join(ROOT, "tools", "translators", "cache")
OUT_ROOT = None              # --out-dir: write posts + cache here (trial runs), skip seo sync

# USD per million tokens: (input, output). Cache writes bill 1.25x input,
# cache reads 0.1x input. Used only for the cost line printed at the end.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
USAGE = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "requests": 0}
USAGE_LOCK = threading.Lock()
SEO_LOCK = threading.Lock()


class Pending(BaseException):
    """Batch mode: a request this step needs has no result yet. BaseException so
    the per-segment `except Exception` handlers don't swallow it."""


class BatchStore:
    """--batch mode. Every request is keyed by a hash of its exact parameters;
    a round runs the normal pipeline, and any request without a stored result
    is queued instead of sent. The queue goes out as one Message Batch, results
    land in results.jsonl, and the next round replays the pipeline with them."""

    def __init__(self, root):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.results_path = os.path.join(root, "results.jsonl")
        self.state_path = os.path.join(root, "state.json")
        self.results = {}
        self.pending = {}
        self.lock = threading.Lock()
        if os.path.exists(self.results_path):
            with open(self.results_path, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        row = json.loads(line)
                        self.results[row["key"]] = row

    def get(self, key, params):
        with self.lock:
            row = self.results.get(key)
            if row is None:
                self.pending[key] = params
            return row

    def add_results(self, rows):
        with self.lock, open(self.results_path, "a", encoding="utf-8") as f:
            for row in rows:
                self.results[row["key"]] = row
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def load_state(self):
        if os.path.exists(self.state_path):
            with open(self.state_path, encoding="utf-8") as f:
                return json.load(f)
        return {"in_flight": [], "errors": {}}

    def save_state(self, state):
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)


BATCH = None                 # BatchStore when --batch is on


def record_usage(u):
    with USAGE_LOCK:
        USAGE["requests"] += 1
        USAGE["input"] += u.input_tokens or 0
        USAGE["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        USAGE["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        USAGE["output"] += u.output_tokens or 0


def usage_report():
    line = (f"usage [{MODEL}, effort={EFFORT}]: requests {USAGE['requests']}, input {USAGE['input']:,}, "
            f"cache write {USAGE['cache_write']:,}, cache read {USAGE['cache_read']:,}, output {USAGE['output']:,}")
    price = PRICES.get(MODEL)
    if price:
        pin, pout = price
        if BATCH is not None:   # Message Batches bill at 50%
            pin, pout = pin / 2, pout / 2
        cost = (USAGE["input"] * pin + USAGE["cache_write"] * pin * 1.25
                + USAGE["cache_read"] * pin * 0.1 + USAGE["output"] * pout) / 1e6
        line += f" ≈ ${cost:.2f}"
    return line
DEBUG = bool(os.getenv("TRANSLATOR_DEBUG"))   # log every validation retry
CACHE_VERSION = 2            # bump to invalidate every cached translation

BATCH_MAX_SEGMENTS = 30      # segments per request
BATCH_MAX_CHARS = 3500       # source chars per request
BATCH_WORKERS = 4            # concurrent requests per post
FULL_CONTEXT_CHARS = 30000   # posts up to this size ride along in full …
WINDOW_BEFORE = 5000         # … longer ones get a window around the batch
WINDOW_AFTER = 2500
SEGMENT_RETRIES = 2          # individual retries after a failed validation

SOURCE_NEGATION = re.compile(r"不是|並非|而非|而是|並不|不算|非")
KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30fa\u30fc-\u30ff]")   # leftover Japanese kana in Korean output

# --- Per-target language profile -----------------------------------------------

PROFILES = {
    "en": {
        "extra_tags": ["english", "ai-translation"],
        "category_pre":  {"Z 度旅行遊記": "Travel Journals"},
        "category_post": {
            "travel journals": "Travel Journals",
            "ZRealm Life":     "ZRealm Life.",
            "ZRealm Development": "ZRealm Dev.",
            "ZRealm Dev":      "ZRealm Dev.",
            "Robotic Process Automation": "ZRealm Robotic Process Automation",
        },
        "lang_label_zh": "英文",
        "lang_label_translate": "英文",
        "lang_role": "英語",
        "forbid_han": True,
        "forbid_chars": None,
        "examples": [
            ("10:30 抵達 [東京車站](:1:) 、買好車票", "10:30 Arrived at [Tokyo Station](:1:) and Bought Tickets"),
            ("_這家店 **非常推薦** ，詳情請參考 [官方網站](:1:) 。_", "_I **highly recommend** this place; see the [official website](:1:) for details._"),
            ("![[**入口處**](:1:)](:2:)", "![[**Entrance**](:1:)](:2:)"),
            ("呼叫 ⟦c1⟧ 後會回傳 ⟦c2⟧ 物件", "Calling ⟦c1⟧ returns a ⟦c2⟧ object"),
        ],
        "style_rules": (
            "使用自然、道地的英文，像英文母語的部落客親自寫的，不要逐字直譯；"
            "中文沒有時態，請依文意與上下文決定英文時態並保持前後一致"
            "（回憶過去的事用過去式）；標題用 Title Case。"
            "保留作者本人的口吻：原文口語就口語、直白就直白、粗話就用對等的粗話，"
            "不要潤飾得比原文更正式、更華麗或更正面，不要加原文沒有的形容詞與總結句；"
            "用簡單常見的字、長句拆成短句；原文沒有破折號就不要用 em dash（—）；"
            "避免 journey、landscape、flourishing、vibrant、delve、rewarding、"
            "embrace、explore、testament 這類空泛的行銷腔用字。"
        ),
    },
    "jp": {
        "extra_tags": ["japanese", "ai-translation"],
        "category_pre":  {"Z 度旅行遊記": "Z度旅行記"},
        "category_post": {},
        "lang_label_zh": "日文",
        "lang_label_translate": "日文",
        "lang_role": "日語",
        "forbid_han": False,
        "forbid_chars": mds.NON_JAPANESE,
        "self_correction": re.compile(r"ではなく|ではありません[、,]|いや、|というか"),
        "examples": [
            ("10:30 抵達 [東京車站](:1:) 、買好車票", "10:30 [東京駅](:1:)に到着、切符を購入"),
            ("_這家店 **非常推薦** ，詳情請參考 [官方網站](:1:) 。_", "_このお店は **とてもおすすめ** です。詳しくは[公式サイト](:1:)をご覧ください。_"),
            ("![[**入口處**](:1:)](:2:)", "![[**入口**](:1:)](:2:)"),
            ("呼叫 ⟦c1⟧ 後會回傳 ⟦c2⟧ 物件", "⟦c1⟧ を呼び出すと ⟦c2⟧ オブジェクトが返ります"),
        ],
        "style_rules": (
            "使用自然的日文，像日本部落客親自寫的，不要逐字直譯；"
            "全文統一使用「です・ます」體（標題用體言止め或常體即可）；標點用日文全形（、。！？（）「」），數字與英文保持半形；"
            "不可殘留中文詞彙或簡繁體漢字寫法，一律改成日文的說法與日文漢字"
            "（例：自駕→レンタカー／ドライブ、浮潛→シュノーケリング）；"
            "日本的地名、店名、設施名使用日文的正式寫法；天數用日文慣用寫法（例：9 天 8 夜→8泊9日）。"
        ),
    },
    "ko": {
        "extra_tags": ["korean", "ai-translation"],
        "category_pre":  {"Z 度旅行遊記": "Z도 여행기"},
        "category_post": {},
        "lang_label_zh": "韓文",
        "lang_label_translate": "韓文",
        "lang_role": "韓語",
        "forbid_han": True,
        "forbid_chars": KANA,
        "self_correction": re.compile(r"이 아니라|아니, |아니 그게"),
        "examples": [
            ("10:30 抵達 [東京車站](:1:) 、買好車票", "10:30 [도쿄역](:1:) 도착, 승차권 구매"),
            ("_這家店 **非常推薦** ，詳情請參考 [官方網站](:1:) 。_", "_이 가게는 **정말 추천해요**. 자세한 내용은 [공식 웹사이트](:1:)를 참고하세요._"),
            ("![[**入口處**](:1:)](:2:)", "![[**입구**](:1:)](:2:)"),
            ("呼叫 ⟦c1⟧ 後會回傳 ⟦c2⟧ 物件", "⟦c1⟧을 호출하면 ⟦c2⟧ 객체가 반환돼요"),
        ],
        "style_rules": (
            "使用自然的韓文，像韓國部落客親自寫的，不要逐字直譯；"
            "內文統一使用部落格常見的「해요체」（~했어요、~예요），標題用名詞結尾或簡短的句子；"
            "不可殘留中文漢字或日文假名，日本的地名、車站、店名、設施名依韓國慣用的外來語標記寫成韓文"
            "（例：名古屋→나고야、伊勢神宮→이세 신궁、近鐵→긴테쓰），"
            "國際品牌、產品、技術名詞若韓國習慣直接用英文（iPhone、Swift、GitHub）就保留英文；"
            "保留作者口吻，不要比原文更正式或更華麗。"
        ),
    },
}


# --- Prompts -------------------------------------------------------------------

def prompt_brief(target_label):
    return (
        "你是一位科技(iOS/RPA/AI)與旅遊專家，也是資深的繁體中文→"
        f"{target_label}譯者。以下是我的文章全文，請仔細閱讀後產生一份「翻譯簡報」，"
        "之後分批翻譯這篇文章時每一批都會附上它，用來確保整篇譯文的理解、語氣與用詞一致。"
        "請用 JSON 回應，不需要 codeblock，格式："
        '{"summary":"","style":"","glossary":[{"source":"","target":""}]}。'
        "summary：文章重點總結，300 字以內，不要冗詞贅字。"
        f"style：給譯者的{target_label}風格指引，100 字以內，說明敘事人稱、時態"
        "（哪些部分是回憶過去、哪些是現在的狀況）、語氣（例如感性回憶、輕鬆遊記、技術教學）。"
        f"glossary：文章中的專有名詞（地名、店名、景點、產品、公司、技術名詞）以及反覆出現的"
        f"關鍵詞或容易翻錯、容易前後不一致的說法，source 為原文、target 為{target_label}慣用譯名；"
        f"有官方{target_label}名稱請用官方名稱；原文本來就是{target_label}或英文的不用列；最多 80 條。"
    )


def prompt_translate(profile):
    label = profile["lang_label_translate"]
    return (
        f"你是一位科技(iOS/RPA/AI)與旅遊專家，也是資深的繁體中文→{label}譯者。"
        f"我會提供文章的翻譯簡報與原文脈絡，然後給你其中一批依原文順序排列的片段，請把每個片段翻譯成{label}。"
        "\n\n輸入是 JSON：{\"segments\":[{\"id\":1,\"type\":\"paragraph\",\"text\":\"...\"}]}。"
        "請只回應 JSON，不需要 codeblock：{\"translations\":{\"1\":\"...\",\"2\":\"...\"}}，"
        "每個 id 都要有對應的譯文，不可合併、拆分、增減或調換片段。"
        "\n\n翻譯原則："
        "\n1. 先讀懂原文脈絡再翻譯，譯文要忠實於原意（特別注意肯定/否定、數量、比較、反諷），不可增刪內容、不可加入解釋或評論。每個片段只能回傳一個最終譯文：不可出現自我修正（例如「…ではなく…」「不對，應該是…」）、翻譯備註、括號說明或多個候選譯法。"
        f"\n2. {profile['style_rules']}"
        "\n3. 專有名詞與關鍵詞一律依照翻譯簡報的詞彙表，同一個詞在全文的譯法必須一致；日本的商品、品牌、餐點要譯成它真正的身分（例：哈密瓜冰結＝麒麟「冰結」哈密瓜口味調酒，不是冰沙）。"
        "\n4. 片段的區塊符號（#、-、>、縮排）已經移除，請不要自行加上；也不要用 ``` 包裝譯文。"
        "\n5. 連結文字、圖片說明、粗體與斜體裡的文字同樣要翻譯，不可以把原文留著或搬到句尾。"
        "片段內的行內 Markdown（**粗體**、_斜體_、[連結文字](:1:)、![圖片說明](:2:)、反斜線跳脫、HTML 標籤）"
        "必須原樣保留在對應的文字上，只翻譯其中的自然語言。"
        "\n6. 佔位符：`](:N:)` 代表連結網址；`⟦cN⟧` 代表一段行內程式碼或 HTML entity，"
        "它的實際內容列在該片段的 code 欄位（只供你理解語意，不要寫進譯文）。"
        "每個佔位符都必須原樣保留、恰好出現一次，放在譯文中語意對應的位置；"
        "不可以用反引號包住佔位符，也不可以自行新增行內程式碼。URL、檔案路徑、`{:...}` 一律不可更動。"
        "\n7. 片段中有換行時，譯文請保留相同數量的換行。"
        "\n8. type 說明：heading 是標題（簡短、不加句號）；list 是清單項目；quote 是引言；"
        "table 是表格的一列（保留所有 | 分隔符，只翻譯儲存格文字）；"
        "html 是含 HTML 的一行（只翻譯標籤之外的文字）；"
        "code 是程式碼區塊中的一行，只能翻譯註解裡的自然語言，程式碼本身、字串字面值、縮排與符號都必須原樣保留，"
        "如果該行的中文不在註解中就原樣回傳。"
        "\n\n範例（注意 [ ]、](:N:)、⟦cN⟧、**、_ 都留在對應的譯文上，不可改成【】或直接拿掉）："
        + "".join(f"\n原文：{a}\n譯文：{b}" for a, b in profile["examples"])
    )


def prompt_seo(profile):
    target_label = profile["lang_label_zh"]
    return (
        f"你是一位科技(iOS/RPA/AI)與旅遊部落客本人。我會提供文章的原始標題、描述、重點總結與開頭內容，"
        f"請幫我寫「{target_label}」版的標題跟描述。它們會直接顯示在文章頁面最上方，讀者第一眼就會看到，"
        f"所以必須像作者本人寫的，不能像 AI 或行銷文案。"
        f"\n\n先判斷文章類型："
        f"\n(A) 個人散文、心得、回憶、感想、遊記這類敘述文：標題直接忠實翻譯原始標題，保留原本的語氣與簡短；"
        f"只有在原標題完全看不出主題時，才在後面用「｜」補一小段平實的說明。"
        f"描述用作者第一人稱、平實地說這篇在講什麼（可直接以原始描述為基礎），一到兩句即可，不需要湊字數，不要把文章內容逐項列出來。"
        f"\n(B) 技術教學、工具介紹、問題解法這類資訊文：標題 40 到 60 個字以內，主關鍵詞靠前，可用半形「：｜—」分段；"
        f"描述 140 到 156 個字以內，一句話講清楚受眾 + 痛點 + 解法 + 成果。"
        f"\n\n共同規則："
        f"\n- 描述一律不可超過 160 個字元。"
        f"\n- 必須忠實反映文章實際的主題、立場與情緒（感嘆就是感嘆、失落就是失落），不可以寫出文章沒有的內容、結論或承諾，不可以把負面或感傷的文章寫成正面勵志。"
        f"\n- 不要用對讀者喊話的祈使句開頭（Explore / Discover / Learn / Dive into / Unlock、〜を紹介します、〜する方へ 這類），"
        f"不要用 journey、landscape、evolving、embrace、insights、comprehensive、heartfelt 這類空泛的行銷腔用字，不要「本文 / This article」。"
        f"\n- 標題不要寫年份。品牌名與專有名詞用通用寫法並保留大小寫，並依照我提供的詞彙表。"
        f"\n- 必須是純正的{target_label}，不可夾雜中文詞彙或中文漢字寫法。{profile['style_rules']}"
        f'\n\n請使用 {{"title":"","description":""}} 的 JSON 格式回應，不需要 codeblock。'
    )


def prompt_taxonomy(target_role):
    return (
        f"你是一位科技(iOS/RPA/AI)旅遊與{target_role}專家。"
        f"幫我把文章 tags, categories 翻譯成符合場景的{target_role}文。"
        f'請使用 {{"tags":[],"categories":[]}} 的 JSON 格式回應，不需要 codeblock，'
        f"陣列的數量與順序必須與輸入完全相同，不可以有空字串。"
        f"如果原本就是{target_role}文或英文請務必保持原本的大小寫及符號。"
    )


# --- Cache ---------------------------------------------------------------------

def compute_source_hash(post):
    payload = json.dumps(
        [
            post.content,
            post.get("title", "") or "",
            post.get("description", "") or "",
            sorted(post.get("tags") or []),
            sorted(post.get("categories") or []),
        ],
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_content_hash(post):
    """What decides whether a translated post is stale: the text a reader sees.
    Tags/categories are excluded — bin/unify-tags normalizes them in place after
    every sync, which must not make every post look changed."""
    payload = json.dumps(
        [post.content, post.get("title", "") or "", post.get("description", "") or ""],
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_path(target, sub, filename):
    root = os.path.join(OUT_ROOT, "cache") if OUT_ROOT else CACHE_ROOT
    return os.path.join(root, target, sub, filename + ".json")


def load_cache(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            # v1 entries were whole re-rendered blocks translated without
            # context — never reuse them.
            if data.get("version") == CACHE_VERSION:
                return data
        except Exception:
            pass
    return {}


def save_cache(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)


# --- Claude helpers ----------------------------------------------------------------

def _parse_json_object(text):
    """The prompts ask for bare JSON; tolerate a ```json fence or stray prose."""
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def chat_json(client, messages, temperature=None, nonce=0):
    """One Claude request that must return a JSON object.

    `messages` keeps the chat-style shape the rest of this file builds:
    every "system" entry becomes a top-level system block (the last one gets
    a cache breakpoint, so the prompt + article context is cached across the
    batches of a post) and the remaining entries are sent, in order, as the
    text blocks of a single user turn. `temperature` is accepted for call-site
    compatibility only — current Claude models reject sampling parameters.
    """
    system = [{"type": "text", "text": m["content"]} for m in messages if m["role"] == "system"]
    # Realtime: cache the prompt + article context across a post's batches.
    # Message Batches hit the cache only rarely (measured ~7%), so there the
    # 1.25x cache-write premium costs more than it saves — send it uncached.
    if system and BATCH is None:
        system[-1]["cache_control"] = {"type": "ephemeral"}
    user = [{"type": "text", "text": m["content"]} for m in messages if m["role"] != "system"]

    params = {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user}],
        "output_config": {"effort": EFFORT},
    }
    last = None
    for attempt in range(3):
        if BATCH is not None:
            # `nonce` / `attempt` make a deliberate re-ask a distinct request;
            # otherwise identical params would just replay the same answer.
            key = hashlib.sha256(
                json.dumps([params, nonce, attempt], ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:32]
            row = BATCH.get(key, params)
            if row is None:
                raise Pending(key)
            if row.get("error"):
                raise RuntimeError(f"batch request failed: {row['error']}")
            stop_reason, text = row["stop_reason"], row["text"]
            stop_category = row.get("stop_category")
        else:
            # Batches can't take `fallbacks`; the realtime path keeps them.
            resp = client.beta.messages.create(
                **params, betas=[FALLBACK_BETA], fallbacks="default",
            )
            record_usage(resp.usage)
            stop_reason = resp.stop_reason
            stop_category = getattr(resp.stop_details, "category", None) if resp.stop_details else None
            text = "".join(b.text for b in resp.content if b.type == "text")
        if stop_reason == "refusal":
            raise RuntimeError(f"model declined the request (refusal: {stop_category})")
        if stop_reason == "max_tokens":
            last = RuntimeError("response hit max_tokens")
            continue
        try:
            data = _parse_json_object(text)
            if isinstance(data, dict):
                return data
        except Exception as e:  # malformed JSON → ask again
            last = e
    raise RuntimeError(f"model did not return valid JSON: {last}")


def gather(*steps):
    """Run independent steps; in batch mode, let every one of them queue its
    requests before reporting Pending, so one round covers them all."""
    out, pending = [], None
    for step in steps:
        try:
            out.append(step())
        except Pending as p:
            out.append(None)
            pending = p
    if pending is not None:
        raise pending
    return out


def make_brief(client, post, profile):
    data = chat_json(
        client,
        [
            {"role": "system", "content": prompt_brief(profile["lang_label_translate"])},
            {
                "role": "user",
                "content": f"標題：{post.get('title', '')}\n\n文章內容:\n"
                + mds.context_text(post.content)[:120000],
            },
        ],
    )
    glossary = {}
    for row in data.get("glossary") or []:
        if isinstance(row, dict):
            s, t = str(row.get("source") or "").strip(), str(row.get("target") or "").strip()
            if s and t and s != t:
                glossary[s] = t
    return {
        "summary": str(data.get("summary") or "").strip(),
        "style": str(data.get("style") or "").strip(),
        "glossary": glossary,
    }


# --- Body translation ------------------------------------------------------------

class BodyTranslator:
    def __init__(self, client, profile, brief, body, old_translations, log):
        self.client = client
        self.profile = profile
        self.brief = brief
        self.old = old_translations
        self.new = {}
        self.log = log
        self.failed = []
        self.retries = 0
        self.outline = {}      # heading source → translation, filled by the first pass
        self.system = prompt_translate(profile)
        self.ctx_lines = mds.context_text(body).split("\n")
        self.full_context = len(body) <= FULL_CONTEXT_CHARS

    # .. context ..

    def _brief_text(self, glossary=None):
        parts = [f"【文章總結】\n{self.brief['summary']}"]
        if self.brief.get("style"):
            parts.append(f"【風格指引】\n{self.brief['style']}")
        glossary = self.brief["glossary"] if glossary is None else glossary
        if glossary:
            parts.append("【詞彙表】\n" + "\n".join(f"{s} → {t}" for s, t in glossary.items()))
        if self.outline:
            parts.append(
                "【已定稿的標題譯文（內文提到相同事物時用詞請與此一致）】\n"
                + "\n".join(f"{s} → {t}" for s, t in self.outline.items())
            )
        return "\n\n".join(parts)

    def _messages(self, batch):
        """system prompt → article-level context → batch. The first two are
        identical for every batch of a post, so Claude's prompt cache kicks in."""
        payload = {
            "segments": [
                {"id": i + 1, "type": s.kind, "text": s.body}
                | ({"code": {f"c{n + 1}": c for n, c in enumerate(s.codes)}} if s.codes else {})
                for i, s in enumerate(batch)
            ]
        }
        if self.full_context:
            context = self._brief_text() + "\n\n【原文全文（僅供理解脈絡，不要翻譯這一段）】\n" + "\n".join(self.ctx_lines)
            lead = ""
        else:
            # Long post: glossary trimmed to what this batch + window mentions.
            first, last = batch[0].line, batch[-1].line + batch[-1].body.count("\n")
            before, n, i = [], 0, first - 1
            while i >= 0 and n < WINDOW_BEFORE:
                before.append(self.ctx_lines[i]); n += len(self.ctx_lines[i]) + 1; i -= 1
            after, n, i = [], 0, last + 1
            while i < len(self.ctx_lines) and n < WINDOW_AFTER:
                after.append(self.ctx_lines[i]); n += len(self.ctx_lines[i]) + 1; i += 1
            window_before = "\n".join(reversed(before))
            window_after = "\n".join(after)
            haystack = window_before + window_after + "".join(s.body for s in batch)
            glossary = {s: t for s, t in self.brief["glossary"].items() if s in haystack}
            context = self._brief_text(glossary={})
            lead = (
                (f"【本批相關詞彙】\n" + "\n".join(f"{s} → {t}" for s, t in glossary.items()) + "\n\n" if glossary else "")
                + f"【這一批之前的原文（僅供理解脈絡，不要翻譯）】\n{window_before}\n\n"
                + f"【這一批之後的原文（僅供理解脈絡，不要翻譯）】\n{window_after}\n\n"
            )
        return [
            {"role": "system", "content": self.system},
            {"role": "system", "content": context},
            {"role": "user", "content": lead + "【請翻譯這一批片段】\n" + json.dumps(payload, ensure_ascii=False)},
        ]

    # .. requests ..

    def _request(self, batch, feedback=None):
        messages = self._messages(batch)
        if feedback:
            messages.append({"role": "user", "content": feedback})
        # Retries run warmer so the model doesn't just repeat its first answer.
        data = chat_json(self.client, messages, temperature=0.7 if feedback else 0.2)
        tr = data.get("translations")
        if not isinstance(tr, dict):
            tr = {k: v for k, v in data.items() if str(k).isdigit()}
        out = []
        for i in range(len(batch)):
            v = tr.get(str(i + 1))
            out.append(mds.repair(batch[i], v.strip("\n")) if isinstance(v, str) else None)
        return out

    def _check(self, seg, out):
        if out is None:
            return ["缺少這個 id 的譯文"], []
        hard, soft = mds.validate(
            seg, out, forbid_han=self.profile["forbid_han"], forbid_chars=self.profile["forbid_chars"]
        )
        # Self-correction leaking into the output ("9泊8日…ではなく8泊9日"): flag a
        # correction phrase the source has no negation for.
        sc = self.profile.get("self_correction")
        if sc and sc.search(out) and not SOURCE_NEGATION.search(seg.body):
            soft.append("譯文出現原文沒有的自我修正或否定說法（例如「…ではなく…」），只能輸出單一最終譯文")
        return hard, soft

    def _translate_batch(self, batch):
        try:
            outs = self._request(batch)
        except Exception as e:
            self.log(f"  ! batch failed ({e}); retrying segment by segment")
            outs = [None] * len(batch)

        pending = None
        for seg, out in zip(batch, outs):
            try:
                self._finish_segment(seg, out)
            except Pending as p:
                pending = p
        if pending is not None:
            raise pending

    def _finish_segment(self, seg, out):
        hard, soft = self._check(seg, out)
        best, best_soft = (out, soft) if not hard else (None, None)
        attempts = 0
        while (hard or soft) and attempts < SEGMENT_RETRIES:
            attempts += 1
            self.retries += 1
            if DEBUG:
                self.log(f"  ? retry {attempts} ({'; '.join(hard + soft)}): {seg.body[:40]!r} ⇒ {(out or '')[:60]!r}")
            feedback = (
                "上一次的譯文有以下問題，請修正後重新翻譯這個片段：\n- "
                + "\n- ".join(hard + soft)
                + (f"\n\n上一次的譯文：{out}" if out else "")
            )
            try:
                out = self._request([seg], feedback)[0]
            except Exception as e:
                self.log(f"  ! retry failed: {e}")
                continue
            hard, soft = self._check(seg, out)
            if not hard and (best is None or len(soft) < len(best_soft)):
                best, best_soft = out, soft

        if best is None:
            self.failed.append(seg)
            self.log(f"  ✗ kept untranslated ({'; '.join(hard) or 'no output'}): {seg.body[:50]!r}")
            return
        if best_soft:
            self.log(f"  ~ accepted with warning ({'; '.join(best_soft)}): {seg.body[:50]!r}")
        if seg.kind not in ("table", "code"):
            best = mds.escape_new_pipes(seg.body, best)
        self.new[seg.key] = best

    def run(self, segs):
        todo, seen = [], set()
        for seg in segs:
            if seg.key in seen:
                continue
            seen.add(seg.key)
            if seg.key in self.old:
                self.new[seg.key] = self.old[seg.key]
            else:
                todo.append(seg)

        def make_batches(group, max_segments):
            batches, cur, size = [], [], 0
            for seg in group:
                if cur and (len(cur) >= max_segments or size + len(seg.body) > BATCH_MAX_CHARS):
                    batches.append(cur); cur, size = [], 0
                cur.append(seg); size += len(seg.body)
            if cur:
                batches.append(cur)
            return batches

        def run_batches(batches):
            if not batches:
                return
            if BATCH is not None:
                # Batch mode: no network here, just queue every batch's requests.
                gather(*[lambda b=b: self._translate_batch(b) for b in batches])
                return
            # Warm the prompt cache with the first batch, then fan out.
            self._translate_batch(batches[0])
            with concurrent.futures.ThreadPoolExecutor(max_workers=BATCH_WORKERS) as ex:
                list(ex.map(self._translate_batch, batches[1:]))

        # Pass 1 — headings, seen together as the article outline so they come
        # out parallel in wording. Pass 2 — everything else, with the finished
        # outline in context.
        heading_batches = make_batches([s for s in todo if s.kind == "heading"], 40)
        run_batches(heading_batches)
        for seg in segs:
            if seg.kind == "heading" and seg.key in self.new:
                self.outline[seg.body] = self.new[seg.key]
        body_batches = make_batches([s for s in todo if s.kind != "heading"], BATCH_MAX_SEGMENTS)
        run_batches(body_batches)
        batches = heading_batches + body_batches

        for seg in segs:
            if seg.key in self.new:
                seg.out = self.new[seg.key]
        return len(todo), len(batches)


# --- Front matter ------------------------------------------------------------------

def translate_seo(client, post, profile, brief):
    glossary = "\n".join(f"{s} → {t}" for s, t in list(brief["glossary"].items())[:40])
    user = (
        f"Title: {post.get('title', '')}\nDescription:\n{post.get('description', '')}\n\n"
        f"文章總結：\n{brief['summary']}\n\n詞彙表：\n{glossary}\n\n"
        f"文章開頭：\n{mds.context_text(post.content)[:2000]}"
    )
    messages = [{"role": "system", "content": prompt_seo(profile)}, {"role": "user", "content": user}]
    seo = {}
    for attempt in range(3):
        seo = chat_json(client, messages, temperature=0.4, nonce=attempt)
        text = f"{seo.get('title') or ''}{seo.get('description') or ''}"
        leftovers = (profile["forbid_han"] and mds.HAN.search(text)) or (
            profile["forbid_chars"] is not None and profile["forbid_chars"].search(text)
        )
        if seo.get("title") and seo.get("description") and not leftovers:
            break
    return seo


def translate_taxonomy(client, post, profile):
    """Known categories map deterministically; only free-form Chinese labels go
    to the model, and a bad answer (wrong count / empty string) is discarded."""
    src_cats = post.get("categories") or []
    if isinstance(src_cats, str):
        src_cats = [src_cats]
    src_tags = list(post.get("tags") or [])
    cats = [profile["category_pre"].get(c, c) for c in src_cats]
    tags = list(src_tags)

    if any(mds.HAN.search(str(x)) for x in cats + tags):
        try:
            tax = chat_json(
                client,
                [
                    {"role": "system", "content": prompt_taxonomy(profile["lang_role"])},
                    {
                        "role": "user",
                        "content": f"文章標題：{post.get('title', '')}\n"
                        + json.dumps({"tags": tags, "categories": cats}, ensure_ascii=False),
                    },
                ],
            )
        except Exception as e:
            print(f"  ! taxonomy failed, keeping originals: {e}")
            tax = {}

        def merge(orig, new):
            if not (isinstance(new, list) and len(new) == len(orig)):
                return orig
            # Only replace entries that actually needed translating.
            return [
                str(n).strip() if mds.HAN.search(str(o)) and isinstance(n, str) and n.strip() else o
                for o, n in zip(orig, new)
            ]

        tags = merge(tags, tax.get("tags"))
        cats = merge(cats, tax.get("categories"))

    cats = [profile["category_post"].get(c, c) for c in cats]
    for extra in profile["extra_tags"]:
        if extra not in tags:
            tags.append(extra)
    return cats, tags


_SEO_LOCK = threading.Lock()


def sync_seo_entry(target, filename, title, description):
    """seo_maker.py copies the translated title/description into
    assets/data/seo/{target}/results.json — which is what the page actually
    shows — but skips slugs that already exist. When a post is re-translated,
    refresh its existing entry here so the page doesn't keep the stale one.
    New posts are left for seo_maker.py as before."""
    path = os.path.join(ROOT, "assets", "data", "seo", target, "results.json")
    slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", os.path.splitext(filename)[0])
    with _SEO_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as f:
                results = json.load(f)
        except Exception:
            return
        entry = {"title": title, "description": description}
        if slug not in results or results[slug] == entry:
            return
        results[slug] = entry
        with open(path, "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False)


# --- Per-post pipeline ---------------------------------------------------------------

def process_file(filename, src_dir, dst_dir, profile, api_key, target, sub, force=False, use_cache=True):
    src_path = os.path.join(src_dir, filename)
    dst_path = os.path.join(dst_dir, filename)
    cache_p = cache_path(target, sub, filename)

    try:
        with open(src_path, "r", encoding="utf-8") as f:
            post = frontmatter.load(f)
    except Exception as e:
        print(f"✗ read failed: {filename} — {e}")
        return

    content_hash = compute_content_hash(post)
    if os.path.exists(dst_path) and not force:
        done_hash = (load_cache(cache_p) or {}).get("content_hash")
        # No recorded hash (translated before hashes were kept): treat as current.
        if not done_hash or done_hash == content_hash:
            return "skip"
        if BATCH is None:
            print(f"↻ source changed, updating: {filename}")

    def log(msg):
        print(f"[{filename[:10]}…{filename[-15:-3]}] {msg}" if msg.startswith("  ") else msg)

    src_hash = compute_source_hash(post)
    cache = load_cache(cache_p) if use_cache else {}
    old_translations = cache.get("translations") or {}

    client = anthropic.Anthropic(api_key=api_key, max_retries=5, timeout=300)

    items = mds.parse(post.content)
    segs = mds.segments(items)
    if BATCH is None:
        print(f"… translating: {filename} (segments: {len(segs)}, cached: {len(old_translations)})")

    # The brief (summary + style + glossary) is reused while the source is
    # unchanged so re-runs keep the same terminology.
    brief = cache.get("brief") if cache.get("source_hash") == src_hash else None

    # The translated title and first category are the post's URL on that
    # language's site. Updating an existing translation (source edited on
    # Medium, or --force) must not move it: keep its title, description,
    # categories and tags unless the zh-tw title / description changed.
    # --no-cache is the full re-translation and regenerates them.
    meta_hash = hashlib.sha256(
        json.dumps([post.get("title", ""), post.get("description", "")], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    existing = None
    if use_cache and os.path.exists(dst_path) and cache.get("meta_hash") in (None, meta_hash):
        try:
            existing = frontmatter.load(dst_path)
        except Exception:
            existing = None
        if existing is not None and not existing.get("title"):
            existing = None
    try:
        # The brief and taxonomy are independent; the body and SEO need the brief.
        brief, (cats, tags) = gather(
            (lambda: brief) if brief else (lambda: make_brief(client, post, profile)),
            (lambda: (existing.get("categories") or [], existing.get("tags") or [])) if existing
            else (lambda: translate_taxonomy(client, post, profile)),
        )
        translator = BodyTranslator(client, profile, brief, post.content, old_translations, log)
        (sent, batches), seo = gather(
            lambda: translator.run(segs),
            (lambda: {"title": existing.get("title"), "description": existing.get("description")}) if existing
            else (lambda: translate_seo(client, post, profile, brief)),
        )
    except Pending:
        return "pending"
    body = mds.align_lines(post.content, mds.render(items))

    post.content = body
    post["title"] = seo.get("title") or post.get("title", "")
    post["description"] = seo.get("description") or post.get("description", "")
    post["categories"] = cats
    post["tags"] = tags

    os.makedirs(dst_dir, exist_ok=True)
    with open(dst_path, "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))

    if post["title"] and post["description"] and existing is None:
        if not OUT_ROOT:
            with SEO_LOCK:
                sync_seo_entry(target, filename, post["title"], post["description"])

    save_cache(
        cache_p,
        {
            "version": CACHE_VERSION,
            "source_hash": src_hash,
            "content_hash": content_hash,
            "meta_hash": meta_hash,
            "brief": brief,
            "translations": translator.new,
        },
    )
    status = "✓" if not translator.failed else "⚠"
    print(
        f"{status} wrote {dst_path} (segments: {len(segs)}, sent: {sent} in {batches} batches, "
        f"retries: {translator.retries}, reused: {len(translator.new) - (sent - len(translator.failed))}, untranslated: {len(translator.failed)})"
    )


def submit_and_wait(client, store, state):
    """Send the queued requests as Message Batches (split to stay under the
    100k-request / 256 MB limits), wait for them, store the results."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    if store.pending:
        chunks, cur, size = [], [], 0
        for key, params in store.pending.items():
            n = len(json.dumps(params, ensure_ascii=False).encode("utf-8"))
            # Small uploads: one big POST can time out on a slow uplink.
            if cur and (len(cur) >= 50000 or size + n > 20 * 1024 * 1024):
                chunks.append(cur); cur, size = [], 0
            cur.append((key, params)); size += n
        if cur:
            chunks.append(cur)
        for chunk in chunks:
            batch = client.with_options(timeout=1800).messages.batches.create(requests=[
                Request(custom_id=key, params=MessageCreateParamsNonStreaming(**params))
                for key, params in chunk
            ])
            state["in_flight"].append(batch.id)
            store.save_state(state)
            print(f"→ submitted batch {batch.id} ({len(chunk)} requests)")
        store.pending.clear()

    while state["in_flight"]:
        batch_id = state["in_flight"][0]
        batch = client.messages.batches.retrieve(batch_id)
        if batch.processing_status != "ended":
            c = batch.request_counts
            print(f"… {batch_id}: {c.processing} processing, {c.succeeded} done, {c.errored} errored", flush=True)
            time.sleep(120)
            continue
        rows = []
        for r in client.messages.batches.results(batch_id):
            res = r.result
            if res.type == "succeeded":
                msg = res.message
                record_usage(msg.usage)
                rows.append({
                    "key": r.custom_id,
                    "stop_reason": msg.stop_reason,
                    "stop_category": getattr(msg.stop_details, "category", None) if msg.stop_details else None,
                    "text": "".join(b.text for b in msg.content if b.type == "text"),
                })
            elif res.type == "errored":
                # Retry a failed request once in the next round, then give up on it.
                n = state["errors"].get(r.custom_id, 0) + 1
                state["errors"][r.custom_id] = n
                if n >= 2:
                    rows.append({"key": r.custom_id, "error": str(res.error.error.message)[:300]})
            # canceled / expired: nothing stored, so the next round re-queues it.
        store.add_results(rows)
        state["in_flight"].pop(0)
        store.save_state(state)
        print(f"✓ {batch_id} ended: stored {len(rows)} results  |  {usage_report()}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Translate posts zh-tw → en/jp/ko via the Claude API.")
    parser.add_argument("target", help="Target language code, or a comma list (" + ", ".join(PROFILES) + ")")
    parser.add_argument(
        "posts", nargs="*",
        help="Only process posts whose filename contains one of these (e.g. a slug like 0dfba5fca724)",
    )
    parser.add_argument("--api-key", help="Claude API key (or env CLAUDE_API_KEY / ANTHROPIC_API_KEY)")
    parser.add_argument("--force", action="store_true", help="Re-translate even if the destination file exists")
    parser.add_argument("--no-cache", action="store_true", help="Ignore cached segment translations (re-translate everything)")
    parser.add_argument("--out-dir", help="Trial run: write posts + cache under this dir instead of L10n/ (no seo sync)")
    parser.add_argument(
        "--batch", metavar="DIR",
        help="Use the Message Batches API (50%% cheaper, asynchronous). DIR keeps the request results and "
             "progress, so an interrupted run resumes by re-running the same command.",
    )
    args = parser.parse_args()
    global OUT_ROOT, BATCH
    OUT_ROOT = os.path.abspath(args.out_dir) if args.out_dir else None
    targets = [t.strip() for t in args.target.split(",") if t.strip()]
    for t in targets:
        if t not in PROFILES:
            parser.error(f"unknown target {t!r} (choose from {', '.join(PROFILES)})")

    if args.force and not args.posts:
        print("… --force without post filters: re-translating EVERY post", file=sys.stderr)

    api_key = args.api_key or os.getenv("CLAUDE_API_KEY") or os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        print("✗ Missing Claude key. Pass --api-key or set CLAUDE_API_KEY.", file=sys.stderr)
        sys.exit(1)

    jobs = []
    for target in targets:
        for sub in SUBDIRS:
            src_dir = os.path.join(ROOT, "L10n", "posts", SRC_LANG, sub)
            dst_dir = os.path.join(OUT_ROOT or os.path.join(ROOT, "L10n", "posts"), target, sub)
            if not os.path.isdir(src_dir):
                continue
            files = sorted(f for f in os.listdir(src_dir) if f.endswith(".md") or f.endswith(".markdown"))
            if args.posts:
                files = [f for f in files if any(p in f for p in args.posts)]
            jobs += [(f, src_dir, dst_dir, target, sub) for f in files]

    skipped = {}

    def run_jobs(todo, workers):
        """Returns the jobs that are still waiting on batch results."""
        waiting = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {
                ex.submit(
                    process_file, f, src_dir, dst_dir, PROFILES[target], api_key, target, sub,
                    args.force, not args.no_cache,
                ): (f, src_dir, dst_dir, target, sub)
                for f, src_dir, dst_dir, target, sub in todo
            }
            for fut in concurrent.futures.as_completed(futures):
                try:
                    r = fut.result()
                    if r == "pending":
                        waiting.append(futures[fut])
                    elif r == "skip":
                        skipped[futures[fut][3]] = skipped.get(futures[fut][3], 0) + 1
                except Exception as e:
                    print(f"✗ task error ({futures[fut][3]} {futures[fut][0]}): {e}", file=sys.stderr)
        return waiting

    def report_skipped():
        for t, n in sorted(skipped.items()):
            print(f"⏭  {t}: {n} post(s) up to date, skipped")

    if not args.batch:
        run_jobs(jobs, 5)
        report_skipped()
        return

    BATCH = BatchStore(os.path.abspath(args.batch))
    client = anthropic.Anthropic(api_key=api_key, max_retries=5, timeout=300)
    state = BATCH.load_state()
    done = set(state.get("done") or [])
    if state["in_flight"]:
        print(f"→ resuming: waiting on {len(state['in_flight'])} in-flight batch(es)")
        submit_and_wait(client, BATCH, state)
    rnd = 0
    todo = [j for j in jobs if f"{j[3]}/{j[4]}/{j[0]}" not in done]
    while todo:
        rnd += 1
        waiting = run_jobs(todo, 8)
        for j in todo:
            if j not in waiting:
                done.add(f"{j[3]}/{j[4]}/{j[0]}")
        state["done"] = sorted(done)
        BATCH.save_state(state)
        print(f"── round {rnd}: {len(todo) - len(waiting)} post(s) finished, {len(waiting)} waiting, "
              f"{len(BATCH.pending)} request(s) to send", flush=True)
        if not waiting:
            break
        if not BATCH.pending:
            print("✗ posts are waiting but nothing was queued — stopping to avoid a loop", file=sys.stderr)
            break
        submit_and_wait(client, BATCH, state)
        todo = waiting
    report_skipped()


if __name__ == "__main__":
    main()
    print(usage_report())
