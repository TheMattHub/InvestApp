import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from investapp.config import get_settings, resolve_path
from investapp.models import (
    AiUsage,
    AssetCandidate,
    AssetPriceSnapshot,
    CompanyStatements,
    EtfHoldings,
    FundamentalsSnapshot,
    HoldingMetadata,
    JobRunRecord,
    NotificationDeliveryRecord,
    NotificationPreferences,
    ProfileFitSummary,
    Recommendation,
    RecommendationSnapshot,
    RiskTolerance,
    SavingsGoal,
    StoredAlert,
    SuitabilityProfile,
    UserProfile,
    VirtualHolding,
    VirtualPortfolio,
    WatchlistEntry,
)

DEFAULT_PROFILE_ID = "default"


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _database_path() -> Path:
    settings = get_settings()
    return resolve_path(settings.database_path)


def _json_dumps(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=True)


def _deserialize_profile_fit_summary(payload: dict[str, object]) -> ProfileFitSummary:
    data = dict(payload)
    if "suitability_assessment" not in data:
        investor_style = str(data.get("investor_style", "balanced investor")).lower()
        risk_label = investor_style.split(" ", 1)[0]
        try:
            recommended_risk = RiskTolerance(risk_label)
        except ValueError:
            recommended_risk = RiskTolerance.balanced

        data["suitability_assessment"] = {
            "risk_capacity_score": {
                RiskTolerance.conservative.value: 25,
                RiskTolerance.balanced.value: 45,
                RiskTolerance.growth.value: 65,
                RiskTolerance.aggressive.value: 80,
            }[recommended_risk.value],
            "recommended_risk_tolerance": recommended_risk.value,
            "liquidity_posture": (
                "Legacy snapshot loaded before the suitability questionnaire was added."
            ),
            "notes": [
                "This snapshot predates the suitability questionnaire, so the assessment was backfilled for compatibility."
            ],
        }

    return ProfileFitSummary.model_validate(data)


def _dict_row_factory(cursor: Any, row: Any) -> dict[str, Any]:
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


@contextmanager
def get_connection() -> Any:
    database_path = _database_path()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=30)
    connection.row_factory = _dict_row_factory
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


_SCHEMA_STATEMENTS: list[str] = [
    """CREATE TABLE IF NOT EXISTS saved_profiles (
        profile_id TEXT PRIMARY KEY,
        profile_json TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS recommendation_snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        profile_summary_json TEXT NOT NULL,
        recommendations_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS alert_events (
        alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
        dedupe_key TEXT NOT NULL UNIQUE,
        profile_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        title TEXT NOT NULL,
        severity TEXT NOT NULL,
        message TEXT NOT NULL,
        channels_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS job_runs (
        job_run_id INTEGER PRIMARY KEY AUTOINCREMENT,
        job_name TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        result_json TEXT NOT NULL DEFAULT '{}',
        error_message TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS notification_deliveries (
        delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        channel TEXT NOT NULL,
        delivery_kind TEXT NOT NULL,
        recipient TEXT NOT NULL,
        status TEXT NOT NULL,
        subject TEXT NOT NULL,
        body TEXT NOT NULL,
        error_message TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS watchlist_entries (
        entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        symbol TEXT NOT NULL,
        asset_id TEXT NOT NULL DEFAULT '',
        name TEXT NOT NULL,
        entry_price REAL,
        price_currency TEXT,
        notes TEXT NOT NULL DEFAULT '',
        added_at TEXT NOT NULL,
        UNIQUE(profile_id, symbol)
    )""",
    """CREATE TABLE IF NOT EXISTS asset_price_snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        price REAL NOT NULL,
        price_currency TEXT NOT NULL DEFAULT 'USD',
        change_percent REAL,
        data_source TEXT NOT NULL DEFAULT 'unknown',
        UNIQUE(symbol, recorded_at)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_price_snapshots_symbol
        ON asset_price_snapshots(symbol, recorded_at DESC)""",
    """CREATE INDEX IF NOT EXISTS idx_price_snapshots_symbol_range
        ON asset_price_snapshots(symbol, recorded_at)""",
    """CREATE INDEX IF NOT EXISTS idx_alert_events_profile_id
        ON alert_events(profile_id)""",
    """CREATE INDEX IF NOT EXISTS idx_watchlist_entries_profile_id
        ON watchlist_entries(profile_id)""",
    """CREATE INDEX IF NOT EXISTS idx_notification_deliveries_profile_id
        ON notification_deliveries(profile_id)""",
    """CREATE TABLE IF NOT EXISTS app_settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS holding_metadata (
        entry_id INTEGER PRIMARY KEY,
        quantity REAL NOT NULL DEFAULT 0,
        purchase_date TEXT,
        is_external INTEGER NOT NULL DEFAULT 0,
        asset_type TEXT NOT NULL DEFAULT '',
        regions_json TEXT NOT NULL DEFAULT '[]',
        sectors_json TEXT NOT NULL DEFAULT '[]',
        themes_json TEXT NOT NULL DEFAULT '[]',
        FOREIGN KEY (entry_id) REFERENCES watchlist_entries(entry_id) ON DELETE CASCADE
    )""",
    # Source of truth for what is owned. watchlist_entries.entry_price and holding_metadata hold the
    # position worked out from it (services/transactions.py), so readers need no arithmetic.
    """CREATE TABLE IF NOT EXISTS transactions (
        tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        symbol TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('buy', 'sell', 'dividend', 'fee', 'split')),
        traded_at TEXT,
        quantity REAL NOT NULL DEFAULT 0,
        price REAL,
        fee REAL NOT NULL DEFAULT 0,
        amount REAL,
        currency TEXT,
        fx_rate REAL,
        fx_date TEXT,
        fx_pair TEXT,
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'manual',
        import_ref TEXT,
        name TEXT NOT NULL DEFAULT '',
        asset_id TEXT NOT NULL DEFAULT '',
        is_external INTEGER NOT NULL DEFAULT 0,
        asset_type TEXT NOT NULL DEFAULT '',
        regions_json TEXT NOT NULL DEFAULT '[]',
        sectors_json TEXT NOT NULL DEFAULT '[]',
        themes_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_transactions_symbol ON transactions(profile_id, symbol)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS idx_transactions_import_ref
        ON transactions(profile_id, import_ref) WHERE import_ref IS NOT NULL""",
    # Share splits as Yahoo reports them. prices_fixed: the stored closes from before it were
    # downloaded again, since they were in old shares.
    """CREATE TABLE IF NOT EXISTS asset_splits (
        symbol TEXT NOT NULL,
        split_on TEXT NOT NULL,
        new_units REAL NOT NULL,
        old_units REAL NOT NULL,
        prices_fixed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (symbol, split_on)
    )""",
    # A company's main business, from Yahoo; '' when it has none for the symbol.
    """CREATE TABLE IF NOT EXISTS asset_industries (
        symbol TEXT PRIMARY KEY,
        industry TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS savings_goals (
        profile_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        amount REAL NOT NULL,
        target_date TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS virtual_portfolios (
        portfolio_id INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id TEXT NOT NULL,
        name TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        strategy_notes TEXT NOT NULL DEFAULT '',
        UNIQUE(profile_id, name)
    )""",
    """CREATE TABLE IF NOT EXISTS scout_observations (
        observation_id INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        price REAL NOT NULL,
        price_currency TEXT NOT NULL DEFAULT 'USD',
        change_percent REAL,
        data_source TEXT NOT NULL DEFAULT 'alpha_vantage',
        UNIQUE(symbol, recorded_at)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_scout_observations_recorded_at
        ON scout_observations(recorded_at DESC)""",
    """CREATE TABLE IF NOT EXISTS virtual_holdings (
        holding_id INTEGER PRIMARY KEY AUTOINCREMENT,
        portfolio_id INTEGER NOT NULL,
        symbol TEXT NOT NULL,
        name TEXT NOT NULL,
        asset_type TEXT NOT NULL DEFAULT '',
        regions_json TEXT NOT NULL DEFAULT '[]',
        sectors_json TEXT NOT NULL DEFAULT '[]',
        themes_json TEXT NOT NULL DEFAULT '[]',
        quantity REAL NOT NULL,
        entry_price REAL NOT NULL,
        entry_date TEXT,
        currency TEXT NOT NULL DEFAULT 'USD',
        FOREIGN KEY (portfolio_id) REFERENCES virtual_portfolios(portfolio_id) ON DELETE CASCADE,
        UNIQUE(portfolio_id, symbol)
    )""",
    # ------------------------------------------------------------------
    # Asset catalog (large searchable universe, metadata-only)
    # ------------------------------------------------------------------
    """CREATE TABLE IF NOT EXISTS asset_catalog (
        asset_id TEXT PRIMARY KEY,
        symbol TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        asset_type TEXT NOT NULL,
        asset_categories_json TEXT NOT NULL DEFAULT '[]',
        regions_json TEXT NOT NULL DEFAULT '[]',
        sectors_json TEXT NOT NULL DEFAULT '[]',
        themes_json TEXT NOT NULL DEFAULT '[]',
        risk_level TEXT NOT NULL DEFAULT 'growth',
        isin TEXT,
        ter_pct REAL,
        price_currency TEXT,
        supported_platforms_json TEXT NOT NULL DEFAULT '[]',
        notes TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL,
        data_quality TEXT NOT NULL DEFAULT 'unverified',
        verified_at TEXT,
        active INTEGER NOT NULL DEFAULT 0,
        tier TEXT,
        last_viewed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE INDEX IF NOT EXISTS idx_catalog_active
        ON asset_catalog(active, tier)""",
    """CREATE INDEX IF NOT EXISTS idx_catalog_isin
        ON asset_catalog(isin)""",
    """CREATE INDEX IF NOT EXISTS idx_catalog_verified
        ON asset_catalog(verified_at)""",
    """CREATE INDEX IF NOT EXISTS idx_catalog_source
        ON asset_catalog(source)""",
    """CREATE TABLE IF NOT EXISTS asset_index_memberships (
        symbol TEXT NOT NULL,
        index_code TEXT NOT NULL,
        PRIMARY KEY (symbol, index_code)
    )""",
    """CREATE INDEX IF NOT EXISTS idx_memberships_index
        ON asset_index_memberships(index_code)""",
    """CREATE TABLE IF NOT EXISTS fx_rates (
        pair TEXT PRIMARY KEY,
        rate REAL NOT NULL,
        fetched_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS fundamentals_snapshots (
        symbol TEXT PRIMARY KEY,
        snapshot_json TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        fetched_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS company_statements (
        symbol TEXT PRIMARY KEY,
        statements_json TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS ai_usage (
        usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
        recorded_at TEXT NOT NULL,
        tier INTEGER NOT NULL,
        job_type TEXT NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        input_tokens INTEGER NOT NULL,
        output_tokens INTEGER NOT NULL,
        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        batch INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ai_usage_recorded ON ai_usage(recorded_at)",
    # Append-only decision log. Settlement (analysis/scorecard.py) fills settled_at once per row,
    # with excess_return, or with settlement_note when the view could not be scored.
    """CREATE TABLE IF NOT EXISTS ai_decisions (
        decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        symbol TEXT NOT NULL,
        source TEXT NOT NULL,
        rating TEXT,
        conviction REAL,
        horizon_days INTEGER,
        thesis TEXT NOT NULL DEFAULT '',
        price_at_decision REAL,
        price_currency TEXT,
        benchmark TEXT NOT NULL,
        benchmark_price REAL,
        model TEXT,
        prompt_version TEXT,
        cache_key TEXT,
        data_gaps_json TEXT NOT NULL DEFAULT '[]',
        cost_usd REAL NOT NULL DEFAULT 0,
        settled_at TEXT,
        excess_return REAL,
        settlement_note TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ai_decisions_cache_key ON ai_decisions(cache_key)",
    "CREATE INDEX IF NOT EXISTS idx_ai_decisions_symbol ON ai_decisions(symbol, created_at)",
    # Append-only cap log. A decision on a pending row (approved/rejected/superseded) is a new
    # row pointing back at it through ref_change_id; rows are never updated.
    """CREATE TABLE IF NOT EXISTS cap_changes (
        change_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        cap_key TEXT NOT NULL,
        old_value REAL NOT NULL,
        new_value REAL NOT NULL,
        status TEXT NOT NULL CHECK (status IN
            ('applied', 'pending', 'approved', 'rejected', 'superseded')),
        source TEXT NOT NULL CHECK (source IN ('default', 'ai_assessment', 'user')),
        reason TEXT NOT NULL,
        ref_change_id INTEGER REFERENCES cap_changes(change_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_cap_changes_key ON cap_changes(cap_key, change_id)",
    # One row per Anthropic message batch (weekly analysis). status: submitted -> ended | expired.
    # payload_json maps custom_id -> item metadata; estimate_usd and tier let a restart
    # re-create the in-process reservation; cost_usd is the settled cost once ended.
    """CREATE TABLE IF NOT EXISTS ai_batches (
        batch_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('submitted', 'ended', 'expired')),
        kind TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        tier INTEGER NOT NULL,
        reservation_id TEXT NOT NULL,
        estimate_usd REAL NOT NULL,
        cost_usd REAL NOT NULL DEFAULT 0,
        completed_at TEXT
    )""",
    # Full share lists of held ETFs (services/etf_holdings.py); a failed refresh only sets error.
    """CREATE TABLE IF NOT EXISTS etf_holdings (
        isin TEXT PRIMARY KEY,
        issuer TEXT NOT NULL,
        as_of TEXT,
        fetched_at TEXT,
        error TEXT,
        lines_json TEXT NOT NULL DEFAULT '[]'
    )""",
    # One row per portfolio assessment run that got a reply (status done | unparseable).
    """CREATE TABLE IF NOT EXISTS portfolio_assessments (
        assessment_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT,
        model TEXT,
        cost_usd REAL NOT NULL DEFAULT 0
    )""",
    # One row per deep dive with at least one finished call (models.DeepDive in result_json).
    """CREATE TABLE IF NOT EXISTS ai_deep_dives (
        deep_dive_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        symbol TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('done', 'incomplete', 'unparseable')),
        result_json TEXT NOT NULL,
        cost_usd REAL NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS idx_ai_deep_dives_symbol ON ai_deep_dives(symbol, deep_dive_id)",
    # --- Automated trading (services/trading). The log refuses edits; see ledger.py. ---
    """CREATE TABLE IF NOT EXISTS trading_log (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        kind TEXT NOT NULL,
        actor TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        prev_hash TEXT NOT NULL,
        hash TEXT NOT NULL
    )""",
    """CREATE TRIGGER IF NOT EXISTS trading_log_no_update BEFORE UPDATE ON trading_log
        BEGIN SELECT RAISE(ABORT, 'the trading log cannot be edited'); END""",
    """CREATE TRIGGER IF NOT EXISTS trading_log_no_delete BEFORE DELETE ON trading_log
        BEGIN SELECT RAISE(ABORT, 'the trading log cannot be edited'); END""",
    """CREATE TABLE IF NOT EXISTS trading_orders (
        order_id TEXT PRIMARY KEY,
        request_id TEXT NOT NULL UNIQUE,
        fingerprint TEXT NOT NULL,
        account_id TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('refused', 'waiting', 'sending', 'filled',
            'failed', 'declined', 'expired', 'cancelled')),
        placed_by TEXT NOT NULL CHECK (placed_by IN ('assistant', 'user')),
        automatic INTEGER NOT NULL DEFAULT 0,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        reason TEXT NOT NULL,
        code TEXT NOT NULL,
        message TEXT NOT NULL,
        review_json TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_trading_orders_status ON trading_orders(status, created_at)",
    # scrypt hash of the trading password; left out of backups.
    "CREATE TABLE IF NOT EXISTS trading_secret (id INTEGER PRIMARY KEY CHECK (id = 1), hash TEXT NOT NULL)",
    # The simulated broker's own books, as a real broker would keep them.
    """CREATE TABLE IF NOT EXISTS sim_accounts (
        account_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        currency TEXT NOT NULL,
        cash REAL NOT NULL CHECK (cash >= 0)
    )""",
    """CREATE TABLE IF NOT EXISTS sim_positions (
        account_id TEXT NOT NULL REFERENCES sim_accounts(account_id),
        symbol TEXT NOT NULL,
        quantity REAL NOT NULL CHECK (quantity >= 0),
        PRIMARY KEY (account_id, symbol)
    )""",
    """CREATE TABLE IF NOT EXISTS sim_fills (
        order_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES sim_accounts(account_id),
        filled_at TEXT NOT NULL,
        symbol TEXT NOT NULL,
        side TEXT NOT NULL,
        quantity REAL NOT NULL,
        price REAL NOT NULL,
        value REAL NOT NULL,
        fee REAL NOT NULL
    )""",
    # Practice portfolios: one simulated account each. Prices and values are in its currency.
    """CREATE TABLE IF NOT EXISTS practice_portfolios (
        account_id TEXT PRIMARY KEY REFERENCES sim_accounts(account_id),
        created_at TEXT NOT NULL,
        closed_at TEXT,
        name TEXT NOT NULL,
        goal TEXT NOT NULL,
        currency TEXT NOT NULL,
        by_hand INTEGER NOT NULL,
        copied INTEGER NOT NULL,
        start_cash REAL NOT NULL,
        start_value REAL NOT NULL,
        start_index REAL
    )""",
    """CREATE TABLE IF NOT EXISTS practice_starts (
        account_id TEXT NOT NULL REFERENCES practice_portfolios(account_id),
        symbol TEXT NOT NULL,
        quantity REAL NOT NULL,
        price REAL NOT NULL,
        PRIMARY KEY (account_id, symbol)
    )""",
    """CREATE TABLE IF NOT EXISTS practice_values (
        account_id TEXT NOT NULL REFERENCES practice_portfolios(account_id),
        day TEXT NOT NULL,
        value REAL NOT NULL,
        index_price REAL,
        PRIMARY KEY (account_id, day)
    )""",
    # An experiment is a practice portfolio with an end day (`ends_on`) and a fixed list of companies.
    """CREATE TABLE IF NOT EXISTS practice_companies (
        account_id TEXT NOT NULL REFERENCES practice_portfolios(account_id),
        symbol TEXT NOT NULL,
        PRIMARY KEY (account_id, symbol)
    )""",
    # What the AI said and did each time it was asked about a practice portfolio.
    """CREATE TABLE IF NOT EXISTS practice_reviews (
        review_id INTEGER PRIMARY KEY AUTOINCREMENT,
        account_id TEXT NOT NULL REFERENCES practice_portfolios(account_id),
        created_at TEXT NOT NULL,
        scheduled INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('done', 'skipped', 'failed')),
        comment TEXT NOT NULL,
        detail TEXT NOT NULL,
        cost_usd REAL NOT NULL,
        trades_json TEXT NOT NULL
    )""",
    # Changes made through the assistant, with the state before and after (services/assistant).
    """CREATE TABLE IF NOT EXISTS assistant_changes (
        set_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        source TEXT NOT NULL,
        title TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('proposed', 'applied', 'dismissed', 'undone')),
        changes_json TEXT NOT NULL,
        record_json TEXT
    )""",
    # What a connected assistant asked for, as it was written, until the person looks at it.
    """CREATE TABLE IF NOT EXISTS assistant_requests (
        request_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        text TEXT NOT NULL UNIQUE
    )""",
    # "day" is the wanted day of the month for monthly, quarterly and yearly repeats.
    """CREATE TABLE IF NOT EXISTS assistant_reminders (
        reminder_id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        text TEXT NOT NULL,
        due TEXT NOT NULL,
        repeat TEXT CHECK (repeat IN ('day', 'week', 'month', 'quarter', 'year')),
        day INTEGER NOT NULL
    )""",
]


# Set to True after init_db() successfully creates the FTS5 virtual table.
# Used by search_catalog() to choose between FTS5 and LIKE fallback.
_fts5_available: bool = False

# Additive column migrations for existing tables (safe to re-run; errors ignored).
_MIGRATION_STATEMENTS: list[str] = [
    "ALTER TABLE asset_catalog ADD COLUMN verification_failures INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE asset_catalog ADD COLUMN last_verification_attempt TEXT",
    # Cost basis at the purchase-date exchange rate. entry_fx_pair ('USDEUR=X') records which
    # currency and base the rate converts, so a later change of either invalidates it.
    "ALTER TABLE holding_metadata ADD COLUMN entry_fx_rate REAL",
    "ALTER TABLE holding_metadata ADD COLUMN entry_fx_date TEXT",
    "ALTER TABLE holding_metadata ADD COLUMN entry_fx_pair TEXT",
    "ALTER TABLE ai_decisions ADD COLUMN settlement_note TEXT",
    "ALTER TABLE practice_portfolios ADD COLUMN review_every INTEGER NOT NULL DEFAULT 0",  # days; 0 = on request
    "ALTER TABLE practice_portfolios ADD COLUMN ends_on TEXT",
    "ALTER TABLE practice_portfolios ADD COLUMN rivals_json TEXT",  # worked out again every hour
    "ALTER TABLE practice_portfolios ADD COLUMN final_json TEXT",  # the result on the last day
]


# A holding with no transactions (saved before they existed, or restored from an older backup)
# becomes one opening buy. Safe to re-run.
OPENING_BUYS_SQL = """
    INSERT INTO transactions
        (profile_id, symbol, kind, traded_at, quantity, price, currency, fx_rate, fx_date, fx_pair,
         source, name, asset_id, is_external, asset_type, regions_json, sectors_json, themes_json,
         created_at)
    SELECT we.profile_id, we.symbol, 'buy', hm.purchase_date, hm.quantity, we.entry_price,
           we.price_currency, hm.entry_fx_rate, hm.entry_fx_date, hm.entry_fx_pair,
           'opening', we.name, we.asset_id, hm.is_external, hm.asset_type, hm.regions_json,
           hm.sectors_json, hm.themes_json, we.added_at
    FROM holding_metadata hm
    JOIN watchlist_entries we ON we.entry_id = hm.entry_id
    WHERE hm.quantity > 0 AND NOT EXISTS (
        SELECT 1 FROM transactions t WHERE t.profile_id = we.profile_id AND t.symbol = we.symbol)
