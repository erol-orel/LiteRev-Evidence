#!/usr/bin/env python3
"""The security-header snippet in every block of the nginx site that sets its own add_header.

nginx gives a block the add_header lines of the levels above only when the block sets
none of its own. The site's `/`, `/assets/` and image locations set Cache-Control, Pragma
and Expires, so the five headers deploy.sh puts at http level (step 7) reached neither the
pages nor the bundle: only /api had them, from the API itself (WP-15 review). deploy.sh
runs this on every deploy, on each file of /etc/nginx/sites-enabled:

    nginx_site_headers.py missing --snippet S [--conf-dir D] FILE...
        one line per block (server, location, or `if` in a location) that sets its own
        add_header and does not include S; nothing when every such block has it. Exit 0.
    nginx_site_headers.py add --snippet S [--conf-dir D] FILE
        FILE's text on stdout, with `include S;` put before the first add_header of each
        such block; the text unchanged when there is nothing to add. Exit 1, and nothing on
        stdout, when the file cannot be read or parsed.

It writes no file: deploy.sh writes the text `add` prints, validates it with `nginx -t`,
and puts the previous file back without reloading on a refusal. A block that does not set
its own add_header is never touched (it inherits the http level already), and a block that
already sends one of the snippet's headers itself is left alone (the snippet would send
that header twice): `missing` keeps naming it, for a person to settle. An add_header that
a block takes from one of its own include files counts as its own.

Standard library only, Python 3.8 and later (the server's system Python may run it).
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import os
import sys
from typing import List, NamedTuple, Optional, Set, Tuple

#: The blocks whose own add_header stop the inheritance from the levels above, and where
#: add_header is allowed (an `if` with an add_header can only sit in a location).
BLOCKS = ("server", "location", "if")
#: How deep include files are followed when looking for an add_header.
MAX_INCLUDE_DEPTH = 5


class ParseError(ValueError):
    """The file is not nginx configuration this reader understands."""


class Token(NamedTuple):
    kind: str            # "word", ";", "{" or "}"
    value: str
    start: int           # offset in the text


class Node(NamedTuple):
    words: List[str]
    start: int           # offset of the first word
    children: Optional[List["Node"]]   # None for a simple directive


def _line(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def tokenize(text: str) -> List[Token]:
    """nginx's own reading of a configuration file (ngx_conf_read_token): words, quoted
    strings, `;`, `{` and `}`, comments from a `#` at the start of a word to the end of the
    line. Inside an unquoted word a `}` is part of the word, and so is the `{` of `${`."""
    tokens: List[Token] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
        elif c in ";{}":
            tokens.append(Token(c, c, i))
            i += 1
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise ParseError(f"guillemet non fermé, ligne {_line(text, i)}")
            tokens.append(Token("word", text[i + 1:j], i))
            i = j + 1
        else:
            j = i
            while j < n:
                ch = text[j]
                if ch == "\\":
                    j += 2
                elif ch == "$" and text[j + 1:j + 2] == "{":
                    j += 2
                elif ch in " \t\r\n;{":
                    break
                else:
                    j += 1
            tokens.append(Token("word", text[i:j], i))
            i = j
    return tokens


def parse(text: str) -> Node:
    """The tree of directives: the root holds the top-level ones."""
    root = Node([], 0, [])
    stack = [root]
    words: List[Token] = []
    for tok in tokenize(text):
        if tok.kind == "word":
            words.append(tok)
            continue
        if tok.kind == "}":
            if words or len(stack) == 1:
                raise ParseError(f"« }} » inattendu, ligne {_line(text, tok.start)}")
            stack.pop()
            continue
        if not words:
            raise ParseError(f"« {tok.kind} » inattendu, ligne {_line(text, tok.start)}")
        node = Node([w.value for w in words], words[0].start, [] if tok.kind == "{" else None)
        stack[-1].children.append(node)
        if tok.kind == "{":
            stack.append(node)
        words = []
    if words or len(stack) != 1:
        raise ParseError("fin de fichier inattendue (bloc ou directive non fermé)")
    return root


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
        return fh.read()


class Site:
    """What the snippet and the include files around a site file say."""

    def __init__(self, snippet: str, conf_dir: str) -> None:
        self.snippet = os.path.normpath(snippet)
        self.conf_dir = conf_dir
        try:
            self.names = self.headers_of(parse(_read(snippet)).children)[0]
        except (OSError, ParseError):
            self.names = set()

    def resolve(self, arg: str) -> List[str]:
        """The files an include names: relative to the configuration directory, as nginx
        reads them, and a pattern expanded."""
        pattern = os.path.normpath(os.path.join(self.conf_dir, arg))
        if any(ch in pattern for ch in "*?["):
            return sorted(os.path.normpath(p) for p in glob.glob(pattern))
        return [pattern]

    def is_snippet(self, arg: str) -> bool:
        pattern = os.path.normpath(os.path.join(self.conf_dir, arg))
        return pattern == self.snippet or fnmatch.fnmatchcase(self.snippet, pattern)

    def headers_of(self, children: List[Node], depth: int = 0,
                   seen: Optional[Set[str]] = None) -> Tuple[Set[str], bool]:
        """The header names a list of directives sets (lower case), following its include
        files but not the snippet, and whether it sets any add_header at all."""
        seen = set() if seen is None else seen
        names: Set[str] = set()
        sets_any = False
        for d in children:
            if d.children is not None or not d.words:
                continue
            if d.words[0] == "add_header":
                sets_any = True
                if len(d.words) > 1:
                    names.add(d.words[1].lower())
            elif d.words[0] == "include" and len(d.words) > 1 and depth < MAX_INCLUDE_DEPTH:
                for path in self.resolve(d.words[1]):
                    if path == self.snippet or path in seen:
                        continue
                    seen.add(path)
                    try:
                        sub = parse(_read(path)).children
                    except (OSError, ParseError):
                        continue
                    more, any_more = self.headers_of(sub, depth + 1, seen)
                    names |= more
                    sets_any = sets_any or any_more
        return names, sets_any


class Block(NamedTuple):
    label: str           # "location /assets/"
    line: int
    anchor: int          # where the include goes: before the block's first add_header
    clash: Set[str]      # the snippet's headers the block already sends itself


def blocks_without_snippet(text: str, site: Site) -> List[Block]:
    """Every server, location or `if` block that sets its own add_header (directly or from
    one of its include files) and does not include the snippet."""
    found: List[Block] = []

    def walk(node: Node) -> None:
        for child in node.children or []:
            if child.children is None:
                continue
            if child.words[0] in BLOCKS:
                anchor = None
                names: Set[str] = set()
                has_snippet = False
                for d in child.children:
                    if d.children is not None:
                        continue
                    if d.words[0] == "include" and len(d.words) > 1 and site.is_snippet(d.words[1]):
                        has_snippet = True
                        continue
                    own, sets_any = site.headers_of([d])
                    if sets_any:
                        names |= own
                        if anchor is None:
                            anchor = d.start
                if anchor is not None and not has_snippet:
                    label = " ".join(child.words)
                    if len(label) > 70:
                        label = label[:67] + "..."
                    found.append(Block(label, _line(text, child.start), anchor,
                                       {n for n in names if n in site.names}))
            walk(child)

    walk(parse(text))
    return found


def add_snippet(text: str, site: Site) -> str:
    """The text with `include <snippet>;` before the first add_header of every block that
    needs it and sends none of the snippet's headers itself."""
    newline = "\r\n" if "\r\n" in text else "\n"
    path = site.snippet
    if any(ch in path for ch in " \t;{}#'\""):
        path = '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'
    directive = f"include {path};"
    for block in sorted(blocks_without_snippet(text, site), key=lambda b: b.anchor, reverse=True):
        if block.clash:
            continue
        at = block.anchor
        indent = text[text.rfind("\n", 0, at) + 1:at]
        if indent.strip(" \t") == "":
            insert = directive + newline + indent      # the add_header begins its line
        else:
            insert = directive + " "                   # `location / { add_header ...; }`
        text = text[:at] + insert + text[at:]
    return text


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("missing", "add"))
    parser.add_argument("--snippet", required=True, help="the add_header snippet deploy.sh writes")
    parser.add_argument("--conf-dir", default="/etc/nginx",
                        help="where nginx resolves a relative include (default /etc/nginx)")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):      # a C locale must not break an accent
        sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape")
    site = Site(args.snippet, args.conf_dir)

    if args.mode == "add":
        if len(args.files) != 1:
            parser.error("add takes one file")
        try:
            out = add_snippet(_read(args.files[0]), site)
        except (OSError, ParseError) as exc:
            print(f"{args.files[0]} : {exc}", file=sys.stderr)
            return 1
        sys.stdout.buffer.write(out.encode("utf-8", "surrogateescape"))
        return 0

    for path in args.files:
        try:
            blocks = blocks_without_snippet(_read(path), site)
        except (OSError, ParseError) as exc:
            print(f"{path} : illisible ({exc})")
            continue
        for b in blocks:
            note = ""
            if b.clash:
                note = f" : envoie déjà {', '.join(sorted(b.clash))} lui-même, à régler à la main"
            print(f"{path}:{b.line} {b.label}{note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
