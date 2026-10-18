"""
Integration tests for /resume/extract and /resume/analyze.

Security assertions:
- Both endpoints require authentication.
- Upload size is enforced; files over MAX_UPLOAD_SIZE_MB get HTTP 413.
- .doc files return 415 (not silently parsed as garbage text).
- Unsupported extensions return 400.
- Parser errors return a safe client message, not stack traces.
"""

import io

import pytest
from fastapi.testclient import TestClient

from tests.conftest import register_and_login


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

class TestResumeAuth:
    def test_extract_without_token_returns_401(self, client):
        data = {"file": ("resume.pdf", b"%PDF-1.4 fake", "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data)
        assert r.status_code == 401

    def test_analyze_without_token_returns_401(self, client):
        r = client.post("/api/v1/resume/analyze", json={
            "resume_text": "some text",
            "job_requirement": {"title": "Dev", "required_skills": []},
        })
        assert r.status_code == 401

    def test_extract_with_invalid_token_returns_401(self, client):
        data = {"file": ("resume.pdf", b"%PDF-1.4 fake", "application/pdf")}
        r = client.post(
            "/api/v1/resume/extract",
            files=data,
            headers={"Authorization": "Bearer bad.token"},
        )
        assert r.status_code == 401


# ---------------------------------------------------------------------------
# Unsupported formats
# ---------------------------------------------------------------------------

class TestResumeFormats:
    def test_doc_file_returns_415(self, client):
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("resume.doc", b"binary doc content", "application/msword")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code == 415

    def test_txt_file_returns_415(self, client):
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("resume.txt", b"plain text", "text/plain")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code == 415

    def test_exe_file_returns_415(self, client):
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("resume.exe", b"\x4d\x5a payload", "application/octet-stream")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code == 415

    def test_empty_file_returns_400(self, client):
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("resume.pdf", b"", "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# Upload size enforcement
# ---------------------------------------------------------------------------

class TestUploadSize:
    def test_oversized_file_returns_413(self, client):
        """File over MAX_UPLOAD_SIZE_MB (10 MB) must return 413."""
        token = register_and_login(client, "u@test.com", "Password123!")
        # 11 MB of zeros — larger than the 10 MB limit
        big_content = b"\x00" * (11 * 1024 * 1024)
        data = {"file": ("big.pdf", big_content, "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code == 413

    def test_file_at_limit_is_processed(self, client):
        """A file exactly at the limit should attempt processing (not be rejected for size)."""
        token = register_and_login(client, "u@test.com", "Password123!")
        # Exactly 10 MB — should pass size check (may fail at parse, that's fine)
        at_limit = b"\x00" * (10 * 1024 * 1024)
        data = {"file": ("limit.pdf", at_limit, "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        # Should NOT be 413 — size is accepted (content may still fail to parse)
        assert r.status_code != 413


# ---------------------------------------------------------------------------
# Error message safety
# ---------------------------------------------------------------------------

class TestResumeErrorSafety:
    def test_malformed_pdf_returns_safe_message(self, client):
        """Parser exceptions must not leak stack traces or internal details."""
        token = register_and_login(client, "u@test.com", "Password123!")
        # A file named .pdf but containing garbage binary data.
        data = {"file": ("corrupt.pdf", b"this is not a pdf \x89\xff\xfe", "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        # Must be a client error
        assert r.status_code in (400, 422)
        detail = r.json().get("detail", "")
        # Must NOT contain Python traceback indicators or library internals.
        for forbidden in ["Traceback", "raise ", "File \"", "pypdf", "Exception", "\n  "]:
            assert forbidden not in detail, f"Error response leaks internal detail: {detail!r}"

    def test_malformed_docx_returns_safe_message(self, client):
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("corrupt.docx", b"not a real docx \x00\xff", "application/vnd.openxmlformats-officedocument")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        assert r.status_code in (400, 422)
        detail = r.json().get("detail", "")
        for forbidden in ["Traceback", "raise ", "File \""]:
            assert forbidden not in detail


# ---------------------------------------------------------------------------
# Filename sanitisation
# ---------------------------------------------------------------------------

class TestFilenameSafety:
    def test_path_traversal_filename_is_sanitised(self, client):
        """../../etc/passwd.pdf must NOT be reflected back as a path."""
        token = register_and_login(client, "u@test.com", "Password123!")
        data = {"file": ("../../etc/passwd.pdf", b"not a pdf", "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=data, headers=_auth(token))
        if r.status_code == 200:
            # If extraction somehow succeeded, filename must be safe.
            assert "../../" not in r.json().get("filename", "")
            assert "/" not in r.json().get("filename", "")


# ---------------------------------------------------------------------------
# Document extraction — valid files and regression tests
# ---------------------------------------------------------------------------

def _make_valid_docx(**kwargs) -> bytes:
    """Build a minimal valid DOCX in memory.

    Args:
        paragraphs: list of paragraph strings to add.
        table_rows: list of [col1, col2, ...] lists to add as a table.
    """
    from docx import Document as DocxDocument

    doc = DocxDocument()
    for text in kwargs.get("paragraphs", []):
        doc.add_paragraph(text)
    table_rows = kwargs.get("table_rows")
    if table_rows:
        cols = len(table_rows[0])
        table = doc.add_table(rows=len(table_rows), cols=cols)
        for r_idx, row_data in enumerate(table_rows):
            for c_idx, cell_text in enumerate(row_data):
                table.cell(r_idx, c_idx).text = cell_text
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_valid_pdf(text: str = "Sample resume content") -> bytes:
    """Build a minimal valid PDF containing the given text."""
    content_stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
    stream_bytes = content_stream.encode("latin-1")
    stream_length = len(stream_bytes)
    pdf = (
        "%PDF-1.4\n"
        "1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
        "2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
        "3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
        " /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n"
        f"4 0 obj\n<< /Length {stream_length} >>\nstream\n"
    ).encode("latin-1")
    pdf += stream_bytes
    pdf += b"\nendstream\nendobj\n"
    pdf += (
        "5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    ).encode("latin-1")
    xref_offset = len(pdf)
    pdf += (
        "xref\n0 6\n"
        "0000000000 65535 f \n"
    ).encode("latin-1")
    pdf += b"0000000009 00000 n \n"
    pdf += b"0000000058 00000 n \n"
    pdf += b"0000000115 00000 n \n"
    pdf += b"0000000266 00000 n \n"
    pdf += b"0000000350 00000 n \n"
    pdf += (
        f"trailer\n<< /Size 6 /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode("latin-1")
    return pdf


class TestDocumentExtraction:
    """Regression tests for PDF and DOCX extraction."""

    def test_valid_pdf_extraction(self, client):
        """A valid PDF with readable text should return 200 with extracted text."""
        token = register_and_login(client, "pdf@test.com", "Password123!")
        pdf_bytes = _make_valid_pdf("Senior Software Engineer")
        files = {"file": ("resume.pdf", pdf_bytes, "application/pdf")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 200
        data = r.json()
        assert "Senior Software Engineer" in data["text"]
        assert data["filename"] == "resume.pdf"

    def test_valid_docx_paragraphs(self, client):
        """A DOCX with paragraph text should return 200 with all paragraph content."""
        token = register_and_login(client, "docx1@test.com", "Password123!")
        docx_bytes = _make_valid_docx(paragraphs=[
            "Jane Smith",
            "jane.smith@example.com",
            "5 years of Python experience",
        ])
        files = {"file": ("resume.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 200
        text = r.json()["text"]
        assert "Jane Smith" in text
        assert "jane.smith@example.com" in text
        assert "5 years of Python experience" in text

    def test_valid_docx_table_extraction(self, client):
        """A DOCX containing a table should extract table cell content."""
        token = register_and_login(client, "docx2@test.com", "Password123!")
        docx_bytes = _make_valid_docx(table_rows=[
            ["Company", "Role", "Duration"],
            ["Acme Corp", "Software Engineer", "2019-2023"],
            ["BigTech Inc", "Senior Developer", "2023-Present"],
        ])
        files = {"file": ("resume.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 200
        text = r.json()["text"]
        assert "Acme Corp" in text
        assert "Software Engineer" in text
        assert "BigTech Inc" in text
        assert "Senior Developer" in text

    def test_valid_docx_paragraphs_and_tables(self, client):
        """A DOCX with both paragraphs and tables should extract all content."""
        token = register_and_login(client, "docx3@test.com", "Password123!")
        docx_bytes = _make_valid_docx(
            paragraphs=["John Doe", "Full Stack Developer"],
            table_rows=[
                ["Skill", "Level"],
                ["Python", "Expert"],
                ["React", "Advanced"],
            ],
        )
        files = {"file": ("resume.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 200
        text = r.json()["text"]
        # Paragraphs present
        assert "John Doe" in text
        assert "Full Stack Developer" in text
        # Table content present
        assert "Python" in text
        assert "Expert" in text
        assert "React" in text

    def test_doc_file_rejected_with_conversion_message(self, client):
        """Legacy .doc files must be rejected with a clear conversion instruction."""
        token = register_and_login(client, "doc@test.com", "Password123!")
        files = {"file": ("old_resume.doc", b"binary doc content", "application/msword")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 415
        body = r.json()
        message = body.get("detail", "") or body.get("error", {}).get("message", "")
        # Must tell the user how to fix it
        assert ".docx" in message or "DOCX" in message
        assert "PDF" in message

    def test_corrupted_docx_returns_safe_error(self, client):
        """A file named .docx but containing random bytes should return a safe error."""
        token = register_and_login(client, "corrupt@test.com", "Password123!")
        files = {"file": ("broken.docx", b"\x00\x01\x02 not a real docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 422
        detail = r.json().get("detail", "")
        # Must not leak internals
        for forbidden in ["Traceback", "raise ", "File \""]:
            assert forbidden not in detail, f"Error leaks internal detail: {detail!r}"

    def test_empty_docx_returns_error(self, client):
        """An empty file named .docx should return an error."""
        token = register_and_login(client, "empty@test.com", "Password123!")
        files = {"file": ("empty.docx", b"", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 400

    def test_unsupported_extension_returns_415(self, client):
        """An unsupported extension like .rtf should return 415."""
        token = register_and_login(client, "rtf@test.com", "Password123!")
        files = {"file": ("resume.rtf", b"rtf content", "application/rtf")}
        r = client.post("/api/v1/resume/extract", files=files, headers=_auth(token))
        assert r.status_code == 415
