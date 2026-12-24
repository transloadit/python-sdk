import hashlib
import hmac
import json
import copy
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urljoin, urlsplit

import requests

from .response import as_response
from . import __version__

TIMEOUT = 60


def escape_id(id_):
    """
    Return the ID as exactly one segment of a request path.
    """
    id_ = "" if id_ is None else str(id_)
    if re.fullmatch(r"(\.|%2e){0,2}", id_, re.IGNORECASE):
        raise ValueError(f"Invalid ID: {id_!r}")
    return quote(id_, safe="-._~!$&'()*+,;=:@")


def escape_template_id(template_id):
    """
    Like escape_id, but keep the slash of "builtin/" Template IDs.
    """
    prefix = "builtin/"
    if str(template_id).startswith(prefix):
        return prefix + escape_id(str(template_id)[len(prefix):])
    return escape_id(template_id)


def check_assembly_url(url, service):
    """
    Return the URL to request for an Assembly URL of the Transloadit API or of the service.
    """
    url = str(url)
    api = re.fullmatch(
        r"https?://api2(?:[-.]([a-z0-9-]+))?\.transloadit\.com/assemblies/([a-z0-9]{32})", url
    )
    if api:
        name, assembly_id = api.groups()
        # The certificate covers api2-<name>, but not api2.<name>.
        host = f"api2-{name}" if name else "api2"
        return f"https://{host}.transloadit.com/assemblies/{assembly_id}"

    parts = urlsplit(service)
    for base in (service.rstrip("/"), f"{parts.scheme}://{parts.netloc}"):
        own = re.fullmatch(re.escape(base) + r"/assemblies/([a-z0-9]{32})", url)
        if own:
            return f"{base}/assemblies/{own.group(1)}"

    raise ValueError(f"Not an Assembly URL of the Transloadit API or the service: {url!r}")


def refuse_other_origin(response, **kwargs):
    """
    Response hook that refuses a redirect to another scheme, host or port.
    """
    if response.is_redirect:
        parts = urlsplit(response.url)
        target = urljoin(response.url, response.headers["location"])
        if not target.startswith(f"{parts.scheme}://{parts.netloc}/"):
            raise ValueError("Refused a redirect to another scheme, host or port.")


class Request:
    """
    Transloadit tailored HTTP Request object.

    :Attributes:
        - transloadit (<translaodit.client.Transloadit>):
            An instance of the Transloadit class.

    :Constructor Args:
        - transloadit (<transloadit.client.Transloadit>)
    """

    HEADERS = {"Transloadit-Client": "python-sdk:" + __version__}

    def __init__(self, transloadit):
        self.transloadit = transloadit

    @as_response
    def get(self, path, params=None, _hooks=None):
        """
        Makes a HTTP GET request.

        :Args:
            - path (str): URL path to which the request should be made.
            - params (Optional[dict]): Optional params to send along with the request.

        Return an instance of <transloadit.response.Response>
        """
        return requests.get(
            self._get_full_url(path),
            params=self._to_payload(params),
            headers=self.HEADERS,
            timeout=TIMEOUT,
            hooks=_hooks,
        )

    @as_response
    def post(self, path, data=None, extra_data=None, files=None):
        """
        Makes a HTTP POST request.

        :Args:
            - path (str): URL path to which the request should be made.
            - data (Optional[dict]): The body of the request. This would be stored under the 'params' field.
            - extra_data (Optional[dict]): This is also added to the body of the request but not under the
                'params' field.
            - files (Optional[dict]): Files to upload with the request. This should be a key, value pair of
                field name and file stream respectively.

        Return an instance of <transloadit.response.Response>
        """
        data = self._to_payload(data)
        if extra_data:
            data.update(extra_data)
        return requests.post(
            self._get_full_url(path),
            data=data,
            files=files,
            headers=self.HEADERS,
            timeout=TIMEOUT,
        )

    @as_response
    def put(self, path, data=None):
        """
        Makes a HTTP PUT request.

        :Args:
            - path (str): URL path to which the request should be made.
            - data (Optional[dict]): The body of the request.

        Return an instance of <transloadit.response.Response>
        """
        data = self._to_payload(data)
        return requests.put(
            self._get_full_url(path),
            data=data,
            headers=self.HEADERS,
            timeout=TIMEOUT,
        )

    @as_response
    def delete(self, path, data=None, _hooks=None):
        """
        Makes a HTTP DELETE request.

        :Args:
            - path (str): URL path to which the request should be made.
            - data (Optional[dict]): The body of the request.

        Return an instance of <transloadit.response.Response>
        """
        data = self._to_payload(data)
        return requests.delete(
            self._get_full_url(path),
            data=data,
            headers=self.HEADERS,
            timeout=TIMEOUT,
            hooks=_hooks,
        )

    def _to_payload(self, data):
        data = copy.deepcopy(data or {})
        expiry = datetime.now(timezone.utc) + timedelta(seconds=self.transloadit.duration)
        data["auth"] = {
            "key": self.transloadit.auth_key,
            "expires": expiry.strftime("%Y/%m/%d %H:%M:%S+00:00"),
        }
        json_data = json.dumps(data)
        return {"params": json_data, "signature": self._sign_data(json_data)}

    def _sign_data(self, message):
        hash_string = hmac.new(
            self.transloadit.auth_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha384
        ).hexdigest()
        return f"sha384:{hash_string}"

    def _get_full_url(self, url):
        if url.startswith(("http://", "https://")):
            return url
        else:
            return self.transloadit.service + url
