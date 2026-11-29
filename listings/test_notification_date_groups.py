from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Notification
from .notification_date_groups import build_notification_date_groups


class NotificationDateGroupTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='date-group-owner', password='safe-password-123',
        )
        self.now = timezone.make_aware(timezone.datetime(2026, 11, 29, 12, 0))

    def create_notification(self, *, created_ago=timedelta(), occurred_at=None, is_read=False):
        notification = Notification.objects.create(
            recipient=self.user,
            kind='order_status',
            title='日期分组测试通知',
            message='用于验证通知按本地日期分组。',
            is_read=is_read,
        )
        created_at = self.now - created_ago
        Notification.objects.filter(pk=notification.pk).update(
            created_at=created_at,
            last_occurred_at=occurred_at,
        )
        notification.refresh_from_db()
        return notification

    def test_group_labels_cover_today_yesterday_and_dates(self):
        today = self.create_notification()
        yesterday = self.create_notification(created_ago=timedelta(days=1))
        older_same_year = self.create_notification(created_ago=timedelta(days=40))
        older_other_year = self.create_notification(created_ago=timedelta(days=500))

        groups = build_notification_date_groups(
            [today, yesterday, older_same_year, older_other_year], now=self.now,
        )

        self.assertEqual(
            [group['label'] for group in groups],
            ['今天', '昨天', '10月20日', f"{timezone.localtime(self.now - timedelta(days=500)).date().year}年{timezone.localtime(self.now - timedelta(days=500)).date().month}月{timezone.localtime(self.now - timedelta(days=500)).date().day}日"],
        )
        self.assertEqual(groups[0]['iso_date'], '2026-11-29')
        self.assertEqual(groups[0]['id'], 'notification-date-20261129')
        self.assertEqual(groups[0]['weekday'], '星期日')
        self.assertEqual(groups[3]['iso_date'], timezone.localtime(self.now - timedelta(days=500)).date().isoformat())
        self.assertEqual(
            groups[3]['iso_date'],
            timezone.localtime(self.now - timedelta(days=500)).date().isoformat(),
        )

    def test_last_occurred_at_wins_over_created_at(self):
        local_occurred = timezone.make_aware(timezone.datetime(2026, 11, 20, 8, 0))
        notification = self.create_notification(created_ago=timedelta(days=3), occurred_at=local_occurred)

        groups = build_notification_date_groups([notification], now=self.now)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['iso_date'], '2026-11-20')

    def test_counts_are_page_local_and_preserve_order(self):
        first = self.create_notification()
        second = self.create_notification()
        third = self.create_notification(is_read=True)

        groups = build_notification_date_groups([first, second, third], now=self.now)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['notifications'], [first, second, third])
        self.assertEqual(groups[0]['page_count'], 3)
        self.assertEqual(groups[0]['page_unread_count'], 2)

    def test_date_boundary_uses_local_time(self):
        before = timezone.make_aware(timezone.datetime(2026, 11, 28, 23, 30))
        after = timezone.make_aware(timezone.datetime(2026, 11, 29, 0, 30))
        first = self.create_notification(occurred_at=before)
        second = self.create_notification(occurred_at=after)

        groups = build_notification_date_groups([first, second], now=self.now)

        self.assertEqual([group['iso_date'] for group in groups], ['2026-11-28', '2026-11-29'])
        self.assertEqual(groups[0]['label'], '昨天')
        self.assertEqual(groups[1]['label'], '今天')


class NotificationDateGroupViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='date-group-viewer', password='safe-password-123',
        )
        self.client.force_login(self.user)

    def test_page_renders_group_headings_and_keeps_bulk_actions(self):
        today = Notification.objects.create(
            recipient=self.user, kind='message_received',
            title='今天的通知', message='分组渲染测试。',
        )
        yesterday = Notification.objects.create(
            recipient=self.user, kind='order_status',
            title='昨天的通知', message='分组渲染测试。',
            is_read=True,
        )
        Notification.objects.filter(pk=yesterday.pk).update(
            created_at=timezone.now() - timedelta(days=1),
        )
        yesterday.refresh_from_db()

        response = self.client.get(reverse('notification_list'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('notification_date_groups', response.context)
        groups = response.context['notification_date_groups']
        self.assertEqual([group['label'] for group in groups], ['今天', '昨天'])
        self.assertContains(response, 'id="notification-date-')
        self.assertContains(response, '本页 1 条 · 未读 1 条')
        self.assertContains(response, '本页 1 条')
        self.assertContains(response, 'notification-bulk-form')
        self.assertContains(response, 'notification-select-all')

    def test_list_orders_merged_rows_by_latest_occurrence(self):
        merged = Notification.objects.create(
            recipient=self.user, kind='message_received',
            title='被合并的通知', message='最近一次发生应该排在最前。',
        )
        plain = Notification.objects.create(
            recipient=self.user, kind='order_status',
            title='普通通知', message='按创建时间排在其后。',
        )
        older = Notification.objects.create(
            recipient=self.user, kind='report_update',
            title='较早的通知', message='没有聚合更新时间。',
        )
        now = timezone.now()
        Notification.objects.filter(pk=merged.pk).update(
            created_at=now - timedelta(days=3),
            last_occurred_at=now - timedelta(minutes=5),
        )
        Notification.objects.filter(pk=plain.pk).update(
            created_at=now - timedelta(minutes=10),
        )
        yesterday_noon = timezone.make_aware(timezone.datetime.combine(
            timezone.localtime(now).date() - timedelta(days=1),
            timezone.datetime.min.time(),
        ))
        Notification.objects.filter(pk=older.pk).update(
            created_at=yesterday_noon,
        )
        merged.refresh_from_db()
        plain.refresh_from_db()
        older.refresh_from_db()

        response = self.client.get(reverse('notification_list'))

        self.assertEqual(response.status_code, 200)
        rows = list(response.context['notifications'].object_list)
        self.assertEqual(rows, [merged, plain, older])
        groups = response.context['notification_date_groups']
        self.assertEqual([group['label'] for group in groups], ['今天', '昨天'])
        self.assertEqual(groups[0]['notifications'], [merged, plain])
        self.assertEqual(groups[1]['notifications'], [older])

    def test_empty_page_keeps_empty_state(self):
        response = self.client.get(reverse('notification_list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['notification_date_groups'], [])
        self.assertContains(response, '暂时没有通知')
