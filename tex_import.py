"""Parse ex_test LaTeX questions and extract visual environments to PNG assets.

The parser does not upload assets or write to the database.  Each question
contains an ``assets`` list with PNG bytes; the Flask layer is responsible for
uploading them and persisting their storage paths.
"""

import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from tex_renderer import render_latex_to_png, LatexRenderError


VISUAL_ENVIRONMENTS = ("tikzpicture", "tabular", "tabular*", "tabularx")
ASSET_MARKER_PREFIX = "@@TOAN12_ASSET_"


def extract_braced_content(text: str, start: int) -> Tuple[Optional[str], int]:
    """Read a balanced {...} group; braces escaped with an odd number of \\ are ignored."""
    if start >= len(text) or text[start] != "{":
        return None, start

    depth = 0
    i = start
    content_start = start + 1

    while i < len(text):
        char = text[i]
        if char == "\\":
            # Skip the escaped character. This correctly preserves \{ and \}.
            i += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[content_start:i], i + 1
        i += 1

    return None, start


def skip_whitespace(text: str, pos: int) -> int:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    return pos


def find_command_groups(text: str, command: str):
    """Find first balanced braced argument after each occurrence of a command."""
    results = []
    pattern = re.compile(r"\\" + re.escape(command) + r"\b")
    for match in pattern.finditer(text):
        pos = skip_whitespace(text, match.end())
        if pos < len(text) and text[pos] == "{":
            content, end = extract_braced_content(text, pos)
            if content is not None:
                results.append((content, match.start(), end))
    return results


def strip_tex_comments(text: str) -> str:
    """Remove unescaped TeX comments while preserving escaped percent signs."""
    cleaned_lines = []
    for line in text.splitlines():
        i = 0
        while i < len(line):
            if line[i] == "%":
                backslashes = 0
                j = i - 1
                while j >= 0 and line[j] == "\\":
                    backslashes += 1
                    j -= 1
                if backslashes % 2 == 0:
                    line = line[:i]
                    break
            i += 1
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)


def remove_center_environment(text: str) -> str:
    if not text:
        return text
    text = re.sub(r"\\begin\s*\{\s*center\s*\}", "", text, flags=re.I)
    text = re.sub(r"\\end\s*\{\s*center\s*\}", "", text, flags=re.I)
    return text


def normalize_math(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\\displaystyle\s*", r"\\displaystyle ", text)
