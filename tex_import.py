
"""Parse ex_test LaTeX questions and extract visual environments to PNG assets.

The parser does not upload assets or write to the database. Each question
contains an ``assets`` list with PNG bytes; the Flask layer is responsible
for uploading them and persisting their storage paths.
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

    text = re.sub(
        r"\\begin\s*\{\s*center\s*\}",
        "",
        text,
        flags=re.I
    )

    text = re.sub(
        r"\\end\s*\{\s*center\s*\}",
        "",
        text,
        flags=re.I
    )

    return text


def normalize_math(text: str) -> str:
    if not text:
        return ""

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\\displaystyle\s*", r"\\displaystyle ", text)
    text = re.sub(
        r"\\overrightarrow\s*\{([^{}]+)\}",
        r"\\vec{\1}",
        text
    )

    return text.strip()


def normalize_answer_marker(text: str) -> str:
    return re.sub(r"\\True\b\s*", "", text).strip()


def _environment_start(text: str, pos: int):
    """Return (environment_name, start_of_begin_command, end_of_begin_command)."""
    match = re.match(
        r"\\begin\s*\{\s*(tikzpicture|tabular\*?|tabularx)\s*\}",
        text[pos:],
        flags=re.I,
    )

    if not match:
        return None

    return match.group(1), pos, pos + match.end()


def _find_environment_end(text: str, env_name: str, body_start: int):
    """Find matching end, allowing nested instances of the same environment."""
    token_re = re.compile(
        r"\\(begin|end)\s*\{\s*" + re.escape(env_name) + r"\s*\}",
        flags=re.I,
    )

    depth = 1

    for match in token_re.finditer(text, body_start):
        if match.group(1).lower() == "begin":
            depth += 1
        else:
            depth -= 1

            if depth == 0:
                return match.start(), match.end()

    return None


def _compile_asset(
    source: str,
    assets: List[Dict[str, Any]],
    errors: List[str],
    field_name: str,
    alt: str
):
    """Compile one visual fragment; leave source untouched if compilation fails."""
    try:
        png_bytes = render_latex_to_png(source)

    except Exception as exc:
        message = str(exc).replace("\n", " ")[:350]

        errors.append(
            f"{field_name}: không chuyển được hình/bảng thành PNG ({message})"
        )

        return None

    marker = f"{ASSET_MARKER_PREFIX}{uuid.uuid4().hex}@@"

    assets.append({
        "marker": marker,
        "png_bytes": png_bytes,
        "layout": "block",
        "alt_text": alt or "Hình minh họa",
        "source_latex": source,
        "field_name": field_name,
    })

    return marker


def _process_immini(
    text: str,
    assets: List[Dict[str, Any]],
    errors: List[str],
    field_name: str
) -> str:
    """Turn \immini{left}{right} into a two-column HTML wrapper with a PNG on the right."""
    command_re = re.compile(r"\\immini\b")
    cursor = 0
    output = []

    while True:
        match = command_re.search(text, cursor)

        if not match:
            output.append(text[cursor:])
            break

        output.append(text[cursor:match.start()])

        pos = skip_whitespace(text, match.end())

        if pos >= len(text) or text[pos] != "{":
            output.append(text[match.start():match.end()])
            cursor = match.end()
            continue

        left, left_end = extract_braced_content(text, pos)

        if left is None:
            output.append(text[match.start():])
            break

        pos2 = skip_whitespace(text, left_end)

        if pos2 >= len(text) or text[pos2] != "{":
            output.append(text[match.start():left_end])
            cursor = left_end
            continue

        right, right_end = extract_braced_content(text, pos2)

        if right is None:
            output.append(text[match.start():])
            break

        right_clean = remove_center_environment(right).strip()

        marker = _compile_asset(
            right_clean,
            assets,
            errors,
            field_name,
            alt="Hình minh họa",
        )

        if marker:
            left_html = _process_visuals(
                left.strip(),
                assets,
                errors,
                field_name
            )

            replacement = (
                '<div class="immini-layout">'
                '<div class="immini-text">' + left_html + '</div>'
                '<div class="immini-figure">' + marker + '</div>'
                '</div>'
            )

        else:
            replacement = text[match.start():right_end]

        output.append(replacement)
        cursor = right_end

    return "".join(output)


def _process_visuals(
    text: str,
    assets: List[Dict[str, Any]],
    errors: List[str],
    field_name: str
) -> str:
    """Extract supported TikZ/table environments from a field and replace with tokens."""
    if not text:
        return ""

    text = remove_center_environment(text)

    output = []
    cursor = 0

    begin_re = re.compile(
        r"\\begin\s*\{\s*(tikzpicture|tabular\*?|tabularx)\s*\}",
        flags=re.I,
    )

    while True:
        match = begin_re.search(text, cursor)

        if not match:
            output.append(text[cursor:])
            break

        env_name = re.sub(r"\s+", "", match.group(1))

        end_info = _find_environment_end(
            text,
            env_name,
            match.end()
        )

        if not end_info:
            output.append(text[cursor:])
            break

        end_start, end_after = end_info

        output.append(text[cursor:match.start()])

        fragment = text[match.start():end_after]

        marker = _compile_asset(
            fragment,
            assets,
            errors,
            field_name,
            alt=(
                "Bảng biến thiên"
                if env_name.lower().startswith("tabular")
                else "Hình minh họa"
            ),
        )

        output.append(marker if marker else fragment)

        cursor = end_after

    return "".join(output)


def prepare_content(
    text: str,
    assets=None,
    errors=None,
    field_name="question"
) -> str:
    """Normalize a field and extract visual environments to PNG markers."""
    if not text:
        return ""

    if assets is None:
        assets = []

    if errors is None:
        errors = []

    text = normalize_math(text)
    text = remove_center_environment(text)

    # Process immini before standalone environments.
    text = _process_immini(
        text,
        assets,
        errors,
        field_name
    )

    text = _process_visuals(
        text,
        assets,
        errors,
        field_name
    )

    return text.strip()


def parse_choice_options(content: str):
    """
    Parse exactly four braced options and identify the unique \\True option.

    Important:
    Stop immediately after reading four options. Content after the fourth
    option may contain TikZ, tables, or other LaTeX environments and must
    not be interpreted as additional answer options.
    """
    options = []
    i = 0

    while i < len(content) and len(options) < 4:
        i = skip_whitespace(content, i)

        if i >= len(content):
            break

        if content[i] != "{":
            i += 1
            continue

        option, end = extract_braced_content(content, i)

        if option is None:
            break

        options.append(option.strip())
        i = end

    if len(options) != 4:
        return (
            None,
            None,
            f"\\choice cần đúng 4 phương án, hiện tìm thấy {len(options)}."
        )

    correct = []
    cleaned_options = []

    for index, option in enumerate(options):
        if re.search(r"\\True\b", option):
            correct.append("ABCD"[index])

        cleaned_options.append(
            normalize_answer_marker(option)
        )

    if len(correct) != 1:
        return (
            None,
            None,
            "Mỗi câu trắc nghiệm phải có đúng một phương án chứa \\True."
        )

    return cleaned_options, correct[0], None


def parse_ex_test(raw: str):
    """Parse ex_test four-option questions and attach PNG assets for supported visuals.

    Return shape remains ``(questions, errors)`` for compatibility.
    Each parsed question retains the existing DB fields and adds:
      - source_tex: original complete ex block
      - assets: list of PNG assets to upload in app.py
      - render_errors: visual-render warnings for that question
    """
    questions = []
    errors = []

    if not isinstance(raw, str) or not raw.strip():
        return [], ["File LaTeX đang trống."]

    source = strip_tex_comments(raw)

    ex_pattern = re.compile(
        r"\\begin\s*\{\s*ex\s*\}(.*?)\\end\s*\{\s*ex\s*\}",
        re.DOTALL
    )

    blocks = list(ex_pattern.finditer(source))

    if not blocks:
        return [], [
            "Không tìm thấy câu hỏi trong môi trường \\begin{ex} ... \\end{ex}."
        ]

    for number, match in enumerate(blocks, start=1):
        block = match.group(1).strip()
        source_tex = match.group(0)

        explanations = find_command_groups(block, "loigiai")

        explanation_group = (
            explanations[0]
            if explanations
            else None
        )

        explanation = (
            explanation_group[0].strip()
            if explanation_group
            else ""
        )

        choice_match = re.search(r"\\choice\b", block)

        if not choice_match:
            errors.append(
                f"Câu {number}: không tìm thấy lệnh \\choice; "
                "phiên bản này chỉ nhập câu trắc nghiệm 4 lựa chọn."
            )
            continue

        question_text = block[:choice_match.start()].strip()

        question_text = re.sub(
            r"^(?:\[[^\]]*\]\s*)+",
            "",
            question_text
        )

        if explanation_group:
            options_content = block[
                choice_match.end():explanation_group[1]
            ]
        else:
            options_content = block[choice_match.end():]

        options, answer, choice_error = parse_choice_options(
            options_content
        )

        if choice_error:
            errors.append(
                f"Câu {number}: {choice_error}"
            )
            continue

        assets = []
        render_errors = []

        question_html = prepare_content(
            question_text,
            assets,
            render_errors,
            "question"
        )

        option_html = [
            prepare_content(
                option,
                assets,
                render_errors,
                f"option_{letter.lower()}"
            )
            for letter, option in zip("ABCD", options)
        ]

        explanation_html = prepare_content(
            explanation,
            assets,
            render_errors,
            "explanation"
        )

        if not question_html.strip():
            errors.append(
                f"Câu {number}: nội dung câu hỏi đang trống."
            )
            continue

        questions.append({
            "question": question_html,
            "option_a": option_html[0],
            "option_b": option_html[1],
            "option_c": option_html[2],
            "option_d": option_html[3],
            "answer": answer,
            "explanation": explanation_html,
            "source_tex": source_tex,
            "assets": assets,
            "render_errors": render_errors,
        })

        for warning in render_errors:
            errors.append(
                f"Câu {number}: {warning}"
            )

    return questions, errors
