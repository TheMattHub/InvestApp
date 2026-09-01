import json

from fastapi.testclient import TestClient

from investapp.app import create_app
from investapp.config import get_settings
from investapp.storage import DEFAULT_PROFILE_ID, get_connection, init_db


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
