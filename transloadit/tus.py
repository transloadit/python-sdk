"""Resumable uploads with tuspy that stay on the host they were started on."""
from urllib.parse import urljoin

import requests
from tusclient import client, uploader
from tusclient.exceptions import TusCommunicationError, TusUploadFailed
from tusclient.request import TusRequest, catch_requests_error

from .request_errors import hide_request_url


class _Session(requests.Session):
    def request(self, method, url, *args, **kwargs):
        with hide_request_url(url):
            return super().request(method, url, *args, **kwargs)

    def rebuild_auth(self, prepared_request, response):
        # Requests calls this hook for each redirect, before it sends the next request.
        # Its rule for keeping credentials is also the rule for the upload: the same
        # host and port, or an upgrade from http to https on the default ports.
        if self.should_strip_auth(response.request.url, prepared_request.url):
            raise TusCommunicationError(
                f"The upload server answered with status {response.status_code} and a redirect "
                "to another host, which is not followed.",
                response.status_code,
            )
        if response.request.method == "PATCH" and response.status_code not in (307, 308):
            raise TusCommunicationError(
                f"The upload server answered with status {response.status_code}, a redirect "
                "that is followed without the file content.",
                response.status_code,
            )
        super().rebuild_auth(prepared_request, response)


# tuspy has no option for redirects or for a session. The methods below are those of
# tuspy that send a request, with the session above instead of the requests module.


def _read_offset(headers):
    try:
        return int(headers.get("upload-offset"))
    except (TypeError, ValueError):
        return None


class _Request(TusRequest):
    def perform(self):
        try:
            chunk = self.file.read(self._content_length)
            self.add_checksum(chunk)
            # Requests sends the content of text files as UTF-8.
            self.sent_bytes = len(chunk.encode() if isinstance(chunk, str) else chunk)
            with _Session() as session:
                response = session.patch(self._url, data=chunk, headers=self._request_headers)
        except requests.RequestException as error:
            raise TusUploadFailed(error)
        self.status_code = response.status_code
        self.response_content = response.content
        self.response_headers = {name.lower(): value for name, value in response.headers.items()}


class Uploader(uploader.Uploader):
    @catch_requests_error
    def create_url(self):
        with _Session() as session:
            response = session.post(self.client.url, headers=self.get_url_creation_headers())
        url = response.headers.get("location")
        # Only the Location of a successful answer is the address of a new upload. The tus
        # protocol allows another host there: it is the server's choice, not a redirect.
        if url is None or not 200 <= response.status_code < 300:
            raise TusCommunicationError(
                f"Attempt to retrieve create file url with status {response.status_code}",
                response.status_code,
                response.content,
            )
        return urljoin(response.url, url)

    @catch_requests_error
    def get_offset(self):
        with _Session() as session:
            # Like tuspy, this does not follow any redirects.
            response = session.head(self.url, headers=self.get_headers())
        offset = _read_offset(response.headers)
        if offset is None or not 200 <= response.status_code < 300:
            raise TusCommunicationError(
                f"Attempt to retrieve offset fails with status {response.status_code}",
                response.status_code,
                response.content,
            )
        request = getattr(self, "request", None)  # The one that failed.
        if offset < 0 or request is not None and offset > self.offset + request.sent_bytes:
            raise TusCommunicationError(
                f"Attempt to retrieve offset returned {offset}, which was not sent yet",
                response.status_code,
                response.content,
            )
        return offset

    def _do_request(self):
        self.request = _Request(self)
        if self.offset == self.stop_at:
            # A retry found out that the server already has the whole file.
            self.request.response_headers = {"upload-offset": str(self.offset)}
            return
        try:
            self.request.perform()
            if not 200 <= self.request.status_code < 300:
                raise TusUploadFailed("", self.request.status_code, self.request.response_content)
        except TusUploadFailed as error:
            self._retry_or_cry(error)
        else:
            # Without progress, tuspy would send the same part of the file forever.
            offset = _read_offset(self.request.response_headers)
            if offset is None or not self.offset < offset <= self.offset + self.request.sent_bytes:
                raise TusCommunicationError(
                    f"The upload server answered with offset {offset} after it was sent "
                    f"{self.request.sent_bytes} bytes at offset {self.offset}.",
                    self.request.status_code,
                    self.request.response_content,
                )


class TusClient(client.TusClient):
    def uploader(self, *args, **kwargs):
        kwargs["client"] = self
        return Uploader(*args, **kwargs)
