import json

from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository, get_connection, init_db


def test_legacy_snapshot_without_suitability_assessment_still_renders(
    monkeypatch,
    tmp_path,
) -> None:
    database_path = tmp_path / "legacy-snapshot.db"
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(database_path))
    monkeypatch.setenv("INVESTAPP_MARKET_PROVIDER", "demo")
    get_settings.cache_clear()

    try:
        client = TestClient(create_app())
        client.post(
            "/dashboard/profile",
            data={
                "display_name": "Matteo",
                "age_range": "25-34",
                "country": "Italy",
                "base_currency": "EUR",
                "lump_sum_amount": "12000",
                "monthly_budget": "600",
                "risk_tolerance": "growth",
                "investment_horizon": "long",
                "objectives": ["wealth_growth"],
                "preferred_regions": ["Europe"],
                "preferred_sectors": ["technology"],
                "preferred_assets": ["etf", "stock"],
            },
        )

        init_db()
        with get_connection() as connection:
            connection.execute("DELETE FROM recommendation_snapshots")
            connection.execute(
                """
                INSERT INTO recommendation_snapshots (
                    profile_id,
                    created_at,
                    profile_summary_json,
                    recommendations_json
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    DEFAULT_PROFILE_ID,
                    "2026-05-03T20:00:00+00:00",
                    json.dumps(
                        {
                            "investor_style": "Growth long investor",
                            "core_allocations": [
                                {
                                    "sleeve": "global_equities",
                                    "target_weight": 70,
                                    "rationale": "Legacy snapshot",
                                }
                            ],
                            "satellite_allocations": [],
                            "watchlist_themes": ["long-term growth"],
                            "recommended_channels": ["email"],
                        }
                    ),
                    json.dumps([]),
                ),
            )

        homepage = client.get("/")
        digest_preview = client.get("/api/alerts/digest-preview")

        assert homepage.status_code == 200
        assert digest_preview.status_code == 200
    finally:
        get_settings.cache_clear()


def test_a_job_cut_off_by_a_stop_does_not_run_forever(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "jobs.db"))
    get_settings.cache_clear()
    init_db()
    repo = AppRepository()
    repo.finish_job_run(repo.start_job_run("monitoring_cycle"), status="success")
    repo.start_job_run("monitoring_cycle")
    repo.close_interrupted_job_runs()
    assert [j.status for j in repo.list_job_runs()] == ["interrupted", "success"]


def test_an_old_backup_says_that_holdings_are_missing() -> None:
    from investapp.routers.data import _lost_holdings
    holding = {"entry_id": 1, "quantity": 5}
    assert "1 of your holdings" in _lost_holdings(
        {"watchlist_entries": [{"symbol": "VWCE.DE"}], "holding_metadata": [holding]})
    assert _lost_holdings(
        {"watchlist_entries": [{"symbol": "VWCE.DE", "entry_id": 1}], "holding_metadata": [holding]}) is None
