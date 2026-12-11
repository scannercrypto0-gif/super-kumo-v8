"""Fixed BTC 15m observation clock policy.

The caller must obtain measurements from an independently verified Windows
time source, and retain the original clock evidence. This module enforces
timing bounds. It does not contact a provider or authorize a collector run.
"""
from dataclasses import dataclass

CADENCE_NS = 300_000_000_000
OFFSET_LIMIT_US = 250_000
DRIFT_PER_CADENCE_US = 100_000


class InvalidClock(ValueError):
    """Terminal clock refusal for the current observation session."""


@dataclass(frozen=True)
class Measurement:
    session: str
    utc_ns: int
    monotonic_ns: int
    offset_us: int
    uncertainty_us: int


class ObservationClock:
    def __init__(self):
        self.measurement = None
        self.last_receipt = None
        self.invalid = False

    def _require(self, condition):
        if self.invalid or not condition:
            self.invalid = True
            raise InvalidClock('INVALID CLOCK')

    def check_measurement(self, sample):
        """Reject a failed measurement (None) or any unverified clock transition."""
        self._require(isinstance(sample, Measurement)
                      and type(sample.session) is str and bool(sample.session)
                      and all(type(n) is int for n in (
                          sample.utc_ns, sample.monotonic_ns, sample.offset_us,
                          sample.uncertainty_us))
                      and sample.utc_ns >= 0 and sample.monotonic_ns >= 0
                      and sample.uncertainty_us >= 0
                      and abs(sample.offset_us) + sample.uncertainty_us <= OFFSET_LIMIT_US)
        previous = self.measurement
        if previous is not None:
            elapsed = sample.monotonic_ns - previous.monotonic_ns
            drift = (abs(sample.offset_us - previous.offset_us)
                     + sample.uncertainty_us + previous.uncertainty_us)
            wall_elapsed = sample.utc_ns - previous.utc_ns
            self._require(sample.session == previous.session and 0 < elapsed <= CADENCE_NS
                          and wall_elapsed >= 0 and
                          max(drift * 1_000, abs(wall_elapsed - elapsed)) * CADENCE_NS
                          <= DRIFT_PER_CADENCE_US * 1_000 * elapsed)
        if self.last_receipt is not None:
            last_utc, last_mono = self.last_receipt
            self._require(sample.utc_ns >= last_utc and sample.monotonic_ns >= last_mono)
        self.measurement = sample

    def check_receipt(self, *, session, utc_ns, monotonic_ns):
        """Require a current admissible sample and monotonic receipt clock."""
        previous = self.measurement
        self._require(previous is not None and session == previous.session
                      and type(utc_ns) is int and type(monotonic_ns) is int)
        elapsed = monotonic_ns - previous.monotonic_ns
        wall_elapsed = utc_ns - previous.utc_ns
        self._require(0 <= elapsed <= CADENCE_NS and wall_elapsed >= 0
                      and abs(wall_elapsed - elapsed) <= DRIFT_PER_CADENCE_US * 1_000)
        if self.last_receipt is not None:
            last_utc, last_mono = self.last_receipt
            self._require(utc_ns >= last_utc and monotonic_ns >= last_mono)
        self.last_receipt = utc_ns, monotonic_ns
