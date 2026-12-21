"""Read-only XML parsers for Trados .sdlxliff and Word .docx documents."""

from patent_qa.parsers.docx_parser import parse_docx
from patent_qa.parsers.sdlxliff import parse_sdlxliff

__all__ = ["parse_docx", "parse_sdlxliff"]
