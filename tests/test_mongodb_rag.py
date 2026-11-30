"""mongodb_rag.read_file (the command-line ingestion loader): every supported file type must load."""
import pytest

import mongodb_rag as rag
from fakes import FakeColl, FakeEmbedder, make_pdf

LONG = "Some real content that is longer than twenty characters, repeated for chunking. "


@pytest.mark.parametrize("name", ["notes.txt", "README.md", "table.csv", "conf.json", "query.sql", "script.py",
                                  "app.log", "NOTES.TXT", "Guide.MD", "my.notes.v2.txt"])
def test_text_like_files_load(tmp_path, name):
    f = tmp_path / name
    f.write_text(LONG * 3, encoding="utf-8")
    pages = rag.read_file(str(f))
    assert pages is not None and len(pages) == 1
    assert pages[0].page_content == (LONG * 3).strip()
    assert pages[0].metadata["source"] == str(f)


@pytest.mark.parametrize("name", ["virus.exe", "report.docx", "photo.png", "noextension", "archive.tar.gz"])
def test_unsupported_types_return_none(tmp_path, name):
    f = tmp_path / name
    f.write_bytes(b"whatever")
    assert rag.read_file(str(f)) is None


def test_only_the_final_extension_counts(tmp_path):
    folder = tmp_path / "v1.2.pdf"                      # a folder name that looks like a file type
    folder.mkdir()
    f = folder / "notes.txt"
    f.write_text(LONG, encoding="utf-8")
    assert len(rag.read_file(str(f))) == 1
    (tmp_path / "plain").write_text(LONG, encoding="utf-8")        # no extension at all, even if the dir has dots
    assert rag.read_file(str(tmp_path / "plain")) is None


def test_very_short_files_are_dropped(tmp_path):
    f = tmp_path / "tiny.txt"
    f.write_text("too short", encoding="utf-8")
    assert rag.read_file(str(f)) == []                   # the caller skips files with no usable pages


def test_encodings_and_line_endings(tmp_path):
    bom = tmp_path / "bom.txt"
    bom.write_bytes(b"\xef\xbb\xbf" + (LONG + "\r\n" + LONG).encode())
    text = rag.read_file(str(bom))[0].page_content
    assert text.startswith("Some real") and "\r" not in text and "﻿" not in text

    legacy = tmp_path / "legacy.txt"
    legacy.write_bytes(("café crème brûlée served daily at the cafe " * 2).encode("cp1252"))
    assert "café crème" in rag.read_file(str(legacy))[0].page_content


def test_pdf_still_loads_with_page_numbers(tmp_path):
    f = tmp_path / "Report.PDF"                          # upper-case extension too
    f.write_bytes(make_pdf(["alpha page one has enough words", "bravo page two has enough words"]))
    pages = rag.read_file(str(f))
    assert [p.metadata["page"] for p in pages] == [0, 1]
    assert "bravo" in pages[1].page_content


def test_loaded_markdown_goes_through_chunk_embed_store(tmp_path):
    f = tmp_path / "README.md"
    f.write_text("# Deployment\n\n" + "Run the checklist before every release. " * 40, encoding="utf-8")
    pages = rag.read_file(str(f))
    chunks = rag.chunking(pages)
    docs = rag.embed(chunks, FakeEmbedder())
    coll = FakeColl()
    rag.store(docs, coll)
    assert len(coll.docs) == len(chunks) > 1
    assert all(d["source"] == str(f) and d["page"] is None and len(d["embedding"]) == FakeEmbedder.DIM
               for d in coll.docs)
