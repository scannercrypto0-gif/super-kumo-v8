import pytest

from aql.observation.btc_live_clock import Measurement, ObservationClock
from aql.observation.btc_live_windows_clock import _record

STATUS = """Source: clock.example.test
Leap Indicator: 0(no warning)
Last Sync Error: 0 (The command completed successfully.)
Stratum: 2 (secondary reference)
Root Delay: 0.005s
Root Dispersion: 0.005s
Time since Last Good Sync Time: 10s
Phase Offset: -0.0012s
"""


def test_clock_report_preserves_uncertainty_and_applies_pinned_bounds():
    body = _record('Type: NT5DS (Policy)', STATUS, 'clock.example.test', 'session', 10, 20, 1000)
    sample = Measurement(**body['measurement'])
    assert sample.offset_us == -1200
    assert sample.uncertainty_us == 10836
    ObservationClock().check_measurement(sample)


@pytest.mark.parametrize('old,new', [('300', '900'), ('clock.example.test', 'other.example.test'),
                                     ('10s', '301s'), ('0(no warning)', '3(not synchronized)')])
def test_clock_report_rejects_bad_evidence(old, new):
    status = STATUS.replace(old, new)
    if status == STATUS:
        status = STATUS.replace('0.005s', '-0.005s', 1)
    with pytest.raises(ValueError, match='INVALID CLOCK'):
        _record('Type: NT5DS (Policy)', status, 'clock.example.test', 'session', 10, 20, 1000)


def test_query_checks_tool_pin_before_execution(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from aql.observation import btc_live_windows_clock as provider
    from aql.warehouse.storage import seal

    binary = tmp_path / 'w32tm.exe'
    binary.write_bytes(b'fixture')
    calls = []

    def run(args, **options):
        calls.append(args[1:])
        output = 'Type: NT5DS (Policy)' if args[-1] == '/configuration' else STATUS
        return SimpleNamespace(stdout=output.encode('ascii'))

    monkeypatch.setattr(provider.sys, 'platform', 'win32')
    monkeypatch.setattr(provider.subprocess, 'run', run)
    with pytest.raises(ValueError, match='INVALID CLOCK'):
        provider.acquire_windows_clock(binary, executable_sha256='0' * 64,
                                       approved_source='clock.example.test', session='fixture')
    assert not calls
    record = provider.acquire_windows_clock(binary, executable_sha256=seal(b'fixture'),
                                            approved_source='clock.example.test', session='fixture')
    assert record['synchronized'] is True
    assert calls == [['/query', '/configuration'], ['/query', '/status', '/verbose']]
