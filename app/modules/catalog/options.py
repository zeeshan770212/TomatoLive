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
    price: ExtraPrice = Field(
        0, description="Added to the price of the dish, or the full price if the group sets it"
    )
    is_available: bool = True


class OptionGroupInput(BaseModel):
    name: text(100) = Field(examples=["Size"])  # type: ignore[valid-type]
    min_choices: Annotated[int, Field(ge=0, le=30)] = 0
    max_choices: Annotated[int, Field(ge=1, le=30)] = 1
    sets_price: bool = Field(
        False, description="For sizes: the chosen option's price replaces the price of the dish"
    )
    options: Annotated[list[OptionInput], Field(min_length=1, max_length=30)]

    @model_validator(mode="after")
    def _possible(self) -> Self:
        if not self.min_choices <= self.max_choices <= len(self.options):
            raise ValueError("choices must be between the least, the most, and how many there are")
        if sum(o.is_available for o in self.options) < self.min_choices:
            raise ValueError(
                f"too few choices are on sale in {self.name}; mark the whole dish sold out instead"
            )
        if self.sets_price:
            if (self.min_choices, self.max_choices) != (1, 1):
                raise ValueError("customers must choose exactly one size")
            if any(o.price < 1 for o in self.options):
                raise ValueError(f"every choice in {self.name} needs a full price of at least 1")
        return self


class OptionGroups(BaseModel):
    groups: Annotated[list[OptionGroupInput], Field(max_length=10)]

    @model_validator(mode="after")
    def _one_price(self) -> Self:
        if sum(g.sets_price for g in self.groups) > 1:
            raise ValueError("only one group can set the price of a dish")
        return self


class OptionResponse(BaseModel):
    id: uuid.UUID
    name: str
    price: Money
    is_available: bool


class OptionGroupResponse(BaseModel):
    name: str
    min_choices: int
    max_choices: int
    sets_price: bool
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
                "sets_price": group.sets_price,
                "options": options,
            }
        )
    return groups


def _sets_price(group: dict[str, Any]) -> bool:
    return bool(group.get("sets_price"))  # groups saved before sizes had prices lack it


def lowest_size(groups: list[dict[str, Any]]) -> int | None:
    """The cheapest size on sale, which is the "from" price of the dish. None without sizes."""
    sizes = [o for g in groups if _sets_price(g) for o in g["options"] if o["is_available"]]
    return min((o["price_minor"] for o in sizes), default=None)


def unit_price(item: MenuItem, chosen: list[dict[str, Any]]) -> int:
    """`chosen` comes from `choose`, so a dish with sizes always has one in it."""
    base = 0 if any(_sets_price(g) for g in item.option_groups) else item.price_minor
    return base + sum(int(o["price_minor"]) for o in chosen)


def shown(item: MenuItem) -> list[OptionGroupResponse]:
    return [
        OptionGroupResponse(
            name=group["name"],
            min_choices=group["min_choices"],
            max_choices=group["max_choices"],
            sets_price=_sets_price(group),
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
