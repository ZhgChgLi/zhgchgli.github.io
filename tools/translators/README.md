# Translators

Localizes posts in `L10n/posts/zh-tw/` into other languages.

## How translation works (`translator.py` + `md_segments.py`)

Posts are **not** re-rendered through a Markdown library. `md_segments.py`
splits the body into source lines and writes every line back exactly where it
was, so the translated file always has the same line count, block markers,
blank lines, code fences, raw HTML, link URLs and kramdown `{:...}` attributes
as the zh-tw source. Only the *inner text* of each heading / paragraph / list
item / quote / table row (and comment lines inside code blocks) is sent to
the model, with link destinations masked as `](:1:)` and inline code / HTML entities
masked as `⟦c1⟧` (their content is passed alongside for context), so the model
cannot alter them.

For each post:

1. **Brief** — one call reads the whole article and returns a summary, a style
   note (person / tense / tone) and a glossary of names and recurring terms.
2. **Headings first** — all headings are translated together as an outline so
   their wording is parallel; the finished outline joins the context.
3. **Body in batches** — segments go out in document order (≤30 segments /
   ≤3,500 chars per request, 4 requests in parallel). Every request carries the
   brief plus the full article (posts over 30k chars get a window around the
   batch instead), so sentences are translated in context with consistent
   terminology rather than as isolated fragments.
4. **Validation** — each returned segment is checked: link placeholders, inline
   code, URLs, HTML tags and table pipes must be intact; line breaks and
   `**`/`~~` counts should match; English output must not contain leftover
   Chinese, Japanese output must not contain Chinese-only characters or
   traditional glyphs. Failures are retried individually (up to 2×) with the
   problem spelled out. A segment that still fails a hard check is left in
   Chinese and reported (`⚠ … untranslated: N`); it is not cached, so
   `--force <slug>` retries just those.
5. **Front matter** — SEO title/description are generated from the summary,
   glossary and article opening (so they describe the actual article);
   categories use the fixed maps in `PROFILES`, and only labels containing
   Chinese are sent to the model.

Set `TRANSLATOR_DEBUG=1` to log every validation retry, `TRANSLATOR_MODEL` /
`TRANSLATOR_EFFORT` to override the model (default `claude-sonnet-5-5`, effort
`low` — picked by a blind A/B against Opus 5.5 and Haiku 5.5; Haiku invented
place names). The key is `CLAUDE_API_KEY` (repo-root `.env` locally, a repo
secret in CI). Every run prints its token usage and an approximate cost.

### Batch mode (bulk re-translation)

`--batch DIR` sends the requests through the Message Batches API instead
(50% price, asynchronous — usually minutes to an hour per round, at most 24 h).
Each round runs the normal pipeline; requests without a stored result are
queued, sent as one batch, and the next round replays with the answers, so the
same validation / retry logic applies. Results and progress live in DIR, so an
interrupted run resumes by re-running the same command. Batch requests skip
prompt caching (batches rarely hit the cache) and server-side fallbacks.

```bash
python3 tools/translators/translator.py en,jp,ko --force --no-cache --batch tools/translators/.batch-run
```

`--out-dir DIR` writes posts and cache under DIR instead of `L10n/` (trial runs,
model comparisons).

### Cache

en/jp/ko use a **per-post cache** at
`tools/translators/cache/{target}/{sub}/{filename}.json` with shape
`{"version": 2, "source_hash": "...", "brief": {...}, "translations": {<source segment>: <translated>}}`.

- Only **new** posts (no target `.md`) and posts whose zh-tw body / title / description
  changed since the last translation (`content_hash` in the cache) are translated; the
  rest are skipped with zero API calls. Tags are not part of the hash (`bin/unify-tags`
  rewrites them). `--force` re-translates regardless.
- When a post is (re)translated, each segment is looked up in `translations`
  first and only new / changed segments call Claude. The brief is reused while
  `source_hash` is unchanged, so terminology stays stable across re-runs.
- `source_hash` covers `post.content + title + description + sorted(tags) +
  sorted(categories)`.
- Caches from older versions are ignored.

The cache is committed to git so re-runs across machines reuse translations.

| Script | Target | Mechanism | Cost |
|---|---|---|---|
| `translator.py en` | `L10n/posts/en/` | Claude Sonnet 5.5 | API tokens |
| `translator.py jp` | `L10n/posts/jp/` | Claude Sonnet 5.5 | API tokens |
| `translator.py ko` | `L10n/posts/ko/` | Claude Sonnet 5.5 | API tokens |
| `translator_jp.py` | (alias) | Calls `translator.py jp` | — |
| `translator_cn.py` | `L10n/posts/zh-cn/` | OpenCC (Traditional → Simplified), same line-preserving parser | Free, deterministic |
| `typo_checker.py` | `L10n/posts/zh-tw/` (read-only) | OpenAI GPT-4.1-mini | API tokens |

