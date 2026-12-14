#!/usr/bin/env python3
"""Serial comma check.

Every list of three or more takes a comma before the final conjunction: "red, white, and blue", never "red, white
and blue". This check finds lists that end "A, B and C" or "A, B or C" without the comma before the conjunction.

    python3 check_serial_comma.py                     # every tracked Markdown file
    python3 check_serial_comma.py FILE...             # these files (Markdown rules apply to .md)
    python3 check_serial_comma.py --changed BASE      # only lines added since BASE, in changed Markdown files
    python3 check_serial_comma.py --pr-event          # the pull request title and body in $GITHUB_EVENT_PATH
    python3 check_serial_comma.py --stdin             # text on standard input (a commit message, a draft)
    python3 check_serial_comma.py --fix [FILE...]     # insert the missing commas; review the diff after
    python3 check_serial_comma.py --strict ...        # treat "maybe" findings as failures too

It reads text, not grammar: it skips code, link targets, web addresses, HTML comments, block quotes, and quotations
(their authors' punctuation stays), and it leaves alone a list that goes on after the conjunction ("A, B and C, D"),
where the and/or usually joins words inside one item. So it misses some lists and misreads a few phrases as lists.
A line that is not a list can say so with <!-- serial-comma: not a list -->; never mark a real list. Paths in
.serial-comma-skip (one glob per line) are skipped: only verbatim copies of text the project did not write belong
there. Findings it is sure of (four or more items, or three one-word items) fail with exit 1; a three-item match
with a longer item is printed as "maybe" and does not fail, because such a match is often an aside or a clause.
Each finding is path:line. Standard library only, Python 3.8 or later.
"""
import fnmatch
import json
import os
import re
import subprocess
import sys

IGNORE_MARK = "serial-comma: not a list"
RULE = "Put a comma before the final and/or in every list of three or more."  # SERIAL_COMMA_RULE overrides it

# A list item: one to four words. A word may carry inner dots, slashes, hyphens, apostrophes, plus signs, and
# @ or # (package names, versions, handles), and may be bold or italic.
WORD = r"[*_]{0,2}[\w@#][\w'’./+&@#-]*[*_]{0,2}"
ITEM = rf"{WORD}(?: {WORD}){{0,3}}"
LIST = re.compile(rf"(?<![\w'’.-])((?:{ITEM}, )+)({ITEM}) (and|or) ({WORD})")

# Words that open an introductory phrase or a clause rather than a list item. "However, A and B", "If it fails,
# retry and report", "In 2026, A and B" are not lists.
INTRO = set("""
however also then instead otherwise meanwhile finally first second third next now here there still yes no so thus
hence later earlier again today tomorrow yesterday tonight currently previously similarly likewise conversely
moreover furthermore additionally nevertheless nonetheless alternatively accordingly consequently ideally
fortunately unfortunately notably importantly specifically generally typically usually often sometimes once
if when whenever while whereas where wherever because since although though unless until after before as
in on at by for with without from to into onto upon within during under over above below across through
throughout per via about against among between beyond despite except like near of off outside past toward
towards unlike versus
ok okay well oh hi hello thanks sorry please
""".split())

# Words that, opening the segment after a comma, show a clause or an aside rather than the next list item.
CLAUSE = set("""
which who whom whose where when while whereas that because since although though unless until if so but yet
then and or nor as thus hence however otherwise including such e.g. i.e. etc not except plus once after before
never always only also even just usually often sometimes still already again each both either neither
in on at by for with without from to into onto upon within during under over above below across through
throughout per via about against among between beyond despite like near of off past toward towards versus
""".split())

MONTHS = set("""january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec""".split())


def bare(word):
    return word.strip("*_").lower()


def scrub(line):
    """Blank out what is not prose, keeping columns so a reader can find the spot."""
    def blank(m):
        return " " * len(m.group(0))
    line = re.sub(r"<!--.*?--!?>", blank, line, flags=re.DOTALL)  # HTML comments, including the "--!>" ending
    line = re.sub(r"`+[^`]*`+", blank, line)
    line = re.sub(r"\]\([^)]*\)", "]", line)                      # link targets
    line = re.sub(r"“[^”]*”|(?<![\w])\"[^\"]*\"", blank, line)        # quotations keep their author's punctuation
    line = re.sub(r"<https?://[^>]*>|https?://\S+", blank, line)   # web addresses
    line = re.sub(r"<[^>]+>", blank, line)                         # HTML tags
    line = re.sub(r"\[([^\]]*)\]", r"\1", line)                     # link text stays prose
    line = re.sub(r"\*\*|__|(?<!\w)[*_]|[*_](?!\w)", "", line)        # emphasis markers
    return line


