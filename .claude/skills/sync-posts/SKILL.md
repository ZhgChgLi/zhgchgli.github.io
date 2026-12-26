---
name: sync-posts
description: Sync the latest Medium posts into the site and translate only new or changed posts into en / jp / ko (plus zh-cn, SEO/FAQ data), then commit and push. Use when the user asks to 更新最新文章、同步 Medium、跑翻譯、補翻譯, or to publish new posts.
---

# Sync Medium posts + translate what changed

GitHub Actions no longer fetches or translates (the workflow lives in
`.github/workflows-disabled/`). It only refreshes stats and rebuilds. All
content work runs locally with this procedure.

## Hard rules

- **Never commit, print or cat `.env`.** To check a key exists:
  `grep -c "^CLAUDE_API_KEY=" .env`. `.env` is gitignored; keep it that way.
- Never `--force` a full re-translation unless the user asks: it costs about $70
  for all three languages.
- Commit and push only what this run produced: posts, assets, and `assets/data/*`.

## 1. Preflight

```bash
grep -cE "^(MEDIUM_COOKIE_UID|MEDIUM_COOKIE_SID|CLAUDE_API_KEY|OPENAI_API_KEY)=" .env   # expect 4
git status -sb | head -3      # start from a clean, up-to-date main
git pull --ff-only
```

## 2. Fetch + translate (one command)

```bash
bin/zmtm-local            # add --no-ai to fetch only
```

It runs these steps:

1. Fetches Medium (`unlist.txt` plus the user feed) into `L10n/posts/zh-tw/zmediumtomarkdown/`.
2. Optimizes photos.
3. Runs a typo check on changed posts.
4. Generates zh-tw SEO/AIO data.
5. Runs `translator.py en|jp|ko`.
6. Runs zh-cn conversion (`translator_cn.py`).
7. Runs `bin/unify-tags`.
8. Generates en/jp/ko SEO/AIO data.

How the translator picks posts: by default it only translates a post that is
**new** (no destination file) or whose **zh-tw body, title or description
changed**. This uses `content_hash` in `tools/translators/cache/<lang>/…json`.
A changed post re-sends only its edited segments. Everything else prints
`⏭ <lang>: N post(s) up to date`.

Run it in the background; long travel posts take minutes. To translate
something specific:

```bash
P=tools/translators/.venv/bin/python
$P tools/translators/translator.py en,jp,ko <slug> --force     # one post, reuses cached segments
$P tools/translators/howto_maker.py ko                          # HowTo data (not in zmtm-local)
```

Many posts at once (about 10 or more), when the user isn't in a hurry: use
`--batch tools/translators/.batch-run` for half price. Batch mode has no refusal
fallback. A post refused with `cyber` has to be re-run in realtime, without
`--batch`.

## 3. Check the output

- Read the run log for these lines:
  - `⚠ wrote … untranslated: N`: a segment was left in Chinese. Grep the
    `✗ kept untranslated` lines. If the cause is a validator false positive,
    fix `tools/translators/md_segments.py` and re-run that slug with `--force`.
    Only the failed segments call the API.
  - `✗ task error … refusal`: re-run that slug in realtime.
- Report the `usage … ≈ $X` cost line to the user.
- Spot-check that the new post's en/jp/ko front matter has a title, categories
  and tags.
- Optional local build: `RBENV_VERSION=3.2.11 bin/lang <lang> build -d /tmp/site-<lang>`.

## 4. Commit + push

New travel posts can carry 1 GB or more of images, and a single push of that
size dies with `Broken pipe`. Push the images in chunks of about 120 MB first,
each commit marked `[skip ci]`. Then push the posts and data in one final
commit, which triggers the deploy:

```bash
export GIT_SSH_COMMAND="ssh -o ServerAliveInterval=15 -o ServerAliveCountMax=20"
du -sh assets/<new-slug>       # small (< ~150 MB)? a single commit is fine
```

The final commit holds:
- `L10n/posts/*/` (zh-tw, zh-cn, en, jp, ko)
- `assets/data/` (seo/aio/howto/photos.json)
- `tools/translators/cache/`

Afterwards:
- Watch `gh run list --workflow pages.yml --limit 1` until it succeeds.
- Confirm the post is live: `curl -s https://zhgchg.li/feed.xml | grep "<title"`.
- The shell repos in `vars.SHELL_REPOS` (en, zh-cn, jp, ko) rebuild
  automatically after the main deploy.

## Known gotchas

- Run ZMediumToMarkdown on rbenv Ruby 3.2.11 or newer; `bin/zmtm-local` picks it.
  Jekyll keeps the repo's own Ruby.
- Cloudflare blocks medium.com requests; `tools/zmtm/browser_request.rb` falls
  back to headless Chrome, so Chrome must be installed.
- A 403 on a third-party og:image (kkday and similar) is only a warning. The
  post still converts.
- Translator model: Sonnet 5.5 at effort low. Haiku was tried and rejected.
