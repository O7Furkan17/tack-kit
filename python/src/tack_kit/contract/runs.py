"""What started a run: the tack-kit metadata on `RUN_STARTED`."""

from typing import Annotated, Literal

from pydantic import Field
from typing_extensions import TypeAliasType

from tack_kit.contract.wire import (
    ActionId,
    ClientTurnId,
    Id,
    Name,
    Opt,
    TurnSeconds,
    WireModel,
)


class TextSource(WireModel):
    """A run started by text the user typed."""

    source: Literal["text"] = "text"
    client_turn_id: ClientTurnId
    max_seconds: TurnSeconds


class IntentSource(WireModel):
    """A run started by an intent, for example a menu item."""

    source: Literal["intent"] = "intent"
    client_turn_id: ClientTurnId
    intent: Name
    label: Opt[Annotated[str, Field(min_length=1, max_length=80)]] = None
    max_seconds: TurnSeconds


class CardSource(WireModel):
    """A run started by the answer to a card."""

    source: Literal["card"] = "card"
    client_turn_id: ClientTurnId
    card_id: Id
    action: ActionId
    max_seconds: TurnSeconds


class ServerSource(WireModel):
    """A run the server started on its own, without a request."""

    source: Literal["server"] = "server"
    max_seconds: TurnSeconds


RunInfo = TypeAliasType(
    "RunInfo",
    Annotated[
        TextSource | IntentSource | CardSource | ServerSource,
        Field(
            discriminator="source",
            description="What started a run, tagged by `source`.",
        ),
    ],
)
"""What started a run, tagged by `source`."""
