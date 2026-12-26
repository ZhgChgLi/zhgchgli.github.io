---
name: sync-posts
description: Run the original ZMediumToMarkdown GitHub Actions CI/CD locally. It fetches the latest Medium posts, then runs photo optimization, the typo check, SEO/AIO, and translation (en/jp/ko only for new or changed posts, plus zh-cn), then unify-tags. It reviews the translations, commits "Update fetched posts.", pushes, and opens the typo issue. Use when the user asks to 更新最新文章、同步 Medium、跑翻譯、補翻譯, or to publish new posts.
---

# Sync posts: the old GitHub Actions pipeline, run locally

This procedure reproduces `.github/workflows-disabled/ZMediumToMarkdown.yml`
step for step. That workflow no longer runs on GitHub: Actions now only refreshes
stats and deploys. Keep the steps, their order and their outputs the same. When
the workflow file changes, update this skill to match.

## Hard rules

- **Never commit, print or cat `.env`.** To check a key exists, run
  `grep -c "^CLAUDE_API_KEY=" .env`.
- Never run `translator.py --force` over every post unless the user asks for it.
  That costs about $70 for all three languages.
- Don't fix typos in zh-tw posts locally. Medium is the source of truth: the
  next fetch overwrites the file. Report typos through the issue in step 14
  instead.

## Preflight

```bash
grep -cE "^(MEDIUM_COOKIE_UID|MEDIUM_COOKIE_SID|CLAUDE_API_KEY|OPENAI_API_KEY)=" .env   # expect 4
git status -sb | head -3 && git pull --ff-only     # start clean, on main
rm -f .typo-report.json
```

## Steps 1–12: `bin/zmtm-local`

Run it in the background; it takes several minutes. It covers these workflow
steps, in order:

| # | Workflow step | What `bin/zmtm-local` runs |
|---|---|---|
| 1 | Install ZMediumToMarkdown | checks gem ≥ 4 on rbenv Ruby ≥ 3.2 |
| 2 | Stage zh-tw posts into `_posts/` | copies `L10n/posts/zh-tw/zmediumtomarkdown/` |
| 3 | Update unlisted posts | `-p` for each line of `unlist.txt` |
| 4 | Fetch latest posts | `-u zhgchgli` |
| 5 | Move fetched posts back | `_posts/…` → `L10n/posts/zh-tw/…` |
| 6 | Optimize photos | `optimize_photos.py` |
| 7 | Typo & duplicate-character check (zh-tw) | `typo_checker.py --files <changed zh-tw>` → `.typo-report.json` |
| 8 | Generate SEO metadata | `seo_maker.py` |
| 9 | Generate AIO FAQ metadata | `aio_maker.py` |
| 10 | Translate (en, jp, ko, zh-cn) and unify tags | `translator.py en/jp/ko`, `translator_cn.py`, `bin/unify-tags`, then `sync_pins.py` |
| 11 | SEO metadata (en, jp, ko) | `seo_maker.py en/jp/ko` |
| 12 | AIO FAQ metadata (en, jp, ko) | `aio_maker.py en/jp/ko` |

```bash
bin/zmtm-local > /tmp/zmtm-run.log 2>&1      # run_in_background
```

`translator.py` translates only new posts, plus posts whose zh-tw body, title or
description changed (`content_hash` in `tools/translators/cache/`). A changed
post re-sends only its edited segments. Every other post prints
`⏭ <lang>: N post(s) up to date`.

`sync_pins.py` was not in the workflow. `pin` comes from Medium's pinned
stories but only lands in zh-tw, so this step copies it to every language.

### Check the run before committing

- `✗ Missing env` / `✗ ZMediumToMarkdown >= 4 required`: fix it and re-run.
- `⚠ wrote … untranslated: N`: grep the `✗ kept untranslated` lines. If the
  validator is wrong (a false positive), fix
  `tools/translators/md_segments.py` and run
  `translator.py <lang> <slug> --force`. Only the failed segments call the API.
- `✗ task error … refusal`: re-run that slug in realtime.
- Report the cost from each `usage … ≈ $X` line.
- `bin/unify-tags` fails with `rbenv: version '3.1.3' is not installed`: run
  `RBENV_VERSION=3.2.11 ./bin/unify-tags`, then run `sync_pins.py` and steps 11–12
  by hand.

## Review the translations (before step 13)

This step is new; the old workflow committed translations without reviewing
them. Don't commit until it passes.

**1. Mechanical check.** Run it on every en/jp/ko post that differs from HEAD:

```bash
tools/translators/.venv/bin/python tools/translators/review_translations.py
```

It compares each translation to its zh-tw source and checks:
- line count and each line's markdown prefix (heading, list, quote level, indent);
- link and image URLs;
- leftover Chinese, and Japanese kana inside a Korean post;
- empty front matter, and `pin` mismatches.

`translator.py` already repairs indentation drift and paragraphs that start with
"4. " or "+ " (`md_segments.align_lines`), so structural failures here are rare.
When one does come up:
- **Prefix or line count:** re-run `translator.py <lang> <slug> --force`. It
  reuses cached segments and re-sends only the broken ones.
- **Leftover Han:** judge each case. Leave it when it is a proper noun quoted
  on purpose (a YouTube channel, shop or app name), a Japanese station or
  product name, or the very word the post is discussing (e.g. 「出门」 in the
  Xiao AI post). Otherwise re-run that slug.
