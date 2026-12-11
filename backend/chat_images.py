"""Parse bounded chat uploads and identify the formats accepted by the assistant."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException, Request
from PIL import Image
from pydantic import BaseModel, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from .materials import safe_name

MAX_IMAGES = 4
IMAGE_LIMIT = 5 * 1024 * 1024
TOTAL_LIMIT = 10 * 1024 * 1024
MESSAGE_LIMIT = 64 * 1024
MEDIA = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


class ChatMessage(BaseModel):
    requestId: UUID
    question: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] = ""


@dataclass(frozen=True)
class ChatImage:
    name: str
    media_type: str
    data: bytes

    @property
    def digest(self):
        return sha256(self.data).hexdigest()


def identify(name, data):
    try:
        with Image.open(BytesIO(data), formats=tuple(MEDIA)) as picture:
            if picture.width * picture.height > 20_000_000:
                raise ValueError("图片最多支持 2000 万像素")
            if getattr(picture, "is_animated", False):
                raise ValueError("请发送静态图片")
            picture.load()
            return ChatImage(name, MEDIA[picture.format], data)
    except (Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("请发送可读取的 PNG、JPEG 或 WebP 图片") from exc


async def read_message(request: Request):
    media = request.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    if media not in ("application/json", "multipart/form-data"):
        raise HTTPException(415, "请使用 JSON 或表单发送消息")
    bound = MESSAGE_LIMIT + (TOTAL_LIMIT if media == "multipart/form-data" else 0)
    length = request.headers.get("content-length", "")
    if length.isascii() and length.isdecimal() and int(length) > bound:
        raise HTTPException(413, "消息或图片过大")

    async def stream():
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > bound:
                raise MultiPartException("消息或图片过大")
            yield chunk

    try:
        if media == "application/json":
            return ChatMessage.model_validate_json(b"".join([chunk async for chunk in stream()])), []
        form = await MultiPartParser(
            request.headers, stream(), max_fields=1, max_files=MAX_IMAGES, max_part_size=MESSAGE_LIMIT,
        ).parse()
        try:
            message = ChatMessage.model_validate_json(form.get("message"))
            images = []
            total = 0
            for key, part in form.multi_items():
                if key == "message" and isinstance(part, str):
                    continue
                if key != "image" or not isinstance(part, UploadFile):
                    raise ValueError("仅支持上传图片")
                data = await part.read(IMAGE_LIMIT + 1)
                total += len(data)
                if len(data) > IMAGE_LIMIT or total > TOTAL_LIMIT:
                    raise HTTPException(413, "每张图片最多 5 MB，合计最多 10 MB")
                images.append(await run_in_threadpool(identify, safe_name(part.filename), data))
            return message, images
        finally:
            await form.close()
    except MultiPartException as exc:
        raise HTTPException(413, "每条消息最多发送 4 张图片，合计最多 10 MB") from exc
