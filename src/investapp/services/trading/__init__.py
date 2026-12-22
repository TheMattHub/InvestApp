"""Automated trading on simulated money. Design: docs/superpowers/specs/2026-12-22-automated-trading-design.md

The assistant and every other AI module may import `agent` only. `controls` and `engine` hold what
only the signed-in user may do; tests/test_trading_engine.py enforces this.
"""
