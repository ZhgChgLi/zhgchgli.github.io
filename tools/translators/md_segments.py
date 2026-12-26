"""Structure-preserving Markdown segmentation shared by the translators.

The old translators parsed posts with mistune and re-rendered every block,
which (a) silently skipped whatever mistune folded into an HTML block — e.g. a
heading glued right under an <iframe> —, (b) re-escaped Markdown and broke
kramdown syntax (`{:target="\\_blank"}`, `\\\\|`), and (c) reflowed lists and
blank lines.

This module never re-renders. A post body is split into source lines; each
line is either kept verbatim (blank lines, code, raw HTML, image-only lines,
anything without Han characters) or becomes part of a Segment. A Segment keeps
its block marker (`### `, `- `, `> `, indentation) and trailing whitespace on
the script side and only exposes the inner text for translation, with link
destinations and kramdown IALs masked out (`](:1:)`) so they cannot be
altered. Rendering puts every line back exactly where it was.
"""
import re
from collections import Counter
from dataclasses import dataclass, field

HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# Characters that give away untranslated Chinese inside Japanese text: Chinese-only
# function words, plus traditional forms whose Japanese shinjitai differs
# (樂→楽, 會→会 …). Forms still common in Japanese names (澤, 濱, 德, 臺, 那 …) are
# deliberately left out.
NON_JAPANESE = re.compile(
    "[們麼嗎啊吧呢哪啦喔很妳你您她它裡哦啥歲夠啡咖"
    "樂會來實體驗發經國學歡觀廣應戰圖關點圓氣變讀單處對當傳藝轉邊鐵與萬數樣殘兒區醫"
    "譯擇惡壓圍榮營鹽價覺歸舊據舉權縣險顯獻嚴廳號濟雜參齒濕寫釋壽收從獸縱將燒獎條狀"
    "乘淨剩疊讓釀觸寢盡粹醉穗隨樞聲靜齊攝竊專淺踐錢潛纖禪雙壯搜插爭總聰莊裝騷增臟藏"
    "屬續墮帶滯擔膽團彈斷遲晝蟲鑄聽鎮遞黨盜稻獨屆貳惱腦廢拜賣麥髮拔蠻拂佛寶豐沒滿"
    "默藥餘譽搖謠賴亂覽兩獵綠壘勵禮靈齡戀爐勞樓錄灣]"
)

_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_PREFIX = re.compile(
    r"^[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|\d{1,9}[.)][ \t]+)*"
)
_HEADING = re.compile(r"^#{1,6}[ \t]")
_LIST = re.compile(r"^(?:[-*+]|\d{1,9}[.)])[ \t]")
_RULE = re.compile(r"^[ \t]*(?:[-=*_][ \t]*){3,}$")
_TABLE_SEP = re.compile(r"^[ \t]*\|?[ \t:|-]+\|[ \t:|-]*$")
_FOOTER = re.compile(r"converted from Medium by \[ZMediumToMarkdown\]")
# Real tags only (<a …>, </div>, <br/>, <!-- … -->): prose like "x -> y <- z" or
# "=/>/≥/</≤" must not count as markup, or every translation of it "changes HTML".
_HTML_TAG = re.compile(r"<(?:/?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]*)?/?|!--.*?--)>")
_CODE_SPAN = re.compile(r"`+[^`\n]+`+")
# ASCII part only: placeholders like http://example.com/頁面名 legitimately get
# translated after the first non-ASCII character.
_BARE_URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]+")
_IAL = re.compile(r"\{:[^}\n]*\}")

# `](dest "title"){:ial}` — dest may contain one level of balanced parens.
_LINK_DEST = re.compile(
    r"\]\((?:[^()\s]|\([^()\s]*\))*(?:[ \t]+\"[^\"\n]*\")?\)(?:\{:[^}\n]*\})?"
)
_MASK = re.compile(r"\]\(:(\d+):\)")
# Inline code spans and HTML entities → ⟦c1⟧. Models "tidy" code (curly quotes,
# spacing, merging spans) and decode `&lt;` into real `<`; a placeholder can't
# be altered, and the original text rides along separately for context.
_CODE_OR_ENTITY = re.compile(r"`+[^`\n]+`+|&(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);")
_CMASK = re.compile(r"⟦c(\d+)⟧")
_CMASK_LOOSE = re.compile(r"`*[⟦\[【]\s*[cC]\s*(\d+)\s*[⟧\]】]`*")


