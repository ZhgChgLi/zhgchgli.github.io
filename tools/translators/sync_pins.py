#!/usr/bin/env python3
"""
Make every language's `pin:` follow its zh-tw master.

`pin: true` is written by ZMediumToMarkdown from the post's Medium "pinned"
state, so Medium is the source of truth — but only the zh-tw file is re-fetched.
Translations already on disk are skipped by the translators, so without this a
post unpinned on Medium stays pinned on the other language sites (and a newly
pinned one never shows up there).

Usage:
    python3 tools/translators/sync_pins.py          # fix files in place
    python3 tools/translators/sync_pins.py --check  # report only, exit 1 if out of sync
"""
import glob
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
POSTS = os.path.join(ROOT, "L10n", "posts")
MASTER = "zh-tw"


def front_matter_end(lines):
    if not lines or lines[0].strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return i
    return None


def is_pinned(lines, end):
    return any(l.strip() == "pin: true" for l in lines[1:end])


def main():
    check = "--check" in sys.argv[1:]
    master = {}
    for p in glob.glob(os.path.join(POSTS, MASTER, "**", "*.md"), recursive=True):
        lines = open(p, encoding="utf-8").read().split("\n")
        end = front_matter_end(lines)
        if end is not None:
            master[os.path.relpath(p, os.path.join(POSTS, MASTER))] = is_pinned(lines, end)

    changed = []
    for lang in sorted(os.listdir(POSTS)):
        if lang == MASTER or not os.path.isdir(os.path.join(POSTS, lang)):
            continue
        for rel, want in master.items():
            p = os.path.join(POSTS, lang, rel)
            if not os.path.exists(p):
                continue
            lines = open(p, encoding="utf-8").read().split("\n")
            end = front_matter_end(lines)
            if end is None:
                continue
            pin_rows = [i for i in range(1, end) if lines[i].startswith("pin:")]
            if want == is_pinned(lines, end) and (want or not pin_rows):
                continue
            changed.append(f"{lang}/{rel}: pin → {want}")
            if check:
                continue
            for i in reversed(pin_rows):
                del lines[i]
                end -= 1
            if want:
                lines.insert(end, "pin: true")
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))

    for c in changed:
        print(("✗ " if check else "↻ ") + c)
    print(f"{'out of sync' if check else 'synced'}: {len(changed)} file(s)")
    sys.exit(1 if check and changed else 0)


if __name__ == "__main__":
    main()
