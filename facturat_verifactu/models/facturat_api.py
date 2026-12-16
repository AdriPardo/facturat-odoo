# Copyright 2026 SEREDON (Adrián Pardo Moreno)
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).
"""Client for the facturaT+ REST API (/api/v1).

Plain Python on top of ``requests``: no Odoo imports, so it can be tested
alone. The API key travels only in the ``Authorization`` header and is never
part of an exception message, a log line or a returned value.
"""

import logging
import time

import requests

_logger = logging.getLogger(__name__)

DEFAULT_URL = "https://facturat.seredon.com"
TIMEOUT = (5, 30)  # connect, read (seconds)


class FacturatError(Exception):
    """Error talking to facturaT+.

    ``retry`` tells the caller whether trying again later can succeed
    (network problems, 429, 5xx) or whether something must be fixed first
    (bad key, rejected data).
    """

    def __init__(self, message, status=None, retry=False, retry_after=None, code=None, detail=None):
        super().__init__(message)
        self.status = status
        self.retry = retry
        self.retry_after = retry_after
        # Stable code so the Odoo layer can show a translated message:
        # https, missing_key, network, unauthorized, forbidden, rate_limit,
        # unavailable, rejected.
        self.code = code
        self.detail = detail


class FacturatClient:
    def __init__(self, url, api_key, session=None, timeout=TIMEOUT):
        self.url = (url or DEFAULT_URL).strip().rstrip("/")
        self._api_key = (api_key or "").strip()
        self._session = session or requests.Session()
        self.timeout = timeout
        if not self.url.startswith("https://") and not self._is_local(self.url):
            raise FacturatError("The facturaT+ URL must use HTTPS.", retry=False, code="https")
        if not self._api_key:
            raise FacturatError("Missing facturaT+ API key.", retry=False, code="missing_key")

    @staticmethod
    def _is_local(url):
        host = url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
        return host in {"localhost", "127.0.0.1", "host.docker.internal"} or host.endswith(".local")

    def __repr__(self):
        return "<FacturatClient url=%s key=***>" % self.url

    def _scrub(self, text):
        text = str(text or "")
        if self._api_key and self._api_key in text:
            text = text.replace(self._api_key, "***")
        return text

    def _request(self, method, path, **kwargs):
        url = self.url + path
        headers = {
            "Authorization": "Bearer " + self._api_key,
            "Accept": "application/json",
            "User-Agent": "odoo-facturat_verifactu",
        }
        started = time.monotonic()
        try:
            resp = self._session.request(method, url, headers=headers, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            _logger.info("facturaT+ %s %s failed: %s", method, path, type(exc).__name__)
            raise FacturatError(
                "Could not reach facturaT+ (%s)." % type(exc).__name__,
                retry=True,
                code="network",
                detail=type(exc).__name__,
            ) from None
        elapsed = int((time.monotonic() - started) * 1000)
        _logger.debug("facturaT+ %s %s -> %s in %s ms", method, path, resp.status_code, elapsed)
        if resp.status_code < 400:
            return resp
        detail = self._detail(resp)
        status = resp.status_code
        if status == 401:
            raise FacturatError(
                "facturaT+ rejected the API key (wrong, revoked or from another account).",
                status=status,
                retry=False,
                code="unauthorized",
            )
        if status == 403:
            raise FacturatError(
                "facturaT+ refused the request: %s" % (detail or "forbidden"),
                status=status,
                retry=False,
                code="forbidden",
                detail=detail,
            )
        if status == 429:
            retry_after = resp.headers.get("Retry-After")
            raise FacturatError(
                "facturaT+ asks to slow down: %s" % detail,
                status=status,
                retry=True,
                retry_after=int(retry_after) if str(retry_after or "").isdigit() else None,
                code="rate_limit",
                detail=detail,
            )
        if status >= 500:
            raise FacturatError(
                "facturaT+ is not available right now (HTTP %s)." % status,
                status=status,
                retry=True,
                code="unavailable",
            )
        raise FacturatError(
            detail or "facturaT+ answered HTTP %s." % status, status=status, retry=False, code="rejected", detail=detail
        )

    def _detail(self, resp):
        try:
            data = resp.json()
        except ValueError:
            return self._scrub(resp.text[:300])
        detail = data.get("detail") if isinstance(data, dict) else data
        if isinstance(detail, list):
            parts = []
            for item in detail[:5]:
                if isinstance(item, dict):
                    where = ".".join(str(x) for x in item.get("loc", []) if x != "body")
                    parts.append(("%s: %s" % (where, item.get("msg"))) if where else str(item.get("msg")))
                else:
                    parts.append(str(item))
            detail = "; ".join(parts)
        elif isinstance(detail, dict):
            detail = detail.get("detail") or detail.get("mensaje") or str(detail)
        return self._scrub(detail)

    # --- operations ---------------------------------------------------------

    def account(self):
        """GET /api/v1/cuenta: who the key belongs to, its companies and AEAT mode."""
        return self._request("GET", "/api/v1/cuenta").json()

    def send_invoice(self, payload):
        """POST /api/v1/facturas. Idempotent by id_externo / numero."""
        return self._request("POST", "/api/v1/facturas", json=payload).json()

    def invoice_status(self, remote_id):
        return self._request("GET", "/api/v1/facturas/%d" % int(remote_id)).json()

    def cancel_invoice(self, remote_id):
        """POST /api/v1/facturas/anulacion: AEAT cancellation record."""
        return self._request("POST", "/api/v1/facturas/anulacion", json={"id": int(remote_id)}).json()
