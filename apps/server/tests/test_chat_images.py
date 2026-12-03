from io import BytesIO

import pytest
from PIL import Image

from app.modules.conversation.domain.chat_image import prepare_chat_image
from app.shared.exceptions.errors import AppError


def test_image_is_normalized_to_bounded_jpeg() -> None:
    image = BytesIO()
    Image.new("RGBA", (2400, 1200), "red").save(image, format="PNG")
    with Image.open(BytesIO(prepare_chat_image(image.getvalue()))) as result:
        assert result.format == "JPEG"
        assert result.size == (1600, 800)
        assert not result.getexif()


def test_invalid_image_is_rejected() -> None:
    with pytest.raises(AppError, match="图片"):
        prepare_chat_image(b"not an image")


def test_image_orientation_is_applied_without_preserving_exif() -> None:
    source = Image.new("RGB", (64, 32), "red")
    exif = source.getexif()
    exif[274] = 6
    image = BytesIO()
    source.save(image, format="JPEG", exif=exif)
    with Image.open(BytesIO(prepare_chat_image(image.getvalue()))) as result:
        assert result.size == (32, 64)
        assert not result.getexif()
