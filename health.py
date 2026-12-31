"""Read-only, aggregate diagnostics. Never forward raw exceptions or targets."""
from collections import Counter
from datetime import timedelta


ALERT_REASONS = {'投递超时', '网络异常', '权限不足', '会话不可用', '消息限流', '卡片异常',
                 '投递失败', '订阅已取消', '无目标', '快讯已过期', '时间无效'}


def snapshot(cfg, state, latest, weekly, now, find_report, queue):
    today = now.date()
    day = today.isoformat()
    no_news = set(state.get('daily_no_news_dates') or [])
    no_news.add(state.get('daily_no_news_date'))
    days = []
    for offset in range(7, 0, -1):
        date = (today - timedelta(days=offset)).isoformat()
        record = find_report(date)
        if isinstance(record, dict) and record.get('date') == date and record.get('ok', True):
            label = '官方索引' if record.get('official_index') else '已生成'
        elif date in no_news:
            label = '无新增'
        elif date == state.get('daily_failure_date'):
            label = '生成失败'
        else:
            label = '无记录'
        days.append({'date': date, 'status': label})

    daily_ok = latest.get('date') == day
    if daily_ok:
        daily = '官方索引' if latest.get('official_index') else '已生成'
    elif day in no_news:
        daily = '无新增'
    elif state.get('daily_failure_date') == day:
        daily = '生成失败'
    elif not (cfg.ENABLED and cfg.AUTO_GENERATE):
        daily = '定时关闭'
    elif (now.hour, now.minute) < (cfg.PUSH_HOUR, cfg.PUSH_MINUTE):
        daily = '未到时间'
    else:
        daily = '尚无结果'
    if daily_ok:
        if any((job.get('report') or {}).get('date', day) == day for job in state.get('daily_outbox') or []):
            daily += ' · 待投递'
        elif state.get('last_push_date') == day:
            daily += ' · 已推送'
        elif (state.get('daily_failed_delivery') or {}).get('date') == day:
            daily += ' · 投递失败'
        else:
            daily += ' · 未确认推送'

    delta = (now.isoweekday() - cfg.WEEKLY_WEEKDAY) % 7
    if not delta and (now.hour, now.minute) < (cfg.WEEKLY_HOUR, cfg.WEEKLY_MINUTE):
        delta = 7
    scheduled = today - timedelta(days=delta)
    period = (scheduled - timedelta(days=scheduled.isoweekday())).isoformat()
    if not (cfg.ENABLED and cfg.WEEKLY_ENABLED):
        week = '定时关闭'
    elif weekly.get('period_end') == period:
        if state.get('last_weekly_push_date') == period:
            week = '已推送'
        elif state.get('last_weekly_push_error'):
            week = '已生成 · 投递待核实'
        else:
            week = '已生成 · 未确认推送'
    elif (state.get('weekly_retry_period') == period or
          state.get('weekly_failure_date') == scheduled.isoformat()):
        week = '生成失败'
    else:
        week = '无记录'

    alert = '定时关闭' if not (cfg.ENABLED and cfg.ALERT_ENABLED) else (
        '最近检查异常' if state.get('last_alert_error') else
        '已检查' if state.get('last_alert_attempt_ts') else '尚未检查')
    failed = (queue or {}).get('failed', [])
    counts = Counter()
    for row in failed:
        reason = row.get('reason') if isinstance(row, dict) else None
        counts[reason if isinstance(reason, str) and reason in ALERT_REASONS else '未分类'] += 1
    return {
        'daily': daily, 'weekly': week, 'period': period,
        'daily_failures': int(state.get('daily_failures') or 0) if state.get('daily_failure_date') == day else 0,
        'weekly_failures': int(state.get('weekly_failures') or 0) if week == '生成失败' else 0,
        'days': days, 'suspected': sum(d['status'] in ('无记录', '生成失败') for d in days),
        'alerts': '快讯队列读取失败' if queue is None else alert,
        'waiting': len(queue.get('outbox', [])) if queue is not None else None,
        'failed': len(failed) if queue is not None else None, 'reasons': dict(counts),
        'incomplete': [name for name, key in [('日报', 'daily_source_errors'), ('快讯', 'last_alert_source_errors')]
                       if state.get(key)],
    }
