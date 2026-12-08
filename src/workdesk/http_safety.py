"""Shared HTTP handling for credential-bearing requests."""

from urllib.request import HTTPRedirectHandler


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
