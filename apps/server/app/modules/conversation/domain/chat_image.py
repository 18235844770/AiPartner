from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from app.shared.exceptions.errors import AppError

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
MAX_STORED_BYTES = 1024 * 1024
IMAGE_ONLY_TEXT = "[用户分享了一张图片]"


def stored_jpeg_usable(data: bytes) -> bool:
    if not data or len(data) > MAX_STORED_BYTES or not data.startswith(b"\xff\xd8"):
        return False
    try:
        with Image.open(BytesIO(data)) as image:
            image.verify()
        return True
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return False


def prepare_chat_image(data: bytes) -> bytes:
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise AppError("请选择一张不超过 8 MB 的图片")
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > MAX_IMAGE_PIXELS or getattr(source, "is_animated", False):
                raise AppError("请选择静态图片，像素总数不能超过 2400 万")
            corrected = ImageOps.exif_transpose(source)
            corrected.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            rgba = corrected.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            # Encode fresh pixels without carrying EXIF, location, or other source metadata.
            output = BytesIO()
            rgb.save(output, "JPEG", quality=85, optimize=True)
            if output.tell() > MAX_STORED_BYTES:
                output = BytesIO()
                rgb.save(output, "JPEG", quality=65, optimize=True)
            if output.tell() > MAX_STORED_BYTES:
                raise AppError("图片压缩后仍过大，请选择更小的图片")
            return output.getvalue()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AppError("无法读取图片，请选择 JPEG、PNG 或 WebP") from exc
