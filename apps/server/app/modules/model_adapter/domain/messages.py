import re
from base64 import b64encode
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_JPEG_DATA_URL = "data:image/jpeg;base64,"
_DATA_IMAGE = re.compile(r"data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+")


class TextContentPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    text: str = Field(min_length=1)


class ImageUrlSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1)

    @field_validator("url")
    @classmethod
    def jpeg_data_url(cls, value: str) -> str:
        if not value.startswith(_JPEG_DATA_URL):
            raise ValueError("图片必须以内嵌 JPEG 传递")
        payload = value[len(_JPEG_DATA_URL):]
        if not payload or not re.fullmatch(r"[A-Za-z0-9+/=]+", payload):
            raise ValueError("图片数据无效")
        return value


class ImageContentPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["image_url"] = "image_url"
    image_url: ImageUrlSource


ContentPart = Annotated[TextContentPart | ImageContentPart, Field(discriminator="type")]


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str | list[ContentPart] = Field(min_length=1)

    @model_validator(mode="after")
    def reject_image_as_text(self) -> "ChatMessage":
        if isinstance(self.content, str) and _DATA_IMAGE.search(self.content):
            raise ValueError("图片不能作为普通文本")
        return self


class TextCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    model_name: str
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None


def image_content_part(jpeg: bytes) -> ImageContentPart:
    if not jpeg:
        raise ValueError("图片内容为空")
    return ImageContentPart(image_url=ImageUrlSource(url=f"{_JPEG_DATA_URL}{b64encode(jpeg).decode('ascii')}"))


def message_has_image(message: ChatMessage) -> bool:
    if isinstance(message.content, str):
        return False
    return any(isinstance(part, ImageContentPart) for part in message.content)


def messages_have_images(messages: list[ChatMessage]) -> bool:
    return any(message_has_image(item) for item in messages)


def plain_text(message: ChatMessage) -> str:
    if isinstance(message.content, str):
        return message.content
    return "\n".join(part.text for part in message.content if isinstance(part, TextContentPart))


def image_payload_stats(messages: list[ChatMessage]) -> tuple[int, int]:
    count = 0
    total = 0
    for message in messages:
        if isinstance(message.content, str):
            continue
        for part in message.content:
            if isinstance(part, ImageContentPart):
                count += 1
                total += _b64_size(part.image_url.url[len(_JPEG_DATA_URL):])
    return count, total


def snapshot_message(message: ChatMessage) -> dict[str, object]:
    if isinstance(message.content, str):
        return {"role": message.role, "content": redact_embedded_images(message.content)}
    parts: list[dict[str, object]] = []
    for part in message.content:
        if isinstance(part, ImageContentPart):
            parts.append({
                "type": "image_url",
                "image_url": {
                    "omitted": True,
                    "media_type": "image/jpeg",
                    "bytes": _b64_size(part.image_url.url[len(_JPEG_DATA_URL):]),
                },
            })
            continue
        dumped = part.model_dump(mode="json")
        text = dumped.get("text")
        if isinstance(text, str):
            dumped["text"] = redact_embedded_images(text)
        parts.append(dumped)
    return {"role": message.role, "content": parts}


def redact_embedded_images(value: str) -> str:
    return _DATA_IMAGE.sub("[image omitted]", value)


def _b64_size(payload: str) -> int:
    padding = len(payload) - len(payload.rstrip("="))
    return max(0, (len(payload) * 3 // 4) - padding)


def build_chat_payload(
    model_name: str,
    messages: list[ChatMessage],
    parameters: dict[str, object],
    *,
    json_object: bool,
    stream: bool,
) -> dict[str, object]:
    """只转发官方文档已说明的参数。型号来自配置，不在这里指定。"""
    payload: dict[str, object] = {
        "model": model_name,
        "messages": [item.model_dump() for item in messages],
        "stream": stream,
    }
    temperature = parameters.get("temperature")
    if isinstance(temperature, int | float) and not isinstance(temperature, bool) and 0 <= float(temperature) <= 2:
        payload["temperature"] = float(temperature)
    max_tokens = parameters.get("max_tokens")
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and 1 <= max_tokens <= 393216:
        payload["max_tokens"] = max_tokens
    thinking = parameters.get("thinking")
    if thinking in {"enabled", "disabled"}:
        payload["thinking"] = {"type": thinking}
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    return payload
