# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import time

import pytest

from shortlist.profiles import pdf
from tests.pdfs import LINKED_RESUME, Run, blank_pdf, make_linked_pdf, make_pdf


def test_text_and_hidden_links_are_extracted() -> None:
    data = make_pdf(links=[("LinkedIn", "https://www.linkedin.com/in/asha-test")])
    result = pdf.extract_text(data)
    assert result.page_count == 1
    assert "Built an order-tracking API in Django REST Framework" in result.text
    assert result.links == ["https://www.linkedin.com/in/asha-test"]


def test_five_pages_is_the_limit() -> None:
    assert pdf.extract_text(make_pdf(pages=5)).page_count == 5
    with pytest.raises(pdf.ResumeFileError, match="more than 5 pages"):
        pdf.extract_text(make_pdf(pages=6))


def test_a_scanned_pdf_gets_the_spec_message() -> None:
    with pytest.raises(pdf.ResumeFileError) as info:
        pdf.extract_text(blank_pdf())
    assert str(info.value) == (
        "We couldn't read text from this PDF. Export your resume as a text PDF and try again."
    )


def test_not_a_pdf() -> None:
    with pytest.raises(pdf.ResumeFileError, match="isn't a PDF"):
        pdf.extract_text(b"PK\x03\x04 a zip file pretending")


def test_too_big() -> None:
    with pytest.raises(pdf.ResumeFileError, match="bigger than 3 MB"):
        pdf.extract_text(b"%PDF-1.7" + b"0" * pdf.MAX_BYTES)


def test_password_protected() -> None:
    with pytest.raises(pdf.ResumeFileError, match="password-protected"):
        pdf.extract_text(make_pdf(password="secret"))


def test_corrupt_pdf() -> None:
    with pytest.raises(pdf.ResumeFileError, match="couldn't open this PDF"):
        pdf.extract_text(b"%PDF-1.7\n" + b"garbage " * 50)


def test_slow_pdfs_time_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(_data: bytes) -> pdf.PdfText:
        time.sleep(0.5)
        return pdf.PdfText(text="x", page_count=1)

    monkeypatch.setattr(pdf, "_read", slow)
    with pytest.raises(pdf.ResumeFileError, match="took too long"):
        pdf.extract_text(make_pdf(), timeout_s=0.05)


def test_each_link_knows_the_words_it_sits_on() -> None:
    result = pdf.extract_text(make_linked_pdf(LINKED_RESUME))
    before = {uri: result.text[:end] for end, uri in result.anchors}
    assert before["https://github.com/ashav-test/mock"].endswith("Next.js | GitHub")
    assert before["https://mock-demo.example.com"].endswith("GitHub | Live")
    assert before["https://colab.research.google.com/drive/x1"].endswith("PyTorch | Colab")
    assert before["https://www.linkedin.com/in/asha-test"].endswith("example.com | LinkedIn")
    # A link written out in the text has no hidden target to place.
    assert len(result.anchors) == 4


def test_a_link_goes_after_its_own_word_not_the_text_that_follows() -> None:
    link = "https://github.com/ashav-test/"
    text = "ASHA VERMA, a made-up engineer for tests, with ranks and links"
    lines: list[list[Run]] = [
        [(text, None)],
        [("Rank ", None), ("492", link + "rank"), ("/30k+ in a contest", None)],
        [("Code", link + "code"), (", ", None), ("Demo", link + "demo"), ("|Docs", None)],
    ]
    result = pdf.extract_text(make_linked_pdf(lines))
    before = {uri.rsplit("/", 1)[1]: result.text[:end] for end, uri in result.anchors}
    assert before["rank"].endswith("Rank 492/30k+")
    assert before["code"].endswith("\nCode")
    assert before["demo"].endswith("Code, Demo")
