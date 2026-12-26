#!/usr/bin/env python3
"""
Convert zh-tw posts → zh-cn (Simplified Chinese) using OpenCC, a deterministic
lexical converter. No API key, no network.

The body goes through md_segments.py, the same structure-preserving parser the
en/jp translator uses: every source line is written back exactly where it was,
and only the text of each block is converted. Code blocks, inline code, HTML
tags, link URLs and image paths are never touched, so the zh-cn file differs
from the zh-tw one only in its characters.

Only processes a post when its zh-cn target file does NOT exist yet. Use
--force (optionally with slugs) to rebuild.

Usage:
    pip install -r tools/translators/requirements.txt
    python tools/translators/translator_cn.py
    python tools/translators/translator_cn.py --force 0dfba5fca724
"""
import argparse
import concurrent.futures
import os
import sys

import frontmatter
from opencc import OpenCC

import md_segments as mds

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SRC_LANG = "zh-tw"
DST_LANG = "zh-cn"
SUBDIRS = ["zmediumtomarkdown", "ai"]
EXTRA_TAG = "simplified-chinese"


def convert_body(body, client):
    items = mds.parse(body, translate_code=False)
    for seg in mds.segments(items):
        seg.out = "".join(
            chunk if protected else client.convert(chunk)
            for chunk, protected in mds.split_inline_protected(seg.body)
        )
    return mds.render(items)


def process_file(filename, src_dir, dst_dir, force=False):
    src_path = os.path.join(src_dir, filename)
    dst_path = os.path.join(dst_dir, filename)

    if os.path.exists(dst_path) and not force:
        print(f"⏭  exists, skip: {filename}")
        return

    try:
        with open(src_path, "r", encoding="utf-8") as f:
            post = frontmatter.load(f)
    except Exception as e:
        print(f"✗ read failed: {filename} — {e}")
        return

    client = OpenCC("t2s")

    print(f"… converting: {filename}")
    post.content = convert_body(post.content, client)

    if post.get("title"):
        post["title"] = client.convert(post["title"])
    if post.get("description"):
        post["description"] = client.convert(post["description"])

    tags = list(post.get("tags") or [])
    if EXTRA_TAG not in tags:
        tags.append(EXTRA_TAG)
    post["tags"] = tags

    os.makedirs(dst_dir, exist_ok=True)
    with open(dst_path, "w", encoding="utf-8") as f:
        f.write(frontmatter.dumps(post))
    print(f"✓ wrote {dst_path}")


def main():
    parser = argparse.ArgumentParser(description="Convert posts zh-tw → zh-cn via OpenCC.")
    parser.add_argument(
        "posts", nargs="*",
        help="Only process posts whose filename contains one of these (e.g. a slug like 0dfba5fca724)",
    )
    parser.add_argument("--force", action="store_true", help="Rebuild even if the destination file exists")
    args = parser.parse_args()

    for sub in SUBDIRS:
        src_dir = os.path.join(ROOT, "L10n", "posts", SRC_LANG, sub)
        dst_dir = os.path.join(ROOT, "L10n", "posts", DST_LANG, sub)
        if not os.path.isdir(src_dir):
            continue
        files = sorted(f for f in os.listdir(src_dir) if f.endswith(".md") or f.endswith(".markdown"))
        if args.posts:
            files = [f for f in files if any(p in f for p in args.posts)]

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as ex:
            futures = [ex.submit(process_file, f, src_dir, dst_dir, args.force) for f in files]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    fut.result()
                except Exception as e:
                    print(f"✗ task error: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
