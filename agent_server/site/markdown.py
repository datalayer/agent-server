# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A page's HTML as Markdown, for the agents that ask for it.

``html_to_markdown(html, url)`` keeps what a reader of the page needs:
headings, paragraphs, links and images (made absolute against the page's
address, or its ``<base href>``), lists, tables, quotes, code blocks and
inline code, emphasis. It drops what is not the page's content: scripts,
styles, forms' controls, hidden elements, and the site's navigation, banner
and footer (``<nav>``, ``<footer>``, a ``<header>`` outside the article, and
the ARIA roles ``navigation``, ``banner``, ``contentinfo``, ``search``). When
the page marks its content with ``<main>`` (or ``role="main"``), only that is
kept, under the page's title.

The standard library's HTML parser reads the page: no dependency, and the
same answer wherever the package is installed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
#: Never content: dropped with everything inside.
_DROPPED = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "canvas",
        "iframe",
        "object",
        "nav",
        "footer",
        "form",
        "button",
        "select",
        "textarea",
        "input",
        "dialog",
    }
)
_BOILERPLATE_ROLES = frozenset({"navigation", "banner", "contentinfo", "search"})
_BLOCKS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "body",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "html",
        "li",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "ul",
    }
)
#: An open element of these is closed by a new one of the same group (HTML's implied ends).
_IMPLIED_END = {
    "p": {"p"} | (_BLOCKS - {"li", "dd", "dt"}),
    "li": {"li"},
    "dt": {"dt", "dd"},
    "dd": {"dt", "dd"},
    "tr": {"tr"},
    "td": {"td", "th", "tr"},
    "th": {"td", "th", "tr"},
    "option": {"option"},
}
_SPACES = re.compile(r"\s+")
#: Inline elements written as their text between two marks.
_EMPHASIS = {"strong": "**", "b": "**", "em": "*", "i": "*", "del": "~~", "s": "~~", "strike": "~~"}


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_Node | str] = field(default_factory=list)


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#document")
        self.stack: list[_Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        for _ in range(len(self.stack) - 1):
            top = self.stack[-1].tag
            if top in _IMPLIED_END and tag in _IMPLIED_END[top]:
                self.stack.pop()
            else:
                break
        node = _Node(tag, {name.lower(): value or "" for name, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in _VOID and self.stack[-1].tag == tag.lower():
            self.stack.pop()

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def _parse(html: str) -> _Node:
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    return builder.root


def _find(node: _Node, match) -> _Node | None:
    for child in node.children:
        if isinstance(child, _Node):
            if match(child):
                return child
            found = _find(child, match)
            if found is not None:
                return found
    return None


def _text_of(node: _Node) -> str:
    parts: list[str] = []
    for child in node.children:
        parts.append(child if isinstance(child, str) else _text_of(child))
    return "".join(parts)


def _hidden(node: _Node) -> bool:
    attrs = node.attrs
    return (
        "hidden" in attrs
        or attrs.get("aria-hidden", "").lower() == "true"
        or attrs.get("role", "").lower() in _BOILERPLATE_ROLES
    )


def _escape_inline(text: str) -> str:
    return re.sub(r"([\\`*_\[\]])", r"\\\1", text)


class _Renderer:
    def __init__(self, base: str) -> None:
        self.base = base

    def url(self, value: str) -> str | None:
        value = value.strip()
        if not value or value.lower().startswith(("javascript:", "data:", "vbscript:")):
            return None
        absolute = urljoin(self.base, value)
        return absolute.replace(" ", "%20").replace(")", "%29").replace("(", "%28")

    # -- inline -------------------------------------------------------------

    def inline(self, node: _Node, *, code: bool = False) -> str:
        out: list[str] = []
        for child in node.children:
            if isinstance(child, str):
                out.append(child if code else _escape_inline(_SPACES.sub(" ", child)))
                continue
            if child.tag in _DROPPED or _hidden(child):
                continue
            out.append(self.inline_element(child, code=code))
        return "".join(out)

    def image(self, node: _Node) -> str:
        src = self.url(node.attrs.get("src", ""))
        if src is None:
            return ""
        alt = _SPACES.sub(" ", node.attrs.get("alt", "")).strip()
        return f"![{_escape_inline(alt)}]({src})"

    def link(self, node: _Node) -> str:
        text = self.inline(node).strip()
        href = self.url(node.attrs.get("href", ""))
        if href is None or href.startswith("#") or not text:
            return text
        return f"[{text}]({href})"

    @staticmethod
    def code(node: _Node) -> str:
        text = _SPACES.sub(" ", _text_of(node))
        if not text.strip():
            return ""
        fence = "``" if "`" in text else "`"
        return f"{fence}{text}{fence}"

    def inline_element(self, node: _Node, *, code: bool) -> str:
        tag = node.tag
        if tag == "br":
            return "  \n"
        if tag == "img":
            return self.image(node)
        if code:
            return self.inline(node, code=True)
        if tag == "a":
            return self.link(node)
        if tag in _EMPHASIS:
            text = self.inline(node).strip()
            return f"{_EMPHASIS[tag]}{text}{_EMPHASIS[tag]}" if text else ""
        if tag in ("code", "kbd", "samp", "tt"):
            return self.code(node)
        if tag in _BLOCKS or tag in ("table", "tr", "td", "th"):
            # A block inside inline content: its text, on the line.
            return " " + self.inline(node) + " "
        return self.inline(node)

    # -- blocks -------------------------------------------------------------

    def blocks(self, node: _Node) -> list[str]:
        """The Markdown blocks of a node's children, inline runs gathered into paragraphs."""
        out: list[str] = []
        run: list[_Node | str] = []

        def flush() -> None:
            if run:
                text = self.inline(_Node("span", children=list(run))).strip()
                text = re.sub(r"[ \t]+\n", "  \n", text)
                if text:
                    out.append(text)
                run.clear()

        for child in node.children:
            if isinstance(child, _Node) and (child.tag in _DROPPED or _hidden(child)):
                continue
            if isinstance(child, _Node) and child.tag in _BLOCKS | {"table"}:
                flush()
                out.extend(self.block(child))
            else:
                run.append(child)
        flush()
        return out

    def block(self, node: _Node) -> list[str]:
        tag = node.tag
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            text = self.inline(node).strip()
            return [f"{'#' * int(tag[1])} {text}"] if text else []
        if tag == "hr":
            return ["---"]
        if tag == "pre":
            return [self.pre(node)]
        if tag in ("ul", "ol"):
            listed = self.listing(node, ordered=tag == "ol")
            return [listed] if listed else []
        if tag == "blockquote":
            inner = "\n\n".join(self.blocks(node))
            return ["\n".join(f"> {line}" if line else ">" for line in inner.splitlines())]
        if tag == "table":
            table = self.table(node)
            return [table] if table else []
        if tag == "dt":
            text = self.inline(node).strip()
            return [f"**{text}**"] if text else []
        return self.blocks(node)

    def pre(self, node: _Node) -> str:
        language = ""
        code = _find(node, lambda child: child.tag == "code")
        for holder in (code, node):
            if holder is None:
                continue
            for name in holder.attrs.get("class", "").split():
                if name.startswith(("language-", "lang-")):
                    language = name.split("-", 1)[1]
                    break
            if language:
                break
        text = _text_of(node).strip("\n")
        fence = "```"
        while fence in text:
            fence += "`"
        return f"{fence}{language}\n{text}\n{fence}"

    def listing(self, node: _Node, *, ordered: bool, depth: int = 0) -> str:
        lines: list[str] = []
        number = 0
        for child in node.children:
            if not isinstance(child, _Node) or child.tag != "li" or _hidden(child):
                continue
            number += 1
            marker = f"{number}. " if ordered else "- "
            nested: list[str] = []
            own = _Node("li")
            for part in child.children:
                if isinstance(part, _Node) and part.tag in ("ul", "ol"):
                    nested.append(self.listing(part, ordered=part.tag == "ol", depth=depth + 1))
                else:
                    own.children.append(part)
            text = "\n\n".join(self.blocks(own)).strip()
            indent = "  " * depth
            body = text.replace("\n", "\n" + indent + " " * len(marker))
            lines.append(f"{indent}{marker}{body}".rstrip())
            lines.extend(item for item in nested if item)
        return "\n".join(lines)

    def table(self, node: _Node) -> str:
        rows: list[tuple[list[str], bool]] = []

        def collect(parent: _Node) -> None:
            for child in parent.children:
                if not isinstance(child, _Node):
                    continue
                if child.tag == "tr":
                    cells = [
                        self.inline(cell).strip().replace("|", "\\|").replace("\n", " ")
                        for cell in child.children
                        if isinstance(cell, _Node) and cell.tag in ("td", "th")
                    ]
                    heading = all(
                        cell.tag == "th"
                        for cell in child.children
                        if isinstance(cell, _Node) and cell.tag in ("td", "th")
                    )
                    if cells:
                        rows.append((cells, heading or parent.tag == "thead"))
                elif child.tag in ("thead", "tbody", "tfoot"):
                    collect(child)

        collect(node)
        if not rows:
            return ""
        width = max(len(cells) for cells, _ in rows)
        if rows[0][1]:
            head, body = rows[0][0], [cells for cells, _ in rows[1:]]
        else:
            head, body = [""] * width, [cells for cells, _ in rows]

        def line(cells: list[str]) -> str:
            return "| " + " | ".join(cells + [""] * (width - len(cells))) + " |"

        return "\n".join([line(head), line(["---"] * width), *(line(cells) for cells in body)])


def _is_main(node: _Node) -> bool:
    return node.tag == "main" or node.attrs.get("role", "").lower() == "main"


def _drop_site_header(node: _Node, inside_content: bool = False) -> None:
    """Remove a ``<header>`` that is the site's banner, not an article's heading."""
    kept: list[_Node | str] = []
    for child in node.children:
        if isinstance(child, _Node):
            content = inside_content or child.tag in ("article", "main") or _is_main(child)
            if child.tag == "header" and not inside_content:
                continue
            _drop_site_header(child, content)
        kept.append(child)
    node.children = kept


def html_to_markdown(html: str, url: str) -> str:
    """The page ``html``, found at ``url``, as Markdown."""
    root = _parse(html)
    base = url
    base_node = _find(root, lambda node: node.tag == "base" and bool(node.attrs.get("href")))
    if base_node is not None:
        base = urljoin(url, base_node.attrs["href"])
    title_node = _find(root, lambda node: node.tag == "title")
    title = _SPACES.sub(" ", _text_of(title_node)).strip() if title_node is not None else ""
    head = _find(root, lambda node: node.tag == "head")
    if head is not None:
        head.children = []
    content = _find(root, _is_main)
    if content is None:
        _drop_site_header(root)
        content = _find(root, lambda node: node.tag == "body") or root
    blocks = _Renderer(base).blocks(content)
    if title and not any(block.startswith("# ") for block in blocks):
        blocks.insert(0, f"# {title}")
    text = "\n\n".join(blocks).strip()
    return re.sub(r"\n{3,}", "\n\n", text) + "\n"


def markdown_path(path: str) -> str:
    """The address of a page's Markdown, by the llms.txt convention: ``.md`` added.

    ``/docs/intro`` is ``/docs/intro.md``; ``/`` and ``/docs/`` (a folder) are
    ``/index.html.md`` and ``/docs/index.html.md``.
    """
    if path.endswith("/"):
        return path + "index.html.md"
    return path + ".md"


def html_candidates(path: str) -> list[str]:
    """The pages a ``.md`` address can be the Markdown of, the likeliest first."""
    stripped = path[: -len(".md")]
    candidates = [stripped]
    for index in ("index.html", "index"):
        if stripped.endswith("/" + index):
            candidates.append(stripped[: -len(index)])
    return [candidate for candidate in candidates if candidate and candidate != path]


def is_markdown_address(path: str) -> bool:
    """Whether a path names a Markdown file: ``/docs/intro.md``, not ``/.md``."""
    return path.lower().endswith(".md") and path.rsplit("/", 1)[-1].lower() != ".md"


def same_site(url: str, origin: str) -> bool:
    parts, site = urlsplit(url), urlsplit(origin)
    return (parts.scheme, parts.netloc) == (site.scheme, site.netloc)


__all__ = [
    "html_candidates",
    "html_to_markdown",
    "is_markdown_address",
    "markdown_path",
    "same_site",
]
