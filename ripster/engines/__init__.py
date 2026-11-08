"""Engine abstraction layer."""
from .base import EngineBase, EngineResult
from .registry import get_engine, REGISTRY

__all__ = ["EngineBase", "EngineResult", "get_engine", "REGISTRY"]

# Единственный движок, который импортируется здесь: остальные подтягивает тот,
# кто их зовёт (runner, routes), а @register живёт именно от импорта модуля.
# Без этой строки get_engine('youtube') падал KeyError в установках, где
# selfcheck-обход движков не запускался.
from . import youtube  # noqa: F401  (регистрация @register)

# Zvuk — тот же случай: get_engine('zvuk') падал KeyError именно потому,
# что модуль никто не импортировал и @register не выполнялся. Держим
# движок в реестре всегда; доступен ли он по факту, решает проверка токена
# перед прогоном (см. runner._zvuk_preflight), а не наличие записи в реестре.
from . import zvuk  # noqa: F401  (регистрация @register)