- **`pin` mismatch:** run `sync_pins.py`.

**2. Claude content review of the new or changed posts** (about $0.5 per post, Batches):

```bash
P=tools/translators/.venv/bin/python
$P tools/translators/review_llm.py <slug> [<slug>…]     # flags problems by line → .review-run/report.md
$P tools/translators/review_llm.py --verify medium      # re-checks each flag at high effort, applies confirmed fixes
```

`--verify` writes confirmed fixes into the translation cache and re-renders only
the post body. Front matter is left alone, because the translated title is the
post's URL. The first-pass reviewer gets many things wrong, so never apply
`report.md` directly: always go through `--verify`.
`.review-run/verify.md` lists what was fixed and the **errors in the zh-tw source**.
Report those to the user to fix on Medium.

**3. Read the new or changed posts.** Read them yourself, starting with the
post(s) this sync added. For each language, look at the title, description,
headings and a few body sections next to the zh-tw source, and check:
- **Facts:** names, numbers, dates, prices, currencies and units match the
  source (e.g. NT$ stays NT$, 9 天 8 夜 → 8泊9日 in jp). Nothing is invented
  or dropped.
- **Products and places:** they are rendered as what they really are, not
  translated literally (哈密瓜冰結 is the Kirin chu-hi; Japanese place names
  use their local spelling).
- **One clean final text:** no self-corrections ("…ではなく…", "아니,
  …") and no translator notes.
- **Register:** jp is です/ます with full-width punctuation; ko is 해요체 with
  no Han or kana; en is natural, not word-for-word.
- **Front matter:** title and description read like headlines, and the
  categories match the site's existing category names.

Fix a bad segment by re-running the slug (`--force`, which reuses the cache).
For a whole post that reads badly, use `--force --no-cache`. Never hand-edit
the en/jp/ko files: the next run of the slug overwrites manual edits.

In the final summary, list each post you reviewed, what you fixed, and any
Han you deliberately left in place.

## Step 13: Commit and push fetched posts

This is the same commit the workflow made: `L10n` and `assets`, message
`Update fetched posts.`, then rebase onto main and push. Also add
`tools/translators/cache`, because the translator's change detection depends on it.

```bash
git add L10n assets tools/translators/cache
git diff --cached --quiet && echo "no changes to commit"
git commit -m "Update fetched posts."
git pull --rebase --autostash origin main
GIT_SSH_COMMAND="ssh -o ServerAliveInterval=15 -o ServerAliveCountMax=20" git push origin HEAD:main
```

Some travel posts carry 1 GB of images or more (`du -sh assets/<slug>`), and a
push that size dies with `Broken pipe`. Commit and push those images first in
chunks of about 120 MB, each commit message marked `[skip ci]`. Then make the
`Update fetched posts.` commit with everything else.

The push triggers `pages.yml`. That workflow deploys zh-tw and dispatches the
shell repos in `vars.SHELL_REPOS` (en, zh-hans, jp, ko). Confirm the result:

```bash
gh run list --workflow pages.yml --limit 1
curl -s https://zhgchg.li/feed.xml | grep -m3 "<title"
```

## Step 14: Open issue for typo / sentence findings

The workflow ran this step even when an earlier step failed (`if: always()`).
Skip it when `.typo-report.json` is missing or reports 0 issues. Otherwise
build the same title and body the workflow used:

```bash
issue_count=$(jq '[.files[].issues | length] | add // 0' .typo-report.json)
file_count=$(jq '.files | length' .typo-report.json)
if [[ "$issue_count" -gt 0 ]]; then
  title="[typo-checker] $(date -u +%Y-%m-%d): ${file_count} 個檔案 / ${issue_count} 處待 review"
  {
    echo "本次 ZMediumToMarkdown 排程在 zh-tw 文章中偵測到下列校對問題，**未自動修改原文**，請 review 後手動處理。"
    echo
    jq -r '.files[] | "## " + .file,
      (.issues[] | "- **[" + (.type // "?") + "]** `" + (.quote // "") + "`"
        + (if (.suggestion // "") != "" then " → `" + .suggestion + "`" else "" end)
        + (if (.reason // "") != "" then " — " + .reason else "" end)), ""' .typo-report.json
    echo; echo "---"; echo
    echo "若有誤判請忽略，並在此 issue 留言以便調整 \`tools/translators/typo_checker.py\` prompt。"
    echo; echo "🔁 Local run: /sync-posts ($(git rev-parse --short HEAD))"
  } > .typo-report.body.md
  gh issue create -R ZhgChgLi/zhgchgli.github.io -t "$title" -F .typo-report.body.md -l typo-checker \
    || gh issue create -R ZhgChgLi/zhgchgli.github.io -t "$title" -F .typo-report.body.md
fi
```

Fix the typos on Medium. The next sync brings the corrections in.

## Known gotchas

- Cloudflare blocks requests to medium.com. `tools/zmtm/browser_request.rb`
  falls back to headless Chrome, so Google Chrome must be installed.
- A 403 on a third-party og:image (kkday and similar) is only a warning. The
  post still converts.
- Translator model: Sonnet 5.5 at effort low (`TRANSLATOR_MODEL` /
  `TRANSLATOR_EFFORT` override it). Haiku was tested and rejected.
- Bulk re-translation (about 10+ posts) when time isn't pressing: use
  `translator.py en,jp,ko --batch tools/translators/.batch-run` for half price.
  Batch mode has no refusal fallback.
