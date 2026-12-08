import json

from core import paths
from core.storage import get_storage
from ml.common import research_log


def test_log_and_count_runs():
    assert research_log.runs().empty
    research_log.log_run("factor", "mom_12_1", params={"n": 5}, metrics={"ic": 0.04}, notes="giả thuyết")
    research_log.log_run("factor", "mom_12_1", params={"n": 10}, metrics={"ic": 0.03})
    research_log.log_run("factor", "low_vol", metrics={"ic": 0.01})
    assert research_log.trial_count("mom_12_1") == 2
    assert research_log.trial_count("low_vol", kind="model") == 0
    df = research_log.runs(name="mom_12_1")
    assert json.loads(df["params"].iloc[1]) == {"n": 10}
    assert df["notes"].iloc[0] == "giả thuyết"
    assert df["run_id"].is_unique


def test_write_report():
    key = research_log.write_report("mom_12_1", "# Momentum\nIC 0,04", version="20261208")
    assert key == paths.research_report("mom_12_1", "20261208")
    assert get_storage().read_bytes(key).decode("utf-8").startswith("# Momentum")
