# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The consumer's Kafka settings (the same variables and meanings as EarlyBird's), the
Telegram deep link and the consumer's schedule."""

import pytest
from django.test import override_settings

from shortlist.integrations.earlybird import consumer, linking
from shortlist.tasks.schedules import SCHEDULES

PEM = "-----BEGIN CERTIFICATE-----\nMIIBfake\nline2\n-----END CERTIFICATE-----\n"


@pytest.mark.parametrize(
    "stored",
    [
        PEM,
        PEM.replace("\n", "\\n"),  # one line with literal \n, as EarlyBird's script writes it
        PEM.replace("\n", "\r\n"),  # Windows newlines
        '"' + PEM.strip() + '"',  # surrounding quotes from a dashboard
        "  " + PEM + "  ",
    ],
)
def test_pem_text_is_read_like_earlybird_reads_it(stored: str) -> None:
    assert consumer.pem(stored) == PEM


BASE = {
    "KAFKA_BOOTSTRAP_SERVERS": " kafka-eb.aivencloud.com:12345 ",
    "KAFKA_GROUP_ID": "shortlist",
    "KAFKA_TOPIC_PREFIX": "eb.",
    "KAFKA_SSL_CA_PEM": PEM,
    "KAFKA_SSL_CERT_PEM": PEM,
    "KAFKA_SSL_KEY_PEM": PEM,
    "KAFKA_SASL_MECHANISM": "SCRAM-SHA-256",
    "KAFKA_SASL_USERNAME": "avnadmin",
    "KAFKA_SASL_PASSWORD": "not-a-real-password",
}


def test_ssl_uses_the_client_certificate() -> None:
    with override_settings(**BASE, KAFKA_SECURITY_PROTOCOL="SSL"):
        config = consumer.kafka_config()
    assert config["bootstrap.servers"] == "kafka-eb.aivencloud.com:12345"
    assert config["security.protocol"] == "SSL"
    assert config["ssl.ca.pem"] == config["ssl.certificate.pem"] == config["ssl.key.pem"] == PEM
    assert "sasl.username" not in config
    # Spec 3.14: manual commits after the database, no history on first start.
    assert config["group.id"] == "shortlist"
    assert config["enable.auto.commit"] is False and config["enable.auto.offset.store"] is False
    assert config["auto.offset.reset"] == "latest"


def test_sasl_ssl_uses_the_ca_and_a_password() -> None:
    with override_settings(**BASE, KAFKA_SECURITY_PROTOCOL="sasl_ssl"):
        config = consumer.kafka_config()
    assert config["security.protocol"] == "SASL_SSL"
    assert config["sasl.mechanism"] == "SCRAM-SHA-256" and config["sasl.username"] == "avnadmin"
    assert config["ssl.ca.pem"] == PEM and "ssl.key.pem" not in config


def test_plaintext_is_for_test_brokers_and_anything_else_is_refused() -> None:
    with override_settings(**BASE, KAFKA_SECURITY_PROTOCOL="PLAINTEXT"):
        assert "ssl.ca.pem" not in consumer.kafka_config()
    with (
        override_settings(**BASE, KAFKA_SECURITY_PROTOCOL="SASL_PLAINTEXT"),
        pytest.raises(ValueError, match="SSL, SASL_SSL or PLAINTEXT"),
    ):
        consumer.kafka_config()


def test_the_three_topics() -> None:
    with override_settings(KAFKA_TOPIC_PREFIX="eb."):
        assert consumer.topics() == [
            "eb.jobs.discovered.v1",
            "eb.alerts.requested.v1",
            "eb.jobs.closed.v1",
        ]


def test_the_deep_link() -> None:
    with override_settings(EARLYBIRD_BOT_USERNAME="earlybird_jobs_bot"):
        assert (
            linking.deep_link("K7PQ2MXR") == "https://t.me/earlybird_jobs_bot?start=link_K7PQ2MXR"
        )


def test_codes_avoid_letters_people_misread() -> None:
    for confusing in "0O1I":
        assert confusing not in linking.ALPHABET
    assert linking.LENGTH == 8


def test_the_consumer_schedule_exists_only_when_enabled() -> None:
    schedule = SCHEDULES["consume_earlybird"]
    assert schedule.cron == "CRON_TZ=Asia/Kolkata */15 * * * *" and schedule.retries == 0
    with override_settings(EARLYBIRD_ENABLED=False):
        assert not schedule.wanted
    with override_settings(EARLYBIRD_ENABLED=True):
        assert schedule.wanted
    assert SCHEDULES["maintenance"].wanted


def test_tick_does_nothing_while_disabled() -> None:
    with override_settings(EARLYBIRD_ENABLED=False, KAFKA_BOOTSTRAP_SERVERS="x:1"):
        assert consumer.tick() == {"skipped": 1}
    with override_settings(EARLYBIRD_ENABLED=True, KAFKA_BOOTSTRAP_SERVERS=""):
        assert consumer.tick() == {"skipped": 1}
