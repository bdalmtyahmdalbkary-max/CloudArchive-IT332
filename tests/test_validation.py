"""Filename, size, category and identifier validation."""

import pytest

from app.config import Config
from app.utils.validators import (
    ValidationError,
    clean_category,
    clean_document_id,
    clean_text,
    sanitize_filename,
    validate_upload,
)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("report.pdf", "report.pdf"),
        ("  quarterly report 2026.pdf ", "quarterly_report_2026.pdf"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\system32\\cmd.exe", "cmd.exe"),
        # werkzeug's secure_filename drops the parentheses outright.
        ("invoice(1).csv", "invoice1.csv"),
    ],
)
def test_sanitize_filename_strips_paths_and_unsafe_characters(raw, expected):
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "///", "???"])
def test_sanitize_filename_rejects_empty_results(raw):
    with pytest.raises(ValidationError) as error:
        sanitize_filename(raw)
    assert error.value.status_code == 400


def test_sanitize_filename_rejects_overlong_names():
    with pytest.raises(ValidationError):
        sanitize_filename("a" * 200 + ".pdf")


def test_validate_upload_returns_canonical_content_type():
    name, content_type, extension = validate_upload("Report.PDF", 2048)
    assert name == "Report.PDF"
    assert extension == ".pdf"
    assert content_type == "application/pdf"


def test_validate_upload_rejects_unsupported_extension():
    with pytest.raises(ValidationError) as error:
        validate_upload("payload.exe", 100)
    assert error.value.status_code == 415
    assert "Unsupported file type" in error.value.message


def test_validate_upload_rejects_zero_byte_file():
    with pytest.raises(ValidationError) as error:
        validate_upload("empty.txt", 0)
    assert error.value.status_code == 400


def test_validate_upload_rejects_oversized_file(monkeypatch):
    monkeypatch.setattr(Config, "MAX_CONTENT_LENGTH", 1024)
    with pytest.raises(ValidationError) as error:
        validate_upload("big.txt", 2048)
    assert error.value.status_code == 413


@pytest.mark.parametrize("category", list(Config.CATEGORIES))
def test_clean_category_accepts_known_categories(category):
    assert clean_category(category) == category


def test_clean_category_defaults_to_other():
    assert clean_category("") == "Other"
    assert clean_category(None) == "Other"


def test_clean_category_rejects_unknown_value():
    with pytest.raises(ValidationError) as error:
        clean_category("TopSecret")
    assert error.value.status_code == 400


@pytest.mark.parametrize(
    "doc_id, valid",
    [
        ("doc_0123456789ab", True),
        ("doc_0123456789AB", False),
        ("doc_short", False),
        ("0123456789ab", False),
        ("doc_0123456789ab/../meta", False),
        ("", False),
    ],
)
def test_clean_document_id_enforces_generated_format(doc_id, valid):
    if valid:
        assert clean_document_id(doc_id) == doc_id
    else:
        with pytest.raises(ValidationError):
            clean_document_id(doc_id)


def test_clean_text_trims_and_limits():
    assert clean_text("  Title  ", "Name", 20) == "Title"
    with pytest.raises(ValidationError):
        clean_text("x" * 21, "Name", 20)
    with pytest.raises(ValidationError):
        clean_text("   ", "Name", 20, required=True)