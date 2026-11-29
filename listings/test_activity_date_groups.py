"""Local-date grouping for the paginated activity center feed."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from listings.activity_date_groups import build_activity_date_groups
from chat_messages.models import PrivateMessage
from listings.models import Notification


def _local_dt(**kwargs):
    """Build an aware datetime anchored to the local calendar day."""
    base = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
    return base + timedelta(**kwargs)


def _row(created_at, *, is_read=False, source='notification'):
    return {'created_at': created_at, 'is_read': is_read, 'source': source}


class BuildActivityDateGroupsTests(TestCase):
    def test_groups_by_local_date_with_labels_and_counts(self):
        today = _local_dt()
        yesterday = _local_dt(days=-1)
        rows = [
            _row(today, is_read=True),
            _row(today),
            _row(yesterday),
        ]

        groups = build_activity_date_groups(rows, now=timezone.now())

        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]['label'], '今天')
        self.assertEqual(groups[0]['rows'], [rows[0], rows[1]])
        self.assertEqual(groups[0]['page_count'], 2)
        self.assertEqual(groups[0]['page_unread_count'], 1)
        self.assertEqual(groups[1]['label'], '昨天')
        self.assertEqual(groups[1]['rows'], [rows[2]])
        self.assertEqual(groups[1]['page_count'], 1)
        self.assertEqual(groups[1]['page_unread_count'], 1)
        self.assertTrue(all(group['id'].startswith('activity-date-') for group in groups))

    def test_cross_year_date_uses_year_prefix_and_order_is_preserved(self):
        now = timezone.localtime()
        last_year_day = now.replace(
            year=now.year - 1, month=12, day=15,
            hour=12, minute=0, second=0, microsecond=0,
        )
        rows = [_row(now), _row(last_year_day)]

        groups = build_activity_date_groups(rows, now=now)

        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[1]['label'], f'{last_year_day.year}年12月15日')
        self.assertEqual(groups[0]['rows'], [rows[0]])
        self.assertEqual(groups[1]['rows'], [rows[1]])

    def test_local_time_boundary_splits_dates_across_midnight(self):
        # 23:30 yesterday and 00:30 today in local time must land in two
        # sections even though both timestamps are only one hour apart.
        today_midnight = timezone.localtime().replace(hour=0, minute=30, second=0, microsecond=0)
        yesterday_late = today_midnight - timedelta(hours=1)
        rows = [_row(today_midnight), _row(yesterday_late)]

        groups = build_activity_date_groups(rows, now=timezone.now())

        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]['label'], '今天')
        self.assertEqual(groups[1]['label'], '昨天')

    def test_rows_without_timestamp_are_skipped(self):
        rows = [_row(_local_dt()), {'is_read': False}]

        groups = build_activity_date_groups(rows, now=timezone.now())

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['page_count'], 1)


class ActivityCenterDateGroupViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='activity-dates', password='safe-password-123')
        self.other_user = User.objects.create_user(username='activity-sender', password='safe-password-123')

    def test_view_passes_local_date_groups_and_renders_section_headings(self):
        Notification.objects.create(
            recipient=self.user, kind='order_status',
            title='今天的订单通知', message='请尽快处理。',
        )
        yesterday_notification = Notification.objects.create(
            recipient=self.user, kind='comment_received',
            title='昨天的留言通知', message='有人评论了你的商品。',
            is_read=True,
        )
        Notification.objects.filter(id=yesterday_notification.id).update(
            created_at=_local_dt(days=-1),
        )
        today_message = PrivateMessage.objects.create(
            sender=self.other_user, receiver=self.user,
            content='今天的私信内容。',
        )
        PrivateMessage.objects.filter(id=today_message.id).update(
            created_at=_local_dt(minutes=-1),
        )

        self.client.login(username='activity-dates', password='safe-password-123')
        response = self.client.get(reverse('activity_center'))

        self.assertEqual(response.status_code, 200)
        groups = response.context['activity_date_groups']
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]['label'], '今天')
        self.assertEqual(groups[0]['page_count'], 2)
        self.assertEqual(groups[0]['page_unread_count'], 2)
        self.assertEqual(groups[1]['label'], '昨天')
        self.assertEqual(groups[1]['page_count'], 1)
        self.assertEqual(groups[1]['page_unread_count'], 0)
        self.assertContains(response, '本页 2 条 · 未读 2 条')
        self.assertContains(response, '本页 1 条')

    def test_empty_feed_renders_empty_state_without_groups(self):
        self.client.login(username='activity-dates', password='safe-password-123')
        response = self.client.get(reverse('activity_center'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['activity_date_groups'], [])
        self.assertContains(response, '当前筛选条件下还没有站内动态')
