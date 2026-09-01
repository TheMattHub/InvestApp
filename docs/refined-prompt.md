# Refined Build Prompt

Use this prompt when you want an AI coding assistant to continue building InvestApp.

## Prompt

Build a personal finance intelligence web app for one or two trusted users. The app should collect an investor profile, translate that profile into a target allocation and idea preferences, discover real investment candidates from reliable APIs, monitor those candidates over time, and send explainable alerts by email or chat.

The system should support stocks, ETFs, bonds, indexes, and similar investment instruments. It must focus on explainability, transparency, and user fit rather than black-box recommendations. Each recommendation should state why it matches the user's profile, what role it serves in the portfolio, and what changed to trigger a notification.

## Core capabilities

- User onboarding that captures demographics, budget, time horizon, risk tolerance, preferred asset types, geographic exposure, sector preferences, and investment objectives.
- Profile-to-allocation logic that maps preferences into a practical core and satellite allocation.
- Market discovery that screens candidate instruments from APIs and, only when necessary, selected web sources.
- Monitoring jobs that track price moves, technical trend changes, dividend events, earnings/news signals, and fit-score changes.
- Notifications by email and chat with summaries, reasons, and severity.
- A small web dashboard for profile editing, watchlists, candidate review, alert history, and provider status.

## Constraints

- Start as a research and monitoring app, not a brokerage or auto-trading product.
- Optimize for a private deployment now, but keep the design ready for a second trusted user later.
- Prefer official or structured APIs for market data and fund metadata. Use HTML scraping only as a controlled fallback.
- Keep recommendation logic explainable and auditable.
- Treat all output as decision support, not financial advice.

## MVP scope

- Single deployable backend with lightweight web UI
- One or two user accounts
- Profile questionnaire and saved profile
- Candidate discovery from a demo provider first, then replaceable live providers
- Scheduled monitoring jobs
- Email and Telegram-ready notification abstractions
- Recommendation preview and alert preview endpoints

## Non-goals for MVP

- Brokerage integration
- Trade execution
- Complex tax optimization
- Portfolio syncing from banks or brokers
- Machine learning ranking without explainability

## Success criteria

- A user can enter a profile and immediately receive a coherent allocation summary.
- The app can surface candidate ideas that match the user's preferences.
- The app can explain why each idea fits and why each alert was sent.
- The architecture can evolve from a solo tool into a small family-use app without a rewrite.

