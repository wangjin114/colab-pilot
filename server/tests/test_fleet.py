"""Offline fleet tests. Never read real credentials or change the registered accounts."""
import pytest
import server
import settings


@pytest.fixture
def fleet(monkeypatch, tmp_path):
    old = settings.get_data_dir()
    settings.set_data_dir(tmp_path)
    server._invalidate_accounts_cache()
    settings.update_settings(lambda s: s.update(
        active_account="a", accounts={"a": {}, "b": {"last_seen_balance": 930}},
        legacy_account_migrated=True))
    monkeypatch.setattr(server, "load_credentials_for_account",
                        lambda a: (a or "a", None, a or "a"))
    monkeypatch.setattr(server, "get_user_email", lambda a: a)
    monkeypatch.setattr(server, "create_colab_client", lambda a: (a, a))
    monkeypatch.setattr(server, "fetch_raw_ccu_info",
                        lambda a, **kw: {"currentBalance": 42, "consumptionRateHourly": 2})
    monkeypatch.setattr(server.colab_manager, "list_assignments_data",
                        lambda c, a: [{"hardware": "T4", "endpoint": "vm-" + a}])
    try:
        yield
    finally:
        server._invalidate_accounts_cache()
        settings.set_data_dir(old)


def test_failed_primary_still_reports_billing(fleet, monkeypatch):
    monkeypatch.setattr(server, "load_credentials_for_account",
                        lambda a: ("b", None, "b") if a == "b" else (None, "expired", "a"))
    cloud, accounts, _ = server.collect_cloud_and_accounts(all_accounts=True)
    assert not cloud["authenticated"]
    assert accounts["other_burning_accounts"][0]["assignments"][0]["endpoint"] == "vm-b"
    assert accounts["items"][0]["authenticated"] is False
    assert accounts["items"][1]["balance"] == 42


def test_missing_usage_keeps_visible_instances(fleet, monkeypatch):
    def fail_usage(*args, **kw):
        raise TimeoutError("unavailable")
    monkeypatch.setattr(server, "fetch_raw_ccu_info", fail_usage)
    _, accounts, _ = server.collect_cloud_and_accounts()
    for item in accounts["items"]:
        assert item["assignments_count"] == 1
        assert item["error"] and not item["usage_known"]
        assert item["balance"] is None
    assert accounts["other_burning_accounts"][0]["usage_known"] is False


def test_partial_data_never_invents_a_zero_or_reuses_old_cache(fleet, monkeypatch):
    server.collect_cloud_and_accounts()
    monkeypatch.setattr(server, "fetch_raw_ccu_info", lambda *a, **kw: {"currentBalance": 7})
    _, accounts, _ = server.collect_cloud_and_accounts(all_accounts=True)
    assert all(not s["usage_known"] for s in accounts["items"])
    _, accounts, _ = server.collect_cloud_and_accounts()
    assert accounts["items"][1]["balance"] == 7


def test_missing_inventory_keeps_measured_rate(fleet, monkeypatch):
    def fail_list(*args):
        raise TimeoutError("unavailable")
    monkeypatch.setattr(server.colab_manager, "list_assignments_data", fail_list)
    _, accounts, _ = server.collect_cloud_and_accounts()
    assert all(s["burn_rate"] == 2 and not s["inventory_known"] for s in accounts["items"])
    assert accounts["other_burning_accounts"][0]["burn_rate"] == 2


def test_managed_watchdog_survives_unknown_inventory(fleet, monkeypatch):
    settings.update_settings(lambda s: s.update(runtime_activity={
        "a::vm-a": {"account_id": "a", "endpoint": "vm-a", "managed": True}
    }))
    monkeypatch.setattr(server, "load_credentials_for_account", lambda a: (None, "offline", a))
    assert server.has_guarded_active_runtimes() is True
    # An uncertain listing must never authorize a stop by itself.
    assert server._watchdog_list_active_across_accounts() == []


def test_mcp_summary_does_not_report_zero_when_unknown(fleet, monkeypatch):
    monkeypatch.setattr(server, "fetch_raw_ccu_info", lambda *a, **kw: {})
    monkeypatch.setattr(server.colab_manager, "list_assignments_data", lambda *a: [])
    cloud, accounts, _ = server.collect_cloud_and_accounts()
    text = server.format_snapshot_summary({"cloud": cloud, "accounts": accounts})
    assert "消耗速率 未知" in text
    assert "仍可能有实例计费" in text


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [None, {"burn_rate_hourly": 0.0, "usage_known": False}, "failed"])
async def test_stop_receipt_never_confirms_unknown_billing(fleet, monkeypatch, usage):
    monkeypatch.setattr(server.colab_manager, "stop_runtime",
                        lambda *a, **kw: {"stopped": [{"hardware": "T4", "endpoint": "vm-a"}], "count": 1})
    def after_stop(*args):
        if usage == "failed":
            raise TimeoutError
        return {"usage": usage}, {}, None
    monkeypatch.setattr(server, "collect_cloud_and_accounts", after_stop)
    result = await server.stop_colab_runtime("vm-a", "a", guarded=True)
    assert result.structured_content["ok"] is True
    assert "消耗速率: 未知" in result.content[0].text
    assert result.structured_content["usage_known"] is False


def test_web_stop_needs_explicit_boolean_force(fleet, monkeypatch):
    def stop(*args, **kwargs):
        assert kwargs["guarded"] and not kwargs["force"]
        return {"stopped": [], "count": 0}
    monkeypatch.setattr(server.colab_manager, "stop_runtime", stop)
    monkeypatch.setattr(server, "collect_snapshot", lambda: {})
    server._dispatch_web_tool("stop_colab_runtime", {
        "account": "a", "endpoint_or_name": "vm-a", "force": "false"
    })


def test_malformed_secondary_quota_keeps_both_vm_lists(fleet, monkeypatch):
    monkeypatch.setattr(server, "fetch_raw_ccu_info", lambda a, **kw: {
        "currentBalance": 10,
        "consumptionRateHourly": False if a == "b" else 1,
        "eligibleGpus": 17 if a == "b" else ["T4"],
    })
    _, accounts, _ = server.collect_cloud_and_accounts(all_accounts=True)
    main, secondary = accounts["items"]
    assert main["usage_known"] and main["eligible_gpus"] == ["T4"]
    assert not secondary["usage_known"] and secondary["eligible_gpus"] == []
    assert main["assignments_count"] == secondary["assignments_count"] == 1


@pytest.mark.asyncio
async def test_stop_receipt_confirms_measured_zero(fleet, monkeypatch):
    monkeypatch.setattr(server.colab_manager, "stop_runtime",
                        lambda *a, **kw: {"stopped": [], "count": 0})
    monkeypatch.setattr(server, "collect_cloud_and_accounts",
                        lambda *a: ({"usage": {"burn_rate_hourly": 0, "usage_known": True}}, {}, None))
    result = await server.stop_colab_runtime("vm-a", "a", guarded=True)
    assert result.structured_content["usage_known"] is True
    assert "消耗速率: 0.00 CU/hr" in result.content[0].text
