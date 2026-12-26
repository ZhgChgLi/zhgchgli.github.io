#!/usr/bin/env python3
"""
Content review of en / jp / ko translations by Claude, against the zh-tw source.

review_translations.py checks structure. This script checks meaning: each
translated post is sent with its source to Claude, which lists only real
problems: mistranslation, omission, invented content, wrong facts, numbers,
names or units, self-corrections, untranslated text, wrong register. Source and
translation share line numbers (the translator keeps them line-for-line), so each
issue points at a line. Long posts are reviewed in windows of WINDOW lines.

Runs on the Message Batches API (half price), resumable like translator.py --batch:
re-run the same command after an interruption.

Usage:
    python3 tools/translators/review_llm.py --estimate              # token/cost estimate, no requests
    python3 tools/translators/review_llm.py                         # all posts, all languages
    python3 tools/translators/review_llm.py ko 27998dfe11f4         # one language / slug filter
    python3 tools/translators/review_llm.py --fix high              # re-translate segments flagged high

Output: tools/translators/.review-run/report.json and report.md
"""
import argparse
import glob
import json
import os
import re
import sys

import anthropic
import frontmatter

sys.path.insert(0, os.path.dirname(__file__))
import translator as T  # noqa: E402  (reuses env loading, batch store, usage, JSON parsing)

ROOT = T.ROOT
RUN_DIR = os.path.join(os.path.dirname(__file__), ".review-run")
LANGS = ["en", "jp", "ko"]
LANG_NAME = {"en": "English", "jp": "Japanese", "ko": "Korean"}
WINDOW = 400
EFFORT = os.getenv("REVIEW_EFFORT") or "medium"
SEVERITIES = ["high", "medium", "low"]

SYSTEM = """You are a senior bilingual editor reviewing a {lang} translation of a Traditional Chinese (Taiwan) blog post by a Taiwanese iOS developer (tech articles and travel journals).

You get the source and the translation as numbered lines; line N of the translation translates line N of the source. Code blocks, URLs, image paths and markdown syntax are kept as-is on purpose — do not review them.

Report ONLY real problems a native {lang} reader or the author would want fixed:
- mistranslation: the meaning differs from the source
- omission: information in the source is missing
- addition: content not in the source was added or invented
- fact: a number, date, price, currency, unit, duration or name changed (e.g. NT$ → ¥, 9 days 8 nights miscounted)
- name: a product, place, person, app or brand rendered wrongly (literal translation of a proper noun, wrong local spelling)
- self_correction: the translation contains a correction or note to itself ("X — no, Y", "…ではなく…", translator notes)
- untranslated: Chinese left where it should have been translated (proper nouns quoted on purpose are fine)
- register: wrong tone for the site ({register})
- source: the SOURCE itself has an error (author typo, contradicting numbers) that the translation faithfully kept — report it so the author can fix the original, with severity "low"

Do not report: stylistic preferences, acceptable paraphrases, markdown/code, or anything you are not confident about. If while writing an issue you conclude it is not actually a problem, leave it out entirely. A translation that adds the real-world identity of something (e.g. 哈密瓜冰結 → Kirin Hyoketsu melon chu-hi, 珍珠島 → Mikimoto Pearl Island) is correct, not an addition. An empty list is a good answer.

Severity:
- high: a reader is misinformed (wrong meaning, fact, number, name) or the text is broken
- medium: noticeable but not misleading (omitted nuance, awkward to the point of unclear, register slip)
- low: minor

Return JSON only:
{{"issues": [{{"line": <int, or "title" / "description">, "severity": "high|medium|low", "type": "<one of the types above>", "problem": "<what is wrong, in Traditional Chinese, one sentence>", "suggestion": "<corrected {lang} text for that line or phrase>"}}]}}"""

