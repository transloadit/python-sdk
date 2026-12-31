"""Leave the request URL out of errors of the HTTP libraries."""
import re
import sys
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests
from aiohttp import RequestInfo
from aiohttp.client_reqrep import ConnectionKey
from multidict import CIMultiDict, CIMultiDictProxy
from requests.structures import CaseInsensitiveDict
from urllib3.connection import HTTPConnection
from urllib3.connectionpool import ConnectionPool
from urllib3.response import BaseHTTPResponse
from yarl import URL

HIDDEN = "[hidden]"
CREDENTIAL_HEADERS = {"authorization", "proxy-authorization", "cookie"}


@contextmanager
def hide_request_url(url):
    """
    Remove the request URL from an error raised in this block, and from its causes.

    A request URL can contain the Auth Key and a signature, or be an Assembly URL. The errors
    are changed in place: they keep their class, their other attributes and their causes.
    """
    outer = sys.exception()  # Handled by the caller while this block runs, so not ours to change.
    try:
        yield
    except Exception as error:
        errors = _collect_errors(error, outer)
        texts = _url_texts([url, *(found for item in errors for found in _find_urls(item))])
        for item in errors:
            _clean_error(item, texts)
        raise


def _collect_errors(error, outer):
    errors = []
    pending = [error]
    while pending:
        item = pending.pop()
        if item is outer or any(item is known for known in errors):
            continue
        errors.append(item)
        related = [item.__cause__, item.__context__, *item.args, *vars(item).values()]
        pending.extend(value for value in related if isinstance(value, BaseException))
    return errors


def _is_request(value):
    # Also matches the requests of test libraries, which wrap the original.
    return hasattr(value, "url") and hasattr(value, "method") and hasattr(value, "headers")


def _find_urls(error):
    for name, value in vars(error).items():
        if isinstance(value, RequestInfo):
            yield from (value.url, value.real_url)
        elif _is_request(value):
            yield value.url
        elif isinstance(value, URL) or name in ("url", "_url"):
            yield value


def _url_texts(urls):
    """Return the forms in which a URL can be part of a text, the longest first."""
    texts = set()
    for url in filter(None, urls):
        url = str(url)
        texts.add(url)
        try:
            # aiohttp encodes the URL again and removes the fragment.
            forms = (url, str(URL(url)), str(URL(url).with_fragment(None)))
            texts.update(forms)
            for parts in map(urlsplit, forms):
                target = parts.path + ("?" + parts.query if parts.query else "")
                if len(target) > 1:
                    texts.add(target)
        except ValueError:
            continue
    return sorted(texts, key=len, reverse=True)


def _clean_text(text, texts):
    for url in texts:
        # The library can have added a query, and "/" before it, to the URL that this module knows.
        text = re.sub(re.escape(url) + r"(?:/?[?&]\S*)?", HIDDEN, text)
    text = re.sub(r"(?<=//)[^\s/]+@", "", text)  # The name and password of a proxy.
    # The libraries can encode a URL in a different way.
    return re.sub(r"\S+", lambda word: HIDDEN if re.search("(?:params|signature)=", word[0]) else word[0], text)


def _origin(url):
    try:
        return URL(str(url)).origin()
    except ValueError:
        return URL()


def _clean_headers(headers):
    return [(name, value) for name, value in headers.items() if name.lower() not in CREDENTIAL_HEADERS]


def _clean_value(value, texts):
    if isinstance(value, str):
        return _clean_text(value, texts)
    if isinstance(value, URL):
        return _origin(value)
    if isinstance(value, RequestInfo):
        headers = CIMultiDictProxy(CIMultiDict(_clean_headers(value.headers)))
        return RequestInfo(_origin(value.url), value.method, headers, _origin(value.real_url))
    if isinstance(value, (HTTPConnection, ConnectionPool, BaseHTTPResponse, requests.Response)):
        return None  # Holds the last request or its URL.
    if isinstance(value, ConnectionKey):
        return value._replace(proxy=value.proxy and _origin(value.proxy), proxy_auth=None)
    if _is_request(value):
        request = requests.PreparedRequest()  # Without the body, which can be signed too.
        request.method = value.method
        request.url = str(_origin(value.url))
        request.headers = CaseInsensitiveDict(_clean_headers(value.headers or {}))
        return request
    if type(value) in (list, tuple):
        return type(value)(_clean_value(item, texts) for item in value)
    return value


def _clean_error(error, texts):
    # Errors in the arguments and attributes stay the same objects. They are cleaned separately.
    error.args = _clean_value(error.args, texts)
    for name, value in vars(error).items():
        vars(error)[name] = _clean_value(value, texts)
    if isinstance(error, OSError) and isinstance(error.strerror, str):
        error.strerror = _clean_text(error.strerror, texts)