def prose_lines(text, markdown=True):
    """Yield (line number, prose) for the lines worth checking."""
    fence = None
    front = False
    for n, raw in enumerate(text.splitlines(), 1):
        if markdown:
            if n == 1 and raw.strip() == "---":
                front = True
                continue
            if front:
                if raw.strip() == "---":
                    front = False
                    continue
                m = re.match(r"^\s*(?:description|summary|title):\s*(.*)$", raw)
                if m:
                    yield n, raw, scrub(m.group(1).strip("'\">|- "))
                continue
            m = re.match(r"^\s*(`{3,}|~{3,})", raw)
            if m:
                tok = m.group(1)[0] * 3
                if fence is None:
                    fence = tok
                elif m.group(1).startswith(fence):
                    fence = None
                continue
            if fence or re.match(r"^\s*>", raw) or re.match(r"^( {4,}|\t)\S", raw) and not re.match(r"^\s*([-*+]|\d+\.)\s", raw):
                continue
        yield n, raw, scrub(raw)


def clauses(prose):
    """Split a line into stretches a list cannot cross: table cells, sentences, and parentheticals."""
    for cell in re.split(r"\s\|\s|^\||\|$", prose):
        for part in re.split(r"(?<=[.!?:;])\s+|[()\[\]{}—–]|\s-\s|\s/\s", cell):
            part = re.sub(r"^\s*(?:#{1,6}\s+|[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)", "", part)  # heading and list markers
            part = part.strip(" *_\"'“”‘’")
            if part:
                yield part


def findings(prose):
    """Return (matched text, last word before the conjunction, conjunction, next word) for each list missing its comma."""
    out = []
    num = re.compile(r"[\d:./-]+")
    for part in clauses(prose):
        for m in LIST.finditer(part):
            head, last_before, conj, after = m.group(1), m.group(2), m.group(3), m.group(4)
            items = [i for i in head.split(", ") if i] + [last_before]
            first_words = [bare(w) for w in items[0].split()]
            before = part[:m.start()].strip()
            # The list goes on after the conjunction ("A, B and C, D"): the and/or joins words inside one item.
            if re.match(r"(?: [\w'’./+&@#-]+){0,3},", part[m.end():]):
                continue
            if len(items) == 2:
                # One comma only ("A, B and C"): rule out introductory words, phrases, and clauses ("If it fails,
                # stop and report"), and dates.
                if first_words[0] in INTRO and not before:
                    continue
                if "," not in before and bare(part.split()[0]) in INTRO:
                    continue
                if re.fullmatch(r"\d{1,2}", first_words[-1]) and re.fullmatch(r"\d{4}", bare(items[1].split()[0])):
                    continue  # "December 7, 2026 and later"
                if first_words[-1] in MONTHS:
                    continue
                # Coordinate adjectives ("a dependency-free, byte-exact parser and writer", "in small, green commits
                # and push"): one lowercase word after an article or preposition, then a longer phrase.
                lead = [bare(w) for w in (first_words[:-1] or before.split()[-1:])]
                if (lead and lead[-1] in {"a", "an", "the"} | INTRO and items[0].split()[-1].strip("*_").islower()
                        and len(last_before.split()) >= 2):
                    continue
            # Dates and numbers joined after a name ("Ada, 2026-11-15 and 2026-11-16") are not one list.
            if num.fullmatch(bare(last_before.split()[-1])) and num.fullmatch(bare(after)) and not num.fullmatch(first_words[-1]):
                continue
            # An item that opens with a clause word or a preposition is an aside, not the next list item.
            if any(bare(i.split()[0]) in CLAUSE for i in items[1:]):
                continue
            out.append((m.group(0), last_before.split()[-1], conj, after, certain(items, after)))
    return out


def certain(items, after):
    """True when the match is surely a list: four or more items ("A, B, C and D"), or three one-word items that are
    not numbers ("pick red, white and blue": only the first item's last word counts, since words before it may not
    belong to the list). A three-item match with a longer item ("Page 32, shared sync and backup",
    "house rules, Ada 2026-11-22 and 2026-12-09") is often an aside or a clause, so it is reported as a warning
    to read rather than a failure."""
    if bare(after) in CLAUSE:
        return False  # "A, B and with C": the and/or likely joins a clause, not a last item
    if len(items) >= 3:
        return True
    words = [items[0].split()[-1]] + [w for i in items[1:] for w in i.split()] + [after]
    return len(words) == 3 and not any(re.search(r"\d", w) for w in words)


