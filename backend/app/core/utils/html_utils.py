import re

import nh3

_DISCLAIMER_TAGS = {"a", "b", "strong", "i", "em", "u", "br", "p", "div", "span"}
_DISCLAIMER_ATTRIBUTES = {"a": {"href", "title"}, "span": {"style"}}
_DISCLAIMER_ATTRIBUTE_VALUES = {"a": {"target": {"_blank"}}}
_DISCLAIMER_URL_SCHEMES = {"http", "https", "mailto", "tel"}
_DISCLAIMER_STYLE_PROPERTIES = {"font-size"}

# Strips the optional title from an inline link: [text](url "title") -> [text](url)
_LINK_TITLE_RE = re.compile(r'(\]\(\S+?)\s+"[^"]*"(\))')


def _normalize_whitespace(s: str) -> str:
    s = re.sub(r"[ \t]+\n", "\n", s)   # strip trailing spaces before newlines
    s = re.sub(r"\n{3,}", "\n\n", s)   # collapse 3+ blank lines to 2
    s = re.sub(r"[ \t]{2,}", " ", s)   # collapse runs of spaces/tabs (does NOT touch newlines)
    return s.strip()


def _strip_link_titles(md: str) -> str:
    return _LINK_TITLE_RE.sub(r"\1\2", md)


def html2markdown(html: str, base_url: str | None = None) -> str:
    """Convert HTML to Markdown.

    ``base_url`` resolves relative hrefs to absolute URLs.
    """
    import html2text as _html2text

    h = _html2text.HTML2Text(baseurl=base_url or "")
    h.ignore_links = False   # keep links as [text](url)
    h.ignore_images = True
    h.body_width = 0         # no hard wraps
    h.unicode_snob = True    # keep é, ü, —, © etc. instead of ASCII-mangling them
    return _normalize_whitespace(_strip_link_titles(h.handle(html or "")))


def html2plaintext(html: str) -> str:
    """Convert HTML to plain text.

    Removes script/style/noscript content entirely and decodes HTML entities.
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "lxml")
    for bad in soup(["script", "style", "noscript"]):
        bad.extract()
    text = soup.get_text(separator="\n")
    text = re.sub(r"\n\s*\n", "\n\n", text)
    return text.strip()


def clean_disclaimer_html(html: str | None) -> str | None:
    """Keep only the formatting the disclaimer editor supports: bold, font size, line breaks and links."""
    if html is None:
        return None
    return nh3.clean(
        html,
        tags=_DISCLAIMER_TAGS,
        attributes=_DISCLAIMER_ATTRIBUTES,
        tag_attribute_values=_DISCLAIMER_ATTRIBUTE_VALUES,
        url_schemes=_DISCLAIMER_URL_SCHEMES,
        filter_style_properties=_DISCLAIMER_STYLE_PROPERTIES,
    )
