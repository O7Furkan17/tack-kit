"""Card content: the `content` of an `ACTIVITY_SNAPSHOT`."""

# Pyright rejects narrowing a mutable field, but wire models are frozen.
# pyright: reportIncompatibleVariableOverride=false

from typing import Annotated, Final, Literal, Self

from pydantic import Field, model_validator
from pydantic.config import JsonDict
from typing_extensions import TypeAliasType

from tack_kit.contract.wire import ActionId, JsonObject, Opt, WireModel

CardActionRole = TypeAliasType(
    "CardActionRole",
    Annotated[
        Literal["primary", "secondary", "danger", "dismiss"],
        Field(
            description=(
                "What choosing an action means. The UI derives look and order from it."
            )
        ),
    ],
)
"""What choosing an action means. The UI derives look and order from it."""


class CardAction(WireModel):
    """One button on a card."""

    id: ActionId
    label: Annotated[str, Field(min_length=1, max_length=80)]
    role: CardActionRole


_AT_MOST_ONE_DISMISS: Final[JsonDict] = {
    "contains": {
        "type": "object",
        "properties": {"role": {"const": "dismiss"}},
        "required": ["role"],
    },
    "minContains": 0,
    "maxContains": 1,
}


class _CardBase(WireModel):
    # First, so that `state` is the first JSON key.
    state: str
    actions: Annotated[
        list[CardAction],
        Field(min_length=1, max_length=8, json_schema_extra=_AT_MOST_ONE_DISMISS),
    ]
    data: JsonObject

    @model_validator(mode="after")
    def _check_actions(self) -> Self:
        # JSON Schema cannot check that ids are unique.
        ids = [action.id for action in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("action ids must be unique within a card")
        if sum(action.role == "dismiss" for action in self.actions) > 1:
            raise ValueError("a card has at most one dismiss action")
        return self


class OpenCard(_CardBase):
    """A card waiting for an answer."""

    state: Literal["open"] = "open"


class AnsweredCard(_CardBase):
    """A card the user answered."""

    state: Literal["answered"] = "answered"
    action: ActionId
    summary: Opt[Annotated[str, Field(min_length=1, max_length=500)]] = None

    @model_validator(mode="after")
    def _check_chosen_action(self) -> Self:
        if all(choice.id != self.action for choice in self.actions):
            raise ValueError("the chosen action must be one of the card's actions")
        return self


class ExpiredCard(_CardBase):
    """A card replaced by a newer card of the same kind."""

    state: Literal["expired"] = "expired"


CardContent = TypeAliasType(
    "CardContent",
    Annotated[
        OpenCard | AnsweredCard | ExpiredCard,
        Field(
            discriminator="state",
            description="The content of a card snapshot, tagged by `state`.",
        ),
    ],
)
"""The content of a card snapshot, tagged by `state`."""
