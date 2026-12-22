import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage

import httpx

from investapp.models import (
    DigestDeliveryResult,
    MonitoringBoard,
    MonitoringSpotlight,
    MonitoringSpotlightResponse,
    NewsItem,
    NotificationChannel,
    NotificationDeliveryRecord,
    NotificationDigest,
    NotificationDigestItem,
    NotificationSetupItem,
    NotificationSetupResponse,
    RecommendationSnapshot,
    SpotlightDeliveryResult,
    StoredAlert,
    TestNotificationResult,
    UserProfile,
)
from investapp.services.app_settings import AppSettingsService
from investapp.storage import DEFAULT_PROFILE_ID, AppRepository


def _tg_escape(text: str) -> str:
    """Escape special HTML characters for Telegram HTML parse mode."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class NotificationService:
    def __init__(self, repository: AppRepository | None = None) -> None:
        self.repository = repository or AppRepository()

    def _resolve_telegram_chat_id(self, profile: "UserProfile") -> str:
        return (
            profile.notification_preferences.telegram_chat_id
            or AppSettingsService(self.repository).get("telegram_chat_id")
            or ""
        )

    def build_daily_digest(
        self,
        profile: UserProfile,
        snapshot: RecommendationSnapshot | None,
        alerts: list[StoredAlert],
        previous_snapshot: RecommendationSnapshot | None = None,
        monitoring_board: MonitoringBoard | None = None,
        profile_id: str = DEFAULT_PROFILE_ID,
        news_items: list[NewsItem] | None = None,
    ) -> NotificationDigest:
        generated_at = datetime.now(UTC).replace(microsecond=0).isoformat()
        recommendations = snapshot.recommendations if snapshot is not None else []
        highlights: list[NotificationDigestItem] = []
        previous_scores = self._score_map(previous_snapshot)
        ranked_entries = monitoring_board.overall if monitoring_board is not None else []

        if ranked_entries:
            for entry in ranked_entries[:3]:
                recommendation = entry.recommendation
                detail = (
                    f"Overall rank #{entry.overall_rank}: {recommendation.candidate.name} "
                    f"scored {recommendation.match_score}/100 as a "
                    f"{recommendation.portfolio_role.lower()}."
                )
                previous_score = previous_scores.get(recommendation.candidate.symbol)
                if previous_score is not None:
                    delta = recommendation.match_score - previous_score
                    if delta:
                        direction = "up" if delta > 0 else "down"
                        detail += f" Score moved {direction} by {abs(delta)} point(s)."
                if recommendation.candidate.latest_price is not None:
                    detail += (
                        f" Price: {recommendation.candidate.latest_price:.2f} "
                        f"{recommendation.candidate.price_currency or ''}."
                    )
                if recommendation.platform_availability is not None:
                    detail += f" {recommendation.platform_availability.label}."
                highlights.append(
                    NotificationDigestItem(
                        label="Overall monitoring rank",
                        detail=detail.strip(),
                    )
                )

            for category in monitoring_board.categories[:4]:
                if not category.entries:
                    continue
                entry = category.entries[0]
                recommendation = entry.recommendation
                detail = (
                    f"{recommendation.candidate.name} leads {category.category_label} at "
                    f"#{entry.category_rank} in category and #{entry.overall_rank} overall."
                )
                if recommendation.candidate.price_change_percent is not None:
                    detail += (
                        f" Daily move: {recommendation.candidate.price_change_percent:.2f}%."
                    )
                if recommendation.platform_availability is not None:
                    detail += f" {recommendation.platform_availability.label}."
                highlights.append(
                    NotificationDigestItem(
                        label=f"Category leader: {category.category_label}",
                        detail=detail,
                    )
                )
        else:
            for recommendation in recommendations[:3]:
                detail = (
                    f"{recommendation.candidate.name} scored {recommendation.match_score}/100 "
                    f"as a {recommendation.portfolio_role.lower()}."
                )
                previous_score = previous_scores.get(recommendation.candidate.symbol)
                if previous_score is not None:
                    delta = recommendation.match_score - previous_score
                    if delta:
                        direction = "up" if delta > 0 else "down"
                        detail += f" Score moved {direction} by {abs(delta)} point(s)."
                if recommendation.candidate.latest_price is not None:
                    detail += (
                        f" Price: {recommendation.candidate.latest_price:.2f} "
                        f"{recommendation.candidate.price_currency or ''}."
                    )
                if recommendation.platform_availability is not None:
                    detail += f" {recommendation.platform_availability.label}."
                highlights.append(
                    NotificationDigestItem(
                        label="Recommendation",
                        detail=detail.strip(),
                    )
                )

        for alert in alerts[:3]:
            highlights.append(
                NotificationDigestItem(
                    label=f"Alert: {alert.severity}",
                    detail=alert.message,
                )
            )

        if not highlights:
            highlights.append(
                NotificationDigestItem(
                    label="Quiet day",
                    detail="No major recommendation or alert changes were recorded yet.",
                )
            )

        subject = f"InvestApp daily summary for {profile.display_name}"
        n_cats = len(monitoring_board.categories) if monitoring_board is not None else 0
        n_alerts = len(alerts)
        alert_part = f", {n_alerts} alert{'s' if n_alerts != 1 else ''}" if n_alerts else ""
        summary = (
            f"{len(recommendations)} recommendations across {n_cats} categories{alert_part}."
        )

        # News headlines: active traders see positive + negative; long-term investors see negative only.
        market_headlines: list[str] = []
        if news_items:
            from investapp.models import TradingStyle as _TS
            is_trader = profile.trading_style == _TS.active_trader
            impactful = [
                i for i in news_items
                if i.sentiment == "negative" or (is_trader and i.sentiment == "positive")
            ]
            impactful.sort(key=lambda i: (i.sentiment != "negative", i.published_at))
            limit = 3 if is_trader else 2
            for item in impactful[:limit]:
                icon = "📉" if item.sentiment == "negative" else "📈"
                market_headlines.append(f"{icon} {item.title}")

        return NotificationDigest(
            profile_id=profile_id,
            generated_at=generated_at,
            subject=subject,
            summary=summary,
            highlights=highlights,
            monitoring_board=monitoring_board,
            recommendation_count=len(recommendations),
            alert_count=len(alerts),
            market_headlines=market_headlines,
        )

    def build_setup_status(self, profile: UserProfile) -> NotificationSetupResponse:
        app_settings = AppSettingsService(self.repository)
        prefs = profile.notification_preferences
        items: list[NotificationSetupItem] = []

        if prefs.email_enabled:
            if not prefs.email_address:
                items.append(
                    NotificationSetupItem(
                        channel="email",
                        status="needs_input",
                        title="Email delivery needs a recipient address",
                        detail="Add the email address you want to receive daily summaries and alerts on.",
                    )
                )
            elif not app_settings.get("smtp_host"):
                items.append(
                    NotificationSetupItem(
                        channel="email",
                        status="needs_provider",
                        title="Email is enabled but SMTP is not configured",
                        detail=(
                            "For Gmail, use smtp.gmail.com on port 587 with an app password. "
                            "You can also use any SMTP provider you control."
                        ),
                    )
                )
            else:
                items.append(
                    NotificationSetupItem(
                        channel="email",
                        status="ready",
                        title="Email delivery is ready for testing",
                        detail=f"Digest emails will target {prefs.email_address}.",
                    )
                )
        else:
            items.append(
                NotificationSetupItem(
                    channel="email",
                    status="disabled",
                    title="Email notifications are currently disabled",
                    detail="Enable them in the profile form when you want to start receiving summaries.",
                )
            )

        if prefs.telegram_enabled:
            if not prefs.telegram_chat_id:
                items.append(
                    NotificationSetupItem(
                        channel="telegram",
                        status="needs_input",
                        title="Telegram needs a chat id",
                        detail=(
                            "A Telegram display name or phone number is not enough for bot delivery. "
                            "You will need the numeric chat id after starting the bot."
                        ),
                    )
                )
            elif not app_settings.get("telegram_bot_token"):
                items.append(
                    NotificationSetupItem(
                        channel="telegram",
                        status="needs_provider",
                        title="Telegram is enabled but the bot token is missing",
                        detail="Create a bot with BotFather, store the token, then start the bot from your Telegram account.",
                    )
                )
            else:
                items.append(
                    NotificationSetupItem(
                        channel="telegram",
                        status="ready",
                        title="Telegram delivery is ready for testing",
                        detail=f"Digest messages will target chat id {prefs.telegram_chat_id}.",
                    )
                )
        else:
            items.append(
                NotificationSetupItem(
                    channel="telegram",
                    status="disabled",
                    title="Telegram notifications are currently disabled",
                    detail="Enable them later if you want instant bot messages in addition to email.",
                )
            )

        return NotificationSetupResponse(items=items)

    def build_monitoring_spotlight(
        self,
        profile: UserProfile,
        monitoring_board: MonitoringBoard | None,
        profile_id: str = DEFAULT_PROFILE_ID,
        news_items: list[NewsItem] | None = None,
    ) -> MonitoringSpotlightResponse:
        if monitoring_board is None or not monitoring_board.overall:
            return MonitoringSpotlightResponse(spotlight=None)

        entry = monitoring_board.overall[0]
        recommendation = entry.recommendation
        candidate = recommendation.candidate
        primary_reason = recommendation.reasons[0] if recommendation.reasons else "High profile fit."
        price_line = ""
        if candidate.latest_price is not None:
            price_line = (
                f" Price {candidate.latest_price:.2f} {candidate.price_currency or ''}."
            )
        move_line = ""
        if candidate.price_change_percent is not None:
            move_line = f" Daily move {candidate.price_change_percent:.2f}%."

        provider_link = self._provider_link(candidate.symbol, candidate.data_source)
        body = (
            f"#{entry.overall_rank} overall in {entry.category_label}: {candidate.symbol} "
            f"({candidate.name}). Score {recommendation.match_score}/100."
            f" {primary_reason}"
            f" {recommendation.platform_availability.label if recommendation.platform_availability is not None else ''}"
            f"{price_line}{move_line}"
        ).strip()

        # Pick the most impactful news headline for this symbol, if any.
        news_headline: str | None = None
        if news_items:
            sym_upper = candidate.symbol.upper()
            sym_news = [
                i for i in news_items
                if sym_upper in [s.upper() for s in i.symbols] and i.sentiment != "neutral"
            ]
            if sym_news:
                sym_news.sort(key=lambda i: i.sentiment != "negative")
                news_headline = sym_news[0].title

        return MonitoringSpotlightResponse(
            spotlight=MonitoringSpotlight(
                profile_id=profile_id,
                generated_at=monitoring_board.generated_at,
                title=f"InvestApp spotlight for {profile.display_name}",
                body=body,
                symbol=candidate.symbol,
                provider_link=provider_link,
                category_label=entry.category_label,
                overall_rank=entry.overall_rank,
                news_headline=news_headline,
            )
        )

    def deliver_daily_digest(
        self,
        profile: UserProfile,
        digest: NotificationDigest,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> DigestDeliveryResult:
        prefs = profile.notification_preferences

        if not prefs.daily_digest_enabled:
            return DigestDeliveryResult(
                status="skipped",
                profile_id=profile_id,
                message="Daily digest is disabled in notification preferences.",
            )

        enabled_channels = self._enabled_channels(profile)
        if not enabled_channels:
            return DigestDeliveryResult(
                status="skipped",
                profile_id=profile_id,
                message="No notification channels are enabled yet for daily digests.",
            )

        deliveries_created = 0
        deliveries_sent = 0
        deliveries_skipped = 0

        for channel in enabled_channels:
            delivery = self._deliver_channel(
                profile_id=profile_id,
                digest=digest,
                channel=channel,
                profile=profile,
            )
            deliveries_created += 1
            if delivery.status == "sent":
                deliveries_sent += 1
            else:
                deliveries_skipped += 1

        if deliveries_skipped == 0:
            message = f"Daily digest sent via {deliveries_sent} channel{'s' if deliveries_sent != 1 else ''}."
        elif deliveries_sent == 0:
            message = f"Daily digest could not be sent ({deliveries_skipped} channel{'s' if deliveries_skipped != 1 else ''} failed)."
        else:
            message = f"Daily digest sent via {deliveries_sent} channel(s), {deliveries_skipped} failed."

        return DigestDeliveryResult(
            status="completed",
            profile_id=profile_id,
            message=message,
            deliveries_created=deliveries_created,
            deliveries_sent=deliveries_sent,
            deliveries_skipped=deliveries_skipped,
        )

    def send_test_notification(
        self,
        profile: UserProfile,
        channel: str,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> TestNotificationResult:
        subject = "InvestApp test notification"
        plain_body = (
            f"This is a test message from InvestApp for {profile.display_name}. "
            "If you received this, your notification channel is configured correctly."
        )

        if channel == "email":
            delivery = self._deliver_email_raw(
                profile_id=profile_id,
                subject=subject,
                body=plain_body,
                recipient=profile.notification_preferences.email_address or "",
                delivery_kind="test",
            )
        elif channel == "telegram":
            h = _tg_escape
            tg_body = (
                f"✅ <b>InvestApp</b> — Test notification\n\n"
                f"Hello, <b>{h(profile.display_name)}</b>!\n"
                f"Your Telegram channel is <b>working correctly</b>.\n\n"
                f"<i>You will receive daily digests and alerts here.</i>"
            )
            delivery = self._deliver_telegram_message(
                profile_id=profile_id,
                subject=subject,
                body=tg_body,
                recipient=self._resolve_telegram_chat_id(profile),
                delivery_kind="test",
            )
        else:
            return TestNotificationResult(
                channel=channel,
                status="error",
                message=f"Unknown channel: {channel}",
            )

        if delivery.status == "sent":
            return TestNotificationResult(
                channel=channel,
                status="sent",
                message=f"Test notification sent via {channel}.",
            )
        return TestNotificationResult(
            channel=channel,
            status="skipped",
            message=f"Test notification could not be sent via {channel}.",
            error=delivery.error_message,
        )

    def deliver_telegram_spotlight(
        self,
        profile: UserProfile,
        spotlight: MonitoringSpotlight | None,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> SpotlightDeliveryResult:
        if spotlight is None:
            return SpotlightDeliveryResult(
                status="skipped",
                profile_id=profile_id,
                message="No monitoring spotlight is available yet.",
            )

        prefs = profile.notification_preferences
        if not prefs.telegram_enabled:
            return SpotlightDeliveryResult(
                status="skipped",
                profile_id=profile_id,
                message="Telegram notifications are disabled in notification preferences.",
            )

        delivery = self._deliver_telegram_message(
            profile_id=profile_id,
            subject=spotlight.title,
            body=self._render_spotlight_telegram(spotlight),
            recipient=self._resolve_telegram_chat_id(profile),
            delivery_kind="monitoring_spotlight",
        )
        if delivery.status == "sent":
            message = "Telegram monitoring spotlight sent."
        else:
            message = "Telegram monitoring spotlight could not be sent."
            if delivery.error_message:
                message += f" Error: {delivery.error_message}"
        return SpotlightDeliveryResult(
            status="completed" if delivery.status == "sent" else "skipped",
            profile_id=profile_id,
            message=message,
            delivery_created=True,
            delivery_sent=delivery.status == "sent",
        )

    def deliver_text(self, profile: UserProfile, subject: str, body: str, kind: str) -> bool | None:
        """A short plain message through every channel that is on. True when one took it, False when
        all failed, None when none is on."""
        results = []
        for channel in self._enabled_channels(profile):
            if channel == NotificationChannel.email:
                record = self._deliver_email_raw(DEFAULT_PROFILE_ID, subject, body,
                                                 profile.notification_preferences.email_address or "", kind)
            else:
                record = self._deliver_telegram_message(
                    DEFAULT_PROFILE_ID, subject, f"<b>{_tg_escape(subject)}</b>\n\n{_tg_escape(body)}",
                    self._resolve_telegram_chat_id(profile), kind)
            results.append(record.status == "sent")
        return any(results) if results else None

    def _enabled_channels(self, profile: UserProfile) -> list[NotificationChannel]:
        prefs = profile.notification_preferences
        channels: list[NotificationChannel] = []

        if prefs.email_enabled:
            channels.append(NotificationChannel.email)
        if prefs.telegram_enabled:
            channels.append(NotificationChannel.telegram)

        return channels

    def _deliver_channel(
        self,
        profile_id: str,
        digest: NotificationDigest,
        channel: NotificationChannel,
        profile: UserProfile,
    ) -> NotificationDeliveryRecord:
        if channel == NotificationChannel.email:
            return self._deliver_email(profile_id, digest, profile)
        return self._deliver_telegram(profile_id, digest, profile)

    def _deliver_email(
        self,
        profile_id: str,
        digest: NotificationDigest,
        profile: UserProfile,
    ) -> NotificationDeliveryRecord:
        return self._deliver_email_raw(
            profile_id=profile_id,
            subject=digest.subject,
            body=self._render_digest_text(digest),
            recipient=profile.notification_preferences.email_address or "",
            delivery_kind="daily_digest",
        )

    def _deliver_email_raw(
        self,
        profile_id: str,
        subject: str,
        body: str,
        recipient: str,
        delivery_kind: str,
    ) -> NotificationDeliveryRecord:
        app_settings = AppSettingsService(self.repository)
        smtp_host = app_settings.get("smtp_host")
        smtp_port = int(app_settings.get("smtp_port") or "587")
        smtp_username = app_settings.get("smtp_username")
        smtp_password = app_settings.get("smtp_password")
        email_from = app_settings.get("notification_email_from")

        if not recipient:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.email.value,
                delivery_kind=delivery_kind,
                recipient="missing-email-address",
                status="skipped",
                subject=subject,
                body=body,
                error_message="No email address configured on the profile.",
            )

        if not smtp_host:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.email.value,
                delivery_kind=delivery_kind,
                recipient=recipient,
                status="skipped",
                subject=subject,
                body=body,
                error_message="SMTP host is not configured yet.",
            )

        message = EmailMessage()
        message["From"] = email_from
        message["To"] = recipient
        message["Subject"] = subject
        message.set_content(body)

        try:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as smtp:
                smtp.starttls()
                if smtp_username:
                    smtp.login(smtp_username, smtp_password)
                smtp.send_message(message)
        except Exception as exc:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.email.value,
                delivery_kind=delivery_kind,
                recipient=recipient,
                status="failed",
                subject=subject,
                body=body,
                error_message=str(exc),
            )

        return self.repository.create_notification_delivery(
            profile_id=profile_id,
            channel=NotificationChannel.email.value,
            delivery_kind=delivery_kind,
            recipient=recipient,
            status="sent",
            subject=subject,
            body=body,
        )

    def _deliver_telegram(
        self,
        profile_id: str,
        digest: NotificationDigest,
        profile: UserProfile,
    ) -> NotificationDeliveryRecord:
        return self._deliver_telegram_message(
            profile_id=profile_id,
            subject=digest.subject,
            body=self._render_digest_telegram(digest),
            recipient=self._resolve_telegram_chat_id(profile),
            delivery_kind="daily_digest",
        )

    def _render_digest_text(self, digest: NotificationDigest) -> str:
        lines = [digest.subject, "", digest.summary, ""]
        for item in digest.highlights:
            lines.append(f"- {item.label}: {item.detail}")
        return "\n".join(lines)

    def _render_digest_telegram(self, digest: NotificationDigest) -> str:
        """Render a rich HTML digest message for Telegram (parse_mode=HTML)."""
        h = _tg_escape
        now_str = digest.generated_at[:10]
        lines: list[str] = []

        lines.append("📊 <b>InvestApp Daily Digest</b>")
        lines.append(f"<i>{h(now_str)}</i>")
        lines.append("─────────────────────")
        lines.append("")

        rec_count = digest.recommendation_count
        alert_count = digest.alert_count
        cat_count = len(digest.monitoring_board.categories) if digest.monitoring_board else 0
        lines.append(
            f"<b>{rec_count}</b> recommendation{'s' if rec_count != 1 else ''}"
            f"  ·  <b>{cat_count}</b> categor{'ies' if cat_count != 1 else 'y'}"
            f"  ·  <b>{alert_count}</b> alert{'s' if alert_count != 1 else ''}"
        )
        lines.append("")

        # Group highlights by type
        rank_items = [it for it in digest.highlights if "rank" in it.label.lower() or it.label == "Recommendation"]
        category_items = [it for it in digest.highlights if "category" in it.label.lower()]
        alert_items = [it for it in digest.highlights if "alert" in it.label.lower()]
        quiet_items = [it for it in digest.highlights if it.label.lower() == "quiet day"]

        if rank_items:
            lines.append("🏆 <b>Top Picks</b>")
            medals = ["🥇", "🥈", "🥉"]
            for i, item in enumerate(rank_items):
                medal = medals[i] if i < len(medals) else "  •"
                lines.append(f"{medal} {h(item.detail)}")
            lines.append("")

        if category_items:
            lines.append("📂 <b>Category Leaders</b>")
            cat_icons = {"ETF": "📦", "Stock": "📈", "Bond": "🏦", "Index": "🌐"}
            for item in category_items:
                icon = next((v for k, v in cat_icons.items() if k.lower() in item.label.lower()), "•")
                label_part = item.label.replace("Category leader: ", "")
                lines.append(f"{icon} <b>{h(label_part)}</b>  {h(item.detail)}")
            lines.append("")

        if alert_items:
            lines.append("⚠️ <b>Recent Alerts</b>")
            for item in alert_items:
                severity = item.label.lower()
                icon = "🔴" if "high" in severity or "critical" in severity else "🟡" if "medium" in severity else "🔵"
                lines.append(f"{icon} {h(item.detail)}")
            lines.append("")

        if quiet_items:
            lines.append(f"✅ <i>{h(quiet_items[0].detail)}</i>")
            lines.append("")

        if digest.market_headlines:
            lines.append("📰 <b>Market Headlines</b>")
            for headline in digest.market_headlines:
                lines.append(h(headline))
            lines.append("")

        lines.append("─────────────────────")
        lines.append("<i>Powered by InvestApp</i>")

        return "\n".join(lines)

    def _render_spotlight_telegram(self, spotlight: MonitoringSpotlight) -> str:
        """Render a rich HTML spotlight message for Telegram (parse_mode=HTML)."""
        h = _tg_escape
        lines: list[str] = []
        lines.append("🔦 <b>Morning Spotlight</b>")
        lines.append(f"<i>Top pick · {spotlight.generated_at[:10]}</i>")
        lines.append("─────────────────────")
        lines.append("")
        lines.append(f"🏅 <b>{h(spotlight.symbol)}</b>  —  {h(spotlight.category_label)}")
        lines.append(f"Rank <b>#{spotlight.overall_rank}</b> overall")
        lines.append("")
        lines.append(h(spotlight.body))
        lines.append("")
        if spotlight.news_headline:
            lines.append(f"📰 <i>{h(spotlight.news_headline)}</i>")
            lines.append("")
        lines.append(f'🔗 <a href="{spotlight.provider_link}">View chart</a>')
        return "\n".join(lines)

    def _deliver_telegram_message(
        self,
        profile_id: str,
        subject: str,
        body: str,
        recipient: str,
        delivery_kind: str,
        parse_mode: str = "HTML",
    ) -> NotificationDeliveryRecord:
        app_settings = AppSettingsService(self.repository)
        telegram_bot_token = app_settings.get("telegram_bot_token")
        if not recipient:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.telegram.value,
                delivery_kind=delivery_kind,
                recipient="missing-telegram-chat-id",
                status="skipped",
                subject=subject,
                body=body,
                error_message="No Telegram chat id configured on the profile.",
            )

        if not telegram_bot_token:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.telegram.value,
                delivery_kind=delivery_kind,
                recipient=recipient,
                status="skipped",
                subject=subject,
                body=body,
                error_message="Telegram bot token is not configured yet.",
            )

        try:
            with httpx.Client(timeout=10.0) as client:
                response = client.post(
                    f"https://api.telegram.org/bot{telegram_bot_token}/sendMessage",
                    json={
                        "chat_id": recipient,
                        "text": body,
                        "parse_mode": parse_mode,
                        "disable_web_page_preview": True,
                    },
                )
                response.raise_for_status()
        except Exception as exc:
            return self.repository.create_notification_delivery(
                profile_id=profile_id,
                channel=NotificationChannel.telegram.value,
                delivery_kind=delivery_kind,
                recipient=recipient,
                status="failed",
                subject=subject,
                body=body,
                # httpx errors quote the request URL, which contains the token.
                error_message=str(exc).replace(telegram_bot_token, "[token]"),
            )

        return self.repository.create_notification_delivery(
            profile_id=profile_id,
            channel=NotificationChannel.telegram.value,
            delivery_kind=delivery_kind,
            recipient=recipient,
            status="sent",
            subject=subject,
            body=body,
        )

    def _provider_link(self, symbol: str, data_source: str) -> str:
        from investapp.services.providers import _to_yahoo_symbol
        return f"https://finance.yahoo.com/quote/{_to_yahoo_symbol(symbol)}"

    def _score_map(
        self,
        snapshot: RecommendationSnapshot | None,
    ) -> dict[str, int]:
        if snapshot is None:
            return {}
        return {
            recommendation.candidate.symbol: recommendation.match_score
            for recommendation in snapshot.recommendations
        }

