"""Client-approved HTML descriptions for Studio Downloads."""

from __future__ import annotations

import re
from html import escape
from html.parser import HTMLParser
from typing import Annotated, override
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StringConstraints

type DownloadId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*$")]
type DownloadText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type DownloadOrigin = Annotated[
    str, Field(pattern=r"^https://([a-zA-Z0-9.-]+|\[[a-fA-F0-9:.]+\])(:[0-9]+)?$")
]

_TAGS = {
    "p",
    "br",
    "h3",
    "h4",
    "ol",
    "ul",
    "li",
    "strong",
    "b",
    "em",
    "i",
    "code",
    "pre",
    "blockquote",
    "a",
}


class _DescriptionParser(HTMLParser):
    """Rebuild markup from known tags, escaped text and validated anchor URLs."""

    def __init__(self, origins: list[str]) -> None:
        super().__init__()
        self.origins = origins
        self.parts: list[str] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _TAGS:
            raise ValueError(f"Unsupported download description tag: {tag}")  # noqa: TRY003
        if tag == "a":
            if len(attrs) != 1 or attrs[0][0] != "href" or not attrs[0][1]:
                raise ValueError("Download anchors require a single href")  # noqa: TRY003
            url = attrs[0][1]
            local = url.startswith("/") and not url.startswith("//")
            external = (
                url.startswith("https://") and f"https://{urlsplit(url).netloc}" in self.origins
            )
            if re.search(r"[\s\\\x00-\x1f\x7f]", url) or not (local or external):
                raise ValueError("Unapproved download description URL")  # noqa: TRY003
            self.parts.append(f'<a href="{escape(url)}" referrerpolicy="no-referrer">')
        elif attrs:
            raise ValueError("Only download anchors accept attributes")  # noqa: TRY003
        else:
            self.parts.append(f"<{tag}>")

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag in _TAGS and tag != "br":
            self.parts.append(f"</{tag}>")

    @override
    def handle_data(self, data: str) -> None:
        self.parts.append(escape(data))


class DownloadEntry(BaseModel):
    """An independently configured entry, with all presentation in its description."""

    model_config = ConfigDict(extra="forbid")

    title: DownloadText
    description: DownloadText
    allowed_origins: list[DownloadOrigin] = Field(
        default_factory=list, alias="allowedOrigins", exclude=True
    )

    @override
    def model_post_init(self, context: object) -> None:
        """Only send reconstructed, safe markup to the browser."""
        for origin in self.allowed_origins:
            HttpUrl(origin)
        parser = _DescriptionParser(self.allowed_origins)
        parser.feed(self.description)
        parser.close()
        self.description = "".join(parser.parts)
