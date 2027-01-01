"""Cliente mínimo de Microsoft Graph. Solo emite peticiones GET."""

import http.client
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

BASE = "https://graph.microsoft.com/v1.0"
GRAPH_HOST = "graph.microsoft.com"
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
TOKEN_TTL = 300  # segundos; az devuelve su token en caché mientras sea válido


class GraphError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(f"HTTP {status} {code}: {message}".rstrip(": "))
        self.status = status
        self.code = code


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """No reenvía el token cuando Graph redirige la descarga a otro host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urlsplit(newurl).hostname != urlsplit(req.full_url).hostname:
            new.remove_header("Authorization")
        return new


def az_token() -> str:
    """Token de la sesión activa de Azure CLI, o GRAPH_TOKEN si está definido."""
    if token := os.environ.get("GRAPH_TOKEN"):
        return token
    az = shutil.which("az")
    if not az:
        raise RuntimeError("No se encontró Azure CLI (az) ni la variable GRAPH_TOKEN.")
    result = subprocess.run(
        [az, "account", "get-access-token", "--resource", "https://graph.microsoft.com",
         "--query", "accessToken", "-o", "tsv"],
        capture_output=True, text=True,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError("Azure CLI no entregó un token. Ejecuta az login primero.")
    return result.stdout.strip()


class GraphClient:
    def __init__(self, token_provider=az_token, opener=None, sleep=time.sleep):
        self._token_provider = token_provider
        self._opener = opener or urllib.request.build_opener(_SafeRedirect)
        self._sleep = sleep
        self._token = None
        self._token_time = 0.0

    def _get_token(self) -> str:
        if self._token is None or time.monotonic() - self._token_time > TOKEN_TTL:
            self._token = self._token_provider()
            self._token_time = time.monotonic()
        return self._token

    def _request(self, path_or_url: str, consume):
        """Abre la URL y entrega la respuesta a `consume`, con reintentos."""
        url = path_or_url if path_or_url.startswith("https://") else BASE + path_or_url
        if urlsplit(url).hostname != GRAPH_HOST:
            raise ValueError("Solo se envía el token a graph.microsoft.com.")
        for attempt in range(1, MAX_ATTEMPTS + 1):
            request = urllib.request.Request(
                url, headers={"Authorization": f"Bearer {self._get_token()}"}, method="GET")
            try:
                with self._opener.open(request, timeout=120) as response:
                    return consume(response)
            except urllib.error.HTTPError as exc:
                error = _parse_error(exc)
                if exc.code not in RETRY_STATUS or attempt == MAX_ATTEMPTS:
                    raise error from None
                delay = _retry_after(exc) or 2 ** attempt
            except (urllib.error.URLError, http.client.HTTPException,
                    TimeoutError, ConnectionError) as exc:
                if attempt == MAX_ATTEMPTS:
                    raise GraphError(0, "NetworkError", type(exc).__name__) from None
                delay = 2 ** attempt
            self._sleep(delay)

    def get(self, path: str) -> dict:
        return self._request(path, lambda response: json.loads(response.read()))

    def pages(self, path: str):
        """Recorre todos los elementos de una colección, siguiendo @odata.nextLink."""
        url = path
        while url:
            page = self.get(url)
            yield from page.get("value", [])
            url = page.get("@odata.nextLink")

    def download(self, path: str, target: Path) -> int:
        """Descarga a un archivo temporal y lo renombra solo si llegó completo."""
        partial = target.with_name(target.name + ".part")

        def save(response) -> int:
            expected = response.headers.get("Content-Length")
            with partial.open("wb") as out:
                shutil.copyfileobj(response, out, 1024 * 1024)
            size = partial.stat().st_size
            if expected is not None and size != int(expected):
                raise http.client.IncompleteRead(b"", int(expected) - size)
            return size

        try:
            size = self._request(path, save)
            partial.replace(target)
            return size
        finally:
            partial.unlink(missing_ok=True)


def _parse_error(exc: urllib.error.HTTPError) -> GraphError:
    try:
        error = json.loads(exc.read()).get("error", {})
        return GraphError(exc.code, error.get("code", "Unknown"), error.get("message", ""))
    except (ValueError, AttributeError, OSError):
        return GraphError(exc.code, "Unknown")


def _retry_after(exc: urllib.error.HTTPError) -> int | None:
    value = exc.headers.get("Retry-After") if exc.headers else None
    return int(value) if value and value.isdigit() else None
