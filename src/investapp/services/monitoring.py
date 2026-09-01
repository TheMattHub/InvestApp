from investapp.models import (
    AlertPreview,
    DiscoverySummary,
    Recommendation,
    TradingStyle,
    UserProfile,
)
from investapp.storage import AppRepository


class MonitoringService:
    def __init__(self, repository: AppRepository | None = None) -> None:
        self.repository = repository or AppRepository()

    def build_alert_preview(
        self,
        profile: UserProfile,
        recommendations: list[Recommendation],
        discovery_summary: DiscoverySummary | None = None,
    ) -> list[AlertPreview]:
        instant_channels = self._instant_channels(profile)
        alerts: list[AlertPreview] = []

        if recommendations and instant_channels:
            top_pick = recommendations[0]
            if top_pick is not None:
                move_text = ""
                if top_pick.candidate.price_change_percent is not None:
                    move_text = (
                        f" Daily move: {top_pick.candidate.price_change_percent:+.2f}%."
                    )
                alerts.append(
                    AlertPreview(
                        title="High-fit candidate detected",
                        severity="high",
                        message=(
                            f"{top_pick.candidate.name} ({top_pick.candidate.symbol}) "
                            f"scored {top_pick.match_score}/100 "
                            f"as a {top_pick.portfolio_role.lower()}.{move_text}"
                        ),
                        channels=instant_channels,
                    )
                )

        mover_threshold = (
            1.5 if profile.trading_style == TradingStyle.active_trader else 5.0
        )
        if discovery_summary is not None and discovery_summary.top_movers and instant_channels:
            mover = discovery_summary.top_movers[0]
            if abs(mover.move_percent) >= mover_threshold:
                alerts.append(
                    AlertPreview(
                        title="Watchlist mover detected",
                        severity="medium" if mover.direction == "up" else "high",
                        message=(
                            f"{mover.name} moved {mover.move_percent:.2f}% and is one of the "
                            "largest tracked daily moves in the screened universe."
                        ),
                        channels=instant_channels,
                    )
                )

        if (
            discovery_summary is not None
            and discovery_summary.provider_status.fallback_used
            and profile.notification_preferences.daily_digest_enabled
        ):
            alerts.append(
                AlertPreview(
                    title="Provider fallback in use",
                    severity="info",
                    message=(
                        "The monitoring cycle used a fallback provider mode, so recommendation "
                        "breadth may be narrower than expected."
                    ),
                    channels=["email"],
                )
            )

        drawdown_alerts = self._build_drawdown_alerts(profile, recommendations, instant_channels)
        alerts.extend(drawdown_alerts)

        return [alert for alert in alerts if alert.channels]

    def build_score_change_alerts(
        self,
        profile: UserProfile,
        current_recommendations: list[Recommendation],
        previous_recommendations: list[Recommendation],
        threshold: int | None = None,
    ) -> list[AlertPreview]:
        instant_channels = self._instant_channels(profile)
        if not instant_channels:
            return []

        if threshold is None:
            threshold = 5 if profile.trading_style == TradingStyle.active_trader else 15

        previous_scores = {
            r.candidate.symbol: r.match_score for r in previous_recommendations
        }
        alerts: list[AlertPreview] = []

        for rec in current_recommendations:
            symbol = rec.candidate.symbol
            prev_score = previous_scores.get(symbol)
            if prev_score is None:
                continue
            delta = rec.match_score - prev_score
            if abs(delta) < threshold:
                continue
            direction = "up" if delta > 0 else "down"
            severity = "high" if abs(delta) >= 15 else "medium"
            alerts.append(
                AlertPreview(
                    title="Score change detected",
                    severity=severity,
                    message=(
                        f"{rec.candidate.name} ({symbol}) score moved {direction} by "
                        f"{abs(delta)} pts to {rec.match_score}/100."
                    ),
                    channels=instant_channels,
                )
            )

        return alerts

    def _build_drawdown_alerts(
        self,
        profile: UserProfile,
        recommendations: list[Recommendation],
        instant_channels: list[str],
    ) -> list[AlertPreview]:
        if not instant_channels:
            return []

        comfort = profile.suitability_profile.max_drawdown_comfort
        # Active traders want early warnings; long-term investors only care about severe drawdowns.
        threshold_pct = (
            max(5, comfort // 2) if profile.trading_style == TradingStyle.active_trader else comfort
        )
        alerts: list[AlertPreview] = []

        for rec in recommendations:
            candidate = rec.candidate
            if candidate.latest_price is None:
                continue

            high = self.repository.get_high_watermark_price(candidate.symbol, days=30)
            if high is None or high <= 0:
                continue

            drawdown_pct = ((candidate.latest_price - high) / high) * 100
            if drawdown_pct <= -threshold_pct:
                alerts.append(
                    AlertPreview(
                        title="Drawdown threshold exceeded",
                        severity="high",
                        message=(
                            f"{candidate.name} ({candidate.symbol}) is down "
                            f"{abs(drawdown_pct):.1f}% from its 30-day high of "
                            f"{high:.2f} {candidate.price_currency or ''}. "
                            f"This exceeds your {threshold_pct}% drawdown comfort."
                        ),
                        channels=instant_channels,
                    )
                )

        return alerts

    def _instant_channels(self, profile: UserProfile) -> list[str]:
        prefs = profile.notification_preferences
        if not prefs.instant_alerts_enabled:
            return []

        channels: list[str] = []
        if prefs.email_enabled:
            channels.append("email")
        if prefs.telegram_enabled:
            channels.append("telegram")
        return channels