def skipped_paths():
    """Paths listed in .serial-comma-skip (one glob per line, # comments): verbatim copies of text the project did not
    write, or mirrors corrected at their source. Never a path for the project's own writing."""
    try:
        lines = open(".serial-comma-skip", encoding="utf-8").read().splitlines()
    except OSError:
        return []
    return [l.split("#", 1)[0].strip() for l in lines if l.split("#", 1)[0].strip()]


def is_skipped(path, globs):
    return any(fnmatch.fnmatch(path, g) or path.startswith(g.rstrip("*").rstrip("/") + "/") for g in globs)


def check_text(text, label, markdown=True, only=None):
    """Findings as (line number, message, fix) where fix is (last word, conjunction, next word)."""
    bad = []
    for n, raw, prose in prose_lines(text, markdown):
        if IGNORE_MARK in raw or (only is not None and n not in only):
            continue
        for hit, last, conj, after, sure in findings(prose):
            bad.append((n, f"{label}:{n}: no serial comma: “{hit}”", (last, conj, after), sure))
    return bad


def fix_line(line, last, conj, after):
    """Insert the comma after `last`, keeping any closing emphasis, code, or link markup that follows it."""
    pat = re.compile(re.escape(last.strip("*_")) + r"((?:[*_`]|\]\([^)]*\))*) (" + conj + r") ")
    for m in pat.finditer(line):
        if line[m.end():].lstrip("*_[`").startswith(after.strip("*_")):
            return line[:m.end(1)] + "," + line[m.end(1):]
    return line


def added_lines(base, path):
    """Line numbers this branch added or changed in `path`, compared with `base`."""
    diff = subprocess.run(["git", "diff", "-U0", "--no-color", f"{base}...HEAD", "--", path], capture_output=True,
                          text=True, check=True).stdout
    lines = set()
    for m in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
        lines.update(range(start, start + count))
    return lines


def main(argv):
    base = None
    if "--changed" in argv:
        i = argv.index("--changed")
        if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
            sys.exit("--changed needs a base, such as origin/main")
        base = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    args = [a for a in argv if not a.startswith("--")]
    fix = "--fix" in argv
    strict = "--strict" in argv
    report = []  # (message, certain)
    if "--pr-event" in argv:
        event = json.load(open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8"))
        pr = event.get("pull_request") or {}
        report += [(b[1], b[3]) for b in check_text(pr.get("title") or "", "pull request title", markdown=False)]
        report += [(b[1], b[3]) for b in check_text(pr.get("body") or "", "pull request body")]
        what = "the pull request title and body"
    elif "--stdin" in argv:
        report += [(b[1], b[3]) for b in check_text(sys.stdin.read(), "stdin")]
        what = "standard input"
    else:
        files = args
        if not files:
            cmd = ["git", "diff", "--name-only", "-z", "--diff-filter=AMR", f"{base}...HEAD"] if base else ["git", "ls-files", "-z"]
            files = subprocess.run(cmd + ["--", "*.md", "*.markdown"], capture_output=True, text=True,
                                   check=True).stdout.split("\0")
        globs = skipped_paths()
        files = [f for f in files if f and not is_skipped(f, globs)]
        for f in files:
            text = open(f, encoding="utf-8", errors="replace").read()
            only = added_lines(base, f) if base else None
            bad = check_text(text, f, markdown=f.lower().endswith((".md", ".markdown")), only=only)
            if fix and bad:
                lines = text.split("\n")
                for n, _, (last, conj, after), sure in bad:
                    if sure or strict:
                        lines[n - 1] = fix_line(lines[n - 1], last, conj, after)
                open(f, "w", encoding="utf-8").write("\n".join(lines))
            report += [(b[1], b[3]) for b in bad]
        what = f"{len(files)} file(s)" + (f", lines changed since {base}" if base else "")
    errors = [m for m, sure in report if sure or strict]
    maybes = [m for m, sure in report if not (sure or strict)]
    annotate = os.environ.get("GITHUB_ACTIONS") == "true"
    for line in errors:
        print(f"::error::{line}" if annotate else line)
    for line in maybes:
        print(f"::warning::maybe {line}" if annotate else f"maybe {line}")
    print(f"{len(errors)} list(s) without a serial comma in {what}" + (" (commas inserted: review the diff)" if fix else "")
          + (f"; {len(maybes)} more that may be lists (warnings: add the comma if it is a list, otherwise leave it)"
             if maybes else "")
          + ". " + os.environ.get("SERIAL_COMMA_RULE", RULE))
    return 1 if errors and not fix else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
