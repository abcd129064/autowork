"""合并连接日志和应用日志，保留异常堆栈与来源文件。"""

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .conn_logger import LOG_NAME
from .log_setup import APP_LOG_NAME, ARCHIVE_COUNT, redact_log_text


_HEADER = re.compile(
    r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[.,]\d{3}) \| (\S+) \| (.*)$')
_CONNECTION = re.compile(r'^\[([^\]]*)\]\s*(.*?)\s*\|\s?(.*)$')
_TARGET = re.compile(r'^(\S+):(\d+|None)(?:\s+user=(.*))?$')
_TYPE = re.compile(r'^[A-Za-z_][\w.]*$')
_EXCEPTION = re.compile(r'^([\w.]+(?:Error|Exception|Interrupt|Exit|Warning))(?::|$)')


def _is_fail_level(level: str) -> bool:
    return level.upper().rsplit('-', 1)[-1] in ('ERROR', 'FATAL', 'CRITICAL')


def parse_log_text(text: str, source: str):
    """兼容连接日志的方括号操作名和标准 logging 的模块名。"""
    records = []
    current = None
    for line in redact_log_text(text).splitlines():
        match = _HEADER.match(line)
        if not match:
            if current is not None:
                current['detail'].append(line)
                if not current['connection']:
                    exc = _EXCEPTION.match(line)
                    if exc:
                        current['etype'] = exc[1]
            continue

        ts, level, body = match.groups()
        host = port = user = etype = ''
        connection = _CONNECTION.match(body)
        if connection:
            op, target, msg = connection.groups()
            remote = _TARGET.match(target)
            if remote:
                host, port, user = remote.groups('')
                if port == 'None':
                    port = ''
            kind, separator, rest = msg.partition(' | ')
            if separator and _TYPE.match(kind):
                etype, msg = kind, rest
        else:
            op, _, msg = body.partition(' | ')

        # 两个日志的毫秒分隔符不同，排序统一使用本地时间，复制保留原行。
        try:
            dt = datetime.fromisoformat(ts.replace(',', '.'))
        except ValueError:
            dt = datetime.min
        current = dict(ts=ts, dt=dt, level=level, op=op, host=host, port=port,
                       user=user, etype=etype, msg=msg, detail=[], source=source,
                       raw=line, fail=_is_fail_level(level), connection=bool(connection))
        records.append(current)
    return records


def log_files(log_dir):
    """仅读取本程序的两组轮转日志，排除会话录屏和其他业务文件。"""
    for name in (LOG_NAME, APP_LOG_NAME):
        for i in range(ARCHIVE_COUNT, -1, -1):
            yield Path(log_dir) / (f'{name}.{i}' if i else name)


def log_signature(log_dir):
    """文件变化和日志轮转都需要刷新。"""
    signature = []
    for path in log_files(log_dir):
        try:
            state = path.stat()
            signature.append((state.st_mtime_ns, state.st_size, state.st_ino))
        except OSError as exc:
            signature.append(exc.errno)
    return tuple(signature)


class DiagnosticReader:
    """按文件复用未变化的解析结果，缓存只跟随当前面板。"""

    def __init__(self, log_dir):
        self.paths = tuple(log_files(log_dir))
        self._cache = {}

    def read(self, signature):
        records = []
        for path, stamp in zip(self.paths, signature):
            cached = self._cache.get(path)
            if cached and cached[0] == stamp:
                records.extend(cached[1])
                continue
            self._cache.pop(path, None)
            try:
                text = path.read_text(encoding='utf-8-sig', errors='replace')
            except FileNotFoundError:
                continue
            except OSError as exc:
                # 被占用的文件下次仍会尝试打开，面板保留其他文件的结果。
                now = datetime.now().isoformat(' ', 'milliseconds')
                text = f'{now} | ERROR | [LOG] | {type(exc).__name__} | 读取 {path.name} 失败，{exc}'
                records.extend(parse_log_text(text, path.name))
            else:
                rows = parse_log_text(text, path.name)
                self._cache[path] = (stamp, rows)
                records.extend(rows)

        # 轮转会改变旧记录的序号，后台读取不能修改界面正在使用的那一份。
        records.sort(key=lambda record: record['dt'])
        for seq, record in enumerate(records):
            if 'seq' not in record:
                record['seq'] = seq
            elif record['seq'] != seq:
                records[seq] = dict(record, seq=seq)
        return records


def load_all_records(log_dir: str):
    """按时间合并两组归档，同一毫秒内保留各文件的写入顺序。"""
    return DiagnosticReader(log_dir).read(log_signature(log_dir))


def is_success_record(r) -> bool:
    return not r['fail'] and ('连接成功' in r['msg'] or '连接验证成功' in r['msg'])


def is_conn_fail_record(r) -> bool:
    """仅统计一次连接的最终结果，重试中间错误仍在明细和错误分布里。"""
    return (r['fail'] and '将重试' not in r['msg']
            and ('连接失败' in r['msg'] or '连接最终失败' in r['msg']))


def aggregate_stats(records):
    """错误按事件计数，连接成功率只使用有结果的连接。"""
    by_host = {}
    etypes = Counter()
    retries = Counter()
    for r in records:
        kind = r['etype'] or r['op'] or r['level']
        if r['fail']:
            etypes[kind] += 1
        host = r['host']
        if not host:
            continue
        if '将重试' in r['msg']:
            retries[host] += 1
        ok = is_success_record(r)
        if not ok and not is_conn_fail_record(r):
            continue

        h = by_host.setdefault(host, dict(host=host, total=0, ok=0, fail=0,
                                          etypes=Counter(), last_dt=None, last_ts=''))
        h['total'] += 1
        if ok:
            h['ok'] += 1
        else:
            h['fail'] += 1
            h['etypes'][kind] += 1
        if h['last_dt'] is None or r['dt'] > h['last_dt']:
            h['last_dt'], h['last_ts'] = r['dt'], r['ts']

    hosts = list(by_host.values())
    for h in hosts:
        top = h.pop('etypes').most_common(1)
        h.pop('last_dt')
        h['rate'] = h['ok'] / h['total']
        h['top_etype'] = f'{top[0][0]} ×{top[0][1]}' if top else '—'
    hosts.sort(key=lambda h: (h['rate'], -h['fail'], h['host']))
    return dict(hosts=hosts, etypes=etypes.most_common(), retries=retries.most_common())
