"""Bounded evidence segments for the public BTCUSDT Spot observation stream."""

from decimal import Decimal
import json
import os
from pathlib import Path
import re
import stat

from aql.observation.btc_live_indicators import POLICY_SHA256, STEP, indicators
from aql.warehouse.storage import canonical, need, seal

ENDPOINT = (
    'wss://data-stream.binance.vision/stream?streams=btcusdt@aggTrade/btcusdt@kline_15m'
)
MAX_SEGMENT_BYTES = 16 * 1024 * 1024
MAX_MESSAGES = 25_000
MAX_CONTINUITY_TRADES = 250_000
MAX_CONTINUITY_CANDLES = 4096
MAX_CONTINUITY_WORK = 4_000_000
MAX_MESSAGE_BYTES = 64 * 1024
DISK_RESERVE = 2 * 1024**3
SEGMENT_ID = re.compile(r'[0-9a-f]{32}')


def _decimal(value, *, positive=False):
    need(type(value) is str and re.fullmatch(r'[0-9]{1,24}(?:\.[0-9]{1,24})?', value),
         'LIVE_MARKET_DECIMAL')
    parsed = Decimal(value)
    need(parsed > 0 if positive else parsed >= 0, 'LIVE_MARKET_DECIMAL')
    return parsed


def _decode(text):
    event = json.loads(text)
    need(type(event) is dict and set(event) == {'stream', 'data'}
         and type(event['data']) is dict, 'LIVE_UNKNOWN_ENVELOPE')
    stream, data = event['stream'], event['data']
    checked_time = data.get('E')
    need(data.get('s') == 'BTCUSDT' and type(checked_time) is int and checked_time >= 0,
         'LIVE_EVENT_IDENTITY')
    if stream == 'btcusdt@aggTrade':
        need(data.get('e') == 'aggTrade' and all(type(data.get(key)) is int and data[key] >= 0
                                               for key in ('a', 'f', 'l', 'T'))
             and data['f'] <= data['l'] and type(data.get('m')) is bool
             and type(data.get('M')) is bool, 'LIVE_TRADE_SHAPE')
        _decimal(data.get('p'), positive=True)
        _decimal(data.get('q'), positive=True)
        return dict(stream=stream, exchange_event_time=checked_time,
                    exchange_transaction_time=data['T'], aggregate_id=data['a'],
                    price=data['p'], quantity=data['q'], buyer_is_maker=data['m'],
                    first_trade_id=data['f'], last_trade_id=data['l'],
                    source_confirmed_close=False), None
    candle = data.get('k')
    need(stream == 'btcusdt@kline_15m' and data.get('e') == 'kline'
         and type(candle) is dict and candle.get('s') == 'BTCUSDT'
         and candle.get('i') == '15m' and type(candle.get('x')) is bool
         and type(candle.get('t')) is int and candle['t'] >= 0 and candle['t'] % STEP == 0
         and candle.get('T') == candle['t'] + STEP - 1, 'LIVE_KLINE_SHAPE')
    need(all(type(candle.get(key)) is int for key in ('f', 'L', 'n'))
         and candle['n'] >= 0 and (
             candle['n'] == 0 and -1 <= candle['f'] <= candle['L']
             or candle['n'] > 0 and 0 <= candle['f'] <= candle['L']
             and candle['n'] <= candle['L'] - candle['f'] + 1), 'LIVE_KLINE_TRADE_BOUNDS')
    opened, high, low, closed = (_decimal(candle.get(key), positive=True) for key in ('o', 'h', 'l', 'c'))
    volume, quote, taker, taker_quote = (_decimal(candle.get(key)) for key in ('v', 'q', 'V', 'Q'))
    need(low <= min(opened, closed) <= max(opened, closed) <= high
         and taker <= volume and taker_quote <= quote and type(candle.get('B')) is str,
         'LIVE_KLINE_MARKET_FIELDS')
    final = candle['x']
    need(not final or checked_time >= candle['T'], 'LIVE_PREMATURE_CLOSE')
    state = dict(stream=stream, exchange_event_time=checked_time,
                 exchange_transaction_time=None, open_ms=candle['t'], source_confirmed_close=final,
                 open=candle['o'], high=candle['h'], low=candle['l'], close=candle['c'],
                 volume=candle['v'], quote_volume=candle['q'], taker_volume=candle['V'],
                 taker_quote_volume=candle['Q'], trades=candle['n'],
                 first_trade_id=candle['f'], last_trade_id=candle['L'])
    return state, (dict(open_ms=candle['t'], high=candle['h'], low=candle['l'],
                        close=candle['c'], source_confirmed_close=True, source_payload_sha256=seal(canonical(candle))) if final else None)


def _create(path, raw):
    with path.open('xb') as file:
        file.write(raw)
        file.flush()
        os.fsync(file.fileno())


