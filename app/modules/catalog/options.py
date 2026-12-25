"""Sizes and add-ons. A dish holds its own choices, because they are always read together."""

import uuid
from collections.abc import Sequence
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, model_validator

from app.api.types import Money, text, to_major
from app.models import MenuItem

ExtraPrice = Annotated[
    float, Field(ge=0, le=100_000, multiple_of=0.01, allow_inf_nan=False, examples=[40])
]


class OptionInput(BaseModel):
    id: uuid.UUID | None = Field(None, description="Send it back to keep the same option")
    name: text(100)  # type: ignore[valid-type]
    price: ExtraPrice = Field(0, description="Added to the price of the dish")
    is_available: bool = True


class OptionGroupInput(BaseModel):
    name: text(100) = Field(examples=["Size"])  # type: ignore[valid-type]
    min_choices: Annotated[int, Field(ge=0, le=30)] = 0
    max_choices: Annotated[int, Field(ge=1, le=30)] = 1
    options: Annotated[list[OptionInput], Field(min_length=1, max_length=30)]

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if not self.min_choices <= self.max_choices <= len(self.options):
            raise ValueError("choices must be between the least, the most, and how many there are")
        if sum(o.is_available for o in self.options) < self.min_choices:
            raise ValueError(
                f"too few choices are on sale in {self.name}; mark the whole dish sold out instead"
            )
        return self


class OptionGroups(BaseModel):
    groups: Annotated[list[OptionGroupInput], Field(max_length=10)]


class OptionResponse(BaseModel):
    id: uuid.UUID
    name: str
    price: Money
    is_available: bool


class OptionGroupResponse(BaseModel):
    name: str
    min_choices: int
    max_choices: int
    options: list[OptionResponse]


def to_store(body: OptionGroups, current: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An option keeps its ID only if this dish already had it, so baskets survive an edit."""
    known = {option["id"] for group in current for option in group["options"]}
    groups = []
    for group in body.groups:
        options = []
        for option in group.options:
            option_id = str(option.id) if option.id else ""
            if option_id in known:
                known.discard(option_id)  # sent twice, the second is a new option
            else:
                option_id = str(uuid.uuid4())
            options.append(
                {
                    "id": option_id,
                    "name": option.name,
                    "price_minor": round(option.price * 100),
                    "is_available": option.is_available,
                }
            )
        groups.append(
            {
                "name": group.name,
                "min_choices": group.min_choices,
                "max_choices": group.max_choices,
                "options": options,
            }
        )
    return groups


def shown(item: MenuItem) -> list[OptionGroupResponse]:
    return [
        OptionGroupResponse(
            name=group["name"],
            min_choices=group["min_choices"],
            max_choices=group["max_choices"],
            options=[
                OptionResponse(
                    id=option["id"],
                    name=option["name"],
                    price=to_major(option["price_minor"]),
                    is_available=option["is_available"],
                )
                for option in group["options"]
            ],
        )
        for group in item.option_groups
    ]


def choose(item: MenuItem, wanted: Sequence[uuid.UUID]) -> tuple[list[dict[str, Any]], str | None]:
    """The chosen options as the order will keep them, or what is wrong with the choice."""
    left = {str(option_id) for option_id in wanted}
    if len(left) != len(wanted):
        return [], f"Choose each option of {item.name} once"
    chosen = []
    for group in item.option_groups:
        picked = [o for o in group["options"] if o["id"] in left and o["is_available"]]
        left -= {o["id"] for o in picked}
        if len(picked) < group["min_choices"]:
            return [], f"Choose {group['min_choices']} from {group['name']} for {item.name}"
        if len(picked) > group["max_choices"]:
            return [], f"Choose at most {group['max_choices']} from {group['name']}"
        chosen += [{k: o[k] for k in ("id", "name", "price_minor")} for o in picked]
    if left:
        return [], f"A choice for {item.name} is no longer available"
    return chosen, None
