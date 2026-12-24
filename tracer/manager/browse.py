import re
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


def parse_library_search(html: str) -> list[dict[str, Any]]:
    names: list[str] = []
    for name in LIBRARY_LINK.findall(html):
        if name not in names:
            names.append(name)
    return [
        {"source": "ollama", "name": name, "title": name, "size_gb": None, "verified": False}
        for name in names[:20]
    ]


def parse_library_tags(name: str, html: str) -> list[dict[str, Any]]:
    tags: list[dict[str, Any]] = []
    for match in TAG_LINK.finditer(html):
        tag = match.group(1)
        if any(item["tag"] == tag for item in tags):
            continue
        window = html[match.end() : match.end() + 600]
        size = SIZE.search(window)
        gigabytes = None
        if size:
            gigabytes = float(size.group(1)) / (1024 if size.group(2) == "MB" else 1)
        tags.append(
            {"source": "ollama", "name": f"{name}:{tag}", "tag": tag, "size_gb": gigabytes, "verified": False}
        )
    return tags[:40]


def parse_hf_search(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "source": "huggingface",
            "repo": item["id"],
            "title": item["id"],
            "downloads": item.get("downloads", 0),
            "likes": item.get("likes", 0),
            "verified": False,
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

    async def fetch(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise BrowseError("The catalogue site could not be reached from here.") from error
        return response

    async def search_ollama(self, query: str) -> list[dict[str, Any]]:
        return parse_library_search((await self.fetch(OLLAMA_SEARCH, {"q": query})).text)

    async def ollama_tags(self, name: str) -> list[dict[str, Any]]:
        return parse_library_tags(name, (await self.fetch(f"{OLLAMA_LIBRARY}/{name}/tags")).text)

    async def search_huggingface(self, query: str) -> list[dict[str, Any]]:
        response = await self.fetch(
            HF_API, {"search": query, "filter": "gguf", "sort": "downloads", "limit": "20"}
        )
        return parse_hf_search(response.json())

    async def huggingface_files(self, repo: str) -> list[dict[str, Any]]:
        response = await self.fetch(f"{HF_API}/{repo}", {"blobs": "true"})
        return parse_hf_files(repo, response.json())
