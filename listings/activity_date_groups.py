"""Turn a paginated activity feed into readable local-date sections.

Activity rows are merged dicts, not model instances, so the notification
group builder cannot be reused directly. Grouping still happens after
pagination: section counts describe the rows visible on this page and must
never be presented as totals for the whole filtered result set.
"""

from listings.notification_date_groups import WEEKDAYS, format_date_label
from django.utils import timezone


def build_activity_date_groups(rows, *, now=None):
    """Group page-local activity dicts by local calendar date."""
    local_now = timezone.localtime(now or timezone.now())
    today = local_now.date()
    groups_by_date = {}

    for row in rows:
        occurred_at = row.get('created_at')
        if not occurred_at:
            continue
        local_date = timezone.localtime(occurred_at).date()
        if local_date not in groups_by_date:
            groups_by_date[local_date] = {
                'id': f'activity-date-{local_date.strftime("%Y%m%d")}',
                'iso_date': local_date.isoformat(),
                'label': format_date_label(local_date, today),
                'weekday': WEEKDAYS[local_date.weekday()],
                'rows': [],
                'page_count': 0,
                'page_unread_count': 0,
            }
        group = groups_by_date[local_date]
        group['rows'].append(row)
        group['page_count'] += 1
        if not row.get('is_read'):
            group['page_unread_count'] += 1

    return list(groups_by_date.values())
