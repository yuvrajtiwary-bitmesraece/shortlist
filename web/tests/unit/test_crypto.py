# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest
from cryptography.fernet import Fernet, InvalidToken
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from shortlist.common import crypto

OLD = Fernet.generate_key().decode()
NEW = Fernet.generate_key().decode()


def test_round_trip() -> None:
    token = crypto.encrypt("+91 98765 43210")
    assert "98765" not in token
    assert crypto.decrypt(token) == "+91 98765 43210"


def test_rotation_keeps_old_values_readable_and_rotate_moves_them_to_the_new_key() -> None:
    with override_settings(FIELD_ENCRYPTION_KEYS=OLD):
        old_token = crypto.encrypt("secret")
    with override_settings(FIELD_ENCRYPTION_KEYS=f"{NEW},{OLD}"):
        assert crypto.decrypt(old_token) == "secret"  # old key still decrypts
        rotated = crypto.rotate(old_token)
    with override_settings(FIELD_ENCRYPTION_KEYS=NEW):
        assert crypto.decrypt(rotated) == "secret"  # the old key can now be dropped
        with pytest.raises(InvalidToken):
            crypto.decrypt(old_token)


def test_missing_keys_fail_loudly() -> None:
    with override_settings(FIELD_ENCRYPTION_KEYS=""), pytest.raises(ImproperlyConfigured):
        crypto.encrypt("x")
