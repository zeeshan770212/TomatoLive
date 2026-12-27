import logging
import re
import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query
from fastapi.responses import JSONResponse

from app.api.types import Limit, errors
from app.errors import BadRequestError, InvalidInputError
from app.infrastructure.database import transaction
from app.models import Order
from app.modules.auth.dependencies import CurrentCustomer, CurrentUser
from app.modules.orders import creation, listing, transitions
from app.modules.orders.access import check_access, order_not_found
from app.modules.orders.schemas import (
    CreateOrderRequest,
    HandoverRequest,
    OrderResponse,
    OrdersResponse,
    QuoteResponse,
    UpdateOrderStatusRequest,
)
from app.modules.orders.view import order_response

router = APIRouter(prefix="/api/orders", tags=["orders"])
logger = logging.getLogger(__name__)

_KEY = re.compile(r"[\x21-\x7e]{1,128}")


@router.post(
    "",
    status_code=201,
    response_model=OrderResponse,
    summary="Create an order",
    responses=errors(400, 401, 403, 409),
)
def create_order(
    body: CreateOrderRequest,
    customer: CurrentCustomer,
    idempotency_key: Annotated[
        str | None,
        Header(description="Required. 1 to 128 visible ASCII characters, unique per order."),
    ] = None,
) -> JSONResponse:
    """The order starts as `PLACED` with payment `PENDING`. Prices, fees, and tax are ours.

    Repeating a request with the same key returns the original response. Reusing the key for a
    different request returns `409 IDEMPOTENCY_CONFLICT`.
    """
    key = (idempotency_key or "").strip()
    if not key:
        raise BadRequestError(
            "The Idempotency-Key header is required", code="IDEMPOTENCY_KEY_REQUIRED"
        )
    if not _KEY.fullmatch(key):
        raise InvalidInputError("Idempotency-Key must be 1 to 128 visible ASCII characters")
    status, response = creation.create_order(customer, key, body)
    return JSONResponse(response, status)


@router.post("/quote", summary="Price a basket", responses=errors(401, 403, 409))
def quote_order(body: CreateOrderRequest, customer: CurrentCustomer) -> QuoteResponse:
    """The same body as creating an order; nothing is saved. A coupon that does not apply is
    left out of the bill and explained in `coupon_problem`."""
    return creation.quote(customer, body)


@router.get("", summary="List your orders", responses=errors(401, 404))
def list_orders(
    user: CurrentUser,
    active: Annotated[
        bool | None, Query(description="Only unfinished (`true`) or finished (`false`) orders")
    ] = None,
    limit: Limit = 50,
    after: Annotated[
        uuid.UUID | None, Query(description="The last order of the previous page")
    ] = None,
) -> OrdersResponse:
    """Newest first. Customers, restaurants, and riders see their own; admins see all.

    New orders do not shift the pages, because each starts from an order, not from a count.
    """
    return listing.list_orders(user, active, limit, after)


@router.get("/{order_id}", summary="Read an order", responses=errors(401, 403, 404))
def get_order(order_id: uuid.UUID, user: CurrentUser) -> OrderResponse:
    """Visible to its customer, its restaurant, its assigned rider, and admins."""
    with transaction() as session:
        order = session.get(Order, order_id)
        if order is None:
            raise order_not_found()
        check_access(session, user, order)
        if user.role == "ADMIN":
            logger.info(
                "audit.admin_order_read",
                extra={"admin_user_id": user.user_id, "order_id": order_id},
            )
        return order_response(session, order, user.role)


@router.post(
    "/{order_id}/status",
    summary="Change an order's status",
    responses=errors(401, 403, 404, 409),
)
def update_status(
    order_id: uuid.UUID, body: UpdateOrderStatusRequest, user: CurrentUser
) -> OrderResponse:
    """`PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`.

    The restaurant accepts (after payment) and marks ready; the assigned rider picks up and
    delivers. If the order `uses_codes`, the restaurant confirms the pickup instead
    (`/handover`), and delivering needs the customer's `code`. Customers may cancel while
    `PLACED`; restaurants while `PLACED`, `ACCEPTED`, or `READY`.
    Orders that wait too long are cancelled by the system.
    Repeating the current status returns the order unchanged.
    """
    return transitions.change_status(
        user, order_id, body.status, body.reason, body.preparation_minutes, body.code
    )


@router.post(
    "/{order_id}/handover",
    summary="Hand the food to the rider",
    responses=errors(401, 403, 404, 409),
)
def hand_over(order_id: uuid.UUID, body: HandoverRequest, user: CurrentUser) -> OrderResponse:
    """The restaurant types in the code its rider shows, which moves the order to `PICKED_UP`.

    Refused with `409` as `WRONG_CODE`, or `CODE_LOCKED` for 5 minutes after 5 wrong codes.
    """
    return transitions.hand_over(user, order_id, body.code)
