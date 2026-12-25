"""Photos of restaurants and dishes. Every upload is decoded and written again, so what we serve
is a plain picture of a sensible size: no scripts, no camera location, no surprises."""

import uuid
import warnings
from io import BytesIO
from threading import BoundedSemaphore

from fastapi import APIRouter, Request, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from app.api.types import errors
from app.errors import InvalidInputError, NotFoundError, PayloadTooLargeError
from app.infrastructure.database import transaction
from app.models import MenuItem, Photo, Restaurant

router = APIRouter(prefix="/api/photos", tags=["restaurants"])
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
LONGEST_SIDE = 1280
_decoding = BoundedSemaphore(2)  # a decoded photo can take 120 MB of memory


async def photo_body(request: Request) -> bytes:
    """Stops reading at the limit, whatever length the client claimed."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BYTES:
            raise PayloadTooLargeError("Choose a photo smaller than 8 MB")
    return bytes(body)


def clean(raw: bytes) -> bytes:
    with _decoding:
        return _clean(raw)


def _clean(raw: bytes) -> bytes:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            picture = Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP"))
        # The size comes from the header, before any pixel is decoded.
        if picture.width * picture.height > MAX_PIXELS:
            raise PayloadTooLargeError("Choose a photo with fewer than 40 megapixels")
        picture.draft("RGB", (LONGEST_SIDE, LONGEST_SIDE))
        upright = ImageOps.exif_transpose(picture)
        if upright.has_transparency_data:
            cutout = upright.convert("RGBA")
            upright = Image.new("RGBA", cutout.size, "white")
            upright.alpha_composite(cutout)
        upright = upright.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise InvalidInputError("Choose a JPEG, PNG, or WebP photo") from None
    upright.thumbnail((LONGEST_SIDE, LONGEST_SIDE))
    out = BytesIO()
    upright.save(out, "WEBP", quality=80)
    return out.getvalue()


def replace(session: Session, owner: Restaurant | MenuItem, content: bytes | None) -> None:
    """A new photo gets a new address, so browsers may keep each one for ever."""
    old = session.get(Photo, owner.photo_id) if owner.photo_id else None
    owner.photo_id = None
    if content is not None:
        photo = Photo(content=content)
        session.add(photo)
        session.flush()
        owner.photo_id = photo.id
    session.flush()
    if old is not None:
        session.delete(old)
        session.flush()


def photo_url(photo_id: uuid.UUID | None) -> str | None:
    return f"/api/photos/{photo_id}" if photo_id else None


@router.get(
    "/{photo_id}",
    summary="A photo",
    response_class=Response,
    responses={200: {"content": {"image/webp": {}}}, **errors(404)},
)
def get_photo(photo_id: uuid.UUID) -> Response:
    with transaction() as session:
        photo = session.get(Photo, photo_id)
        if photo is None:
            raise NotFoundError("Photo not found")
        content = photo.content
    return Response(
        content,
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
