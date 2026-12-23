from datetime import date
from pathlib import Path

from pricing import build_merged_catalog
from renewal import compute_expiring_info, compute_renewal_info, set_account_billing, update_balance_tracking
from settings import (
    ensure_account_entry,
    get_account_bucket,
    load_settings,
    resolve_account_id,
    set_data_dir,
    update_settings,
    validate_pricing_url,
)


def test_multi_account_resolution_and_isolation(tmp_path: Path):
    set_data_dir(tmp_path)

    def _seed(s):
        ensure_account_entry(s, "work@example.com", email="work@example.com", label="主力Pro")
        ensure_account_entry(s, "lab@edu.cn", email="lab@edu.cn", label="实验室号")
        s["active_account"] = "work@example.com"

    update_settings(_seed)
    s = load_settings()
    assert resolve_account_id(s, "") == "work@example.com"
    assert resolve_account_id(s, "实验室号", strict=True) == "lab@edu.cn"
    assert resolve_account_id(s, "lab@", strict=True) == "lab@edu.cn"


def test_renewal_and_90_day_fifo_expiry(tmp_path: Path):
    set_data_dir(tmp_path)
    update_settings(lambda s: ensure_account_entry(s, "a@b.com", email="a@b.com"))
    set_account_billing(15, 100, account_id="a@b.com")

    s = load_settings()
    bucket = get_account_bucket(s, "a@b.com")
    ren = compute_renewal_info(bucket, today=date(2026, 12, 23))
    assert ren["billing_day"] == 15
    assert ren["next_renewal_date"] == "2027-01-15"
    assert ren["days_until_renewal"] == 23

    # Balance 140 CU across Dec 15 (100 CU) + Nov 15 (40 CU remaining FIFO!)
    exp = compute_expiring_info(bucket, 140.0, today=date(2026, 12, 23))
    assert exp is not None
    assert exp["units"] == 40.0
    assert exp["granted_at"] == "2026-11-15"

    # Auto-detect +100 CU grant jump
    _, notice = update_balance_tracking(100.0, account_id="a@b.com", today=date(2026, 12, 1))
    assert notice is None
    _, notice2 = update_balance_tracking(200.0, account_id="a@b.com", today=date(2026, 12, 20))
    assert notice2 is not None
    assert "+100.00 CU" in notice2


def test_pricing_url_validation_and_single_shape_clamp():
    assert validate_pricing_url("https://example.com/p.json") == ("https://example.com/p.json", None)
    assert validate_pricing_url("http://insecure.example/p.json")[1] is not None

    cat = {"models": {"L4": {"supports_high_mem": True, "rate_standard": 1.54, "rate_high_mem": 2.5}, "T4": {"supports_high_mem": True, "rate_standard": 1.07, "rate_high_mem": 1.27}}}
    merged, _ = build_merged_catalog(cat, "bundled", {"observed_rates": {}}, ["T4", "L4"], ["H100"], [], balance_cu=154.0)
    assert merged["L4"]["supports_high_mem"] is False
    assert merged["L4"]["rate_high_mem"] is None
    assert merged["L4"]["est_max_hours"] == 100.0
    assert merged["T4"]["supports_high_mem"] is True
