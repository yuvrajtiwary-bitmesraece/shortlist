# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""EarlyBird integration (spec 3.14): its jobs and alerts arrive over Kafka, accounts are
linked through its Telegram bot, and Shortlist's notifications go out through that bot.
Everything is off unless EARLYBIRD_ENABLED."""
