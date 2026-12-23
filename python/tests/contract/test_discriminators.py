import json
from collections.abc import Iterator, Sequence
from typing import Any, Literal, cast, get_origin

import pytest
from contract_schema import CONTRACT_DIR, schema_validator
from jsonschema.protocols import Validator
from pydantic import BaseModel, ValidationError

from tack_kit.contract import EventRecord, WireModel
from tack_kit.contract.fixtures import VALID_SUFFIX


def _schema_of(model: type[WireModel]) -> Validator:
    return schema_validator(model.__name__)


def _wire_models(value: object) -> Iterator[WireModel]:
    if isinstance(value, WireModel):
        yield value
    if isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _wire_models(getattr(value, name))
    elif isinstance(value, list | tuple):
        for item in cast("Sequence[object]", value):
            yield from _wire_models(item)


def _cases() -> list[Any]:
    cases: dict[tuple[str, str], Any] = {}
    for path in sorted((CONTRACT_DIR / "fixtures/valid").glob(f"*{VALID_SUFFIX}")):
        for line in path.read_text(encoding="utf-8").splitlines():
            for model in _wire_models(EventRecord.model_validate_json(line)):
                for name, field in type(model).model_fields.items():
                    if get_origin(field.annotation) is not Literal:
                        continue
                    if field.is_required():
                        continue
                    wire_name = field.alias or name
                    key = (type(model).__name__, wire_name)
                    cases.setdefault(
                        key, pytest.param(model, wire_name, id="-".join(key))
                    )
    return list(cases.values())


@pytest.mark.parametrize(("model", "wire_name"), _cases())
def test_wire_json_without_a_literal_field_is_rejected_like_the_schema(
    model: WireModel, wire_name: str
) -> None:
    payload = model.model_dump(mode="json")
    del payload[wire_name]

    with pytest.raises(ValidationError):
        type(model).model_validate_json(json.dumps(payload))
    assert not _schema_of(type(model)).is_valid(payload)