def _safe_root(root):
    root = Path(root)
    need(root.is_absolute() and '..' not in root.parts, 'LIVE_ROOT_SCOPE')
    for path in (root, *root.parents):
        info = path.lstat()
        need(not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400
             and stat.S_ISDIR(info.st_mode), 'LIVE_ROOT_LINK')
    return root


def retain_identity(index, key, value, *, limit, conflict):
    """Keep every admitted identity until the run stops."""
    if key in index:
        need(index[key] == value, conflict)
        return False
    need(len(index) < limit, 'LIVE_CONTINUITY_STATE_LIMIT')
    index[key] = value
    return True


def write_segment(root, segment_id, messages, clock, *, history_root, continuity=None, artifact_paths=None, transport_scope=None):
    """Write an offline-verifiable segment from an already approved capture source.

    Both roots must be independently approved by the caller. The historical
    exclusion root is compared lexically and is never opened.
    """
    history_root = Path(history_root)
    candidate = Path(root)
    need(candidate.is_absolute() and history_root.is_absolute()
         and '..' not in candidate.parts and '..' not in history_root.parts
         and not candidate.is_relative_to(history_root)
         and not history_root.is_relative_to(candidate), 'LIVE_WAREHOUSE_OVERLAP')
    root = _safe_root(candidate)
    need(type(segment_id) is str and SEGMENT_ID.fullmatch(segment_id), 'LIVE_SEGMENT_ID')
    from aql.observation.btc_live_retention import verify_destination

    verify_destination(root)

    import pyarrow as pa
    import pyarrow.parquet as pq

    prefix = root / segment_id

    def artifact(suffix):
        path = artifact_paths[suffix] if artifact_paths is not None else prefix.with_suffix(suffix)
        need(path.is_relative_to(root) and path.name == segment_id + suffix, 'LIVE_ARTIFACT_SCOPE')
        _safe_root(path.parent)
        return path

    _create(artifact('.open.json'), canonical(dict(state='OPEN', segment_id=segment_id)))
    lines, normalized, candles = [], [], {}
    continuity = {'trades': {}, 'candles': {}} if continuity is None else continuity
    seen_trades = continuity['trades']
    known_candles = continuity['candles']
    def charge_work():
        work = continuity.get('work', 0) + len(seen_trades) + len(known_candles)
        need(work <= MAX_CONTINUITY_WORK, 'LIVE_CONTINUITY_WORK_LIMIT')
        continuity['work'] = work

    charge_work()
    previous_open = max(known_candles, default=None)
    duplicates = late = 0
    watermark = continuity.get('event_watermark', {})
    continuity['event_watermark'] = watermark
    size = 0
    with artifact('.capture.ndjson').open('xb') as spool:
        for message in messages:
            need(len(lines) < MAX_MESSAGES, 'LIVE_MESSAGE_LIMIT')
            text = message['text']
            need(type(text) is str and len(text.encode('utf-8')) <= MAX_MESSAGE_BYTES, 'LIVE_MESSAGE_SIZE')
            clock.check_receipt(session=message['session'], utc_ns=message['local_receive_utc'],
                                monotonic_ns=message['local_receive_monotonic'])
            line = canonical(message)
            size += len(line) + 1
            need(size <= MAX_SEGMENT_BYTES, 'LIVE_SEGMENT_LIMIT')
            spool.write(line + b"\n")
            spool.flush()
            os.fsync(spool.fileno())
            lines.append(line)
            try:
                event, candle = _decode(text)
            except (ValueError, KeyError, TypeError):
                _create(artifact('.quarantine.json'), canonical(dict(
                    state='QUARANTINED', raw_record=len(lines) - 1, message_sha256=seal(text.encode('utf-8')))))
                raise
            stream, event_time = event['stream'], event['exchange_event_time']
            if event_time < watermark.get(stream, event_time):
                late += 1
            watermark[stream] = max(event_time, watermark.get(stream, event_time))
            if 'aggregate_id' in event:
                identity = event['aggregate_id']
                data_pin = seal(canonical(json.loads(text)['data']))
                if not retain_identity(seen_trades, identity, data_pin, limit=MAX_CONTINUITY_TRADES,
                                       conflict='LIVE_CONFLICTING_AGGREGATE_ID'):
                    duplicates += 1
                    continue
            if candle:
                opened = candle['open_ms']
                if opened not in known_candles:
                    need(previous_open is None or opened > previous_open, 'LIVE_LATE_FINAL_CANDLE')
                if not retain_identity(known_candles, opened, candle, limit=MAX_CONTINUITY_CANDLES,
                                       conflict='LIVE_CONFLICTING_FINAL_CANDLE'):
                    duplicates += 1
                    continue
                candles[opened] = candle
            normalized.append(dict(event, raw_record=len(lines) - 1,
                                   local_receive_utc=message['local_receive_utc'],
                                   local_receive_monotonic=message['local_receive_monotonic'],
                                   processing_time_utc=message['processing_time_utc']))
    need(bool(lines), 'LIVE_EMPTY_SEGMENT')
    raw = b'\n'.join(lines) + b'\n'
    need(artifact('.capture.ndjson').read_bytes() == raw, 'LIVE_CAPTURE_READBACK')
    compressed = pa.Codec('zstd').compress(raw).to_pybytes()
    need(len(compressed) <= MAX_SEGMENT_BYTES, 'LIVE_COMPRESSED_SEGMENT_LIMIT')
    raw_path = artifact('.ndjson.zst')
    _create(raw_path, compressed)
    retained = raw_path.read_bytes()
    restored = pa.Codec('zstd').decompress(retained, len(raw)).to_pybytes()
    need(retained == compressed and restored == raw and len(restored.splitlines()) == len(lines),
         'LIVE_RAW_READBACK')
    sink = pa.BufferOutputStream()
    keys = sorted({key for row in normalized for key in row})
    table = pa.Table.from_pydict({key: [row.get(key) for row in normalized] for key in keys})
    pq.write_table(table, sink, compression='zstd')
    derived = sink.getvalue().to_pybytes()
    need(len(derived) <= MAX_SEGMENT_BYTES, 'LIVE_NORMALIZED_SEGMENT_LIMIT')
    normalized_path = artifact('.parquet')
    _create(normalized_path, derived)
    need(normalized_path.read_bytes() == derived, 'LIVE_NORMALIZED_READBACK')
    charge_work()
    opens = sorted(candles)
    gap_opens = ([previous_open] + opens) if previous_open is not None else opens
    all_outputs = indicators(known_candles[key] for key in sorted(known_candles))
    trade_ids = sorted(seen_trades)
    manifest = dict(state='FINALIZED', segment_id=segment_id, source_identity=ENDPOINT,
                    symbol='BTCUSDT', interval='15m', schema='aql.btc-live-segment.v1',
                    raw_sha256=seal(retained), raw_records=len(lines), raw_bytes=len(raw),
                    duplicate_records=duplicates, late_records=late,
                    normalized_sha256=seal(derived), normalized_records=len(normalized),
                    indicator_policy_sha256=POLICY_SHA256,
                    aggregate_id_discontinuities=[[left, right] for left, right in zip(trade_ids, trade_ids[1:])
                                                  if right > left + 1],
                    indicators=[item for item in all_outputs if item['open_ms'] in candles],
                    gaps=[[left + STEP, right] for left, right in zip(gap_opens, gap_opens[1:])
                          if right != left + STEP], completion_status='NOT_ATTESTED')
    if transport_scope is not None:
        manifest['transport_effects'] = transport_scope(opens, manifest['gaps'])
    _create(artifact('.finalized.json'), canonical(manifest))
    return manifest


