# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The notice shown when an upload is byte for byte a file uploaded before."""

from datetime import UTC, datetime

from shortlist.profiles.models import ResumeUpload
from shortlist.profiles.views import same_file_notice


def test_the_notice_gives_the_first_upload_time_in_india() -> None:
    upload = ResumeUpload(created_at=datetime(2026, 12, 7, 12, 51, 56, tzinfo=UTC))
    notice = same_file_notice(upload)
    assert notice.startswith("This is the same PDF you uploaded on 7 Dec at 6:21 PM IST,")
    assert "Downloads, not Recent" in notice
