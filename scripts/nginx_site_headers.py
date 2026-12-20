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

    nginx_site_headers.py proxy [--conf-dir D] [--port P] NGINX_CONF
        what nginx sends the API (WP-15 review, the proxy the API trusts): one line per
        proxy_pass that reaches port P (directly or through an upstream), read from the
        main file down through every include, with the X-Forwarded-For and
        X-Forwarded-Proto it sets, inherited as nginx inherits proxy_set_header (a level
        that sets one sets them all). `OK` when X-Forwarded-For puts the address nginx sees
        last, where the API's client_ip reads it; `ATTENTION` otherwise; `NOTE` when
        nothing was found or a file could not be read. Exit 0, or 1 when NGINX_CONF itself
        cannot be read. It prints no other directive and no other header's value.

    nginx_site_headers.py demo --snippet L --root R [--conf-dir D] FILE
        FILE's text on stdout, with `include L;` put before the first location of each
        server block whose `root` is R and that has no location of its own for /demo/ and
        does not include L yet; the text unchanged when there is nothing to add. L is the
        `location ^~ /demo/` deploy.sh writes (the demo video revalidated instead of
        no-store, its subtitles served as text/vtt). A server block that already has its own
        /demo/ location is named on stderr and left alone. Exit 1, and nothing on stdout,
        when the file cannot be read or parsed.

