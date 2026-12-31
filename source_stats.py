"""Per-source observations; independent of delivery and editorial state."""
import math
import time
from threading import Lock

from . import store


_LOCK = Lock()
_ERRORS = {
    'TLS连接中断', 'TLS证书验证失败', 'TLS异常', 'DNS解析失败', '连接重置',
    '请求超时', '网络异常', 'HTTP限流', 'HTTP地址失效', 'HTTP服务异常',
    'HTTP请求异常', '解析失败', '采集不完整', '采集异常',
}


def _num(value):
    return value if type(value) in (float, int) and math.isfinite(value) and value > 0 else 0


def _load():
    try:
        data = store._read_json(store.data_dir() / 'source_health.json', {})
        return data if isinstance(data, dict) else {}
    except (OSError, AttributeError):
        return {}


def _recent(row, now):
    points = row.get('points')
    if not isinstance(points, list):
        return []
    return [p for p in points if isinstance(p, list) and len(p) == 3
            and now - 86400 < _num(p[0]) <= now and type(p[1]) is bool
            and type(p[2]) is int and p[2] >= 0]


def record(samples):
    from .sources import OFFICIAL_SOURCES
    known = {s['id'] for s in OFFICIAL_SOURCES}
    with _LOCK:
        now = time.time()
        data = _load()
        for sample in samples:
            key = sample['id']
            if key not in known:
                continue
            old = data.get(key)
            old = old if isinstance(old, dict) else {}
            points = _recent(old, now)
            ok = sample['ok'] is True
            points.append([now, ok, int(_num(sample.get('ms')))])
            row = {field: _num(old.get(field)) for field in
                   ('last_ok', 'last_fail', 'streak', 'first_fail', 'recovery_s', 'retry_at')}
            row['points'] = points[-1024:]
            row['error'] = old.get('error') if isinstance(old.get('error'), str) and old['error'] in _ERRORS else ''
            if ok:
                if row['first_fail']:
                    row['recovery_s'] = max(0, round(now - row['first_fail']))
                row.update(last_ok=now, streak=0, first_fail=0, retry_at=0)
            else:
                label = sample.get('error')
                row.update(last_fail=now, first_fail=row['first_fail'] or now,
                           streak=row['streak'] + 1, error=label if label in _ERRORS else '采集异常',
                           retry_at=_num(sample.get('retry_at')))
            data[key] = row
        store._write_json(store.data_dir() / 'source_health.json', data)


def cooldowns():
    now = time.time()
    return {key: row['retry_at'] for key, row in _load().items()
            if isinstance(row, dict) and _num(row.get('retry_at')) > now}


def summary(sources, state, queue):
    now = time.time()
    data = _load()
    pending = set(state.get('daily_source_pending') or [])
    pending.update((queue or {}).get('source_pending') or [])
    pending.update(str(x).partition(':')[0] for x in state.get('last_alert_source_errors') or [])
    result = []
    for source in sources:
        key = source['id']
        row = data.get(key)
        row = row if isinstance(row, dict) else {}
        points = _recent(row, now)
        failed = sum(not p[1] for p in points)
        streak = int(_num(row.get('streak')))
        status = ('暂无样本' if not points else '限流等待' if _num(row.get('retry_at')) > now
                  else '持续异常' if streak >= 3 else '最近失败' if streak else '偶发波动' if failed else '正常')
        result.append(dict(id=key, name=source['name'], status=status, total=len(points),
                           failed=failed, streak=streak,
                           avg_ms=round(sum(p[2] for p in points)/len(points)) if points else None,
                           last_ok=_num(row.get('last_ok')) or None, last_fail=_num(row.get('last_fail')) or None,
                           error=row.get('error') if isinstance(row.get('error'), str) and row['error'] in _ERRORS else '',
                           pending=key in pending, recovery_s=_num(row.get('recovery_s')) or None))
    return result