REGISTER = {
    "en": "natural, friendly first-person blog English — not word-for-word",
    "jp": "です/ます polite form, full-width Japanese punctuation",
    "ko": "해요체 polite informal form; no Chinese characters (Hanja) and no Japanese kana",
}


def numbered(lines, start, end):
    return "\n".join(f"{i + 1}: {lines[i]}" for i in range(start, end))


def build_requests(lang_filter, slug_filter):
    """Yield (key, meta, params) for every review window."""
    for src in sorted(glob.glob(os.path.join(ROOT, "L10n", "posts", "zh-tw", "*", "*.md"))):
        fname = os.path.basename(src)
        if slug_filter and not any(s in fname for s in slug_filter):
            continue
        for lang in lang_filter:
            dst = src.replace(f"{os.sep}zh-tw{os.sep}", f"{os.sep}{lang}{os.sep}", 1)
            if not os.path.exists(dst):
                continue
            s, d = frontmatter.load(src), frontmatter.load(dst)
            a, b = s.content.split("\n"), d.content.split("\n")
            if len(a) != len(b):
                continue   # structure problem: review_translations.py reports it
            for start in range(0, len(a), WINDOW):
                end = min(start + WINDOW, len(a))
                head = ""
                if start == 0:
                    head = (f"title: {s.get('title', '')}\n => {d.get('title', '')}\n"
                            f"description: {s.get('description', '')}\n => {d.get('description', '')}\n\n")
                user = (f"{head}SOURCE (zh-TW), lines {start + 1}-{end}:\n{numbered(a, start, end)}\n\n"
                        f"TRANSLATION ({LANG_NAME[lang]}), lines {start + 1}-{end}:\n{numbered(b, start, end)}")
                params = {
                    "model": T.MODEL,
                    "max_tokens": 16000,
                    "output_config": {"effort": EFFORT},
                    "system": SYSTEM.format(lang=LANG_NAME[lang], register=REGISTER[lang]),
                    "messages": [{"role": "user", "content": user}],
                }
                key = T.hashlib.sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                meta = {"lang": lang, "file": os.path.relpath(dst, ROOT), "src": os.path.relpath(src, ROOT),
                        "start": start + 1, "end": end}
                yield key, meta, params


