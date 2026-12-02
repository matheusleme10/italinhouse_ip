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
    # escritas (homologação do Catalog): erros que o administrador precisa ver com clareza
    "validation": 422,      # recusado pelo PORTAL antes de qualquer chamada (payload inválido)
    "rejected": 422,        # recusado pelo iFood (400/422) — o código/mensagem do iFood vão no detalhe
    "conflict": 409,        # 409 do iFood (ex.: externalCode já usado, pausa sobreposta)
}


class IFoodError(Exception):
    """Erro já saneado: `message` nunca contém credencial, token ou corpo bruto da requisição."""

    def __init__(self, kind: str, message: str, *, upstream_status: int | None = None, retry_after: float | None = None,
                 upstream_code: str | None = None, fields: dict | None = None, extra: dict | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.upstream_status = upstream_status
        self.retry_after = retry_after
        self.upstream_code = upstream_code          # `code`/`error_code` devolvido pelo iFood (ex.: InterruptionOverlap)
        self.fields = fields                        # campo -> mensagem (validação local)
        self.extra = extra                          # ex.: registro da operação, para a interface mostrar mesmo na falha

    @property
    def http_status(self) -> int:
        return KIND_TO_HTTP.get(self.kind, 502)

    def as_detail(self) -> dict:
        detail = {"code": self.kind, "message": self.message}
        if self.upstream_status:
            detail["upstreamStatus"] = self.upstream_status
        if self.retry_after is not None:
            detail["retryAfter"] = round(self.retry_after, 1)
        if self.upstream_code:
            detail["upstreamCode"] = self.upstream_code
        if self.fields:
            detail["fields"] = self.fields
        if self.extra:
            detail.update(self.extra)
        return detail
