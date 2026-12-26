# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import time

import pytest

from shortlist.profiles import pdf
from shortlist.profiles.contact import split_contact
from tests.pdfs import LINKED_RESUME, Run, blank_pdf, make_linked_pdf, make_pdf


def test_text_and_hidden_links_are_extracted() -> None:
    data = make_pdf(links=[("LinkedIn", "https://www.linkedin.com/in/asha-test")])
    result = pdf.extract_text(data)
    assert result.page_count == 1
    assert "Built an order-tracking API in Django REST Framework" in result.text
    assert result.links == ["https://www.linkedin.com/in/asha-test"]


def icon_resume() -> bytes:
    """A header as pdfLaTeX writes it with FontAwesome: the icons are glyphs named
    "phone" and "linkedin" in their own font, right against the words, and the font maps
    "/" to "♂" (its odd ToUnicode table)."""
    line = (
        "BT /F1 18 Tf 72 740 Td (Asha Verma) Tj ET\n"
        "BT /F2 9 Tf 72 720 Td (\\001) Tj ET BT /F1 9 Tf 81 720 Td (+91 98765 43210) Tj ET\n"
        "BT /F2 9 Tf 200 720 Td (\\002) Tj ET BT /F1 9 Tf 209 720 Td (linkedin.com/in/asha) Tj ET\n"
        "BT /F1 10 Tf 72 690 Td (Experience) Tj ET\n"
        "BT /F1 10 Tf 72 670 Td (Built Django REST APIs for 2,000 merchants) Tj ET\n"
    ).encode("latin-1")
    table = b"1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfchar <2F> <2642> endbfchar"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(line), line),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /ABCDEF+FontAwesome5Free-Solid"
        b" /FirstChar 1 /LastChar 2 /Widths [1000 1000] /ToUnicode 7 0 R"
        b" /Encoding << /Type /Encoding /Differences [1 /phone /linkedin] >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(table), table),
    ]
    out = b"%PDF-1.5\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size = len(objects) + 1
    return out + (
        b"xref\n0 %d\n0000000000 65535 f \n%strailer << /Size %d /Root 1 0 R >>\n"
        b"startxref\n%d\n%%%%EOF" % (size, xref, size, len(out))
    )


def test_icons_dont_spell_their_names_into_the_text() -> None:
    parsed = pdf.extract_text(icon_resume())
    assert "/linkedin" not in parsed.text and "phone" not in parsed.text
    contact = split_contact(parsed.text, parsed.links).contact
    assert contact.linkedin == "https://linkedin.com/in/asha"  # was linkedinlinkedin.com
    assert contact.phones == ["+91 98765 43210"]


def test_private_characters_become_bullets_and_spaces() -> None:
    word = "\uf0b7 Built REST APIs\n\uf0a7 Cut latency\nShortlist \uf08e"
    assert pdf._plain(word) == "• Built REST APIs\n• Cut latency\nShortlist  "


def test_the_biggest_words_are_kept_apart_from_the_rest() -> None:
    assert pdf.extract_text(icon_resume()).big[0] == ["Asha Verma"]
    assert pdf.extract_text(make_pdf()).big == []  # every line is as big as the next


def test_a_hyphen_named_as_a_soft_one_stays_a_hyphen() -> None:
    # Fonts often share one glyph for both, and the exporter names the wrong one. Soft
    # hyphens were dropped: linkedin.com/in/ashaverma and github.com/ashav, someone else's.
    text = pdf._plain("asha\u00adv@example.com github.com/asha\u00adv full\u2010stack \u2011")
    assert text == "asha-v@example.com github.com/asha-v full-stack -"
    contact = split_contact(text).contact
    assert (contact.github_username, contact.email) == ("asha-v", "asha-v@example.com")


def test_characters_the_database_refuses_become_spaces() -> None:
    # A font can map a glyph to U+0000; the saved links had it and the upload failed.
    assert pdf._plain("github.com/asha\x00 | \x01Pune\n") == "github.com/asha  |  Pune\n"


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