def estimate(reqs, client):
    sample = reqs[:: max(1, len(reqs) // 6)][:6]
    ratio_tok, ratio_chr = 0, 0
    for _, _, p in sample:
        n = client.messages.count_tokens(model=p["model"], system=p["system"], messages=p["messages"]).input_tokens
        ratio_tok += n
        ratio_chr += len(p["system"]) + len(p["messages"][0]["content"])
    total_chars = sum(len(p["system"]) + len(p["messages"][0]["content"]) for _, _, p in reqs)
    tin = total_chars * ratio_tok / ratio_chr
    tout = len(reqs) * 2500      # thinking at effort medium + the issue list
    pin, pout = T.PRICES[T.MODEL]
    cost = (tin * pin + tout * pout) / 2 / 1e6
    print(f"{len(reqs)} request(s), ~{tin / 1e6:.1f}M input tokens, ~{tout / 1e6:.1f}M output (assumed) "
          f"→ ≈ ${cost:.2f} on Batches (effort={EFFORT})")


def write_report(reqs, store):
    issues, failed = [], []
    for key, meta, _ in reqs:
        row = store.results.get(key)
        if not row or row.get("error") or row.get("stop_reason") == "refusal":
            failed.append({**meta, "why": (row or {}).get("error") or (row or {}).get("stop_category") or "missing"})
            continue
        try:
            data = T._parse_json_object(row["text"])
        except Exception:
            failed.append({**meta, "why": "unparseable"})
            continue
        for it in data.get("issues") or []:
            if it.get("severity") not in SEVERITIES:
                continue
            line = it.get("line")
            if isinstance(line, int) and not (meta["start"] <= line <= meta["end"]):
                continue
            issues.append({**{k: meta[k] for k in ("lang", "file", "src")}, **it})
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(os.path.join(RUN_DIR, "report.json"), "w", encoding="utf-8") as f:
        json.dump({"issues": issues, "failed": failed}, f, ensure_ascii=False, indent=1)

    by_sev = {s: [i for i in issues if i["severity"] == s] for s in SEVERITIES}
    with open(os.path.join(RUN_DIR, "report.md"), "w", encoding="utf-8") as f:
        f.write(f"# Translation review\n\n{len(issues)} issue(s): "
                + ", ".join(f"{s} {len(v)}" for s, v in by_sev.items()) + f"; {len(failed)} window(s) failed\n\n")
        for sev in SEVERITIES:
            if not by_sev[sev]:
                continue
            f.write(f"## {sev}\n\n")
            for i in sorted(by_sev[sev], key=lambda x: (x["file"], str(x.get("line")))):
                f.write(f"- `{i['file']}` L{i.get('line')} [{i.get('type')}] {i.get('problem')}"
                        f"  \n  → {i.get('suggestion', '')}\n")
            f.write("\n")
    print(f"report: {len(issues)} issue(s) " + ", ".join(f"{s} {len(v)}" for s, v in by_sev.items())
          + f"; {len(failed)} failed → {os.path.relpath(RUN_DIR, ROOT)}/report.md")


VERIFY_SYSTEM = """You are the final editor of a {lang} translation of a Traditional Chinese (Taiwan) blog post. A first-pass reviewer flagged possible problems in one segment. Reviewers are often wrong: verify each claim yourself against the source before changing anything.

Placeholders like ](:1:) (link targets) and ⟦c1⟧ (code spans) must stay exactly as they are, the same set and count, and the segment must keep its number of lines and its markdown markers.

Change the translation only where the source proves it wrong (meaning, fact, number, name, omission, invented content, self-correction, untranslated text, clearly wrong register for: {register}). Keep everything else as it is — do not restyle. Adding the real-world identity of a thing (哈密瓜冰結 → Kirin Hyoketsu chu-hi) is fine. If the source itself is wrong, translate it faithfully and say so in "source_error".

Return JSON only:
{{"verdict": "fix" | "keep", "translation": "<the full corrected segment when verdict is fix, else empty>", "reason": "<one sentence in Traditional Chinese>", "source_error": "<empty, or what is wrong in the source, in Traditional Chinese>"}}"""

PLACEHOLDER = re.compile(r"\]\(:\d+:\)|⟦c\d+⟧")


def _segment_jobs(min_severity):
    """Group report issues by (lang, post, segment) with the cached translation."""
    report = json.load(open(os.path.join(RUN_DIR, "report.json"), encoding="utf-8"))
    keep = SEVERITIES[: SEVERITIES.index(min_severity) + 1]
    jobs, posts = {}, {}
    for it in report["issues"]:
        line = it.get("line")
        if it["severity"] not in keep or it.get("type") == "source" or not isinstance(line, int):
            continue
        if "誤報" in (it.get("problem") or ""):
            continue
        src = os.path.join(ROOT, it["src"])
        if src not in posts:
            body = frontmatter.load(src).content
            posts[src] = (body, T.mds.segments(T.mds.parse(body)))
        body, segs = posts[src]
        seg = next((g for g in segs if g.line <= line - 1 < g.line + g.body.count("\n") + 1), None)
        if seg is None or seg.kind == "code":
            continue
        sub, fname = src.split(os.sep)[-2:]
        cache = T.load_cache(T.cache_path(it["lang"], sub, fname)) or {}
        cur = (cache.get("translations") or {}).get(seg.key)
        if not cur:
            continue
        k = (it["lang"], it["src"], seg.key)
        job = jobs.setdefault(k, {"lang": it["lang"], "src": it["src"], "sub": sub, "fname": fname,
                                  "key": seg.key, "current": cur, "line": seg.line, "issues": [],
                                  "context": "\n".join(body.split("\n")[max(0, seg.line - 3): seg.line + seg.body.count("\n") + 4])})
        job["issues"].append(f"[{it['severity']}/{it.get('type')}] {it.get('problem')} (suggested: {it.get('suggestion', '')})")
    return list(jobs.values())


def rerender_body(lang, src):
    """Rebuild only the BODY of a translated post from its cache. Front matter
    (title, description, tags…) is left byte-for-byte as it is: re-running
    translator.py would regenerate the SEO title, and that title is the URL."""
    sub, fname = src.split(os.sep)[-2:]
    dst = src.replace(f"{os.sep}zh-tw{os.sep}", f"{os.sep}{lang}{os.sep}", 1)
    cache = T.load_cache(T.cache_path(lang, sub, fname)) or {}
    tr = cache.get("translations") or {}
    source = frontmatter.load(src).content
    items = T.mds.parse(source)
    for seg in T.mds.segments(items):
        if seg.key in tr:
            seg.out = tr[seg.key]
    body = T.mds.align_lines(source, T.mds.render(items))
    raw = open(dst, encoding="utf-8").read()
    old = frontmatter.loads(raw).content
    if old and old in raw and body.count("\n") == old.count("\n"):
        with open(dst, "w", encoding="utf-8") as f:
            f.write(raw.replace(old, body, 1))
    else:
        print(f"✗ could not re-render {os.path.relpath(dst, ROOT)} safely — left unchanged")


def verify(min_severity, client):
    jobs = _segment_jobs(min_severity)
    vdir = os.path.join(RUN_DIR, "verify")
    T.BATCH = store = T.BatchStore(vdir)
    state = store.load_state()
    reqs = []
    for j in jobs:
        user = (f"Surrounding source (context only):\n{T.mds.context_text(j['context'])}\n\n"
                f"SOURCE segment:\n{j['key']}\n\nCURRENT {LANG_NAME[j['lang']]} translation:\n{j['current']}\n\n"
                "Flagged by the reviewer:\n" + "\n".join(f"- {x}" for x in j["issues"]))
        params = {"model": T.MODEL, "max_tokens": 16000, "output_config": {"effort": "high"},
                  "system": VERIFY_SYSTEM.format(lang=LANG_NAME[j["lang"]], register=REGISTER[j["lang"]]),
                  "messages": [{"role": "user", "content": user}]}
        key = T.hashlib.sha256(json.dumps(params, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        reqs.append((key, j, params))
    print(f"{len(jobs)} segment(s) to verify")
    for _ in range(4):
        for k, _, p in reqs:
            store.get(k, p)
        if not store.pending and not state["in_flight"]:
            break
        T.submit_and_wait(client, store, state)

    fixed, kept, bad, source_errors, todo = [], 0, [], [], {}
    for k, j, _ in reqs:
        row = store.results.get(k)
        try:
            v = T._parse_json_object(row["text"])
        except Exception:
            bad.append(j); continue
        if v.get("source_error"):
            source_errors.append((j["src"], j["line"] + 1, v["source_error"]))
        new = (v.get("translation") or "").strip("\n")
        if v.get("verdict") != "fix" or not new or new == j["current"]:
            kept += 1; continue
        if (sorted(PLACEHOLDER.findall(new)) != sorted(PLACEHOLDER.findall(j["current"]))
                or new.count("\n") != j["current"].count("\n")):
            bad.append(j); continue
        cp = T.cache_path(j["lang"], j["sub"], j["fname"])
        cache = T.load_cache(cp)
        cache["translations"][j["key"]] = new
        T.save_cache(cp, cache)
        fixed.append((j, new, v.get("reason", "")))
        todo.setdefault(j["lang"], set()).add(j["fname"][11:-3])

    for (lang, src) in sorted({(j["lang"], j["src"]) for j, _, _ in fixed}):
        rerender_body(lang, os.path.join(ROOT, src))
    print(f"→ re-rendered {len({(j['lang'], j['src']) for j, _, _ in fixed})} post(s) from the corrected cache")

    with open(os.path.join(RUN_DIR, "verify.md"), "w", encoding="utf-8") as f:
        f.write(f"# Verified fixes\n\n{len(fixed)} fixed, {kept} kept as is, {len(bad)} rejected (placeholder/line drift or unparseable)\n\n")
        for j, new, why in fixed:
            f.write(f"- `{j['lang']}` `{j['fname']}` L{j['line'] + 1}: {why}\n  - before: {j['current'][:200]}\n  - after: {new[:200]}\n")
        f.write("\n# Errors in the zh-tw source (fix on Medium)\n\n")
        for src, line, what in sorted(set(source_errors)):
            f.write(f"- `{src}` L{line}: {what}\n")
    print(f"verify: {len(fixed)} fixed, {kept} kept, {len(bad)} rejected, {len(set(source_errors))} source error(s) "
          f"→ {os.path.relpath(RUN_DIR, ROOT)}/verify.md")
    print(T.usage_report())


def fix(min_severity):
    """Drop the flagged segments from the translation cache and re-translate those
    posts: only the dropped segments are sent again."""
    report = json.load(open(os.path.join(RUN_DIR, "report.json"), encoding="utf-8"))
    keep = SEVERITIES[: SEVERITIES.index(min_severity) + 1]
    todo = {}
    for it in report["issues"]:
        if it["severity"] not in keep:
            continue
        lang, src = it["lang"], os.path.join(ROOT, it["src"])
        sub, fname = src.split(os.sep)[-2:]
        cp = T.cache_path(lang, sub, fname)
        cache = T.load_cache(cp)
        if not cache:
            continue
        line = it.get("line")
        if isinstance(line, int):
            text = frontmatter.load(src).content.split("\n")[line - 1].strip()
            drop = [k for k in cache.get("translations", {}) if text and text in k]
            for k in drop:
                del cache["translations"][k]
        elif line in ("title", "description"):
            cache["brief"] = None          # SEO title/description are re-derived from a fresh brief
        T.save_cache(cp, cache)
        todo.setdefault(lang, set()).add(fname[11:-3])
    for lang, slugs in todo.items():
        print(f"→ {lang}: re-translating {len(slugs)} post(s)")
        os.system(f"{sys.executable} {os.path.join(os.path.dirname(__file__), 'translator.py')} {lang} "
                  + " ".join(sorted(slugs)) + " --force")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("filters", nargs="*", help="language codes and/or slug fragments")
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument("--fix", choices=SEVERITIES, help="re-translate segments flagged at this severity or worse")
    ap.add_argument("--verify", choices=SEVERITIES,
                    help="verify issues at this severity or worse, apply confirmed fixes through the cache")
    args = ap.parse_args()
    if args.fix:
        return fix(args.fix)

    langs = [f for f in args.filters if f in LANGS] or LANGS
    slugs = [f for f in args.filters if f not in LANGS]
    key = os.getenv("CLAUDE_API_KEY") or os.getenv("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("✗ Missing CLAUDE_API_KEY")
    client = anthropic.Anthropic(api_key=key, max_retries=5, timeout=300)
    if args.verify:
        return verify(args.verify, client)
    reqs = list(build_requests(langs, slugs))
    if args.estimate:
        return estimate(reqs, client)

    T.BATCH = store = T.BatchStore(RUN_DIR)
    state = store.load_state()
    for _ in range(4):
        for k, _, p in reqs:
            store.get(k, p)       # queues anything without a stored result
        if not store.pending and not state["in_flight"]:
            break
        print(f"── {len(store.pending)} review request(s) to send")
        T.submit_and_wait(client, store, state)
    write_report(reqs, store)
    print(T.usage_report())


if __name__ == "__main__":
    main()
