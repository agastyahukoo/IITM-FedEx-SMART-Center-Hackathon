import re
from datetime import datetime
from html import unescape
from typing import Any

import httpx

OLLAMA_SEARCH = "https://ollama.com/search"
OLLAMA_LIBRARY = "https://ollama.com/library"
HF_API = "https://huggingface.co/api/models"
QUANT = re.compile(r"(IQ\d_[A-Z0-9_]+|Q\d_[A-Z0-9_]+|BF16|F16|F32)", re.I)
LIBRARY_LINK = re.compile(r'href="/library/([a-z0-9][a-z0-9._-]*)"')
TAG_LINK = re.compile(r'href="/library/[a-z0-9._-]+:([a-zA-Z0-9._-]+)"')
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s?(GB|MB)")
GGUF_MIN_GB = 0.1
MOST = 30
ENTRY = re.compile(r'href="/library/([a-z0-9][a-z0-9._-]*)"(.*?)</a>', re.S)
PULLS = re.compile(r'title="([\d,]+) downloads"')
UPDATED = re.compile(r'title="Updated ([A-Z][a-z]+ \d{1,2}, \d{4})"')
SUMMARY = re.compile(r"<p[^>]*>([^<]{1,400})</p>")
SPAN = re.compile(r"<span[^>]*>\s*([a-z0-9.]{1,12})\s*</span>")
WEIGHT = re.compile(r"(\d+(?:\.\d+)?)([bm])")
NAMED_WEIGHT = re.compile(r"(?<![A-Za-z0-9.])(\d+(?:\.\d+)?)B(?![A-Za-z0-9])")
ABILITIES = ("vision", "tools", "thinking")
HF_SORT = {"downloads": "downloads", "likes": "likes", "updated": "lastModified"}
HF_FIELDS = ("gguf", "downloads", "likes", "lastModified")


class BrowseError(Exception):
    pass


def make_client(proxy: str, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        proxy=proxy or None,
        transport=transport,
        timeout=15,
        follow_redirects=True,
        headers={"user-agent": "tracer-models"},
    )


def day_of(words: str) -> str | None:
    try:
        return datetime.strptime(words, "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def parse_library_search(html: str) -> list[dict[str, Any]]:
    """The names on the page, and what it says about each. The page may change, so only the name is needed."""
    about = {name: block for name, block in reversed(ENTRY.findall(html))}
    items = []
    for name in list(dict.fromkeys(LIBRARY_LINK.findall(html)))[:MOST]:
        block = about.get(name, "")
        pulls, updated, summary = PULLS.search(block), UPDATED.search(block), SUMMARY.search(block)
        words = SPAN.findall(block)
        if "cloud" in words and not pulls:
            continue  # It runs only at Ollama, so there is nothing to download.
        weights = [WEIGHT.fullmatch(word) for word in words]
        items.append(
            {
                "source": "ollama",
                "name": name,
                "title": name,
                "size_gb": None,
                "verified": False,
                "summary": unescape(summary.group(1)).strip() if summary else "",
                "downloads": int(pulls.group(1).replace(",", "")) if pulls else None,
                "updated": day_of(updated.group(1)) if updated else None,
                "parameters_b": [float(w[1]) / (1000 if w[2] == "m" else 1) for w in weights if w],
                "abilities": [a for a in ABILITIES if a in words],
            }
        )
    return items


def parse_library_tags(name: str, html: str) -> list[dict[str, Any]]:
    tags: list[dict[str, Any]] = []
    links = list(TAG_LINK.finditer(html))
    for n, match in enumerate(links):
        tag = match.group(1)
        if any(item["tag"] == tag for item in tags):
            continue
        # A version's size stands somewhere before the link of the next version.
        end = next((later.start() for later in links[n:] if later.group(1) != tag), len(html))
        size = SIZE.search(html, match.end(), end)
        gigabytes = None
        if size:
            gigabytes = float(size.group(1)) / (1024 if size.group(2) == "MB" else 1)
        tags.append(
            {"source": "ollama", "name": f"{name}:{tag}", "tag": tag, "size_gb": gigabytes, "verified": False}
        )
    return tags[:40]


def weight_of(item: dict[str, Any]) -> float:
    """Billions of parameters. The name is asked first, since the count can come from a small helper file."""
    if named := NAMED_WEIGHT.search(item["id"]):
        return float(named.group(1))
    total = (item.get("gguf") or {}).get("total")
    return round(total / 1e9, 2) if isinstance(total, int | float) else 0.0


def parse_hf_search(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "source": "huggingface",
            "repo": item["id"],
            "title": item["id"],
            "downloads": item.get("downloads", 0),
            "likes": item.get("likes", 0),
            "verified": False,
            "summary": "",
            "updated": str(item.get("lastModified") or "")[:10] or None,
            "parameters_b": [weight] if (weight := weight_of(item)) else [],
            "abilities": [],
        }
        for item in items
        if isinstance(item.get("id"), str)
    ]


def parse_hf_files(repo: str, info: dict[str, Any]) -> list[dict[str, Any]]:
    files = []
    for sibling in info.get("siblings", []):
        filename = str(sibling.get("rfilename", ""))
        if not filename.lower().endswith(".gguf") or "/" in filename:
            continue
        quant = QUANT.search(filename)
        size = sibling.get("size") or (sibling.get("lfs") or {}).get("size")
        if not quant or not size:
            continue
        gigabytes = round(size / 1e9, 2)
        if gigabytes < GGUF_MIN_GB:
            continue
        label = quant.group(1).upper()
        files.append(
            {
                "source": "huggingface",
                "name": f"hf.co/{repo}:{label}",
                "tag": label,
                "file": filename,
                "size_gb": gigabytes,
                "verified": False,
            }
        )
    return sorted(files, key=lambda item: item["size_gb"])


class Browser:
    def __init__(self, proxy: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.client = make_client(proxy, transport)

    async def fetch(self, url: str, params: httpx.QueryParams | None = None) -> httpx.Response:
        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise BrowseError("The catalogue site could not be reached from here.") from error
        return response

    async def search_ollama(self, query: str, sort: str = "downloads") -> list[dict[str, Any]]:
        order = {"q": query, "o": "newest" if sort == "updated" else "popular"}
        return parse_library_search((await self.fetch(OLLAMA_SEARCH, httpx.QueryParams(order))).text)

    async def ollama_tags(self, name: str) -> list[dict[str, Any]]:
        return parse_library_tags(name, (await self.fetch(f"{OLLAMA_LIBRARY}/{name}/tags")).text)

    async def search_huggingface(self, query: str, sort: str = "downloads") -> list[dict[str, Any]]:
        wanted = [("search", query), ("filter", "gguf"), ("sort", HF_SORT[sort]), ("limit", str(MOST))]
        fields = [("expand[]", field) for field in HF_FIELDS]
        response = await self.fetch(HF_API, httpx.QueryParams([*wanted, *fields]))
        return parse_hf_search(response.json())

    async def huggingface_files(self, repo: str) -> list[dict[str, Any]]:
        response = await self.fetch(f"{HF_API}/{repo}", httpx.QueryParams({"blobs": "true"}))
        return parse_hf_files(repo, response.json())
