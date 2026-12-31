"""HTML and XML parsing plus stable structural fingerprints."""

import hashlib
import json
from urllib.parse import urljoin
from xml.etree import ElementTree

from bs4 import BeautifulSoup, NavigableString, Tag

from . import discovery
from .discovery import INDEX, SITEMAP, canonical

ORIGIN = discovery.ORIGIN
SOURCES = (INDEX, SITEMAP)
STRUCTURAL_VERSION = 1
STRUCTURAL_TAGS = frozenset(
    [
        "main",
        "article",
        "section",
        "aside",
        "header",
        "footer",
        "nav",
        "hgroup",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "br",
        "hr",
        "blockquote",
        "pre",
        "figure",
        "figcaption",
        "details",
        "summary",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "caption",
        "colgroup",
        "col",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
    ]
)
STRUCTURAL_ATTRIBUTES = {
    "ol": ("start", "reversed"),
    "li": ("value",),
    "col": ("span",),
    "colgroup": ("span",),
    "th": ("rowspan", "colspan", "scope", "headers"),
    "td": ("rowspan", "colspan", "headers"),
}


def resolve_href(base_url, href):
    href = href.strip()
    try:
        return urljoin(base_url, href)
    except ValueError:
        # Keep evidence of malformed links without failing the document.
        return href


def structural_events(main, base_url):
    stack = [(iter((main,)), None)]
    while stack:
        children, closing = stack[-1]
        node = next(children, None)
        if node is None:
            stack.pop()
            if closing:
                yield ("end", closing)
        elif type(node) is NavigableString:
            yield str(node)
        elif isinstance(node, Tag) and node.name not in {"script", "style", "template"}:
            attributes = {"id": node["id"]} if node.get("id") else {}
            for attr in STRUCTURAL_ATTRIBUTES.get(node.name, ()):
                if attr in node.attrs:
                    value = node[attr]
                    if isinstance(value, str):
                        value = value.strip()
                    attributes[attr] = True if attr == "reversed" else value
            if node.name == "a":
                for attr in ("name", "aria-label"):
                    if node.get(attr):
                        attributes[attr] = node[attr]
                if node.has_attr("href"):
                    attributes["href"] = resolve_href(base_url, node["href"])
            name = None
            if node.name in STRUCTURAL_TAGS or attributes:
                name = node.name
                yield ("start", name, attributes)
            stack.append((iter(node.children), name))


def structural_fingerprint(url, page):
    base = page.find("base", href=True)
    base_url = resolve_href(url, base["href"]) if base else url
    tokens = []
    text_parts = []
    preformatted_depth = 0
    for event in structural_events(page.main, base_url):
        if isinstance(event, str):
            text_parts.append(event)
        else:
            content = "".join(text_parts)
            if preformatted_depth:
                content = content.replace("\r\n", "\n").replace("\r", "\n")
            else:
                content = " ".join(content.split())
            if content:
                tokens.append(("text", content))
            text_parts.clear()
            tokens.append(event)
            if event[1] == "pre":
                preformatted_depth += 1 if event[0] == "start" else -1
    # Include the title so a previously seen main structure cannot substitute
    # for evidence captured under a different title.
    title = " ".join(page.title.get_text().split()) if page.title else ""
    payload = json.dumps(
        [STRUCTURAL_VERSION, title, tokens], separators=(",", ":"), sort_keys=True
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def parse(url, body):
    title, content, links, _ = parse_document(url, body)
    return title, content, links


def parse_document(url, body):
    return parsed_response(url, body)[:4]


def parsed_response(url, body):
    fingerprint = None
    if url == SITEMAP:
        tree = ElementTree.fromstring(body)
        candidates = [node.text for node in tree.findall(".//{*}loc") if node.text]
        title = "Sitemap"
        content = ""
    else:
        page = tree = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
        if not page.main or not page.title:
            raise ValueError("Missing main content or title")
        title = " ".join(page.title.stripped_strings)
        content = "\n".join(
            " ".join(line.split()) for line in page.main.stripped_strings
        )
        if len(content) < 100 or "gigaclear" not in title.lower():
            raise ValueError("Unexpected document")
        candidates = (
            [a["href"] for a in page.main.select("a[href]")] if url == INDEX else []
        )
        fingerprint = structural_fingerprint(url, page)
    links = {result for item in candidates if (result := canonical(item))}
    if url in SOURCES:
        if not links:
            raise ValueError("No residential terms discovered")
        content += "\n" + "\n".join(sorted(links))
    return title, content, links, fingerprint, tree