`typo_checker.py` runs **after fetch, before translation** in
`.github/workflows/ZMediumToMarkdown.yml`. It sends each post's full body
to the model and asks it to flag obvious typos, duplicate characters /
phrases, and serious sentence problems (broken grammar, missing
subject/object, unintelligible sentences). The script **never modifies the
source files** — it emits `.typo-report.json` at repo root and the
workflow's final step opens a GitHub issue listing every finding for
manual review. The CI step also restricts itself to posts with a working-tree
diff via `--files`, so unchanged articles aren't re-reviewed.

Per-post cache lives at `tools/translators/cache/typo_check/{sub}/{filename}.json`
with shape `{"source_hash": "..."}`. A matching `source_hash` skips the
file entirely (zero API calls); editing the file invalidates the cache and
triggers a fresh review on the next run.

The repo ships with the cache **pre-seeded** for every existing zh-tw post
(via `python typo_checker.py --seed`), so on the first workflow run all
existing articles are skipped and only newly-fetched or content-updated
articles trigger OpenAI calls. To force a re-check of a single post, delete
its cache JSON and re-run.

## Setup

```bash
python3 -m venv tools/translators/.venv
source tools/translators/.venv/bin/activate
pip install -r tools/translators/requirements.txt
```

## Run

```bash
CLAUDE_API_KEY=sk-ant-... python3 tools/translators/translator.py en
CLAUDE_API_KEY=sk-ant-... python3 tools/translators/translator.py jp
CLAUDE_API_KEY=sk-ant-... python3 tools/translators/translator.py ko
python3 tools/translators/translator_cn.py
```

## Re-translate a single post

Pass `--force` plus one or more slugs (any substring of the filename):

```bash
# reuse cached segments, only translate what changed
python3 tools/translators/translator.py en --force 2724f02f6e7
# throw the cached segments away and translate from scratch
python3 tools/translators/translator.py en --force --no-cache 2724f02f6e7
python3 tools/translators/translator_cn.py --force 2724f02f6e7
```

`--force` without a slug re-processes **every** post.

## Product ads (`ad_maker.py`)

Builds the in-article affiliate-product ad pool **for the zh-tw site only**.
Pure scraping — **no OpenAI / API key needed** (only `pillow`).

- **Source**: a published Google Sheet CSV (`AD_CSV_URL`, falls back to the
  hard-coded `DEFAULT_CSV_URL`) with columns
  `商品名稱 / 商品連結 / 推廣連結 / 期限`.
  - **商品連結** (the real momo product page) is scraped for the **main image**
    (first `#GoodsDetailPic_S` frame `_R.webp` on a classic `GoodsDetail.jsp`
    page, or `og:image` on a `TP` 賣場 page — saved as `assets/ads/<id>.webp`,
    `id = sha1(推廣連結)[:12]`), the **price** (`市售價` / TP `.primary-price-value`
    → `NT$` no decimals), and the **description** (`og:description`, shown
    verbatim, trimmed to `DESC_MAXLEN`). A short link is auto-resolved to the
    desktop page; momo's image-CDN cert quirk is handled with a relaxed TLS
    context for image downloads only.
  - **推廣連結** (affiliate link) is used only as the card's click-through CTA.
- **Output**: `_data/ad_products.json` (keyed by `id`), consumed at build time
  by `_layouts/post.html` + `assets/js/ad-rotator.js`, which picks one
  in-deadline product at random per page view and replaces the AdSense slot.
  Priority is **sponsor (`_data/active_ad.yml`) > product > AdSense/house**.
- **Dropped**: a product missing name / main image / description is skipped, as
  is a **delisted / nonexistent** product (its page bounces to `Notice.jsp`).
- **Caching**: a product already carrying an image + description is skipped on
  re-run (only its name/deadline are refreshed from the latest CSV). Products
  dropped from the CSV are removed and their image deleted. Per-product failures
  are isolated and never abort the batch.

Runs on every `pages.yml` deploy (zh-tw job only); incremental skip avoids
re-scraping unchanged products.

```bash
AD_CSV_URL='https://docs.google.com/.../pub?...&output=csv' \
  python3 tools/translators/ad_maker.py
```

To re-scrape one product, delete it from `_data/ad_products.json` (and its
`assets/ads/<id>.webp`) and re-run.
