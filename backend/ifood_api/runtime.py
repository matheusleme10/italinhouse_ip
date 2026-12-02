from __future__ import annotations

from .api import IFoodApi
from .auth import TokenManager
from .config import IFoodConfigError, IFoodSettings, load_settings
from .errors import IFoodError
from .service import IFoodReader
from .transport import Transport


class IFoodRuntime:
    def __init__(self, settings: IFoodSettings, *, transport: Transport | None = None):
        self.settings = settings
        self.transport = transport or Transport(settings)
        self.tokens = TokenManager(settings, self.transport)
        self.api = IFoodApi(self.transport, self.tokens)
        self.reader = IFoodReader(settings, self.api)

    async def aclose(self) -> None:
        await self.transport.aclose()


_runtime: IFoodRuntime | None = None


def get_runtime() -> IFoodRuntime:
    global _runtime
    if _runtime is None:
        try:
            _runtime = IFoodRuntime(load_settings())
        except IFoodConfigError as exc:
            raise IFoodError("config", str(exc)) from exc
    return _runtime


def set_runtime(runtime: IFoodRuntime | None) -> None:
    global _runtime
    _runtime = runtime


async def shutdown() -> None:
    global _runtime
    if _runtime is not None:
        await _runtime.aclose()
        _runtime = None