@dataclass
class Segment:
    kind: str          # heading | paragraph | list | quote | table | html | code
    prefix: str        # block marker / indentation of the first line
    body: str          # masked inner text — the only part a translator sees
    suffix: str        # trailing whitespace of the last line
    masks: list = field(default_factory=list)   # link destinations  ](:N:)
    codes: list = field(default_factory=list)   # code spans / entities  ⟦cN⟧
    line: int = 0      # index of the first source line (for context windows)
    out: str = None    # translated body (still masked); None → keep `body`

    @property
    def key(self):
        """Cache / dedupe key."""
        return ("code\x00" if self.kind == "code" else "") + self.body

    def render(self):
        text = self.body if self.out is None else self.out
        return self.prefix + unmask(text, self.masks, self.codes) + self.suffix


def mask(text):
    """Order matters: code spans are set aside first (a span may contain `](`),
    then link destinations, then entities — and anything swallowed by a link
    destination is restored inside it rather than exposed as a placeholder."""
    spans, masks, codes = [], [], []

    def stash(m):
        spans.append(m.group(0))
        return f"\x00{len(spans) - 1}\x00"

    def unstash(t):
        return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], t)

    def link(m):
        masks.append(unstash(m.group(0)))
        return f"](:{len(masks)}:)"

    def code(m):
        codes.append(unstash(m.group(0)))
        return f"⟦c{len(codes)}⟧"

    text = _LINK_DEST.sub(link, _CODE_SPAN.sub(stash, text))
    text = re.sub(r"\x00\d+\x00|&(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#x[0-9a-fA-F]+);", code, text)
    return text, masks, codes


def unmask(text, masks, codes=()):
    def link(m):
        i = int(m.group(1)) - 1
        return masks[i] if 0 <= i < len(masks) else m.group(0)

    def code(m):
        i = int(m.group(1)) - 1
        return codes[i] if 0 <= i < len(codes) else m.group(0)

    return _MASK.sub(link, _CMASK.sub(code, text))


def context_text(body):
    """Source text with link destinations collapsed, for use as LLM context."""
    return _LINK_DEST.sub("](…)", body)


def _has_text(line):
    return bool(HAN.search(line))


def parse(body, translate_code=True):
    """Split a post body into a list of verbatim lines (str) and Segments."""
    items = []
    open_seg = None        # paragraph-ish segment still accepting continuation lines
    fence = None           # closing-fence marker while inside a code block
    in_math = False

    def close():
        nonlocal open_seg
        if open_seg is not None:
            stripped = open_seg.body.rstrip()
            open_seg.suffix = open_seg.body[len(stripped):]
            open_seg.body = stripped
            if open_seg.kind != "code":    # `](` inside code is code, not a link
                open_seg.body, open_seg.masks, open_seg.codes = mask(open_seg.body)
            open_seg = None

    def add(kind, prefix, text, idx, keep_open):
        nonlocal open_seg
        close()
        seg = Segment(kind=kind, prefix=prefix, body=text, suffix="", line=idx)
        items.append(seg)
        open_seg = seg
        if not keep_open:
            close()

    for idx, line in enumerate(body.split("\n")):
        stripped = line.strip()

        if fence is not None:                      # inside ``` … ```
            if stripped.startswith(fence) and not stripped.strip(fence[0]):
                fence = None
                items.append(line)
            elif translate_code and _has_text(line):
                indent = line[: len(line) - len(line.lstrip())]
                add("code", indent, line[len(indent):], idx, keep_open=False)
            else:
                items.append(line)
            continue
        m = _FENCE.match(line)
        if m:
            close()
            fence = m.group(1)
            items.append(line)
            continue

        if stripped == "$$" or (stripped.startswith("$$") and not in_math and not stripped.endswith("$$")):
            close()
            in_math = not in_math
            items.append(line)
            continue
        if in_math:
            items.append(line)
            continue

        if not stripped or _RULE.match(line) or _FOOTER.search(line):
            close()
            items.append(line)
            continue

        if stripped.startswith("<"):               # raw HTML line (<iframe>, <br>, …)
            close()
            if _has_text(_HTML_TAG.sub("", line)):
                add("html", "", line, idx, keep_open=False)
            else:
                items.append(line)
            continue

        if stripped.startswith("|"):               # table row
            close()
            if _TABLE_SEP.match(line) or not _has_text(line):
                items.append(line)
            else:
                indent = line[: len(line) - len(line.lstrip())]
                add("table", indent, line[len(indent):], idx, keep_open=False)
            continue

        if _HEADING.match(stripped):
            kind, keep_open = "heading", False
        elif stripped.startswith(">"):
            kind, keep_open = "quote", True
        elif _LIST.match(stripped):
            kind, keep_open = "list", True
        elif open_seg is not None:                 # lazy continuation line
            open_seg.body += "\n" + line
            continue
        else:
            kind, keep_open = "paragraph", True

        prefix = _PREFIX.match(line).group(0)
        add(kind, prefix, line[len(prefix):], idx, keep_open)

    close()

    # Nothing to translate in a segment without Han characters (already
    # English, pure links/images, numbers…) — demote back to verbatim lines.
    out = []
    for it in items:
        if isinstance(it, Segment) and not _has_text(it.body):
            out.extend(it.render().split("\n"))
        else:
            out.append(it)
    return out