Standard library only, Python 3.8 and later (the server's system Python may run it).
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import os
import sys
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

#: The blocks whose own add_header stop the inheritance from the levels above, and where
#: add_header is allowed (an `if` with an add_header can only sit in a location).
BLOCKS = ("server", "location", "if")
#: How deep include files are followed when looking for an add_header.
MAX_INCLUDE_DEPTH = 5
#: The request headers `proxy` reports: the first is the one client_ip reads (api/core.py).
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-proto")
#: The X-Forwarded-For values that put the address nginx sees in the last place, the one a
#: client cannot write.
TRUSTED_FORWARDED_FOR = ("$proxy_add_x_forwarded_for", "$remote_addr")
#: Blocks whose proxy_pass is not an HTTP proxy to the API, or holds no request at all.
NOT_HTTP_PROXY = ("upstream", "stream", "events", "map", "types", "geo", "split_clients")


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


def _include_directive(site: Site) -> str:
    """`include <snippet>;`, the path quoted when nginx would otherwise misread it."""
    path = site.snippet
    if any(ch in path for ch in " \t;{}#'\""):
        path = '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"include {path};"


def add_snippet(text: str, site: Site) -> str:
    """The text with `include <snippet>;` before the first add_header of every block that
    needs it and sends none of the snippet's headers itself."""
    newline = "\r\n" if "\r\n" in text else "\n"
    directive = _include_directive(site)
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


# ── demo: the location of the demo video, included in the site's server block ──────

def _norm_root(path: str) -> str:
    return os.path.normpath(path).rstrip("/") or "/"


def add_demo_location(text: str, site: Site, root: str) -> Tuple[str, List[str]]:
    """The text with `include <location file>;` before the first location of every server
    block that serves `root`, and the server blocks left alone because they have their own
    /demo/ location (nginx -t would refuse a second one)."""
    newline = "\r\n" if "\r\n" in text else "\n"
    directive = _include_directive(site)
    want = _norm_root(root)
    anchors: List[int] = []
    left: List[str] = []

    def walk(node: Node) -> None:
        for child in node.children or []:
            if child.children is None:
                continue
            if child.words[0] == "server":
                simple = [d for d in child.children if d.children is None]
                serves = any(d.words[0] == "root" and len(d.words) > 1 and _norm_root(d.words[1]) == want
                             for d in simple)
                has = any(d.words[0] == "include" and len(d.words) > 1 and site.is_snippet(d.words[1])
                          for d in simple)
                locations = [d for d in child.children if d.children is not None and d.words[0] == "location"]
                own = [d for d in locations if any(w.rstrip("/") == "/demo" for w in d.words[1:])]
                if serves and not has:
                    if own:
                        left.append(f"{_line(text, own[0].start)} {' '.join(own[0].words)}")
                    elif locations:
                        anchors.append(locations[0].start)
            else:
                walk(child)

    walk(parse(text))
    for at in sorted(anchors, reverse=True):
        indent = text[text.rfind("\n", 0, at) + 1:at]
        insert = directive + (newline + indent if indent.strip(" \t") == "" else " ")
        text = text[:at] + insert + text[at:]
    return text, left


# ── proxy: what nginx tells the API about its client ────────────────────────────────

class Placed(NamedTuple):
    """A directive or a block, with the file it was read from (an include splices files)."""
    node: Node
    path: str
    text: str
    depth: int           # how many includes deep

    @property
    def where(self) -> str:
        return f"{self.path}:{_line(self.text, self.node.start)}"


class Proxied(NamedTuple):
    where: str           # the proxy_pass, file:line
    label: str           # the block it sits in, "location /api/"
    target: str          # the proxy_pass URL
    headers: Dict[str, List[Tuple[str, str]]]   # a PROXY_HEADERS name -> [(value, file:line)]


def expand(site: Site, children: List[Node], path: str, text: str, depth: int,
           unread: List[str]) -> List[Placed]:
    """A block's directives with its include files spliced in where they stand, as nginx
    reads them. A file that cannot be read or parsed is skipped, and said in `unread`."""
    out: List[Placed] = []
    for d in children:
        if d.children is None and d.words[0] == "include" and len(d.words) > 1:
            if depth >= MAX_INCLUDE_DEPTH:
                unread.append(f"{path} : inclusions au-delà de {MAX_INCLUDE_DEPTH} niveaux, non suivies")
                continue
            for sub_path in site.resolve(d.words[1]):
                try:
                    sub_text = _read(sub_path)
                    sub = parse(sub_text).children
                except (OSError, ParseError):
                    unread.append(f"{sub_path} : fichier inclus illisible, non lu")
                    continue
                out.extend(expand(site, sub, sub_path, sub_text, depth + 1, unread))
        else:
            out.append(Placed(d, path, text, depth))
    return out


def _authority(url: str) -> str:
    """`127.0.0.1:8000` from `http://user@127.0.0.1:8000/x`: no scheme, path or user."""
    rest = url.split("://", 1)[1] if "://" in url else url
    return rest.split("/", 1)[0].rsplit("@", 1)[-1]


def _without_user(url: str) -> str:
    if "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    auth, slash, tail = rest.partition("/")
    return f"{scheme}://{auth.rsplit('@', 1)[-1]}{slash}{tail}"


def proxied_to(main_path: str, site: Site, port: int) -> Tuple[List[Proxied], List[str]]:
    """Every proxy_pass of the configuration that reaches `port`, with the X-Forwarded-*
    headers nginx sets on it, and the files that could not be read."""
    unread: List[str] = []
    text = _read(main_path)
    top = expand(site, parse(text).children, main_path, text, 0, unread)
    suffix = f":{port}"

    upstreams: Dict[str, List[str]] = {}

    def collect(items: List[Placed]) -> None:
        for p in items:
            n = p.node
            if n.children is None:
                continue
            inner = expand(site, n.children, p.path, p.text, p.depth, [])
            if n.words[0] == "upstream" and len(n.words) > 1:
                upstreams[n.words[1]] = [c.node.words[1] for c in inner
                                         if c.node.children is None and c.node.words[0] == "server"
                                         and len(c.node.words) > 1]
            else:
                collect(inner)

    collect(top)

    def reaches(url: str) -> bool:
        if "$" in url:                       # a variable: nginx decides at each request
            return False
        auth = _authority(url)
        return auth.endswith(suffix) or any(s.endswith(suffix) for s in upstreams.get(auth, []))

    found: List[Proxied] = []

    def walk(items: List[Placed], inherited: Dict[str, List[Tuple[str, str]]],
             block: Optional[Placed]) -> None:
        own: Dict[str, List[Tuple[str, str]]] = {}
        sets_any = False
        for p in items:
            n = p.node
            if n.children is None and n.words[0] == "proxy_set_header":
                sets_any = True
                if len(n.words) > 2 and n.words[1].lower() in PROXY_HEADERS:
                    own.setdefault(n.words[1].lower(), []).append((n.words[2], p.where))
        # nginx: a level inherits the proxy_set_header of the one above only when it sets none.
        headers = own if sets_any else inherited
        for p in items:
            n = p.node
            if n.children is None:
                if n.words[0] == "proxy_pass" and len(n.words) > 1 and reaches(n.words[1]):
                    label = " ".join(block.node.words) if block else "(niveau principal)"
                    if len(label) > 70:
                        label = label[:67] + "..."
                    found.append(Proxied(p.where, label, _without_user(n.words[1]), headers))
            elif n.words[0] not in NOT_HTTP_PROXY:
                walk(expand(site, n.children, p.path, p.text, p.depth, unread), headers, p)

    walk(top, {}, None)
    return found, list(dict.fromkeys(unread))


def describe(p: Proxied) -> str:
    """One line of the deploy's log for a proxy_pass to the API."""
    def values(name: str) -> str:
        return ", ".join(f"{v} ({w})" for v, w in p.headers.get(name, []))

    head = f"{p.where} {p.label} : proxy_pass {p.target}"
    proto = values("x-forwarded-proto")
    tail = f" ; X-Forwarded-Proto {proto}" if proto else " ; X-Forwarded-Proto non posé"
    xff = p.headers.get("x-forwarded-for", [])
    if len(xff) == 1 and xff[0][0] in TRUSTED_FORWARDED_FOR:
        return f"OK - {head} ; X-Forwarded-For {values('x-forwarded-for')}{tail}"
    if not xff:
        return (f"ATTENTION - {head} ; X-Forwarded-For non posé : nginx relaie celui du client tel "
                f"quel, une adresse qu'il choisit, ou aucun, et tous les visiteurs partagent alors "
                f"une seule limite de débit{tail}")
    return (f"ATTENTION - {head} ; X-Forwarded-For {values('x-forwarded-for')} : attendu "
            f"$proxy_add_x_forwarded_for, une seule fois{tail}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=("missing", "add", "proxy", "demo"))
    parser.add_argument("--snippet", help="the add_header snippet deploy.sh writes (missing, add)")
    parser.add_argument("--conf-dir", default="/etc/nginx",
                        help="where nginx resolves a relative include (default /etc/nginx)")
    parser.add_argument("--port", type=int, default=8000, help="the API's port (proxy, default 8000)")
    parser.add_argument("--root", help="the site's root, the server block to give /demo/ (demo)")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):      # a C locale must not break an accent
        sys.stdout.reconfigure(encoding="utf-8", errors="surrogateescape")
    if args.mode != "proxy" and not args.snippet:
        parser.error(f"{args.mode} needs --snippet")
    site = Site(args.snippet or os.devnull, args.conf_dir)

    if args.mode == "proxy":
        if len(args.files) != 1:
            parser.error("proxy takes the main file, nginx.conf")
        try:
            found, unread = proxied_to(args.files[0], site, args.port)
        except (OSError, ParseError) as exc:
            print(f"NOTE - {args.files[0]} : illisible ({exc}) : X-Forwarded-For non vérifié")
            return 1
        for p in found:
            print(describe(p))
        if not found:
            print(f"NOTE - aucun proxy_pass vers le port {args.port} : X-Forwarded-For non vérifié")
        for item in unread:
            print(f"NOTE - {item}")
        return 0

    if args.mode == "demo":
        if len(args.files) != 1 or not args.root:
            parser.error("demo takes one file and --root")
        try:
            out, left = add_demo_location(_read(args.files[0]), site, args.root)
        except (OSError, ParseError) as exc:
            print(f"{args.files[0]} : {exc}", file=sys.stderr)
            return 1
        for where in left:
            print(f"{args.files[0]}:{where} : a déjà sa propre location /demo/, laissée telle quelle",
                  file=sys.stderr)
        sys.stdout.buffer.write(out.encode("utf-8", "surrogateescape"))
        return 0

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