"""


def _allow_splits(connection: Any) -> None:
    """Copy a transactions table from before share splits into one whose kinds include them
    (SQLite can't change a CHECK). Ids stay, and none is used again: undo looks entries up by id."""
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'transactions'").fetchone()
    if row is None or "'split'" in row["sql"]:
        return
    create = next(s for s in _SCHEMA_STATEMENTS if "EXISTS transactions (" in s)
    connection.execute("BEGIN IMMEDIATE")
    connection.execute(create.replace("EXISTS transactions (", "EXISTS transactions_new ("))
    columns = ", ".join(
        r["name"] for r in connection.execute("PRAGMA table_info(transactions)").fetchall())
    connection.execute(
        f"INSERT INTO transactions_new ({columns}) SELECT {columns} FROM transactions")
    last = connection.execute("SELECT seq FROM sqlite_sequence WHERE name = 'transactions'").fetchone()
    connection.execute("DROP TABLE transactions")
    connection.execute("ALTER TABLE transactions_new RENAME TO transactions")
    if last:
        connection.execute("DELETE FROM sqlite_sequence WHERE name = 'transactions'")
        connection.execute(
            "INSERT INTO sqlite_sequence (name, seq) VALUES ('transactions', ?)", (last["seq"],))
    connection.commit()


def init_db() -> None:
    global _fts5_available
    with get_connection() as connection:
        _allow_splits(connection)
        for stmt in _SCHEMA_STATEMENTS:
            connection.execute(stmt)
        for stmt in _MIGRATION_STATEMENTS:
            try:
                connection.execute(stmt)
            except sqlite3.OperationalError:
                pass  # Column already exists — safe to skip.
        connection.execute(OPENING_BUYS_SQL)
        # FTS5 virtual table for fast catalog search (Phase 3 — skipped in Phase 1).
        # When FTS5 is enabled, search_catalog() will use it; until then LIKE is used.
        _fts5_available = False


class AppRepository:
    def save_profile(
        self,
        profile: UserProfile,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> str:
        updated_at = _utc_now()
        profile_json = _json_dumps(profile.model_dump(mode="json"))

        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO saved_profiles (profile_id, profile_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(profile_id) DO UPDATE SET
                    profile_json = excluded.profile_json,
                    updated_at = excluded.updated_at
                """,
                (profile_id, profile_json, updated_at),
            )

        return updated_at

    def get_profile(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> tuple[UserProfile, str] | None:
        with get_connection() as connection:
            row = connection.execute(
                """
                SELECT profile_json, updated_at
                FROM saved_profiles
                WHERE profile_id = ?
                """,
                (profile_id,),
            ).fetchone()

        if row is None:
            return None

        profile = UserProfile.model_validate(json.loads(row["profile_json"]))
        updates: dict[str, object] = {}
        if not hasattr(profile, "notification_preferences"):
            updates["notification_preferences"] = NotificationPreferences()
        if not hasattr(profile, "suitability_profile"):
            updates["suitability_profile"] = SuitabilityProfile()
        if updates:
            profile = profile.model_copy(update=updates)
        return profile, row["updated_at"]

    def save_recommendation_snapshot(
        self,
        profile_id: str,
        profile_summary: ProfileFitSummary,
        recommendations: list[Recommendation],
    ) -> RecommendationSnapshot:
        created_at = _utc_now()
        profile_summary_json = _json_dumps(profile_summary.model_dump(mode="json"))
        recommendations_json = _json_dumps(
            [item.model_dump(mode="json") for item in recommendations]
        )

        with get_connection() as connection:
            cursor = connection.execute(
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
                    profile_id,
                    created_at,
                    profile_summary_json,
                    recommendations_json,
                ),
            )
            snapshot_id = int(cursor.lastrowid)

        return RecommendationSnapshot(
            snapshot_id=snapshot_id,
            profile_id=profile_id,
            created_at=created_at,
            profile_summary=profile_summary,
            recommendations=recommendations,
        )

    def get_latest_snapshot(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> RecommendationSnapshot | None:
        with get_connection() as connection:
            row = connection.execute(
                """
                SELECT snapshot_id, profile_id, created_at,
                       profile_summary_json, recommendations_json
                FROM recommendation_snapshots
                WHERE profile_id = ?
                ORDER BY snapshot_id DESC
                LIMIT 1
                """,
                (profile_id,),
            ).fetchone()

        if row is None:
            return None

        return RecommendationSnapshot(
            snapshot_id=row["snapshot_id"],
            profile_id=row["profile_id"],
            created_at=row["created_at"],
            profile_summary=_deserialize_profile_fit_summary(
                json.loads(row["profile_summary_json"])
            ),
            recommendations=[
                Recommendation.model_validate(item)
                for item in json.loads(row["recommendations_json"])
            ],
        )

    def list_recommendation_snapshots(
        self,
        profile_id: str = DEFAULT_PROFILE_ID,
        limit: int = 5,
    ) -> list[RecommendationSnapshot]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT snapshot_id, profile_id, created_at,
                       profile_summary_json, recommendations_json
                FROM recommendation_snapshots
                WHERE profile_id = ?
                ORDER BY snapshot_id DESC
                LIMIT ?
                """,
                (profile_id, limit),
            ).fetchall()

        return [
            RecommendationSnapshot(
                snapshot_id=row["snapshot_id"],
                profile_id=row["profile_id"],
                created_at=row["created_at"],
                profile_summary=_deserialize_profile_fit_summary(
                    json.loads(row["profile_summary_json"])
                ),
                recommendations=[
                    Recommendation.model_validate(item)
                    for item in json.loads(row["recommendations_json"])
                ],
            )
            for row in rows
        ]

    def create_alert_if_new(
        self,
        profile_id: str,
        dedupe_key: str,
        title: str,
        severity: str,
        message: str,
        channels: list[str],
    ) -> StoredAlert | None:
        created_at = _utc_now()

        try:
            with get_connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO alert_events (
                        dedupe_key,
                        profile_id,
                        created_at,
                        title,
                        severity,
                        message,
                        channels_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dedupe_key,
                        profile_id,
                        created_at,
                        title,
                        severity,
                        message,
                        _json_dumps(channels),
                    ),
                )
                alert_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            return None

        return StoredAlert(
            alert_id=alert_id,
            dedupe_key=dedupe_key,
            profile_id=profile_id,
            created_at=created_at,
            title=title,
            severity=severity,
            message=message,
            channels=channels,
        )

    def list_alerts(
        self,
        limit: int = 20,
        profile_id: str | None = None,
        hours: int | None = None,
    ) -> list[StoredAlert]:
        conditions: list[str] = []
        params: list[object] = []
        if profile_id is not None:
            conditions.append("profile_id = ?")
            params.append(profile_id)
        if hours is not None:
            cutoff = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
            conditions.append("created_at >= ?")
            params.append(cutoff)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        params.append(limit)
        with get_connection() as connection:
            rows = connection.execute(
                f"""
                SELECT alert_id, dedupe_key, profile_id, created_at,
                       title, severity, message, channels_json
                FROM alert_events
                {where}
                ORDER BY alert_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

        return [
            StoredAlert(
                alert_id=row["alert_id"],
                dedupe_key=row["dedupe_key"],
                profile_id=row["profile_id"],
                created_at=row["created_at"],
                title=row["title"],
                severity=row["severity"],
                message=row["message"],
                channels=json.loads(row["channels_json"]),
            )
            for row in rows
        ]

    def count_alerts(self) -> int:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS count FROM alert_events"
            ).fetchone()
        return int(row["count"])

    def create_notification_delivery(
        self,
        profile_id: str,
        channel: str,
        delivery_kind: str,
        recipient: str,
        status: str,
        subject: str,
        body: str,
        error_message: str | None = None,
    ) -> NotificationDeliveryRecord:
        created_at = _utc_now()

        with get_connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO notification_deliveries (
                    profile_id,
                    created_at,
                    channel,
                    delivery_kind,
                    recipient,
                    status,
                    subject,
                    body,
                    error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    created_at,
                    channel,
                    delivery_kind,
                    recipient,
                    status,
                    subject,
                    body,
                    error_message,
                ),
            )
            delivery_id = int(cursor.lastrowid)

        return NotificationDeliveryRecord(
            delivery_id=delivery_id,
            profile_id=profile_id,
            created_at=created_at,
            channel=channel,
            delivery_kind=delivery_kind,
            recipient=recipient,
            status=status,
            subject=subject,
            body=body,
            error_message=error_message,
        )

    def list_notification_deliveries(
        self,
        limit: int = 20,
    ) -> list[NotificationDeliveryRecord]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT delivery_id, profile_id, created_at, channel,
                       delivery_kind, recipient, status, subject, body, error_message
                FROM notification_deliveries
                ORDER BY delivery_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [
            NotificationDeliveryRecord(
                delivery_id=row["delivery_id"],
                profile_id=row["profile_id"],
                created_at=row["created_at"],
                channel=row["channel"],
                delivery_kind=row["delivery_kind"],
                recipient=row["recipient"],
                status=row["status"],
                subject=row["subject"],
                body=row["body"],
                error_message=row["error_message"],
            )
            for row in rows
        ]

    def start_job_run(self, job_name: str) -> int:
        started_at = _utc_now()

        with get_connection() as connection:
            cursor = connection.execute(
                """
                INSERT INTO job_runs (job_name, started_at, status)
                VALUES (?, ?, ?)
                """,
                (job_name, started_at, "running"),
            )
            return int(cursor.lastrowid)

    def finish_job_run(
        self,
        job_run_id: int,
        status: str,
        result: dict[str, object] | None = None,
        error_message: str | None = None,
    ) -> None:
        finished_at = _utc_now()
        result_json = _json_dumps(result or {})

        with get_connection() as connection:
            connection.execute(
                """
                UPDATE job_runs
                SET finished_at = ?,
                    status = ?,
                    result_json = ?,
                    error_message = ?
                WHERE job_run_id = ?
                """,
                (finished_at, status, result_json, error_message, job_run_id),
            )

    def close_interrupted_job_runs(self) -> None:
        """At start-up: a job still marked as running ended with the previous process."""
        with get_connection() as connection:
            connection.execute(
                "UPDATE job_runs SET status = 'interrupted', finished_at = ?, "
                "error_message = 'The app stopped before this job finished.' "
                "WHERE status = 'running'", (_utc_now(),))

    def list_job_runs(self, limit: int = 20) -> list[JobRunRecord]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT job_run_id, job_name, started_at, finished_at,
                       status, result_json, error_message
                FROM job_runs
                ORDER BY job_run_id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        return [self._row_to_job_run(row) for row in rows]

    def get_last_job_run(self, job_name: str | None = None) -> JobRunRecord | None:
        query = """
            SELECT job_run_id, job_name, started_at, finished_at,
                   status, result_json, error_message
            FROM job_runs
        """
        params: tuple[object, ...] = ()

        if job_name is not None:
            query += " WHERE job_name = ?"
            params = (job_name,)

        query += " ORDER BY job_run_id DESC LIMIT 1"

        with get_connection() as connection:
            row = connection.execute(query, params).fetchone()

        if row is None:
            return None

        return self._row_to_job_run(row)

    def _row_to_job_run(self, row: sqlite3.Row) -> JobRunRecord:
        return JobRunRecord(
            job_run_id=row["job_run_id"],
            job_name=row["job_name"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            status=row["status"],
            result=json.loads(row["result_json"]) if row["result_json"] else {},
            error_message=row["error_message"],
        )

    # ------------------------------------------------------------------
    # Watchlist
    # ------------------------------------------------------------------

    def add_to_watchlist(
        self,
        profile_id: str,
        symbol: str,
        name: str,
        asset_id: str = "",
        entry_price: float | None = None,
        price_currency: str | None = None,
        notes: str = "",
    ) -> WatchlistEntry | None:
        added_at = _utc_now()
        try:
            with get_connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO watchlist_entries
                        (profile_id, symbol, asset_id, name, entry_price, price_currency, notes, added_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (profile_id, symbol, asset_id, name, entry_price, price_currency, notes, added_at),
                )
                entry_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            return None

        return WatchlistEntry(
            entry_id=entry_id,
            profile_id=profile_id,
            symbol=symbol,
            asset_id=asset_id,
            name=name,
            entry_price=entry_price,
            price_currency=price_currency,
            notes=notes,
            added_at=added_at,
        )

    def remove_from_watchlist(self, profile_id: str, symbol: str) -> bool:
        """Remove a watched or held asset. Removing a holding means it was never owned, so its
        transactions go too; an asset sold earlier and only watched keeps its history."""
        with get_connection() as connection:
            connection.execute(
                """
                DELETE FROM transactions WHERE profile_id = ? AND symbol = ? AND EXISTS (
                    SELECT 1 FROM watchlist_entries we
                    JOIN holding_metadata hm ON hm.entry_id = we.entry_id
                    WHERE we.profile_id = transactions.profile_id AND we.symbol = transactions.symbol)
                """,
                (profile_id, symbol),
            )
            cursor = connection.execute(
                "DELETE FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
                (profile_id, symbol),
            )
        return cursor.rowcount > 0

    def get_watchlist(self, profile_id: str = DEFAULT_PROFILE_ID) -> list[WatchlistEntry]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT entry_id, profile_id, symbol, asset_id, name,
                       entry_price, price_currency, notes, added_at
                FROM watchlist_entries
                WHERE profile_id = ?
                ORDER BY added_at DESC
                """,
                (profile_id,),
            ).fetchall()

        return [
            WatchlistEntry(
                entry_id=row["entry_id"],
                profile_id=row["profile_id"],
                symbol=row["symbol"],
                asset_id=row["asset_id"],
                name=row["name"],
                entry_price=row["entry_price"],
                price_currency=row["price_currency"],
                notes=row["notes"] or "",
                added_at=row["added_at"],
            )
            for row in rows
        ]

    def set_entry_price(self, entry_id: int, price: float | None, currency: str | None) -> None:
        with get_connection() as connection:
            connection.execute(
                "UPDATE watchlist_entries SET entry_price = ?, price_currency = ? WHERE entry_id = ?",
                (price, currency, entry_id),
            )

    def is_on_watchlist(self, profile_id: str, symbol: str) -> bool:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
                (profile_id, symbol),
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------
    # Holding metadata (quantity, purchase_date, allocation tags)
    # ------------------------------------------------------------------

    def save_holding_metadata(
        self,
        entry_id: int,
        quantity: float,
        purchase_date: str | None = None,
        is_external: bool = False,
        asset_type: str = "",
        regions: list[str] | None = None,
        sectors: list[str] | None = None,
        themes: list[str] | None = None,
    ) -> HoldingMetadata:
        with get_connection() as connection:
            # A new purchase date makes the stored entry FX rate wrong: clear it so the save
            # path (or the backfill) fetches the rate for the new date.
            connection.execute(
                """
                INSERT INTO holding_metadata
                    (entry_id, quantity, purchase_date, is_external, asset_type,
                     regions_json, sectors_json, themes_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    quantity = excluded.quantity,
                    purchase_date = excluded.purchase_date,
                    is_external = excluded.is_external,
                    asset_type = excluded.asset_type,
                    regions_json = excluded.regions_json,
                    sectors_json = excluded.sectors_json,
                    themes_json = excluded.themes_json,
                    entry_fx_rate = CASE WHEN holding_metadata.purchase_date IS excluded.purchase_date
                                         THEN holding_metadata.entry_fx_rate END,
                    entry_fx_date = CASE WHEN holding_metadata.purchase_date IS excluded.purchase_date
                                         THEN holding_metadata.entry_fx_date END,
                    entry_fx_pair = CASE WHEN holding_metadata.purchase_date IS excluded.purchase_date
                                         THEN holding_metadata.entry_fx_pair END
                """,
                (
                    entry_id,
                    quantity,
                    purchase_date,
                    1 if is_external else 0,
                    asset_type,
                    _json_dumps(regions or []),
                    _json_dumps(sectors or []),
                    _json_dumps(themes or []),
                ),
            )
        saved = self.get_holding_metadata(entry_id)
        assert saved is not None
        return saved

    def set_entry_fx(self, entry_id: int, rate: float, fx_date: str, pair: str) -> None:
        """Store the purchase-date rate (base per 1 unit of the cost currency) for a holding."""
        with get_connection() as connection:
            connection.execute(
                """
                UPDATE holding_metadata
                SET entry_fx_rate = ?, entry_fx_date = ?, entry_fx_pair = ?
                WHERE entry_id = ?
                """,
                (rate, fx_date, pair, entry_id),
            )

    @staticmethod
    def _row_to_holding_metadata(row: Any) -> HoldingMetadata:
        return HoldingMetadata(
            entry_id=row["entry_id"],
            quantity=row["quantity"],
            purchase_date=row["purchase_date"],
            is_external=bool(row["is_external"]),
            asset_type=row["asset_type"],
            regions=json.loads(row["regions_json"]),
            sectors=json.loads(row["sectors_json"]),
            themes=json.loads(row["themes_json"]),
            entry_fx_rate=row["entry_fx_rate"],
            entry_fx_date=row["entry_fx_date"],
            entry_fx_pair=row["entry_fx_pair"],
        )

    def get_holding_metadata(self, entry_id: int) -> HoldingMetadata | None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT * FROM holding_metadata WHERE entry_id = ?",
                (entry_id,),
            ).fetchone()
        return None if row is None else self._row_to_holding_metadata(row)

    def get_all_holding_metadata(self, profile_id: str) -> dict[int, HoldingMetadata]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT hm.*
                FROM holding_metadata hm
                JOIN watchlist_entries we ON we.entry_id = hm.entry_id
                WHERE we.profile_id = ?
                """,
                (profile_id,),
            ).fetchall()
        return {row["entry_id"]: self._row_to_holding_metadata(row) for row in rows}


    # ------------------------------------------------------------------
    # Asset price snapshots
    # ------------------------------------------------------------------

    def save_price_snapshot(
        self,
        symbol: str,
        price: float,
        price_currency: str,
        change_percent: float | None,
        data_source: str,
    ) -> None:
        recorded_at = datetime.now(UTC).date().isoformat()
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO asset_price_snapshots
                    (symbol, recorded_at, price, price_currency, change_percent, data_source)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, recorded_at) DO UPDATE SET
                    price = excluded.price,
                    price_currency = excluded.price_currency,
                    change_percent = excluded.change_percent,
                    data_source = excluded.data_source
                """,
                (symbol, recorded_at, price, price_currency, change_percent, data_source),
            )

    def get_latest_price_snapshot(self, symbol: str) -> AssetPriceSnapshot | None:
        with get_connection() as connection:
            row = connection.execute(
                """
                SELECT snapshot_id, symbol, recorded_at, price, price_currency, change_percent, data_source
                FROM asset_price_snapshots
                WHERE symbol = ?
                ORDER BY recorded_at DESC
                LIMIT 1
                """,
                (symbol,),
            ).fetchone()

        if row is None:
            return None

        return AssetPriceSnapshot(
            snapshot_id=row["snapshot_id"],
            symbol=row["symbol"],
            recorded_at=row["recorded_at"],
            price=row["price"],
            price_currency=row["price_currency"],
            change_percent=row["change_percent"],
            data_source=row["data_source"],
        )

    def get_high_watermark_price(self, symbol: str, days: int = 30) -> float | None:
        with get_connection() as connection:
            row = connection.execute(
                """
                SELECT MAX(price) AS high_price
                FROM asset_price_snapshots
                WHERE symbol = ?
                  AND recorded_at >= date('now', ?)
                """,
                (symbol, f"-{days} days"),
            ).fetchone()

        if row is None or row["high_price"] is None:
            return None

        return float(row["high_price"])

    def get_price_history(
        self,
        symbol: str,
        start_date: str,
        end_date: str,
    ) -> list[AssetPriceSnapshot]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT snapshot_id, symbol, recorded_at, price, price_currency,
                       change_percent, data_source
                FROM asset_price_snapshots
                WHERE symbol = ?
                  AND DATE(recorded_at) >= ?
                  AND DATE(recorded_at) <= ?
                ORDER BY recorded_at ASC
                """,
                (symbol, start_date, end_date),
            ).fetchall()
        return [
            AssetPriceSnapshot(
                snapshot_id=row["snapshot_id"],
                symbol=row["symbol"],
                recorded_at=row["recorded_at"],
                price=row["price"],
                price_currency=row["price_currency"],
                change_percent=row["change_percent"],
                data_source=row["data_source"],
            )
            for row in rows
        ]

    def get_price_history_bulk(
        self,
        symbols: list[str],
        start_date: str,
        end_date: str,
    ) -> dict[str, list[AssetPriceSnapshot]]:
        """Return {symbol → ascending-date snapshots} for many symbols at once.

        SQLite limits parameter count (~999 by default), so the symbol list is
        chunked transparently. Symbols are matched case-sensitively."""
        if not symbols:
            return {}

        chunk = 800  # well under SQLite's parameter limit
        out: dict[str, list[AssetPriceSnapshot]] = {sym: [] for sym in symbols}
        with get_connection() as connection:
            for i in range(0, len(symbols), chunk):
                batch = symbols[i: i + chunk]
                placeholders = ",".join("?" for _ in batch)
                rows = connection.execute(
                    f"""
                    SELECT snapshot_id, symbol, recorded_at, price, price_currency,
                           change_percent, data_source
                    FROM asset_price_snapshots
                    WHERE symbol IN ({placeholders})
                      AND DATE(recorded_at) >= ?
                      AND DATE(recorded_at) <= ?
                    ORDER BY symbol ASC, recorded_at ASC
                    """,
                    (*batch, start_date, end_date),
                ).fetchall()
                for row in rows:
                    out.setdefault(row["symbol"], []).append(
                        AssetPriceSnapshot(
                            snapshot_id=row["snapshot_id"],
                            symbol=row["symbol"],
                            recorded_at=row["recorded_at"],
                            price=row["price"],
                            price_currency=row["price_currency"],
                            change_percent=row["change_percent"],
                            data_source=row["data_source"],
                        )
                    )
        return out

    def get_earliest_recorded_date(self, symbol: str) -> str | None:
        """Return the earliest `recorded_at` ISO date for a symbol, or None if absent."""
        with get_connection() as connection:
            row = connection.execute(
                "SELECT MIN(recorded_at) AS oldest FROM asset_price_snapshots WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        if row is None or row["oldest"] is None:
            return None
        return str(row["oldest"])[:10]

    def save_industries(self, industries: dict[str, str]) -> None:
        now = datetime.now(UTC).isoformat()
        with get_connection() as connection:
            connection.executemany(
                "INSERT OR REPLACE INTO asset_industries (symbol, industry, fetched_at) VALUES (?, ?, ?)",
                [(symbol, industry, now) for symbol, industry in industries.items()])

    def get_industries(self, since: str = "") -> dict[str, str]:
        with get_connection() as connection:
            return {r["symbol"]: r["industry"] for r in connection.execute(
                "SELECT symbol, industry FROM asset_industries WHERE fetched_at >= ?", (since,)).fetchall()}

    def save_splits(self, symbol: str, splits: dict[str, tuple[float, float]]) -> None:
        """{day: (new units, old units)}; a split that is known already stays as it is."""
        with get_connection() as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO asset_splits (symbol, split_on, new_units, old_units) "
                "VALUES (?, ?, ?, ?)", [(symbol, day, *units) for day, units in splits.items()])

    def get_splits(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Oldest first."""
        with get_connection() as connection:
            return [dict(r) for r in connection.execute(
                "SELECT * FROM asset_splits WHERE symbol = COALESCE(?, symbol) ORDER BY split_on",
                (symbol,)).fetchall()]

    def replace_prices_before(self, symbol: str, day: str, snapshots: list[dict]) -> None:
        """Put freshly downloaded closes in the place of all those stored before ``day``."""
        with get_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "DELETE FROM asset_price_snapshots WHERE symbol = ? AND recorded_at < ?", (symbol, day))
            connection.executemany(
                "INSERT INTO asset_price_snapshots "
                "(symbol, recorded_at, price, price_currency, change_percent, data_source) "
                "VALUES (:symbol, :recorded_at, :price, :price_currency, :change_percent, :data_source)",
                [s for s in snapshots if s["recorded_at"] < day])

    def mark_split_prices_fixed(self, symbol: str, until: str) -> None:
        with get_connection() as connection:
            connection.execute("UPDATE asset_splits SET prices_fixed = 1 "
                               "WHERE symbol = ? AND split_on <= ?", (symbol, until))

    def bulk_save_price_snapshots(self, snapshots: list[dict]) -> int:
        count = 0
        with get_connection() as connection:
            for s in snapshots:
                connection.execute(
                    """
                    INSERT INTO asset_price_snapshots
                        (symbol, recorded_at, price, price_currency, change_percent, data_source)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol, recorded_at) DO NOTHING
                    """,
                    (
                        s["symbol"],
                        s["recorded_at"],
                        s["price"],
                        s.get("price_currency", "USD"),
                        s.get("change_percent"),
                        s.get("data_source", "yahoo"),
                    ),
                )
                count += 1
        return count

    # ------------------------------------------------------------------
    # Scout observations  (Alpha Vantage daily discovery scan)
    # ------------------------------------------------------------------

    def save_scout_observation(
        self,
        symbol: str,
        price: float,
        price_currency: str,
        change_percent: float | None,
        data_source: str = "alpha_vantage",
    ) -> None:
        recorded_at = datetime.now(UTC).date().isoformat()
        with get_connection() as connection:
            connection.execute(
                """
                INSERT INTO scout_observations
                    (symbol, recorded_at, price, price_currency, change_percent, data_source)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, recorded_at) DO UPDATE SET
                    price = excluded.price,
                    price_currency = excluded.price_currency,
                    change_percent = excluded.change_percent,
                    data_source = excluded.data_source
                """,
                (symbol, recorded_at, price, price_currency, change_percent, data_source),
            )

    def list_scout_observations(self, limit: int = 20) -> list[dict]:
        """Return the most recent observation per symbol, newest first."""
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT symbol, recorded_at, price, price_currency, change_percent, data_source
                FROM scout_observations o1
                WHERE recorded_at = (
                    SELECT MAX(recorded_at) FROM scout_observations o2 WHERE o2.symbol = o1.symbol
                )
                ORDER BY recorded_at DESC, symbol ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "symbol": row["symbol"],
                "recorded_at": row["recorded_at"],
                "price": float(row["price"]),
                "price_currency": row["price_currency"],
                "change_percent": row["change_percent"],
                "data_source": row["data_source"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Virtual portfolios
    # ------------------------------------------------------------------

    def create_virtual_portfolio(
        self,
        profile_id: str,
        name: str,
        description: str = "",
        strategy_notes: str = "",
    ) -> VirtualPortfolio | None:
        created_at = _utc_now()
        try:
            with get_connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO virtual_portfolios
                        (profile_id, name, description, created_at, is_active, strategy_notes)
                    VALUES (?, ?, ?, ?, 1, ?)
                    """,
                    (profile_id, name, description, created_at, strategy_notes),
                )
                portfolio_id = int(cursor.lastrowid)
        except Exception:
            return None
        return VirtualPortfolio(
            portfolio_id=portfolio_id,
            profile_id=profile_id,
            name=name,
            description=description,
            created_at=created_at,
            is_active=True,
            strategy_notes=strategy_notes,
        )

    def get_virtual_portfolio(self, portfolio_id: int) -> VirtualPortfolio | None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT * FROM virtual_portfolios WHERE portfolio_id = ? AND is_active = 1",
                (portfolio_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_virtual_portfolio(row)

    def list_virtual_portfolios(self, profile_id: str) -> list[VirtualPortfolio]:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM virtual_portfolios
                WHERE profile_id = ? AND is_active = 1
                ORDER BY created_at DESC
                """,
                (profile_id,),
            ).fetchall()
        return [self._row_to_virtual_portfolio(row) for row in rows]

    def soft_delete_virtual_portfolio(self, portfolio_id: int) -> bool:
        with get_connection() as connection:
            cursor = connection.execute(
                "UPDATE virtual_portfolios SET is_active = 0 WHERE portfolio_id = ?",
                (portfolio_id,),
            )
        return cursor.rowcount > 0

    def _row_to_virtual_portfolio(self, row: Any) -> VirtualPortfolio:
        return VirtualPortfolio(
            portfolio_id=row["portfolio_id"],
            profile_id=row["profile_id"],
            name=row["name"],
            description=row["description"],
            created_at=row["created_at"],
            is_active=bool(row["is_active"]),
            strategy_notes=row["strategy_notes"],
        )

    # ------------------------------------------------------------------
    # Virtual holdings
    # ------------------------------------------------------------------

    def add_virtual_holding(
        self,
        portfolio_id: int,
        symbol: str,
        name: str,
        asset_type: str,
        quantity: float,
        entry_price: float,
        regions: list[str] | None = None,
        sectors: list[str] | None = None,
        themes: list[str] | None = None,
        entry_date: str | None = None,
        currency: str = "USD",
    ) -> VirtualHolding | None:
        try:
            with get_connection() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO virtual_holdings
                        (portfolio_id, symbol, name, asset_type, regions_json,
                         sectors_json, themes_json, quantity, entry_price, entry_date, currency)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        portfolio_id,
                        symbol.upper(),
                        name,
                        asset_type,
                        _json_dumps(regions or []),
                        _json_dumps(sectors or []),
                        _json_dumps(themes or []),
                        quantity,
                        entry_price,
                        entry_date,
                        currency,
                    ),
                )
                holding_id = int(cursor.lastrowid)
        except Exception:
            return None
        return VirtualHolding(
            holding_id=holding_id,
            portfolio_id=portfolio_id,
            symbol=symbol.upper(),
            name=name,
            asset_type=asset_type,
            regions=regions or [],
            sectors=sectors or [],
            themes=themes or [],
            quantity=quantity,
            entry_price=entry_price,
            entry_date=entry_date,
            currency=currency,
        )

    def update_virtual_holding(
        self,
        holding_id: int,
        name: str | None = None,
        quantity: float | None = None,
        entry_price: float | None = None,
        entry_date: str | None = None,
        currency: str | None = None,
        regions: list[str] | None = None,
        sectors: list[str] | None = None,
        themes: list[str] | None = None,
    ) -> VirtualHolding | None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT * FROM virtual_holdings WHERE holding_id = ?",
                (holding_id,),
            ).fetchone()
            if row is None:
                return None

            updated = dict(row)
            if name is not None:
                updated["name"] = name
            if quantity is not None:
                updated["quantity"] = quantity
            if entry_price is not None:
                updated["entry_price"] = entry_price
            if entry_date is not None:
                updated["entry_date"] = entry_date
            if currency is not None:
                updated["currency"] = currency
            if regions is not None:
                updated["regions_json"] = _json_dumps(regions)
            if sectors is not None:
                updated["sectors_json"] = _json_dumps(sectors)
            if themes is not None:
                updated["themes_json"] = _json_dumps(themes)

            connection.execute(
                """
                UPDATE virtual_holdings SET
                    name = ?, quantity = ?, entry_price = ?, entry_date = ?,
                    currency = ?, regions_json = ?, sectors_json = ?, themes_json = ?
                WHERE holding_id = ?
                """,
                (
                    updated["name"],
                    updated["quantity"],
                    updated["entry_price"],
                    updated["entry_date"],
                    updated["currency"],
                    updated["regions_json"],
                    updated["sectors_json"],
                    updated["themes_json"],
                    holding_id,
                ),
            )

        return VirtualHolding(
            holding_id=updated["holding_id"],
            portfolio_id=updated["portfolio_id"],
            symbol=updated["symbol"],
            name=updated["name"],
            asset_type=updated["asset_type"],
            regions=json.loads(updated["regions_json"]),
            sectors=json.loads(updated["sectors_json"]),
            themes=json.loads(updated["themes_json"]),
            quantity=updated["quantity"],
            entry_price=updated["entry_price"],
            entry_date=updated["entry_date"],
            currency=updated["currency"],
        )

    def remove_virtual_holding(self, holding_id: int) -> bool:
        with get_connection() as connection:
            cursor = connection.execute(
                "DELETE FROM virtual_holdings WHERE holding_id = ?",
                (holding_id,),
            )
        return cursor.rowcount > 0

    def get_virtual_holdings(self, portfolio_id: int) -> list[VirtualHolding]:
        with get_connection() as connection:
            rows = connection.execute(
                "SELECT * FROM virtual_holdings WHERE portfolio_id = ? ORDER BY holding_id ASC",
                (portfolio_id,),
            ).fetchall()
        return [self._row_to_virtual_holding(row) for row in rows]

    def _row_to_virtual_holding(self, row: Any) -> VirtualHolding:
        return VirtualHolding(
            holding_id=row["holding_id"],
            portfolio_id=row["portfolio_id"],
            symbol=row["symbol"],
            name=row["name"],
            asset_type=row["asset_type"],
            regions=json.loads(row["regions_json"]),
            sectors=json.loads(row["sectors_json"]),
            themes=json.loads(row["themes_json"]),
            quantity=row["quantity"],
            entry_price=row["entry_price"],
            entry_date=row["entry_date"],
            currency=row["currency"],
        )

    # ------------------------------------------------------------------
    # Assistant: change log, and the state it reads and restores
    # ------------------------------------------------------------------

    def insert_assistant_changes(self, title: str, source: str, changes: list[dict]) -> int:
        now = _utc_now()
        with get_connection() as conn:
            # Lists nobody answered are not history.
            conn.execute(
                "DELETE FROM assistant_changes WHERE status IN ('proposed', 'dismissed') AND updated_at < ?",
                ((datetime.now(UTC) - timedelta(days=1)).replace(microsecond=0).isoformat(),))
            return int(conn.execute(
                """INSERT INTO assistant_changes
                       (created_at, updated_at, source, title, status, changes_json)
                   VALUES (?, ?, ?, ?, 'proposed', ?)""",
                (now, now, source, title, _json_dumps(changes))).lastrowid)

    @staticmethod
    def _assistant_dict(row: Any) -> dict[str, Any]:
        out = dict(row)
        out["changes"] = json.loads(out.pop("changes_json"))
        out.pop("record_json")
        return out

    def get_assistant_changes(self, set_id: int) -> dict[str, Any] | None:
        with get_connection() as conn:
            row = conn.execute("SELECT * FROM assistant_changes WHERE set_id = ?", (set_id,)).fetchone()
        return self._assistant_dict(row) if row else None

    def list_assistant_changes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Changes that took effect (undone ones included), newest first."""
        with get_connection() as conn:
            rows = conn.execute(
                """SELECT * FROM assistant_changes WHERE status IN ('applied', 'undone')
                   ORDER BY updated_at DESC, set_id DESC LIMIT ?""", (limit,)).fetchall()
        return [self._assistant_dict(r) for r in rows]

    def get_assistant_record(self, set_id: int) -> dict[str, Any] | None:
        """What applying the change did to the record of buys and sells; None when nothing."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT record_json FROM assistant_changes WHERE set_id = ?", (set_id,)).fetchone()
        return json.loads(row["record_json"]) if row and row["record_json"] else None

    def set_assistant_status(self, set_id: int, status: str) -> None:
        with get_connection() as conn:
            conn.execute("UPDATE assistant_changes SET status = ?, updated_at = ? WHERE set_id = ?",
                         (status, _utc_now(), set_id))

    def add_assistant_request(self, text: str, most: int) -> bool:
        """False when `most` are waiting already. The same text waits only once."""
        with get_connection() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO assistant_requests (created_at, text)
                   SELECT ?, ? WHERE (SELECT COUNT(*) FROM assistant_requests) < ?""", (_utc_now(), text, most))
            return conn.execute("SELECT 1 FROM assistant_requests WHERE text = ?", (text,)).fetchone() is not None

    def list_assistant_requests(self) -> list[dict[str, Any]]:
        with get_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM assistant_requests ORDER BY request_id").fetchall()]

    def take_assistant_request(self, request_id: int) -> str | None:
        """Its text, once: it no longer waits after this."""
        with get_connection() as conn:
            row = conn.execute("DELETE FROM assistant_requests WHERE request_id = ? RETURNING text",
                               (request_id,)).fetchone()
        return row["text"] if row else None

    def add_reminder(self, text: str, due: str, repeat: str | None, day: int) -> int:
        with get_connection() as conn:
            return int(conn.execute(
                "INSERT INTO assistant_reminders (created_at, text, due, repeat, day) VALUES (?, ?, ?, ?, ?)",
                (_utc_now(), text, due, repeat, day)).lastrowid)

    def list_reminders(self) -> list[dict[str, Any]]:
        with get_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM assistant_reminders ORDER BY due, reminder_id").fetchall()]

    def next_reminder_id(self) -> int:
        """Never one that was used before, so that Undo can bring a removed reminder back under its own."""
        with get_connection() as conn:
            row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'assistant_reminders'").fetchone()
        return (row["seq"] if row else 0) + 1

    def move_reminder(self, reminder_id: int, due: str) -> None:
        with get_connection() as conn:
            conn.execute("UPDATE assistant_reminders SET due = ? WHERE reminder_id = ?", (due, reminder_id))

    def delete_reminder(self, reminder_id: int) -> bool:
        with get_connection() as conn:
            return conn.execute(
                "DELETE FROM assistant_reminders WHERE reminder_id = ?", (reminder_id,)).rowcount > 0

    def get_asset_entry_id(self, symbol: str, profile_id: str = DEFAULT_PROFILE_ID) -> int | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT entry_id FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
                (profile_id, symbol)).fetchone()
        return row["entry_id"] if row else None

    def get_asset_row(self, symbol: str, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any] | None:
        """Everything stored about a followed asset; "holding" is None when it is only watched."""
        entry_id = self.get_asset_entry_id(symbol, profile_id)
        if entry_id is None:
            return None
        with get_connection() as conn:
            row = dict(conn.execute(
                """SELECT asset_id, name, entry_price, price_currency, notes, added_at
                   FROM watchlist_entries WHERE entry_id = ?""", (entry_id,)).fetchone())
        holding = self.get_holding_metadata(entry_id)
        row["holding"] = holding.model_dump(mode="json", exclude={"entry_id"}) if holding else None
        return row

    def write_assistant_state(
        self, profile_id: str, set_id: int, status: str, rows: dict[str, dict | None],
        profile: dict[str, dict | None], changes: list[dict], record: dict | None = None,
        reminders: dict[int, dict | None] | None = None,
    ) -> None:
        """Bring watchlist entries to the given rows (as get_asset_row returns them; None removes the
        entry), reminders to theirs, and the profile to profile["profile"] when that key is there (None
        removes it), and save the change with its status. All of it or nothing. Holdings are not touched: they follow
        from the buys and sells (TransactionService), whose change is kept in `record`."""
        now = _utc_now()
        with get_connection() as conn:
            for symbol, row in rows.items():
                if row is None:
                    conn.execute("DELETE FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
                                 (profile_id, symbol))
                    continue
                if row["holding"] is not None:
                    conn.execute(
                        """UPDATE watchlist_entries SET asset_id = ?, name = ?, notes = ?, added_at = ?
                           WHERE profile_id = ? AND symbol = ?""",
                        (row["asset_id"], row["name"], row["notes"], row["added_at"], profile_id, symbol))
                    continue
                conn.execute(
                    """INSERT INTO watchlist_entries (profile_id, symbol, asset_id, name, entry_price,
                                                      price_currency, notes, added_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(profile_id, symbol) DO UPDATE SET
                           asset_id = excluded.asset_id, name = excluded.name,
                           entry_price = excluded.entry_price,
                           price_currency = excluded.price_currency, notes = excluded.notes""",
                    (profile_id, symbol, row["asset_id"], row["name"], row["entry_price"],
                     row["price_currency"], row["notes"], row["added_at"] or now))
            for reminder_id, row in (reminders or {}).items():
                conn.execute("DELETE FROM assistant_reminders WHERE reminder_id = ?", (reminder_id,))
                if row is not None:
                    conn.execute(
                        """INSERT INTO assistant_reminders (reminder_id, created_at, text, due, repeat, day)
                           VALUES (?, ?, ?, ?, ?, ?)""",
                        (reminder_id, row["created_at"] or now, row["text"], row["due"], row["repeat"], row["day"]))
            if "profile" in profile:
                if profile["profile"] is None:
                    conn.execute("DELETE FROM saved_profiles WHERE profile_id = ?", (profile_id,))
                else:
                    conn.execute(
                        """INSERT INTO saved_profiles (profile_id, profile_json, updated_at)
                           VALUES (?, ?, ?)
                           ON CONFLICT(profile_id) DO UPDATE SET
                               profile_json = excluded.profile_json, updated_at = excluded.updated_at""",
                        (profile_id, _json_dumps(profile["profile"]), now))
            conn.execute(
                """UPDATE assistant_changes SET status = ?, updated_at = ?, changes_json = ?, record_json = ?
                   WHERE set_id = ?""",
                (status, now, _json_dumps(changes), _json_dumps(record) if record else None, set_id))

    # ------------------------------------------------------------------
    # Data portability
    # ------------------------------------------------------------------

    def save_goal(self, goal: SavingsGoal, profile_id: str = DEFAULT_PROFILE_ID) -> None:
        with get_connection() as connection:
            connection.execute(
                "INSERT OR REPLACE INTO savings_goals (profile_id, name, amount, target_date) "
                "VALUES (?, ?, ?, ?)",
                (profile_id, goal.name, goal.amount, goal.target_date.isoformat()),
            )

    def get_goal(self, profile_id: str = DEFAULT_PROFILE_ID) -> SavingsGoal | None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT name, amount, target_date FROM savings_goals WHERE profile_id = ?",
                (profile_id,),
            ).fetchone()
        return SavingsGoal.model_validate(row) if row else None

    def delete_goal(self, profile_id: str = DEFAULT_PROFILE_ID) -> bool:
        with get_connection() as connection:
            return connection.execute(
                "DELETE FROM savings_goals WHERE profile_id = ?", (profile_id,)).rowcount > 0

    def export_data(self, snapshot_limit: int = 20) -> dict[str, object]:
        with get_connection() as connection:
            profiles = [
                dict(row)
                for row in connection.execute(
                    "SELECT profile_id, profile_json, updated_at FROM saved_profiles"
                ).fetchall()
            ]
            watchlist = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT entry_id, profile_id, symbol, asset_id, name,
                           entry_price, price_currency, notes, added_at
                    FROM watchlist_entries
                    """
                ).fetchall()
            ]
            holding_metadata = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM holding_metadata"
                ).fetchall()
            ]
            transactions = connection.execute("SELECT * FROM transactions ORDER BY tx_id").fetchall()
            goals = connection.execute("SELECT * FROM savings_goals").fetchall()
            # Prices of single bonds exist nowhere else: they can't be fetched again.
            typed_prices = connection.execute(
                "SELECT symbol, recorded_at, price, price_currency FROM asset_price_snapshots "
                "WHERE data_source = 'typed' ORDER BY symbol, recorded_at").fetchall()
            alerts = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT dedupe_key, profile_id, created_at,
                           title, severity, message, channels_json
                    FROM alert_events
                    ORDER BY alert_id DESC
                    """
                ).fetchall()
            ]
            snapshots = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT profile_id, created_at,
                           profile_summary_json, recommendations_json
                    FROM recommendation_snapshots
                    ORDER BY snapshot_id DESC
                    LIMIT ?
                    """,
                    (snapshot_limit,),
                ).fetchall()
            ]
            virtual_portfolios = [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM virtual_portfolios WHERE is_active = 1"
                ).fetchall()
            ]
            virtual_holdings = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT vh.* FROM virtual_holdings vh
                    JOIN virtual_portfolios vp ON vp.portfolio_id = vh.portfolio_id
                    WHERE vp.is_active = 1
                    """
                ).fetchall()
            ]

        return {
            "export_version": "2",
            "exported_at": _utc_now(),
            "profiles": profiles,
            "watchlist_entries": watchlist,
            "holding_metadata": holding_metadata,
            "transactions": transactions,
            "savings_goals": goals,
            "typed_prices": typed_prices,
            "alert_events": alerts,
            "recommendation_snapshots": snapshots,
            "virtual_portfolios": virtual_portfolios,
            "virtual_holdings": virtual_holdings,
        }

    def import_data(self, data: dict[str, object]) -> dict[str, int]:
        counts: dict[str, int] = {
            "profiles": 0,
            "watchlist_entries": 0,
            "holding_metadata": 0,
            "transactions": 0,
            "savings_goals": 0,
            "typed_prices": 0,
            "alert_events": 0,
            "recommendation_snapshots": 0,
            "virtual_portfolios": 0,
            "virtual_holdings": 0,
        }

        with get_connection() as connection:
            for row in data.get("profiles", []):
                connection.execute(
                    """
                    INSERT INTO saved_profiles (profile_id, profile_json, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(profile_id) DO UPDATE SET
                        profile_json = excluded.profile_json,
                        updated_at = excluded.updated_at
                    """,
                    (row["profile_id"], row["profile_json"], row["updated_at"]),
                )
                counts["profiles"] += 1

            for row in data.get("savings_goals", []):  # like the profile, the backup's wins
                connection.execute(
                    "INSERT OR REPLACE INTO savings_goals (profile_id, name, amount, target_date) "
                    "VALUES (?, ?, ?, ?)",
                    (row["profile_id"], row["name"], row["amount"], row["target_date"]),
                )
                counts["savings_goals"] += 1

            for row in data.get("typed_prices", []):
                counts["typed_prices"] += connection.execute(
                    "INSERT OR IGNORE INTO asset_price_snapshots "
                    "(symbol, recorded_at, price, price_currency, data_source) VALUES (?, ?, ?, ?, 'typed')",
                    (row["symbol"], row["recorded_at"], row["price"], row["price_currency"])).rowcount

            # An asset with a history here keeps it: merging two histories would count trades twice.
            known = {(r["profile_id"], r["symbol"]) for r in connection.execute(
                "SELECT DISTINCT profile_id, symbol FROM transactions").fetchall()}
            entry_id_map: dict[str, int] = {}
            for row in data.get("watchlist_entries", []):
                has_history = (row["profile_id"], row["symbol"]) in known
                try:
                    cursor = connection.execute(
                        """
                        INSERT INTO watchlist_entries
                            (profile_id, symbol, asset_id, name,
                             entry_price, price_currency, notes, added_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["profile_id"],
                            row["symbol"],
                            row.get("asset_id", ""),
                            row["name"],
                            row.get("entry_price"),
                            row.get("price_currency"),
                            row.get("notes", ""),
                            row["added_at"],
                        ),
                    )
                    counts["watchlist_entries"] += 1
                    # track mapping from exported entry_id to new entry_id
                    if "entry_id" in row and not has_history:
                        entry_id_map[str(row["entry_id"])] = int(cursor.lastrowid)
                except sqlite3.IntegrityError:
                    # Symbol already on the watchlist: attach the imported holding to that entry.
                    existing = connection.execute(
                        "SELECT entry_id FROM watchlist_entries WHERE profile_id = ? AND symbol = ?",
                        (row["profile_id"], row["symbol"]),
                    ).fetchone()
                    if existing and "entry_id" in row and not has_history:
                        entry_id_map[str(row["entry_id"])] = existing["entry_id"]

            for row in data.get("holding_metadata", []):
                old_entry_id = str(row.get("entry_id", ""))
                new_entry_id = entry_id_map.get(old_entry_id)
                if new_entry_id is None:
                    continue
                try:
                    connection.execute(
                        """
                        INSERT INTO holding_metadata
                            (entry_id, quantity, purchase_date, is_external,
                             asset_type, regions_json, sectors_json, themes_json,
                             entry_fx_rate, entry_fx_date, entry_fx_pair)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(entry_id) DO NOTHING
                        """,
                        (
                            new_entry_id,
                            row.get("quantity", 0),
                            row.get("purchase_date"),
                            row.get("is_external", 0),
                            row.get("asset_type", ""),
                            row.get("regions_json", "[]"),
                            row.get("sectors_json", "[]"),
                            row.get("themes_json", "[]"),
                            # Older exports have no entry rate; the backfill fills it.
                            row.get("entry_fx_rate"),
                            row.get("entry_fx_date"),
                            row.get("entry_fx_pair"),
                        ),
                    )
                    counts["holding_metadata"] += 1
                except sqlite3.IntegrityError:
                    pass

            columns = [r["name"] for r in connection.execute(
                "PRAGMA table_info(transactions)").fetchall() if r["name"] != "tx_id"]
            for row in data.get("transactions", []):
                if (row["profile_id"], row["symbol"]) in known:
                    continue
                present = [c for c in columns if c in row]
                cursor = connection.execute(
                    f"INSERT OR IGNORE INTO transactions ({', '.join(present)}) "
                    f"VALUES ({', '.join('?' * len(present))})",
                    [row[c] for c in present],
                )
                counts["transactions"] += cursor.rowcount
            connection.execute(OPENING_BUYS_SQL)

            for row in data.get("alert_events", []):
                try:
                    connection.execute(
                        """
                        INSERT INTO alert_events
                            (dedupe_key, profile_id, created_at,
                             title, severity, message, channels_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["dedupe_key"],
                            row["profile_id"],
                            row["created_at"],
                            row["title"],
                            row["severity"],
                            row["message"],
                            row["channels_json"],
                        ),
                    )
                    counts["alert_events"] += 1
                except sqlite3.IntegrityError:
                    pass  # duplicate dedupe_key — already present

            for row in data.get("recommendation_snapshots", []):
                connection.execute(
                    """
                    INSERT INTO recommendation_snapshots
                        (profile_id, created_at,
                         profile_summary_json, recommendations_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        row["profile_id"],
                        row["created_at"],
                        row["profile_summary_json"],
                        row["recommendations_json"],
                    ),
                )
                counts["recommendation_snapshots"] += 1

            portfolio_id_map: dict[str, int] = {}
            for row in data.get("virtual_portfolios", []):
                try:
                    cursor = connection.execute(
                        """
                        INSERT INTO virtual_portfolios
                            (profile_id, name, description, created_at, is_active, strategy_notes)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(profile_id, name) DO NOTHING
                        """,
                        (
                            row["profile_id"],
                            row["name"],
                            row.get("description", ""),
                            row["created_at"],
                            row.get("is_active", 1),
                            row.get("strategy_notes", ""),
                        ),
                    )
                    counts["virtual_portfolios"] += cursor.rowcount
                    if "portfolio_id" in row:
                        # Not lastrowid: it is stale when the portfolio already existed.
                        saved = connection.execute(
                            "SELECT portfolio_id FROM virtual_portfolios "
                            "WHERE profile_id = ? AND name = ?",
                            (row["profile_id"], row["name"]),
                        ).fetchone()
                        portfolio_id_map[str(row["portfolio_id"])] = saved["portfolio_id"]
                except sqlite3.IntegrityError:
                    pass

            for row in data.get("virtual_holdings", []):
                old_pid = str(row.get("portfolio_id", ""))
                new_pid = portfolio_id_map.get(old_pid)
                if new_pid is None:
                    continue
                try:
                    connection.execute(
                        """
                        INSERT INTO virtual_holdings
                            (portfolio_id, symbol, name, asset_type, regions_json,
                             sectors_json, themes_json, quantity, entry_price, entry_date, currency)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(portfolio_id, symbol) DO NOTHING
                        """,
                        (
                            new_pid,
                            row["symbol"],
                            row["name"],
                            row.get("asset_type", ""),
                            row.get("regions_json", "[]"),
                            row.get("sectors_json", "[]"),
                            row.get("themes_json", "[]"),
                            row["quantity"],
                            row["entry_price"],
                            row.get("entry_date"),
                            row.get("currency", "USD"),
                        ),
                    )
                    counts["virtual_holdings"] += 1
                except sqlite3.IntegrityError:
                    pass

        return counts

    # ------------------------------------------------------------------
    # App settings (UI-configurable, DB overrides env vars)
    # ------------------------------------------------------------------

    def get_setting(self, key: str) -> str | None:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT value FROM app_settings WHERE key = ?",
                (key,),
            ).fetchone()
        return row["value"] if row is not None else None

    def save_settings(self, settings: dict[str, str]) -> None:
        updated_at = _utc_now()
        with get_connection() as connection:
            for key, value in settings.items():
                connection.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value = excluded.value,
                        updated_at = excluded.updated_at
                    """,
                    (key, value, updated_at),
                )

    def get_all_settings(self) -> dict[str, str]:
        with get_connection() as connection:
            rows = connection.execute(
                "SELECT key, value FROM app_settings"
            ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ------------------------------------------------------------------
    # Asset catalog
    # ------------------------------------------------------------------

    def _row_to_asset_candidate(self, row: dict) -> AssetCandidate:
        risk_map = {r.value: r for r in RiskTolerance}
        risk = risk_map.get((row.get("risk_level") or "growth").lower(), RiskTolerance.growth)
        return AssetCandidate(
            asset_id=row["asset_id"],
            symbol=row["symbol"],
            name=row["name"],
            asset_type=row["asset_type"],
            asset_categories=json.loads(row.get("asset_categories_json") or "[]"),
            regions=json.loads(row.get("regions_json") or '["Global"]'),
            sectors=json.loads(row.get("sectors_json") or '["diversified"]'),
            themes=json.loads(row.get("themes_json") or "[]"),
            risk_level=risk,
            notes=row.get("notes") or "",
            isin=row.get("isin") or None,
            ter_pct=row.get("ter_pct"),
            price_currency=row.get("price_currency") or None,
            supported_platforms=json.loads(row.get("supported_platforms_json") or "[]"),
            data_source="catalog",
        )

    def bulk_upsert_catalog(
        self,
        entries: list[tuple["AssetCandidate", str, list[str]]],
    ) -> int:
        """Insert or update catalog rows. Each entry is (candidate, source, index_codes).

        Curated rows always win on conflict, then listings, wikipedia and sec_edgar. A row without an
        ISIN keeps the one stored, which may come from the wide list (services/listings.py).
        Returns the number of rows written."""
        now = _utc_now()
        _source_priority = {"curated": 0, "listing": 1, "wikipedia": 2, "sec_edgar": 3}
        count = 0
        with get_connection() as conn:
            for candidate, source, index_codes in entries:
                existing = conn.execute(
                    "SELECT source FROM asset_catalog WHERE symbol = ?",
                    (candidate.symbol,),
                ).fetchone()
                if existing is not None:
                    existing_priority = _source_priority.get(existing["source"], 99)
                    new_priority = _source_priority.get(source, 99)
                    if new_priority > existing_priority:
                        # Lower-quality source should not overwrite a better one.
                        # Still upsert index memberships.
                        for code in index_codes:
                            conn.execute(
                                """
                                INSERT INTO asset_index_memberships (symbol, index_code)
                                VALUES (?, ?)
                                ON CONFLICT DO NOTHING
                                """,
                                (candidate.symbol, code),
                            )
                        continue

                conn.execute(
                    """
                    INSERT INTO asset_catalog (
                        asset_id, symbol, name, asset_type,
                        asset_categories_json, regions_json, sectors_json, themes_json,
                        risk_level, isin, ter_pct, price_currency,
                        supported_platforms_json, notes, source,
                        data_quality, verified_at, active, tier,
                        last_viewed_at, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol) DO UPDATE SET
                        asset_id = excluded.asset_id,
                        name = excluded.name,
                        asset_type = excluded.asset_type,
                        asset_categories_json = excluded.asset_categories_json,
                        regions_json = excluded.regions_json,
                        sectors_json = excluded.sectors_json,
                        themes_json = excluded.themes_json,
                        risk_level = excluded.risk_level,
                        isin = COALESCE(excluded.isin, asset_catalog.isin),
                        ter_pct = excluded.ter_pct,
                        price_currency = excluded.price_currency,
                        supported_platforms_json = excluded.supported_platforms_json,
                        notes = excluded.notes,
                        source = excluded.source,
                        data_quality = excluded.data_quality,
                        verified_at = excluded.verified_at,
                        active = excluded.active,
                        tier = excluded.tier,
                        updated_at = excluded.updated_at
                    """,
                    (
                        candidate.asset_id,
                        candidate.symbol,
                        candidate.name,
                        candidate.asset_type,
                        _json_dumps(candidate.asset_categories),
                        _json_dumps(candidate.regions),
                        _json_dumps(candidate.sectors),
                        _json_dumps(candidate.themes),
                        candidate.risk_level.value,
                        candidate.isin,
                        candidate.ter_pct,
                        candidate.price_currency,
                        _json_dumps(candidate.supported_platforms),
                        candidate.notes,
                        source,
                        "verified" if source == "curated" else "unverified",
                        now if source == "curated" else None,
                        1 if source == "curated" else 0,
                        "hot" if source == "curated" else None,
                        None,
                        now,
                        now,
                    ),
                )
                for code in index_codes:
                    conn.execute(
                        """
                        INSERT INTO asset_index_memberships (symbol, index_code)
                        VALUES (?, ?)
                        ON CONFLICT DO NOTHING
                        """,
                        (candidate.symbol, code),
                    )
                count += 1
        return count

    def search_catalog(
        self,
        q: str,
        index_code: str | None = None,
        asset_type: str | None = None,
        region: str | None = None,
        sector: str | None = None,
        limit: int = 50,
        verified_only: bool = True,
        exchange: str | None = None,
    ) -> list[dict]:
        """Search the asset catalog: every word of `q` in the symbol, the name or the ISIN.
        `exchange` is a ticker suffix such as "MI", or "US" for listings in the United States.

        Returns dicts with catalog fields + index_memberships list.
        Filters are additive: index_code, asset_type, region, and sector all apply together."""
        conditions: list[str] = []
        params: list[object] = []

        if verified_only:
            conditions.append("c.verified_at IS NOT NULL")
        else:
            # Hide rows that repeatedly failed verification, but keep unverified.
            conditions.append("(c.data_quality IS NULL OR c.data_quality != 'dead')")

        if index_code:
            conditions.append(
                "EXISTS ("
                "SELECT 1 FROM asset_index_memberships m "
                "WHERE m.symbol = c.symbol AND m.index_code = ?"
                ")"
            )
            params.append(index_code)

        if asset_type:
            conditions.append("c.asset_type = ?")
            params.append(asset_type)

        if region:
            # regions_json is a JSON array string; LIKE covers substring membership.
            conditions.append("c.regions_json LIKE ?")
            params.append(f"%{region}%")

        if sector:
            # sectors_json is a JSON array string; same LIKE pattern as regions.
            conditions.append("c.sectors_json LIKE ?")
            params.append(f"%{sector}%")

        if exchange == "US":
            conditions.append("(c.symbol NOT LIKE '%.%' OR c.symbol LIKE '%.US')")
        elif exchange:
            conditions.append("c.symbol LIKE ?")
            params.append(f"%.{exchange}")

        for word in q.lower().split():
            needle = f"%{word}%"
            conditions.append(
                "(LOWER(c.symbol) LIKE ? OR LOWER(c.name) LIKE ? "
                "OR (c.isin IS NOT NULL AND LOWER(c.isin) LIKE ?))"
            )
            params.extend([needle, needle, needle])

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        sql = f"""
            SELECT c.*,
                   GROUP_CONCAT(m.index_code) AS index_memberships_str,
                   ps.price AS latest_price, ps.price_currency AS quoted_in
            FROM asset_catalog c
            LEFT JOIN asset_index_memberships m ON c.symbol = m.symbol
            LEFT JOIN (
                SELECT symbol, price, price_currency
                FROM asset_price_snapshots
                WHERE recorded_at = (
                    SELECT MAX(p2.recorded_at)
                    FROM asset_price_snapshots p2
                    WHERE p2.symbol = asset_price_snapshots.symbol
                )
                GROUP BY symbol
            ) ps ON c.symbol = ps.symbol
            {where}
            GROUP BY c.symbol
            ORDER BY
                CASE WHEN c.active = 1 THEN 0 ELSE 1 END,
                c.symbol ASC
            LIMIT ?
        """
        params.append(limit)

        with get_connection() as conn:
            rows = conn.execute(sql, params).fetchall()

        results = []
        for row in rows:
            raw = row.get("index_memberships_str") or ""
            memberships = [x for x in raw.split(",") if x] if raw else []
            results.append({
                "symbol": row["symbol"],
                "name": row["name"],
                "asset_id": row["asset_id"],
                "asset_type": row["asset_type"],
                "asset_categories": json.loads(row.get("asset_categories_json") or "[]"),
                "regions": json.loads(row.get("regions_json") or "[]"),
                "sectors": json.loads(row.get("sectors_json") or "[]"),
                "risk_level": row["risk_level"],
                "isin": row.get("isin"),
                "ter_pct": row.get("ter_pct"),
                # London prices come in pence (GBp), whatever the list says.
                "price_currency": row.get("quoted_in") or row.get("price_currency"),
                "source": row["source"],
                "data_quality": row["data_quality"],
                "verified_at": row.get("verified_at"),
                "active": bool(row["active"]),
                "tier": row.get("tier"),
                "index_memberships": memberships,
                "latest_price": float(row["latest_price"]) if row["latest_price"] is not None else None,
            })
        return results

    def catalog_tag_spelling(self, dimension: Literal["region", "sector"], label: str) -> str | None:
        """The catalog's spelling of a region/sector tag that equals ``label`` ignoring case and
        surrounding spaces, or None when no non-dead catalog row carries it. Exact element match
        via json_each, so "energy" does not match "clean-energy" (unlike search_catalog's LIKE)."""
        column = {"region": "regions_json", "sector": "sectors_json"}[dimension]
        with get_connection() as conn:
            row = conn.execute(
                f"""
                SELECT TRIM(j.value) AS tag
                FROM asset_catalog c, json_each(c.{column}) j
                WHERE json_valid(c.{column})
                  AND (c.data_quality IS NULL OR c.data_quality != 'dead')
                  AND j.type = 'text'
                  AND LOWER(TRIM(j.value)) = LOWER(TRIM(?))
                LIMIT 1
                """,
                (label,),
            ).fetchone()
        return row["tag"] if row else None

    def list_index_codes_with_counts(self) -> list[dict]:
        """Return [{code, count}] for all index codes, ordered by count desc."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT m.index_code AS code, COUNT(*) AS count
                FROM asset_index_memberships m
                JOIN asset_catalog c ON c.symbol = m.symbol
                WHERE (c.data_quality IS NULL OR c.data_quality != 'dead')
                GROUP BY m.index_code
                ORDER BY count DESC, m.index_code ASC
                """
            ).fetchall()
        return [{"code": row["code"], "count": row["count"]} for row in rows]

    def mark_catalog_verified(self, symbol: str) -> None:
        """Mark a catalog entry as verified after a successful price fetch."""
        now = _utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE asset_catalog
                SET verified_at = ?, data_quality = 'verified', updated_at = ?
                WHERE symbol = ?
                """,
                (now, now, symbol),
            )

    def catalog_without_isin(self) -> list[dict]:
        """[{symbol, name}] of the rows that lack an ISIN."""
        with get_connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT symbol, name FROM asset_catalog WHERE isin IS NULL OR isin = ''").fetchall()]

    def set_catalog_isins(self, isins: dict[str, str]) -> None:
        with get_connection() as conn:
            conn.executemany("UPDATE asset_catalog SET isin = ? WHERE symbol = ?",
                             [(isin, symbol) for symbol, isin in isins.items()])

    def mark_catalog_viewed(self, symbol: str) -> None:
        """Record that a user viewed this symbol; used by recompute_active_universe()."""
        now = _utc_now()
        with get_connection() as conn:
            conn.execute(
                "UPDATE asset_catalog SET last_viewed_at = ?, updated_at = ? WHERE symbol = ?",
                (now, now, symbol),
            )

    def set_catalog_active_tier(self, symbol: str, tier: str | None) -> None:
        """Set active=1 + tier, or active=0 + tier=NULL for a catalog entry."""
        now = _utc_now()
        if tier is not None:
            with get_connection() as conn:
                conn.execute(
                    "UPDATE asset_catalog SET active = 1, tier = ?, updated_at = ? WHERE symbol = ?",
                    (tier, now, symbol),
                )
        else:
            with get_connection() as conn:
                conn.execute(
                    "UPDATE asset_catalog SET active = 0, tier = NULL, updated_at = ? WHERE symbol = ?",
                    (now, symbol),
                )

    def retire_curated(self, keep: set[str]) -> int:
        """Hide built-in entries that are no longer in the lists, such as a wrong ticker that was
        replaced. One that is owned or watched stays as it is. Returns how many were hidden."""
        with get_connection() as conn:
            gone = [(_utc_now(), r["symbol"]) for r in conn.execute(
                "SELECT symbol FROM asset_catalog WHERE source = 'curated'"
                " AND symbol NOT IN (SELECT symbol FROM watchlist_entries)") if r["symbol"] not in keep]
            conn.executemany(
                "UPDATE asset_catalog SET source = 'retired', data_quality = 'dead', verified_at = NULL,"
                " active = 0, tier = NULL, updated_at = ? WHERE symbol = ?", gone)
        return len(gone)

    def load_full_catalog(self) -> list[AssetCandidate]:
        """Return all verified catalog entries as AssetCandidate objects."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM asset_catalog WHERE verified_at IS NOT NULL ORDER BY symbol ASC"
            ).fetchall()
        return [self._row_to_asset_candidate(row) for row in rows]

    def load_active_catalog(self, tier: str | None = None) -> list[AssetCandidate]:
        """Return active catalog entries (active=1), optionally filtered by tier."""
        if tier is not None:
            with get_connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM asset_catalog WHERE active = 1 AND tier = ? ORDER BY symbol ASC",
                    (tier,),
                ).fetchall()
        else:
            with get_connection() as conn:
                rows = conn.execute(
                    "SELECT * FROM asset_catalog WHERE active = 1 ORDER BY symbol ASC"
                ).fetchall()
        return [self._row_to_asset_candidate(row) for row in rows]

    def get_catalog_entry(self, symbol: str) -> dict | None:
        """Return a single catalog row as a dict, or None if not found."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM asset_catalog WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        return dict(row) if row is not None else None

    def catalog_size(self) -> tuple[int, int]:
        """Return (total_verified, total_active) counts from the catalog."""
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE verified_at IS NOT NULL) AS verified,
                    COUNT(*) FILTER (WHERE active = 1) AS active
                FROM asset_catalog
                """
            ).fetchone()
        return int(row["verified"]), int(row["active"])

    def catalog_searchable_count(self) -> int:
        """Return the total number of non-dead catalog rows (what search returns for no filters)."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM asset_catalog WHERE data_quality != 'dead'"
            ).fetchone()
        return int(row["n"])

    def catalog_type_counts(self) -> list[dict]:
        """Return [{asset_type, count}] for non-dead rows, ordered by count desc."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT asset_type, COUNT(*) AS count
                FROM asset_catalog
                WHERE data_quality != 'dead'
                GROUP BY asset_type
                ORDER BY count DESC
                """
            ).fetchall()
        return [{"asset_type": r["asset_type"], "count": r["count"]} for r in rows]

    def catalog_region_counts(self, regions: list[str]) -> list[dict]:
        """Return [{region, count}] for each requested region name (substring match on regions_json)."""
        result = []
        with get_connection() as conn:
            for region in regions:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM asset_catalog WHERE data_quality != 'dead' AND regions_json LIKE ?",
                    (f"%{region}%",),
                ).fetchone()
                result.append({"region": region, "count": int(row["n"])})
        return result

    def upsert_fx_rates(self, rates: dict[str, float]) -> None:
        """Store FX rates keyed by Yahoo pair symbol (e.g. "USDEUR=X")."""
        if not rates:
            return
        fetched_at = _utc_now()
        with get_connection() as conn:
            conn.executemany(
                """INSERT INTO fx_rates (pair, rate, fetched_at) VALUES (?, ?, ?)
                   ON CONFLICT(pair) DO UPDATE SET
                       rate = excluded.rate, fetched_at = excluded.fetched_at""",
                [(pair, rate, fetched_at) for pair, rate in rates.items()],
            )

    def get_fx_rates(self, pairs: list[str]) -> dict[str, tuple[float, str]]:
        """Return {pair: (rate, fetched_at ISO)} for the pairs that are stored."""
        if not pairs:
            return {}
        placeholders = ",".join("?" * len(pairs))
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT pair, rate, fetched_at FROM fx_rates WHERE pair IN ({placeholders})",
                pairs,
            ).fetchall()
        return {row["pair"]: (row["rate"], row["fetched_at"]) for row in rows}

    def get_catalog_asset_types(self, symbols: list[str]) -> dict[str, str]:
        """Return {symbol: asset_type} for symbols present in the catalog."""
        result: dict[str, str] = {}
        with get_connection() as conn:
            for i in range(0, len(symbols), 800):
                batch = symbols[i: i + 800]
                placeholders = ",".join("?" * len(batch))
                rows = conn.execute(
                    f"SELECT symbol, asset_type FROM asset_catalog WHERE symbol IN ({placeholders})",
                    batch,
                ).fetchall()
                result.update({row["symbol"]: row["asset_type"] for row in rows})
        return result

    # --- AI usage ledger ---

    def insert_ai_usage(self, row: AiUsage) -> None:
        with get_connection() as conn:
            self._insert_ai_usage(conn, row)

    @staticmethod
    def _insert_ai_usage(conn: Any, row: AiUsage) -> None:
        conn.execute(
            """
            INSERT INTO ai_usage (recorded_at, tier, job_type, provider, model, input_tokens,
                output_tokens, cache_read_tokens, cache_write_tokens, batch, cost_usd)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (_utc_now(), row.tier, row.job_type, row.provider, row.model, row.input_tokens,
             row.output_tokens, row.cache_read_tokens, row.cache_write_tokens,
             int(row.batch), row.cost_usd),
        )

    # --- AI message batches ---

    def insert_ai_batch(self, batch_id: str, kind: str, tier: int, reservation_id: str,
                        estimate_usd: float, payload: dict[str, Any]) -> None:
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO ai_batches (batch_id, created_at, status, kind, payload_json, tier, "
                "reservation_id, estimate_usd) VALUES (?, ?, 'submitted', ?, ?, ?, ?, ?)",
                (batch_id, _utc_now(), kind, json.dumps(payload), tier, reservation_id,
                 estimate_usd),
            )

    @staticmethod
    def _batch_dict(r: Any) -> dict[str, Any]:
        d = dict(r)
        d["payload"] = json.loads(d.pop("payload_json") or "{}")
        return d

    def get_ai_batch(self, batch_id: str) -> dict[str, Any] | None:
        with get_connection() as conn:
            r = conn.execute("SELECT * FROM ai_batches WHERE batch_id = ?", (batch_id,)).fetchone()
        return self._batch_dict(r) if r else None

    def open_ai_batches(self) -> list[dict[str, Any]]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ai_batches WHERE status = 'submitted' ORDER BY created_at").fetchall()
        return [self._batch_dict(r) for r in rows]

    def close_ai_batch(self, batch_id: str, status: str, usages: list[AiUsage]) -> bool:
        """Mark an open batch ended/expired and record its usage, in one transaction, so a crash
        never leaves usage recorded for a batch that still looks open (it would be re-collected
        and charged twice). False, with nothing written, when the batch was not open."""
        with get_connection() as conn:
            cur = conn.execute(
                "UPDATE ai_batches SET status = ?, cost_usd = ?, completed_at = ? "
                "WHERE batch_id = ? AND status = 'submitted'",
                (status, sum(u.cost_usd for u in usages), _utc_now(), batch_id),
            )
            if cur.rowcount == 0:
                return False
            for usage in usages:
                self._insert_ai_usage(conn, usage)
            return True

    # --- AI decision log (append-only: the only update is settle_ai_decision, once per row) ---

    def insert_ai_decision(self, row: dict[str, Any]) -> int:
        """Append one decision. `benchmark` is required; created_at defaults to now."""
        data_gaps = json.dumps(row.get("data_gaps") or [])
        with get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO ai_decisions (created_at, symbol, source, rating, conviction,
                    horizon_days, thesis, price_at_decision, price_currency, benchmark,
                    benchmark_price, model, prompt_version, cache_key, data_gaps_json, cost_usd)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (row.get("created_at") or _utc_now(), row["symbol"], row["source"],
                 row.get("rating"), row.get("conviction"), row.get("horizon_days"),
                 row.get("thesis", ""), row.get("price_at_decision"), row.get("price_currency"),
                 row["benchmark"], row.get("benchmark_price"), row.get("model"),
                 row.get("prompt_version"), row.get("cache_key"), data_gaps,
                 row.get("cost_usd", 0.0)),
            )
            return int(cur.lastrowid)

    def latest_decision_by_cache_key(self, cache_key: str) -> dict[str, Any] | None:
        with get_connection() as conn:
            r = conn.execute(
                "SELECT * FROM ai_decisions WHERE cache_key = ? "
                "ORDER BY created_at DESC, decision_id DESC LIMIT 1",
                (cache_key,),
            ).fetchone()
        return self._decision_dict(r) if r else None

    def latest_decisions(
        self, symbols: list[str], source: str | None = None
    ) -> dict[str, dict[str, Any]]:
        """Newest decision per symbol (optionally for one source), keyed by symbol as stored."""
        if not symbols:
            return {}
        out: dict[str, dict[str, Any]] = {}
        with get_connection() as conn:
            # Chunked to stay under SQLite's bound-variable limit.
            for i in range(0, len(symbols), 500):
                chunk = symbols[i:i + 500]
                sql = (f"SELECT * FROM ai_decisions WHERE symbol IN ({','.join('?' * len(chunk))})"
                       + (" AND source = ?" if source else "")
                       + " ORDER BY created_at ASC, decision_id ASC")
                params = chunk + ([source] if source else [])
                for r in conn.execute(sql, params).fetchall():
                    out[r["symbol"]] = self._decision_dict(r)  # later rows overwrite earlier
        return out

    def list_ai_decision_outcomes(self, unsettled_only: bool = False) -> list[dict[str, Any]]:
        """Every decision's scoring fields (no thesis text), oldest first."""
        sql = ("SELECT decision_id, created_at, symbol, source, rating, conviction, horizon_days, "
               "benchmark, settled_at, excess_return, settlement_note FROM ai_decisions"
               + (" WHERE settled_at IS NULL" if unsettled_only else "")
               + " ORDER BY created_at, decision_id")
        with get_connection() as conn:
            return conn.execute(sql).fetchall()

    def settle_ai_decision(
        self, decision_id: int, excess_return: float | None, note: str | None = None
    ) -> bool:
        """Close one decision. False when it was already settled: a row is never settled twice."""
        with get_connection() as conn:
            cur = conn.execute(
                "UPDATE ai_decisions SET settled_at = ?, excess_return = ?, settlement_note = ? "
                "WHERE decision_id = ? AND settled_at IS NULL",
                (_utc_now(), excess_return, note, decision_id),
            )
            return cur.rowcount == 1

    @staticmethod
    def _decision_dict(r: Any) -> dict[str, Any]:
        d = dict(r)
        d["data_gaps"] = json.loads(d.pop("data_gaps_json") or "[]")
        return d

    def sum_ai_cost(self, since_iso: str, tier: int | None = None) -> float:
        """Total cost recorded at or after since_iso (UTC ISO), optionally for one tier."""
        sql = "SELECT COALESCE(SUM(cost_usd), 0) AS total FROM ai_usage WHERE recorded_at >= ?"
        params: list[Any] = [since_iso]
        if tier is not None:
            sql += " AND tier = ?"
            params.append(tier)
        with get_connection() as conn:
            return float(conn.execute(sql, params).fetchone()["total"])

    def ai_cost_by_job_type(self, since_iso: str) -> dict[str, float]:
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT job_type, SUM(cost_usd) AS total FROM ai_usage "
                "WHERE recorded_at >= ? GROUP BY job_type",
                (since_iso,),
            ).fetchall()
        return {r["job_type"]: float(r["total"]) for r in rows}

    # --- Cap changes (append-only: no update/delete methods by design) ---

    def insert_cap_change(
        self,
        cap_key: str,
        old_value: float,
        new_value: float,
        status: str,
        source: str,
        reason: str,
        ref_change_id: int | None = None,
    ) -> int:
        with get_connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO cap_changes (created_at, cap_key, old_value, new_value, status,
                    source, reason, ref_change_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (_utc_now(), cap_key, old_value, new_value, status, source, reason, ref_change_id),
            )
            return int(cur.lastrowid)

    # --- Portfolio assessments ---

    def insert_portfolio_assessment(
        self, created_at: str, status: str, result_json: str, model: str | None, cost_usd: float,
    ) -> int:
        with get_connection() as conn:
            cur = conn.execute(
                "INSERT INTO portfolio_assessments (created_at, status, result_json, model, cost_usd) "
                "VALUES (?, ?, ?, ?, ?)",
                (created_at, status, result_json, model, cost_usd),
            )
            return int(cur.lastrowid)

    def latest_portfolio_assessment(self) -> dict[str, Any] | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT * FROM portfolio_assessments ORDER BY assessment_id DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row else None

    # --- Deep dives ---

    def insert_deep_dive(self, created_at: str, symbol: str, status: str, result_json: str,
                         cost_usd: float) -> int:
        with get_connection() as conn:
            cur = conn.execute(
                "INSERT INTO ai_deep_dives (created_at, symbol, status, result_json, cost_usd) "
                "VALUES (?, ?, ?, ?, ?)",
                (created_at, symbol, status, result_json, cost_usd),
            )
            return int(cur.lastrowid)

    def latest_deep_dive(self, symbol: str, status: str | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM ai_deep_dives WHERE symbol = ?" + (" AND status = ?" if status else "")
        with get_connection() as conn:
            row = conn.execute(sql + " ORDER BY deep_dive_id DESC LIMIT 1",
                               (symbol, status) if status else (symbol,)).fetchone()
        return dict(row) if row else None

    def list_decision_ratings(self, symbol: str, source: str) -> list[dict[str, Any]]:
        """(created_at, rating) of every decision for one symbol and source, newest first."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT created_at, rating FROM ai_decisions WHERE symbol = ? AND source = ? "
                "ORDER BY created_at DESC, decision_id DESC", (symbol, source)).fetchall()
        return [dict(r) for r in rows]

    def list_cap_changes(self, cap_key: str | None = None) -> list[dict[str, Any]]:
        """All rows oldest first, optionally for one key."""
        sql = "SELECT * FROM cap_changes"
        params: list[Any] = []
        if cap_key is not None:
            sql += " WHERE cap_key = ?"
            params.append(cap_key)
        with get_connection() as conn:
            return [dict(r) for r in conn.execute(sql + " ORDER BY change_id ASC", params)]

    def latest_effective_caps(self) -> dict[str, float]:
        """Newest applied/approved new_value per cap key (unclamped)."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT cap_key, new_value FROM cap_changes "
                "WHERE status IN ('applied', 'approved') ORDER BY change_id ASC"
            ).fetchall()
        return {r["cap_key"]: float(r["new_value"]) for r in rows}  # later rows overwrite

    def open_pending_cap_changes(self) -> dict[str, dict[str, Any]]:
        """Pending rows that no later row references (still awaiting a decision), by key."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM cap_changes p
                WHERE p.status = 'pending'
                  AND NOT EXISTS (SELECT 1 FROM cap_changes d WHERE d.ref_change_id = p.change_id)
                ORDER BY p.change_id ASC
                """
            ).fetchall()
        return {r["cap_key"]: dict(r) for r in rows}

    # --- Fundamentals snapshots ---

    def upsert_fundamentals(self, snapshot: FundamentalsSnapshot) -> bool:
        """Store the snapshot; True when the row is new or its content_hash changed."""
        with get_connection() as conn:
            row = conn.execute(
                "SELECT content_hash FROM fundamentals_snapshots WHERE symbol = ?",
                (snapshot.symbol,),
            ).fetchone()
            conn.execute(
                """
                INSERT INTO fundamentals_snapshots (symbol, snapshot_json, content_hash, fetched_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    snapshot_json = excluded.snapshot_json,
                    content_hash = excluded.content_hash,
                    fetched_at = excluded.fetched_at
                """,
                (snapshot.symbol, snapshot.model_dump_json(), snapshot.content_hash, snapshot.fetched_at),
            )
        return row is None or row["content_hash"] != snapshot.content_hash

    def save_etf_holdings(self, holdings: EtfHoldings) -> None:
        lines = json.dumps([line.model_dump(exclude_none=True) for line in holdings.lines])
        with get_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO etf_holdings (isin, issuer, as_of, fetched_at, error, "
                "lines_json) VALUES (?, ?, ?, ?, NULL, ?)",
                (holdings.isin, holdings.issuer, holdings.as_of, holdings.fetched_at, lines),
            )

    def save_etf_holdings_error(self, isin: str, issuer: str, error: str) -> None:
        """Record a failed refresh; a list stored earlier stays."""
        with get_connection() as conn:
            conn.execute(
                "INSERT INTO etf_holdings (isin, issuer, error) VALUES (?, ?, ?) "
                "ON CONFLICT(isin) DO UPDATE SET error = excluded.error",
                (isin, issuer, error),
            )

    def get_etf_holdings(self, isins: list[str]) -> dict[str, EtfHoldings]:
        """Stored lists by ISIN. For a portfolio's funds: one SQL variable per ISIN."""
        if not isins:
            return {}
        with get_connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM etf_holdings WHERE isin IN ({','.join('?' * len(isins))})", isins
            ).fetchall()
        return {r["isin"]: EtfHoldings(
            isin=r["isin"], issuer=r["issuer"], as_of=r["as_of"], fetched_at=r["fetched_at"],
            error=r["error"], lines=json.loads(r["lines_json"])) for r in rows}

    def save_company_statements(self, statements: list[CompanyStatements]) -> None:
        with get_connection() as conn:
            conn.executemany("INSERT OR REPLACE INTO company_statements (symbol, statements_json) VALUES (?, ?)",
                             [(s.symbol, s.model_dump_json(exclude_none=True)) for s in statements])

    def get_company_statements(self, symbol: str) -> CompanyStatements | None:
        with get_connection() as conn:
            row = conn.execute(
                "SELECT statements_json FROM company_statements WHERE symbol = ?", (symbol,)).fetchone()
        return CompanyStatements.model_validate_json(row["statements_json"]) if row else None

    def has_fundamentals(self) -> bool:
        with get_connection() as conn:
            return conn.execute("SELECT 1 FROM fundamentals_snapshots LIMIT 1").fetchone() is not None

    def get_fundamentals(self, symbols: list[str]) -> dict[str, FundamentalsSnapshot]:
        result: dict[str, FundamentalsSnapshot] = {}
        with get_connection() as conn:
            for i in range(0, len(symbols), 800):
                batch = symbols[i: i + 800]
                placeholders = ",".join("?" * len(batch))
                rows = conn.execute(
                    f"SELECT snapshot_json FROM fundamentals_snapshots WHERE symbol IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    snap = FundamentalsSnapshot.model_validate_json(row["snapshot_json"])
                    result[snap.symbol] = snap
        return result

    def get_fundamentals_by_sector(self, sector: str) -> list[FundamentalsSnapshot]:
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT snapshot_json FROM fundamentals_snapshots
                WHERE json_extract(snapshot_json, '$.sector') = ?
                ORDER BY symbol
                """,
                (sector,),
            ).fetchall()
        return [FundamentalsSnapshot.model_validate_json(row["snapshot_json"]) for row in rows]

    def get_stale_fundamentals_symbols(self, symbols: list[str], max_age_days: int) -> list[str]:
        """Symbols with no stored snapshot or one older than max_age_days (input order kept)."""
        stored: dict[str, str] = {}
        with get_connection() as conn:
            for i in range(0, len(symbols), 800):
                batch = symbols[i: i + 800]
                placeholders = ",".join("?" * len(batch))
                rows = conn.execute(
                    f"SELECT symbol, fetched_at FROM fundamentals_snapshots WHERE symbol IN ({placeholders})",
                    batch,
                ).fetchall()
                stored.update({row["symbol"]: row["fetched_at"] for row in rows})
        cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
        stale: list[str] = []
        for symbol in symbols:
            fetched = stored.get(symbol)
            if fetched is None:
                stale.append(symbol)
                continue
            try:
                when = datetime.fromisoformat(fetched.replace("Z", "+00:00"))
            except ValueError:
                stale.append(symbol)
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            if when < cutoff:
                stale.append(symbol)
        return stale

    def get_symbol_tiers(self, symbols: list[str]) -> dict[str, str | None]:
        """Return {symbol: tier} for the given symbols.

        Symbols absent from the catalog map to None (treated as non-live by the
        tiered screening path — they will not be live-fetched this cycle)."""
        if not symbols:
            return {}
        chunk = 800
        result: dict[str, str | None] = {sym: None for sym in symbols}
        with get_connection() as conn:
            for i in range(0, len(symbols), chunk):
                batch = symbols[i: i + chunk]
                placeholders = ",".join("?" * len(batch))
                rows = conn.execute(
                    f"SELECT symbol, tier FROM asset_catalog WHERE symbol IN ({placeholders})",
                    batch,
                ).fetchall()
                for row in rows:
                    result[row["symbol"]] = row["tier"]
        return result

    def get_latest_price_snapshots_as_dicts(
        self, symbols: list[str]
    ) -> dict[str, dict]:
        """Return {symbol: {price, price_currency, change_percent}} using the most
        recent stored snapshot per symbol. Missing symbols are omitted."""
        if not symbols:
            return {}
        chunk = 800
        result: dict[str, dict] = {}
        with get_connection() as conn:
            for i in range(0, len(symbols), chunk):
                batch = symbols[i: i + chunk]
                placeholders = ",".join("?" * len(batch))
                rows = conn.execute(
                    f"""
                    SELECT s.symbol, s.price, s.price_currency, s.change_percent, s.recorded_at
                    FROM asset_price_snapshots s
                    INNER JOIN (
                        SELECT symbol, MAX(recorded_at) AS max_date
                        FROM asset_price_snapshots
                        WHERE symbol IN ({placeholders})
                        GROUP BY symbol
                    ) latest ON s.symbol = latest.symbol
                              AND s.recorded_at = latest.max_date
                    WHERE s.symbol IN ({placeholders})
                    """,
                    (*batch, *batch),
                ).fetchall()
                for row in rows:
                    result[row["symbol"]] = {
                        "price": float(row["price"]),
                        "price_currency": row["price_currency"] or "USD",
                        "change_percent": row["change_percent"],
                        "recorded_at": row["recorded_at"],
                    }
        return result

    def bulk_set_catalog_tier(self, assignments: dict[str, str | None]) -> None:
        """Update tier (and active flag) for a batch of symbols.

        Passing tier=None sets active=0 and tier=NULL (deactivates the symbol).
        Passing a tier string sets active=1 and the given tier."""
        if not assignments:
            return
        now = _utc_now()
        with get_connection() as conn:
            for symbol, tier in assignments.items():
                if tier is not None:
                    conn.execute(
                        """
                        UPDATE asset_catalog
                        SET active = 1, tier = ?, updated_at = ?
                        WHERE symbol = ?
                        """,
                        (tier, now, symbol),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE asset_catalog
                        SET active = 0, tier = NULL, updated_at = ?
                        WHERE symbol = ?
                        """,
                        (now, symbol),
                    )

    def share_index_memberships(self, symbol: str, others: set[str]) -> None:
        """Put a listing in the indices of the other listings of the same product."""
        with get_connection() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO asset_index_memberships (symbol, index_code)"
                " SELECT ?, index_code FROM asset_index_memberships WHERE symbol = ?", [(symbol, o) for o in others])

    def reset_catalog_all_tiers(self) -> None:
        """Set active=0 and tier=NULL for every row in asset_catalog."""
        now = _utc_now()
        with get_connection() as conn:
            conn.execute(
                "UPDATE asset_catalog SET active = 0, tier = NULL, updated_at = ?",
                (now,),
            )

    def get_curated_symbols(self) -> list[str]:
        """Return all symbols with source='curated'."""
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT symbol FROM asset_catalog WHERE source = 'curated'"
            ).fetchall()
        return [row["symbol"] for row in rows]

    def get_verified_index_members(self, limit: int = 1000) -> list[str]:
        """Return verified symbols that belong to at least one major index, ordered by index count."""
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT c.symbol, COUNT(m.index_code) AS idx_count
                FROM asset_catalog c
                JOIN asset_index_memberships m ON m.symbol = c.symbol
                WHERE c.verified_at IS NOT NULL
                  AND (c.data_quality IS NULL OR c.data_quality != 'dead')
                GROUP BY c.symbol
                ORDER BY idx_count DESC, c.symbol
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [row["symbol"] for row in rows]

    def get_recently_viewed_symbols(self, days: int = 30) -> list[str]:
        """Return symbols with last_viewed_at within the last N days."""
        cutoff = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with get_connection() as conn:
            rows = conn.execute(
                "SELECT symbol FROM asset_catalog WHERE last_viewed_at >= ?",
                (cutoff,),
            ).fetchall()
        return [row["symbol"] for row in rows]

    def get_symbols_to_verify(
        self, limit: int = 200, cooldown_days: int = 30
    ) -> list[str]:
        """Return unverified symbols not attempted within the cooldown window.

        Symbols with verification_failures >= 3 are excluded (already marked dead).
        NULLs in last_verification_attempt sort first so fresh rows are processed
        before re-checking failed ones."""
        cutoff = (datetime.now(UTC) - timedelta(days=cooldown_days)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        with get_connection() as conn:
            rows = conn.execute(
                """
                SELECT symbol FROM asset_catalog
                WHERE data_quality = 'unverified'
                  AND verification_failures < 3
                  AND (last_verification_attempt IS NULL
                       OR last_verification_attempt < ?)
                ORDER BY last_verification_attempt ASC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()
        return [row["symbol"] for row in rows]

    def mark_verification_attempt_failed(
        self, symbol: str, dead_threshold: int = 3
    ) -> bool:
        """Increment failure counter and set last_verification_attempt to now.

        Returns True and sets data_quality='dead' when failures reach
        dead_threshold — the symbol is then permanently excluded from search."""
        now = _utc_now()
        with get_connection() as conn:
            conn.execute(
                """
                UPDATE asset_catalog
                SET verification_failures = verification_failures + 1,
                    last_verification_attempt = ?,
                    updated_at = ?
                WHERE symbol = ?
                """,
                (now, now, symbol),
            )
            row = conn.execute(
                "SELECT verification_failures FROM asset_catalog WHERE symbol = ?",
                (symbol,),
            ).fetchone()

        if row and int(row["verification_failures"]) >= dead_threshold:
            with get_connection() as conn:
                conn.execute(
                    "UPDATE asset_catalog SET data_quality = 'dead', updated_at = ? WHERE symbol = ?",
                    (now, symbol),
                )
            return True
        return False
