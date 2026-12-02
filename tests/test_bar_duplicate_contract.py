import pytest

from aql.g1_integrity import ContentConflictError
from aql.journal.durable_journal import DurableJournal
from aql.models.bar import MarketBar
from aql.research_bar_store import ResearchBarStore


def test_journal_retry_is_noop_and_different_payload_conflicts(tmp_path):
    journal = DurableJournal(str(tmp_path / "journal.sqlite"))

    def bar(close, source="synthetic"):
        return MarketBar("BTCUSDT", "1m", 0, 59_999, 10, 12, 9, close, 0,
                         is_final=True, source=source, ingested_at=60_000)

    first = bar(11)
    assert journal.commit(first) is True
    first_receipt = journal.commit_receipt(first.stable_key())
    assert journal.commit(bar(11, "synthetic-retry")) is False
    assert journal.commit_receipt(first.stable_key()) == first_receipt
    with pytest.raises(ContentConflictError) as error:
        journal.commit(bar(12))
    assert error.value.stable_key == first.stable_key()


def test_research_store_retry_is_noop_and_different_payload_conflicts(tmp_path):
    bar = {"symbol": "BTCUSDT", "interval": "1m", "open_ms": 0, "final": True,
           "o": "10", "h": "12", "l": "9", "c": "11", "v": "0",
           "source_sha256": "a" * 64, "available_at_ms": 60_000}

    with ResearchBarStore(tmp_path / "research.sqlite") as store:
        first = store.insert_1m(bar)
        changes = store.db.total_changes
        assert store.insert_1m(bar) == first
        assert store.db.total_changes == changes
        with pytest.raises(ContentConflictError) as error:
            store.insert_1m(bar | {"c": "12"})
        assert error.value.stable_key == "BTCUSDT:1m:0"
        assert store.read("BTCUSDT", "1m", 0) == first
        assert store.db.total_changes == changes