def segments(items):
    return [it for it in items if isinstance(it, Segment)]


def render(items):
    return "\n".join(it.render() if isinstance(it, Segment) else it for it in items)


def split_inline_protected(text):
    """Yield (chunk, is_protected) — protected = code spans and HTML tags."""
    pos = 0
    for m in re.finditer(r"`+[^`\n]+`+|<[^>\n]*>", text):
        if m.start() > pos:
            yield text[pos:m.start()], False
        yield m.group(0), True
        pos = m.end()
    if pos < len(text):
        yield text[pos:], False


def escape_new_pipes(src, out):
    """kramdown turns any line with a bare `|` into a table. If the translation
    introduced ASCII pipes the source didn't have (e.g. `｜` → `|`), escape them."""
    if "|" not in out or re.search(r"(?<!\\)\|", "".join(c for c, p in split_inline_protected(src) if not p)):
        return out
    return "".join(
        c if p else re.sub(r"(?<!\\)\|", r"\\|", c) for c, p in split_inline_protected(out)
    )


_NUM_NO_SPACE = re.compile(r"^(\d{1,9}[.)])(?=\S)")
_NUM_SPACE = re.compile(r"^(\d{1,9}[.)])[ \t]+")


def repair(seg, out):
    """Normalise placeholder spelling the model may have drifted on:
    `⟦c1⟧` wrapped in backticks, `[c1]`, `⟦C 1⟧` → ⟦c1⟧. Also keep a
    paragraph like "2.常用功能" a paragraph: models write "2. …", which
    Markdown would turn into an ordered list."""
    if not out or seg.kind == "code":
        return out
    if _NUM_NO_SPACE.match(seg.body):
        out = _NUM_SPACE.sub(r"\1", out, count=1)
    if not seg.codes:
        return out
    return _CMASK_LOOSE.sub(lambda m: f"⟦c{int(m.group(1))}⟧", out)


_LEAD = re.compile(r"^[ \t]*")
_MARK = re.compile(r"^((?:#+ |[-*+] |\d+\. |> )*)")
_STRAY_LIST = re.compile(r"^(\d{1,9})\. |^([-+*]) ")


def align_lines(src_body, dst_body):
    """File-level guard after rendering: a translated line must keep its source
    line's structure. Two drifts the per-segment checks let through:
      - indentation changed ("  - x" → "    - x"), which re-nests the list;
      - a paragraph that now *starts* with "4. " or "+ " because of word order
        ("點擊 4. 取得的連結" → "4. で取得した…"), which Markdown renders as a list.
    Returns dst_body with those lines fixed; anything else is left alone."""
    a, b = src_body.split("\n"), dst_body.split("\n")
    if len(a) != len(b):
        return dst_body
    fence = None   # the open fence ("```", "~~~~", …) while inside a code block
    for i, (x, y) in enumerate(zip(a, b)):
        fm = _CODE_FENCE_LINE.match(x)
        if fm:
            mark = re.match(r"\s*(`{3,}|~{3,})", x).group(1)
            if fence is None:
                fence = mark
            # CommonMark: only a bare fence of the same kind, at least as long,
            # closes the block; "```swift" inside a block is content.
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not x.strip()[len(mark):].strip():
                fence = None
            continue
        if not y.strip() or x == y:
            continue
        lx, ly = _LEAD.match(x).group(0), _LEAD.match(y).group(0)
        if lx != ly and _MARK.match(x[len(lx):]).group(1) == _MARK.match(y[len(ly):]).group(1):
            y = lx + y[len(ly):]   # also inside code blocks: prose in a prompt sample keeps its indent
        if fence is not None:
            b[i] = y
            continue
        mx = _MARK.match(x[len(lx):]).group(1)
        rest = y[len(lx) + len(mx):] if y.startswith(lx + mx) else None
        if rest is not None and not _STRAY_LIST.match(x[len(lx) + len(mx):]):
            m = _STRAY_LIST.match(rest)
            if m:
                esc = (m.group(1) + "\\. ") if m.group(1) else ("\\" + m.group(2) + " ")
                y = lx + mx + esc + rest[m.end():]
        b[i] = y
    return "\n".join(b)