def inspect_segment(root, segment_id, *, manifest_sha256=None, artifact_paths=None):
    """Read back a closed segment or identify an interrupted spool; never repair."""
    need(type(segment_id) is str and SEGMENT_ID.fullmatch(segment_id), 'LIVE_SEGMENT_ID')
    prefix = _safe_root(root) / segment_id
    def artifact(suffix):
        return artifact_paths[suffix] if artifact_paths is not None else prefix.with_suffix(suffix)

    final = artifact('.finalized.json')
    if not final.exists():
        return 'INTERRUPTED' if artifact('.open.json').exists() else 'MISSING'
    try:
        raw_manifest = final.read_bytes()
        if manifest_sha256 is None or seal(raw_manifest) != manifest_sha256:
            return 'CORRUPTED'
        manifest = json.loads(raw_manifest)
        if (manifest['segment_id'] != segment_id or manifest['state'] != 'FINALIZED'
                or manifest['source_identity'] != ENDPOINT
                or not 0 < manifest['raw_bytes'] <= MAX_SEGMENT_BYTES):
            return 'CORRUPTED'
        raw = artifact('.ndjson.zst').read_bytes()
        if (seal(raw) != manifest['raw_sha256']
                or seal(artifact('.parquet').read_bytes()) != manifest['normalized_sha256']):
            return 'CORRUPTED'
        import pyarrow as pa

        decoded = pa.Codec('zstd').decompress(raw, manifest['raw_bytes']).to_pybytes()
        spool = artifact('.capture.ndjson')
        return ('FINALIZED' if len(decoded.splitlines()) == manifest['raw_records']
                and spool.stat().st_size == len(decoded) and spool.read_bytes() == decoded else 'CORRUPTED')
    except (OSError, ValueError, KeyError, TypeError):
        return 'CORRUPTED'
