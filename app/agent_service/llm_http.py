from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx


def proxy_for(url: str) -> str | None:
    """Honor HTTPS_PROXY but parse NO_PROXY ourselves.

    httpx rejects malformed NO_PROXY entries such as ``[::1]``, which breaks every
    default client on this workstation; explicit clients avoid reading NO_PROXY.
    """
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not proxy:
        return None
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    host = urlparse(url).hostname or ""
    for entry in no_proxy.split(","):
        entry = entry.strip().strip("[]").lstrip(".")
        if not entry:
            continue
        if host == entry or host.endswith("." + entry):
            return None
    return proxy


def build_http_clients(base_url: str, timeout: float) -> tuple[httpx.Client, httpx.AsyncClient]:
    proxy = proxy_for(base_url)
    kwargs = {"trust_env": False, "timeout": timeout}
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs), httpx.AsyncClient(**kwargs)