_CODE_FENCE_LINE = re.compile(r"^\s*(```|~~~)")


def validate(seg, out, forbid_han=False, forbid_chars=None):
    """Check a translated body against its source. Returns (hard, soft) problem
    lists — hard problems would corrupt the page, soft ones merit one retry."""
    hard, soft = [], []
    src = seg.body
    if not out or not out.strip():
        return ["譯文是空的"], soft

    want = [str(i + 1) for i in range(len(seg.masks))]
    got = _MASK.findall(out)
    if sorted(got) != sorted(want):
        hard.append(
            "連結佔位符 `](:N:)` 必須每個都原樣出現恰好一次"
            f"（應有 {want or '無'}，實際 {got or '無'}）"
        )
    want_c = [str(i + 1) for i in range(len(seg.codes))]
    got_c = _CMASK.findall(out)
    if sorted(got_c) != sorted(want_c):
        hard.append(
            "程式碼佔位符 ⟦cN⟧ 必須每個都原樣出現恰好一次"
            f"（應有 {want_c or '無'}，實際 {got_c or '無'}）"
        )
    if Counter(_CODE_SPAN.findall(src)) != Counter(_CODE_SPAN.findall(out)):
        hard.append("不可以自行加上或更動行內程式碼 `...`")
    if Counter(_BARE_URL.findall(src)) != Counter(_BARE_URL.findall(out)):
        hard.append("URL 必須與原文完全相同")
    if Counter(_IAL.findall(src)) != Counter(_IAL.findall(out)):
        hard.append("`{:...}` 屬性標記必須與原文完全相同")
    if Counter(_HTML_TAG.findall(src)) != Counter(_HTML_TAG.findall(out)):
        hard.append("HTML 標籤必須與原文完全相同")
    if seg.kind == "table" and len(re.findall(r"(?<!\\)\|", src)) != len(re.findall(r"(?<!\\)\|", out)):
        hard.append("表格列的 `|` 數量必須與原文相同")
    if seg.kind in ("heading", "table", "code", "html") and "\n" in out:
        hard.append("這個片段必須維持單行")
    if out.lstrip().startswith("```") and not src.lstrip().startswith("```"):
        hard.append("不要用 ``` 包裝譯文")

    if seg.kind not in ("heading", "table", "code", "html") and src.count("\n") != out.count("\n"):
        soft.append(f"換行數量應與原文相同（原文 {src.count(chr(10)) + 1} 行）")
    for marker in ("**", "~~"):
        if src.count(marker) != out.count(marker):
            soft.append(f"`{marker}` 標記的數量應與原文相同")
    if forbid_han and HAN.search(out):
        soft.append("譯文中仍有未翻譯的中文（確定是應保留原文的專有名詞才可保留）")
    if forbid_chars is not None:
        found = sorted(set(forbid_chars.findall(_MASK.sub("", out))))
        if found:
            soft.append(f"譯文中殘留不屬於目標語言的字元（{'、'.join(found)}，例如中文用字、繁體字形或日文假名），請改成目標語言的說法與文字")
    # (Japanese shares its script with the source, so an identical short
    # segment is often correct there; forbid_chars covers leftovers instead.)
    if forbid_chars is None and out.strip() == src.strip():
        soft.append("譯文與原文完全相同，看起來沒有翻譯（原文本來就是目標語言的寫法才可以相同）")
    return hard, soft
