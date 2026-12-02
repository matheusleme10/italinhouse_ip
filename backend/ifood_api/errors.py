from __future__ import annotations

# kind -> status HTTP que o PORTAL devolve. Erros do iFood nunca são repassados com o mesmo status
# (um 401 do iFood não pode derrubar a sessão do usuário no portal).
KIND_TO_HTTP = {
    "config": 503,
    "auth": 502,
    "forbidden": 502,
    "not_found": 404,
    "bad_request": 502,
    "rate_limited": 429,
    "timeout": 504,
    "network": 502,
    "upstream": 502,
    "invalid_response": 502,
    "not_allowed": 403,
}


class IFoodError(Exception):
    """Erro já saneado: `message` nunca contém credencial, token ou corpo bruto da requisição."""

    def __init__(self, kind: str, message: str, *, upstream_status: int | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.upstream_status = upstream_status
        self.retry_after = retry_after

    @property
    def http_status(self) -> int:
        return KIND_TO_HTTP.get(self.kind, 502)

    def as_detail(self) -> dict:
        detail = {"code": self.kind, "message": self.message}
        if self.upstream_status:
            detail["upstreamStatus"] = self.upstream_status
        if self.retry_after is not None:
            detail["retryAfter"] = round(self.retry_after, 1)
        return detail
