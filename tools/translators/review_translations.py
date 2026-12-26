#!/usr/bin/env python3
"""
Mechanical review of translated posts against their zh-tw source.

Checks every en / jp / ko post that differs from git HEAD (new or modified),
or the posts named on the command line, for problems a reader would notice
but the translator's per-segment validator can miss at file level:

  - body line count differs from the source (structure drifted)
  - a line's markdown prefix changed (heading / list / quote level)
  - link or image URLs differ on a line (order changes are reported as a note)
  - leftover Chinese (any Han for ko; Traditional-only characters for jp;
    Han runs for en)
  - Japanese kana inside a ko post
  - front matter: empty title / categories / tags / description, pin mismatch

Exit code 1 if any file has a hard problem, so it can gate a commit.

Usage:
    python3 tools/translators/review_translations.py             # changed vs HEAD
    python3 tools/translators/review_translations.py 27998dfe11f4 # by slug
    python3 tools/translators/review_translations.py --all        # every post
"""
import glob
import os
import re
import subprocess
import sys

import frontmatter

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
LANGS = ["en", "jp", "ko"]
PREFIX = re.compile(r"^(\s*(?:#+ |[-*+] |\d+\. |> )*)")
URL = re.compile(r"\]\((\S+?)\)")
HAN = re.compile(r"[\u4e00-\u9fff]")
HAN_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30fa\u30fc-\u30ff]")
CODE_FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`]*`")
LINK_TARGET = re.compile(r"\]\([^)]*\)|\{:[^}]*\}|<[^>]+>")


def changed_files():
    out = subprocess.run(
        ["git", "ls-files", "-mo", "--exclude-standard", "--"]
        + [f"L10n/posts/{l}/*.md" for l in LANGS],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.split()
    return [os.path.join(ROOT, p) for p in out]


def prose(line):
    """The part of a line a reader sees as text: no code, URLs or HTML."""
    return LINK_TARGET.sub("", INLINE_CODE.sub("", line))


def review(dst):
    rel = os.path.relpath(dst, os.path.join(ROOT, "L10n", "posts"))
    lang = rel.split(os.sep)[0]
    src = dst.replace(f"{os.sep}{lang}{os.sep}", f"{os.sep}zh-tw{os.sep}", 1)
    if not os.path.exists(src):
        return rel, ["no zh-tw source"], []
    s, d = frontmatter.load(src), frontmatter.load(dst)
    hard, notes = [], []

    for key in ("title", "categories", "tags", "description"):
        if not d.get(key):
            hard.append(f"front matter `{key}` empty")
    if bool(s.get("pin")) != bool(d.get("pin")):
        hard.append(f"pin {d.get('pin')!r} ≠ zh-tw {s.get('pin')!r} (run sync_pins.py)")

    a, b = s.content.split("\n"), d.content.split("\n")
    if len(a) != len(b):
        hard.append(f"body lines {len(b)} ≠ zh-tw {len(a)}")
        return rel, hard, notes

    fence = None
    for i, (x, y) in enumerate(zip(a, b), 1):
        if CODE_FENCE.match(x):
            mark = re.match(r"\s*(`{3,}|~{3,})", x).group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not x.strip()[len(mark):].strip():
                fence = None
        in_code = fence is not None
        px, py = PREFIX.match(x).group(1), PREFIX.match(y).group(1)
        if in_code:
            # Markdown doesn't apply inside a code block: only indentation shows.
            px, py = re.match(r"^[ \t]*", x).group(0), re.match(r"^[ \t]*", y).group(0)
        if px != py or (x.strip() == "") != (y.strip() == ""):
            # "## 一、標題" → "## 1. Title": a Chinese numeral turned into a digit on a
            # heading. Still the same heading — note it, don't fail.
            if px.startswith("#") and re.sub(r"\d+\. $", "", py) == px:
                notes.append(f"L{i} heading numbered")
            else:
                hard.append(f"L{i} markdown prefix: {px!r} → {py!r}")
        ux, uy = URL.findall(x), URL.findall(y)
        if ux != uy:
            (notes if sorted(ux) == sorted(uy) else hard).append(
                f"L{i} link URLs {'reordered' if sorted(ux) == sorted(uy) else 'changed'}"
            )
        if in_code or x == y:
            continue
        text = prose(y)
        if lang == "ko" and HAN.search(text):
            hard.append(f"L{i} Han characters left: {HAN.findall(text)[:6]}")
        elif lang == "en" and HAN_RUN.search(text):
            hard.append(f"L{i} Chinese left: {HAN_RUN.findall(text)[:3]}")
        elif lang == "jp" and HAN_RUN.search(text) and prose(x).strip() == text.strip():
            hard.append(f"L{i} line identical to zh-tw (untranslated?)")
        if lang == "ko" and KANA.search(text):
            hard.append(f"L{i} Japanese kana in Korean: {KANA.findall(text)[:6]}")
    return rel, hard, notes


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--all" in sys.argv:
        files = [f for l in LANGS for f in glob.glob(os.path.join(ROOT, "L10n", "posts", l, "*", "*.md"))]
    elif args:
        files = [f for l in LANGS for f in glob.glob(os.path.join(ROOT, "L10n", "posts", l, "*", "*.md"))
                 if any(a in os.path.basename(f) for a in args)]
    else:
        files = changed_files()
    if not files:
        print("no translated posts to review")
        return

    bad = 0
    for f in sorted(files):
        rel, hard, notes = review(f)
        if hard:
            bad += 1
            print(f"✗ {rel}")
            for h in hard[:12]:
                print(f"    {h}")
            if len(hard) > 12:
                print(f"    … {len(hard) - 12} more")
        else:
            print(f"✓ {rel}" + (f"  ({len(notes)} note(s): {notes[0]})" if notes else ""))
    print(f"\nreviewed {len(files)} file(s): {bad} with problems")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
