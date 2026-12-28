"""Отображение времени базы в часовом поясе Москвы."""
from datetime import datetime, timedelta, timezone

MOSCOW = timezone(timedelta(hours=3))


def moscow_time(value, *, date_only=False):
    if not value:
        return '—'
    stored = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    return stored.astimezone(MOSCOW).strftime('%d.%m.%Y' if date_only else '%d.%m.%Y %H:%M:%S')
