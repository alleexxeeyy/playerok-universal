from __future__ import annotations

from contextvars import ContextVar
from logging import getLogger
from typing import Annotated, Any, Generic, Optional, TypeVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic.functional_validators import ModelWrapValidatorHandler


logger = getLogger("playerokapi")

T = TypeVar("T")

_reported: set[tuple] = set()
_MAX_REPORTED = 1000
_unparsed: ContextVar[list[str] | None] = ContextVar("unparsed", default=None)


def _describe(error: ValidationError) -> str:
    first = error.errors(include_url=False)[0]
    loc = ".".join(str(part) for part in first.get("loc", ())) or "-"
    return f"{first.get('type')} в {loc}"


def _report(field: str, value: Any, error: ValidationError, default: Any = None):
    if isinstance(value, str) and len(value) <= 64:
        key = (field, value)
        shown = repr(value)
    else:
        key = (field, type(value).__name__, _describe(error))
        shown = f"{type(value).__name__} ({_describe(error)})"
    if key not in _reported and len(_reported) < _MAX_REPORTED:
        _reported.add(key)
        logger.debug(f"Не удалось разобрать поле {field}: {shown}, будет {default!r}")


def _or_none(value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo) -> Any:
    try:
        return handler(value)
    except ValidationError as e:
        _report(info.field_name, value, e)
        return None


Tolerant = Annotated[Optional[T], WrapValidator(_or_none)]


def _to_text(value: Any) -> Any:
    # у переключателей Playerok присылает true/false, у выбора нескольких значений — список
    if isinstance(value, bool):
        return "Да" if value else "Нет"
    if isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value):
        return ", ".join(str(_to_text(v)) for v in value)
    return value


Text = Annotated[Optional[str], BeforeValidator(_to_text)]


class PlayerokModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="ignore",
        coerce_numbers_to_str=True,
        use_attribute_docstrings=True,
    )

    _unparsed_fields: tuple[str, ...] = PrivateAttr(())

    @property
    def unparsed_fields(self) -> tuple[str, ...]:
        """ Поля объекта и вложенных в него, которые Playerok прислал в неожиданном виде: их значения потеряны. """
        return self._unparsed_fields

    @model_validator(mode="wrap")
    @classmethod
    def _collect_unparsed(cls, data: Any, handler: ModelWrapValidatorHandler) -> Any:
        token = _unparsed.set([])
        try:
            obj = handler(data)
            fields = _unparsed.get()
        finally:
            _unparsed.reset(token)
        if fields:
            obj._unparsed_fields = tuple(fields)
            outer = _unparsed.get()
            if outer is not None:
                outer += fields
        return obj

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {
                k: [i for i in v if i is not None] if isinstance(v, list) else v
                for k, v in data.items() if v is not None
            }
        return data

    @field_validator("*", mode="wrap")
    @classmethod
    def _keep_the_rest(cls, value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo) -> Any:
        # Playerok меняет типы полей без предупреждения: теряем только само поле, а не весь товар или сделку
        try:
            return handler(value)
        except ValidationError as e:
            fields = _unparsed.get()
            if fields is not None:
                fields.append(info.field_name)
            default = cls.model_fields[info.field_name].get_default(call_default_factory=True)
            if not isinstance(value, list) or not isinstance(default, list):
                _report(info.field_name, value, e, default)
                return default
            kept = []
            for element in value:
                try: kept += handler([element])
                except ValidationError as error: _report(info.field_name, element, error)
            return kept


class PageInfo(PlayerokModel):
    """
    Информация о странице.
    """

    start_cursor: str | None = None
    """ Курсор начала страницы. """
    end_cursor: str | None = None
    """ Курсор конца страницы. """
    has_previous_page: bool | None = None
    """ Имеет ли предыдущую страницу. """
    has_next_page: bool | None = None
    """ Имеет ли следующую страницу. """


class Page(PlayerokModel, Generic[T]):
    """
    Страница объектов. Объект, который не удалось разобрать, пропускается с предупреждением в лог.
    """

    items: list[Annotated[T, WrapValidator(_or_none)]] = []
    """ Объекты страницы. """
    page_info: PageInfo | None = None
    """ Информация о странице. """
    total_count: int | None = None
    """ Всего объектов. """

    @model_validator(mode="before")
    @classmethod
    def _from_edges(cls, data: Any) -> Any:
        if isinstance(data, dict) and "edges" in data:
            edges = data.get("edges") or []
            data = {**data, "items": [e["node"] for e in edges if isinstance(e, dict) and e.get("node") is not None]}
        return data

    @field_validator("items", mode="after")
    @classmethod
    def _skip_broken(cls, items: list) -> list:
        return [item for item in items if item is not None]
