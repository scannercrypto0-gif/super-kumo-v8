from tools.btc_qualification_rehearsal import rehearsal


def test_rehearsal_replays_frozen_pair_and_preserves_real_block():
    report = rehearsal()
    assert report == rehearsal()
    assert report['scope'] == 'SYNTHETIC_TESTED'
    assert report['scientific_verdict'] == 'REAL_PIT_OOS_BLOCKED'
    assert not report['promotion'] and report['orders'] == 0
    assert report['trading_authority'] == 'NONE'
    assert len(report['frozen_pair_result']['slots']) == 2
    assert report['statistical_input_result']['verdict'] == 'INCONCLUSIVE'
    assert report['paired_lab']['scope'] == 'RETROSPECTIVE_NON_PIT_DESCRIPTIVE'
    assert report['paired_lab']['test_only']
