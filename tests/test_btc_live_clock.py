import pytest

from aql.observation.btc_live_clock import CADENCE_NS, InvalidClock, Measurement, ObservationClock


def sample(*, time=0, offset=0, uncertainty=0, session='fixture'):
    return Measurement(session, time, time, offset, uncertainty)


def test_fixed_offset_drift_and_cadence_boundaries():
    clock = ObservationClock()
    clock.check_measurement(sample(offset=150_000))
    clock.check_receipt(session='fixture', utc_ns=CADENCE_NS, monotonic_ns=CADENCE_NS)
    clock.check_measurement(sample(time=CADENCE_NS, offset=250_000))


@pytest.mark.parametrize('second', [
    None, sample(time=CADENCE_NS, offset=100_001),
    sample(time=CADENCE_NS, session='restart'), sample(time=CADENCE_NS + 1),
])
def test_clock_failure_is_terminal(second):
    clock = ObservationClock()
    clock.check_measurement(sample())
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        clock.check_measurement(second)
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        clock.check_measurement(sample(time=1))


def test_uncertainty_counts_against_offset_and_stale_measurement_stops():
    clock = ObservationClock()
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        clock.check_measurement(sample(offset=-250_000, uncertainty=1))
    clock = ObservationClock()
    clock.check_measurement(sample())
    with pytest.raises(InvalidClock, match='INVALID CLOCK'):
        clock.check_receipt(session='fixture', utc_ns=CADENCE_NS+1, monotonic_ns=CADENCE_NS+1)
