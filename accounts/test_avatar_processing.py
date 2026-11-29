# -*- coding: utf-8 -*-
"""Avatar upload normalization guards for long-lived profile storage."""

from io import BytesIO

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from PIL import Image

from .forms import ProfileUpdateForm
from .image_processing import (
    AVATAR_EDGE_PIXELS,
    AvatarImageLimitError,
    normalize_avatar_image,
)


def build_image_file(width, height, color=(120, 160, 200), fmt="PNG"):
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format=fmt)
    return SimpleUploadedFile("avatar.png", buffer.getvalue(), content_type=f"image/{fmt.lower()}")


class NormalizeAvatarImageTests(TestCase):
    def test_small_square_upload_is_kept_unchanged(self):
        upload = build_image_file(256, 256)

        result = normalize_avatar_image(upload)

        self.assertIs(result, upload)

    def test_large_rectangular_upload_becomes_square_webp(self):
        upload = build_image_file(1600, 900)

        result = normalize_avatar_image(upload)

        self.assertEqual(result.content_type, "image/webp")
        self.assertTrue(result.name.endswith(".webp"))
        image = Image.open(result)
        self.assertEqual(image.size, (AVATAR_EDGE_PIXELS, AVATAR_EDGE_PIXELS))
        self.assertEqual(image.format, "WEBP")

    def test_oversized_upload_is_rejected_before_decoding(self):
        # A real PNG header first, padded past the byte limit, so the size
        # guard trips before any decode attempt instead of image validation.
        buffer = BytesIO()
        Image.new("RGB", (256, 256)).save(buffer, format="PNG")
        payload = buffer.getvalue() + b"0" * (5 * 1024 * 1024)
        upload = SimpleUploadedFile("avatar.png", payload, content_type="image/png")

        with self.assertRaises(AvatarImageLimitError):
            normalize_avatar_image(upload)

    def test_undecodable_upload_is_rejected_as_invalid(self):
        upload = SimpleUploadedFile("avatar.png", b"not-an-image", content_type="image/png")

        with self.assertRaises(ValueError):
            normalize_avatar_image(upload)


class AvatarUploadFastFeedbackTests(TestCase):
    """超限头像应当当场被前端拦下，而不是等提交后才失败。"""

    def setUp(self):
        self.user = User.objects.create_user(
            username='avatar-feedback', password='safe-password-123',
        )
        self.client.force_login(self.user)

    def test_edit_page_announces_upload_feedback_and_limit(self):
        response = self.client.get(reverse('edit_profile'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-live="polite"')
        self.assertContains(response, '头像不能超过 5 MB，请压缩后再上传。')
        # 纯文件输入不应再带出 widget 自带的清除复选框。
        self.assertNotContains(response, 'name="avatar-clear"')

    def test_stylesheet_styles_the_avatar_status(self):
        css = (settings.BASE_DIR / 'static' / 'css' / 'style.css').read_text(
            encoding='utf-8',
        )

        self.assertIn('.profile-avatar-status', css)
        self.assertIn('.profile-avatar-status.is-error', css)


class ProfileUpdateAvatarTests(TestCase):
    def test_form_normalizes_large_avatar(self):
        form = ProfileUpdateForm(data={}, files={"avatar": build_image_file(1200, 800)})

        self.assertTrue(form.is_valid(), form.errors)
        avatar = form.cleaned_data["avatar"]
        self.assertEqual(avatar.content_type, "image/webp")

    def test_form_reports_friendly_error_for_oversized_avatar(self):
        buffer = BytesIO()
        Image.new("RGB", (256, 256)).save(buffer, format="PNG")
        payload = buffer.getvalue() + b"0" * (5 * 1024 * 1024)
        upload = SimpleUploadedFile("avatar.png", payload, content_type="image/png")
        form = ProfileUpdateForm(data={}, files={"avatar": upload})

        self.assertFalse(form.is_valid())
        self.assertIn("头像过大", str(form.errors["avatar"][0]))

    def test_form_clearing_avatar_does_not_trigger_processing_error(self):
        form = ProfileUpdateForm(data={"avatar-clear": "on"}, files={})

        self.assertTrue(form.is_valid(), form.errors)
        # ModelForm resolves the cleared field back to the stored avatar.
        self.assertEqual(form.cleaned_data["avatar"], "avatars/default.png")

    def test_form_keeps_stored_avatar_when_no_new_file_is_uploaded(self):
        form = ProfileUpdateForm(
            data={"avatar": "avatars/stored.png"},
            initial={"avatar": "avatars/stored.png"},
            files={},
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["avatar"], "avatars/stored.png")
