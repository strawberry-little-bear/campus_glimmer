# -*- coding: utf-8 -*-
"""Normalize avatar uploads before they reach long-lived profile storage.

Product photos and avatars have different limits: a marketplace photo may keep
some detail at 1600px, while every avatar read path renders at most 160px.
This module therefore makes the stored avatar a bounded square WebP instead of
re-saving the original phone-sized upload.
"""

from io import BytesIO
from uuid import uuid4

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_AVATAR_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_AVATAR_UPLOAD_PIXELS = 20_000_000
AVATAR_EDGE_PIXELS = 512
AVATAR_KEEP_THRESHOLD_BYTES = 512 * 1024
AVATAR_QUALITY_LADDER = (86, 76, 66)


class AvatarImageLimitError(ValueError):
    """The upload exceeds a declared hard limit."""


def _as_rgba(image):
    """WebP can preserve transparency, but rare Pillow modes must be normalized first."""
    if image.mode == 'RGBA':
        return image
    if 'A' in image.getbands() or image.mode in ('LA', 'PA'):
        return image.convert('RGBA')
    return image.convert('RGB')


def normalize_avatar_image(uploaded):
    """Return a small centered square avatar, or an already web-friendly upload."""
    if uploaded is None:
        return uploaded
    if uploaded.size is None or uploaded.size > MAX_AVATAR_UPLOAD_BYTES:
        raise AvatarImageLimitError('avatar-too-large')

    uploaded.file.seek(0)
    try:
        with Image.open(uploaded.file) as source:
            width, height = source.size
            if width * height > MAX_AVATAR_UPLOAD_PIXELS:
                raise AvatarImageLimitError('too-many-avatar-pixels')
            # A small square already matches every avatar slot. Re-encoding it
            # would only risk losing detail without reducing meaningful bandwidth.
            if (
                width == height
                and width <= AVATAR_EDGE_PIXELS
                and uploaded.size <= AVATAR_KEEP_THRESHOLD_BYTES
            ):
                source.seek(0)
                return uploaded

            oriented = ImageOps.exif_transpose(source) or source
            fitted = ImageOps.fit(
                oriented,
                (AVATAR_EDGE_PIXELS, AVATAR_EDGE_PIXELS),
                Image.Resampling.LANCZOS,
                centering=(0.5, 0.5),
            )
            normalized = _as_rgba(fitted)
    except AvatarImageLimitError:
        raise
    except UnidentifiedImageError as exc:
        raise ValueError('undecodable-avatar') from exc

    output = None
    for quality in AVATAR_QUALITY_LADDER:
        output = BytesIO()
        normalized.save(output, format='WEBP', quality=quality, method=4)
        if output.tell() <= AVATAR_KEEP_THRESHOLD_BYTES:
            break

    output.seek(0)
    result = ContentFile(output.read(), name=f'{uuid4().hex}.webp')
    result.content_type = 'image/webp'
    return result
