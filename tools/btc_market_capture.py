"""Opt-in public keyless FRED download command. Not a research runner dependency."""

import argparse
from datetime import date
from http.client import IncompleteRead
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

if __name__ == '__main__':
    sys.dont_write_bytecode = True
    _ROOT = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(_ROOT / 'src'), str(_ROOT)]

from aql.observation.contracts import canonical
from tools.btc_market_chunks import MAX_RESPONSE_BYTES, capture_days, owner_path


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('MARKET_REDIRECT_REFUSED')


def _fetch(opener, source, *, next_request):
    for attempt in range(4):
        time.sleep(max(0, next_request[0] - time.monotonic()))
        next_request[0] = time.monotonic() + 1.0
        try:
            with opener.open(Request(source, headers={'User-Agent': 'Atlas-Macro-Research/1'}),
                             timeout=15) as response:
                if response.status != 200 or response.geturl() != source:
                    raise ValueError('MARKET_HTTP_OR_SOURCE')
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                declared = response.headers.get('Content-Length')
                if not raw or len(raw) > MAX_RESPONSE_BYTES:
                    raise ValueError('MARKET_RESPONSE_SIZE')
                if declared is not None and len(raw) != int(declared):
                    raise IncompleteRead(raw)
                return raw
        except (URLError, TimeoutError, IncompleteRead) as exc:
            if attempt == 3 or isinstance(exc, HTTPError) and exc.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(2 ** attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture-public-fred', action='store_true', required=True,
                        help='Explicitly authorize HTTPS calls to the public FRED graph CSV endpoint')
    parser.add_argument('--store', type=Path, required=True)
    parser.add_argument('--start', type=date.fromisoformat, required=True)
    parser.add_argument('--end', type=date.fromisoformat, required=True, help='Exclusive day')
    args = parser.parse_args()
    store = owner_path(args.store, store=True)
    opener = build_opener(ProxyHandler({}), NoRedirect())
    next_request = [0.0]
    result = capture_days(store, args.start, args.end,
                          fetch=lambda source: _fetch(opener, source, next_request=next_request),
                          now_ms=lambda: time.time_ns() // 1_000_000)
    print(canonical(dict(result, capture_mode='OPT_IN_PUBLIC_FRED',
                         directory_durability='DEGRADED' if sys.platform == 'win32' else 'FSYNC')))


if __name__ == '__main__':
    main()
