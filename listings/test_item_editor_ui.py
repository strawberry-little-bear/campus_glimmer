from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse


class ItemEditorLiveRegionTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            username='editor-a11y-seller', password='safe-password-123',
        )

    def test_fill_progress_bar_has_accessible_name_and_value_text(self):
        self.client.force_login(self.seller)

        response = self.client.get(reverse('new_item'))

        self.assertContains(response, 'data-progress-track', html=False)
        self.assertContains(
            response,
            'aria-label="填写进度" aria-valuemin="0" aria-valuemax="100" '
            'aria-valuenow="0" aria-valuetext="0%"',
            html=False,
        )

    def test_trade_mode_note_announces_mode_changes(self):
        self.client.force_login(self.seller)

        response = self.client.get(reverse('new_item'))

        self.assertContains(response, 'data-trade-mode-note', html=False)
        self.assertContains(
            response,
            'class="item-editor-trade-note" role="status" aria-live="polite"',
            html=False,
        )


class DemandEditorLiveRegionTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            username='demand-a11y-seller', password='safe-password-123',
        )

    def test_fill_progress_bar_has_accessible_name_and_value_text(self):
        self.client.force_login(self.seller)

        response = self.client.get(reverse('new_demand'))

        self.assertContains(response, 'data-progress-track', html=False)
        self.assertContains(
            response,
            'aria-label="填写进度" aria-valuemin="0" aria-valuemax="100" '
            'aria-valuenow="0" aria-valuetext="0%"',
            html=False,
        )
