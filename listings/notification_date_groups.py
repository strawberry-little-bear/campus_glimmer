"""Turn a paginated notification list into readable local-date sections.

Grouping happens after pagination, so a section's counts describe the rows the
user can see on this page. They must never be presented as totals for the whole
filtered result set.
"""

from datetime import timedelta

from django.utils import timezone


WEEKDAYS = ('星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日')


def _display_time(notification):
    return notification.last_occurred_at or notification.created_at


def format_date_label(date, today):
    if date == today:
        return '今天'
    if date == today - timedelta(days=1):
        return '昨天'
    if date.year == today.year:
        return f'{date.month}月{date.day}日'
    return f'{date.year}年{date.month}月{date.day}日'


def build_notification_date_groups(notifications, *, now=None):
    """Build display sections without changing the queryset or its order."""
    local_now = timezone.localtime(now or timezone.now())
    today = local_now.date()
    groups_by_date = {}

    for notification in notifications:
        occurred_at = _display_time(notification)
        if not occurred_at:
            continue
        local_date = timezone.localtime(occurred_at).date()
        if local_date not in groups_by_date:
            groups_by_date[local_date] = {
                'id': f'notification-date-{local_date.strftime("%Y%m%d")}',
                'iso_date': local_date.isoformat(),
                'label': format_date_label(local_date, today),
                'weekday': WEEKDAYS[local_date.weekday()],
                'notifications': [],
                'page_unread_count': 0,
                'page_count': 0,
            }
        group = groups_by_date[local_date]
        group['notifications'].append(notification)
        group['page_count'] += 1
        if not notification.is_read:
            group['page_unread_count'] += 1

    return list(groups_by_date.values())