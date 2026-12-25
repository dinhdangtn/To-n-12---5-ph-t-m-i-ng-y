
"""Parse ex_test LaTeX questions and extract visual environments to PNG assets.

A question is accepted only when every visual fragment in its question,
options and explanation has been rendered successfully to PNG.
"""

import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from tex_renderer import render_latex_to_png


ASSET_MARKER_PREFIX = "@@TOAN12_ASSET_@"


# =========================================================
# HÀM CƠ BẢN
# =========================================================

def extract_braced_content(
    text: str,
    start: int
) -> Tuple[Optional[str], int]:
    """Đọc một nhóm {...}, có xét ngoặc nhọn lồng nhau."""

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
    """Tìm các đối số {...} của một lệnh LaTeX."""

    results = []

    pattern = re.compile(
        r"\\" + re.escape(command) + r"\b"
    )

    for match in pattern.finditer(text):
        pos = skip_whitespace(text, match.end())

        if pos < len(text) and text[pos] == "{":
            content, end = extract_braced_content(text, pos)

            if content is not None:
                results.append(
                    (content, match.start(), end)
                )

    return results


def strip_tex_comments(text: str) -> str:
    """Loại bỏ comment LaTeX, giữ lại dấu % được escape."""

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

    text = re.sub(
        r"\\displaystyle\s*",
        r"\\displaystyle ",
        text
    )

    text = re.sub(
        r"\\overrightarrow\s*\{([^{}]+)\}",
        r"\\vec{\1}",
        text
    )

    return text.strip()


def normalize_answer_marker(text: str) -> str:
    return re.sub(
        r"\\True\b\s*",
        "",
        text
    ).strip()


# =========================================================
# TÌM MÔI TRƯỜNG HÌNH VẼ / BẢNG
# =========================================================

def _find_environment_end(
    text: str,
    env_name: str,
    body_start: int
):
    """Tìm lệnh end tương ứng, có xét môi trường lồng nhau."""

    token_re = re.compile(
        r"\\(begin|end)\s*\{\s*"
        + re.escape(env_name)
        + r"\s*\}",
        flags=re.I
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
    """Biên dịch một hình/bảng thành PNG."""

    try:
        png_bytes = render_latex_to_png(source)

    except Exception as exc:
        message = str(exc).replace("\n", " ")[:350]

        errors.append(
            f"{field_name}: không chuyển được hình/bảng thành PNG "
            f"({message})"
        )

        return None

    marker = (
        f"{ASSET_MARKER_PREFIX}"
        f"{uuid.uuid4().hex}@@"
    )

    assets.append({
        "marker": marker,
        "png_bytes": png_bytes,
        "layout": "block",
        "alt_text": alt or "Hình minh họa",
        "source_latex": source,
        "field_name": field_name,
    })

    return marker


def _process_visuals(
    text: str,
    assets: List[Dict[str, Any]],
    errors: List[str],
    field_name: str
) -> str:
    """Chuyển tất cả TikZ và bảng được hỗ trợ thành PNG."""

    if not text:
        return ""

    text = remove_center_environment(text)

    output = []
    cursor = 0

    begin_re = re.compile(
        r"\\begin\s*\{\s*"
        r"(tikzpicture|tabular\*?|tabularx)"
        r"\s*\}",
        flags=re.I
    )

    while True:
        match = begin_re.search(text, cursor)

        if not match:
            output.append(text[cursor:])
            break

        env_name = re.sub(
            r"\s+",
            "",
            match.group(1)
        )

        end_info = _find_environment_end(
            text,
            env_name,
            match.end()
        )

        if not end_info:
            output.append(text[cursor:])
            errors.append(
                f"{field_name}: môi trường {env_name} "
                "không có lệnh đóng tương ứng."
            )
            break

        end_start, end_after = end_info

        output.append(
            text[cursor:match.start()]
        )

        fragment = text[match.start():end_after]

        marker = _compile_asset(
            fragment,
            assets,
            errors,
            field_name,
            alt=(
                "Bảng"
                if env_name.lower().startswith("tabular")
                else "Hình minh họa"
            )
        )

        # Nếu lỗi, giữ nguyên mã nguồn tạm thời.
        # parse_ex_test sẽ loại toàn bộ câu sau khi kiểm tra errors.
        output.append(
            marker if marker else fragment
        )

        cursor = end_after

    return "".join(output)


# =========================================================
# XỬ LÝ \immini
# =========================================================

def _extract_immini(text: str, search_from: int = 0):
    """
    Tìm một cấu trúc hoàn chỉnh:

    \\immini{nội dung bên trái}{nội dung bên phải}

    Trả về:
    left, right, vị trí bắt đầu, vị trí kết thúc.
    """

    match = re.search(
        r"\\immini\b",
        text[search_from:]
    )

    if not match:
        return None

    command_start = search_from + match.start()
    command_end = search_from + match.end()

    pos = skip_whitespace(
        text,
        command_end
    )

    if pos >= len(text) or text[pos] != "{":
        return None

    left, left_end = extract_braced_content(
        text,
        pos
    )

    if left is None:
        return None

    pos2 = skip_whitespace(
        text,
        left_end
    )

    if pos2 >= len(text) or text[pos2] != "{":
        return None

    right, right_end = extract_braced_content(
        text,
        pos2
    )

    if right is None:
        return None

    return (
        left,
        right,
        command_start,
        right_end
    )


def _process_immini(
    text: str,
    assets: List[Dict[str, Any]],
    errors: List[str],
    field_name: str
) -> str:
    """
    Chuyển tất cả cấu trúc immini thành bố cục hai cột.

    Cột trái: nội dung.
    Cột phải: hình PNG.
    """

    if not text:
        return ""

    output = []
    cursor = 0

    while True:

        extracted = _extract_immini(
            text,
            cursor
        )

        if not extracted:
            output.append(text[cursor:])
            break

        left, right, start, end = extracted

        output.append(
            text[cursor:start]
        )

        right_clean = remove_center_environment(
            right
        ).strip()

        marker = _compile_asset(
            right_clean,
            assets,
            errors,
            field_name,
            alt="Hình minh họa"
        )

        left_html = _process_visuals(
            left.strip(),
            assets,
            errors,
            field_name
        )

        if marker:

            replacement = (
                '<div class="immini-layout">'
                '<div class="immini-text">'
                + left_html +
                '</div>'
                '<div class="immini-figure">'
                + marker +
                '</div>'
                '</div>'
            )

        else:
            replacement = (
                '<div class="immini-layout">'
                '<div class="immini-text">'
                + left_html +
                '</div>'
                '<div class="immini-figure">'
                + right_clean +
                '</div>'
                '</div>'
            )

        output.append(replacement)

        cursor = end

    return "".join(output)


# =========================================================
# XỬ LÝ NỘI DUNG MỘT TRƯỜNG
# =========================================================

def prepare_content(
    text: str,
    assets=None,
    errors=None,
    field_name="question"
) -> str:

    if not text:
        return ""

    if assets is None:
        assets = []

    if errors is None:
        errors = []

    text = normalize_math(text)

    text = remove_center_environment(text)

    # Xử lý immini trước.
    text = _process_immini(
        text,
        assets,
        errors,
        field_name
    )

    # Xử lý TikZ/bảng độc lập còn lại.
    text = _process_visuals(
        text,
        assets,
        errors,
        field_name
    )

    return text.strip()


# =========================================================
# PHÂN TÍCH 4 PHƯƠNG ÁN
# =========================================================

def parse_choice_options(content: str):
    """
    Đọc đúng 4 phương án và xác định duy nhất một \\True.
    Dừng ngay sau phương án thứ tư.
    """

    options = []
    i = 0

    while i < len(content) and len(options) < 4:

        i = skip_whitespace(
            content,
            i
        )

        if i >= len(content):
            break

        if content[i] != "{":
            i += 1
            continue

        option, end = extract_braced_content(
            content,
            i
        )

        if option is None:
            break

        options.append(
            option.strip()
        )

        i = end

    if len(options) != 4:
        return (
            None,
            None,
            f"\\choice cần đúng 4 phương án, "
            f"hiện tìm thấy {len(options)}."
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
            "Mỗi câu trắc nghiệm phải có đúng "
            "một phương án chứa \\True."
        )

    return (
        cleaned_options,
        correct[0],
        None
    )


# =========================================================
# TẠO NỘI DUNG CÂU CÓ \immini VÀ \choice NẰM BÊN TRONG
# =========================================================

def _make_immini_question(
    block: str,
    choice_start: int,
    left: str,
    right: str,
    immini_start: int,
    immini_end: int,
    assets: List[Dict[str, Any]],
    render_errors: List[str]
):
    """
    Xử lý cấu trúc:

    \\immini{
        Nội dung câu hỏi
        \\choice
        {A}{B}{C}{D}
    }{
        TikZ
    }
    """

    prompt = left[:choice_start].strip()

    prefix = block[:immini_start]
    suffix = block[immini_end:]

    prefix_html = prepare_content(
        prefix,
        assets,
        render_errors,
        "question"
    )

    prompt_html = prepare_content(
        prompt,
        assets,
        render_errors,
        "question"
    )

    right_clean = remove_center_environment(
        right
    ).strip()

    marker = _compile_asset(
        right_clean,
        assets,
        render_errors,
        "question",
        alt="Hình minh họa"
    )

    if marker:

        layout_html = (
            '<div class="immini-layout">'
            '<div class="immini-text">'
            + prompt_html +
            '</div>'
            '<div class="immini-figure">'
            + marker +
            '</div>'
            '</div>'
        )

    else:

        layout_html = (
            '<div class="immini-layout">'
            '<div class="immini-text">'
            + prompt_html +
            '</div>'
            '<div class="immini-figure">'
            + right_clean +
            '</div>'
            '</div>'
        )

    suffix_html = prepare_content(
        suffix,
        assets,
        render_errors,
        "question"
    )

    return (
        prefix_html
        + layout_html
        + suffix_html
    )


# =========================================================
# HÀM CHÍNH
# =========================================================

def parse_ex_test(raw: str):
    """
    Phân tích file ex_test.

    Hỗ trợ:
      - Câu hỏi trắc nghiệm 4 phương án.
      - \\immini có \\choice nằm trong đối số thứ nhất.
      - \\immini có \\choice nằm ngoài.
      - TikZ.
      - tabular, tabular*, tabularx.
      - Hình/bảng trong câu hỏi, phương án và lời giải.

    QUY TẮC QUAN TRỌNG:
      Nếu bất kỳ hình/bảng nào không chuyển thành PNG,
      toàn bộ câu hỏi đó sẽ bị loại.

    Các câu hợp lệ khác vẫn được giữ lại.
    """

    questions = []
    errors = []

    if not isinstance(raw, str) or not raw.strip():
        return [], [
            "File LaTeX đang trống."
        ]

    source = strip_tex_comments(raw)

    ex_pattern = re.compile(
        r"\\begin\s*\{\s*ex\s*\}"
        r"(.*?)"
        r"\\end\s*\{\s*ex\s*\}",
        re.DOTALL
    )

    blocks = list(
        ex_pattern.finditer(source)
    )

    if not blocks:
        return [], [
            "Không tìm thấy câu hỏi trong môi trường "
            "\\begin{ex} ... \\end{ex}."
        ]

    for number, match in enumerate(blocks, start=1):

        block = match.group(1).strip()
        source_tex = match.group(0)

        # -------------------------------------------------
        # TÌM LỜI GIẢI
        # -------------------------------------------------

        explanations = find_command_groups(
            block,
            "loigiai"
        )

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

        explanation_start = (
            explanation_group[1]
            if explanation_group
            else len(block)
        )

        body = block[:explanation_start]

        # -------------------------------------------------
        # KIỂM TRA CẤU TRÚC immini
        # -------------------------------------------------

        has_immini = bool(
            re.search(r"\\immini\b", body)
        )

        immini = _extract_immini(body)

        if has_immini and not immini:

            errors.append(
                f"Câu {number}: Cấu trúc \\immini "
                "không đầy đủ hoặc thiếu dấu ngoặc nhọn. "
                "Câu hỏi đã bị bỏ qua."
            )

            continue

        assets = []
        render_errors = []

        # -------------------------------------------------
        # TRƯỜNG HỢP CÓ immini
        # -------------------------------------------------

        if immini:

            (
                left,
                right,
                immini_start,
                immini_end
            ) = immini

            choice_match_left = re.search(
                r"\\choice\b",
                left
            )

            # .............................................
            # choice nằm bên trong đối số thứ nhất
            # .............................................

            if choice_match_left:

                options_content = left[
                    choice_match_left.end():
                ]

                options, answer, choice_error = (
                    parse_choice_options(
                        options_content
                    )
                )

                if choice_error:

                    errors.append(
                        f"Câu {number}: {choice_error}"
                    )

                    continue

                question_html = _make_immini_question(
                    body,
                    choice_match_left.start(),
                    left,
                    right,
                    immini_start,
                    immini_end,
                    assets,
                    render_errors
                )

            # .............................................
            # choice nằm bên ngoài immini
            # .............................................

            else:

                choice_match = re.search(
                    r"\\choice\b",
                    body
                )

                if not choice_match:

                    errors.append(
                        f"Câu {number}: "
                        "Không tìm thấy lệnh \\choice."
                    )

                    continue

                question_source = body[
                    :choice_match.start()
                ]

                options_content = body[
                    choice_match.end():
                ]

                options, answer, choice_error = (
                    parse_choice_options(
                        options_content
                    )
                )

                if choice_error:

                    errors.append(
                        f"Câu {number}: {choice_error}"
                    )

                    continue

                question_html = prepare_content(
                    question_source,
                    assets,
                    render_errors,
                    "question"
                )

        # -------------------------------------------------
        # TRƯỜNG HỢP KHÔNG CÓ immini
        # -------------------------------------------------

        else:

            choice_match = re.search(
                r"\\choice\b",
                body
            )

            if not choice_match:

                errors.append(
                    f"Câu {number}: "
                    "Không tìm thấy lệnh \\choice."
                )

                continue

            question_source = body[
                :choice_match.start()
            ]

            options_content = body[
                choice_match.end():
            ]

            options, answer, choice_error = (
                parse_choice_options(
                    options_content
                )
            )

            if choice_error:

                errors.append(
                    f"Câu {number}: {choice_error}"
                )

                continue

            question_html = prepare_content(
                question_source,
                assets,
                render_errors,
                "question"
            )

        # -------------------------------------------------
        # XỬ LÝ 4 PHƯƠNG ÁN
        # -------------------------------------------------

        option_html = []

        for letter, option in zip(
            "ABCD",
            options
        ):

            option_html.append(
                prepare_content(
                    option,
                    assets,
                    render_errors,
                    f"option_{letter.lower()}"
                )
            )

        # -------------------------------------------------
        # XỬ LÝ LỜI GIẢI
        # -------------------------------------------------

        explanation_html = prepare_content(
            explanation,
            assets,
            render_errors,
            "explanation"
        )

        # -------------------------------------------------
        # QUY TẮC LOẠI CÂU NẾU CÓ BẤT KỲ LỖI HÌNH/BẢNG
        # -------------------------------------------------

        if render_errors:

            error_details = "; ".join(
                render_errors
            )

            errors.append(
                f"Câu {number}: Không chuyển được "
                "một hoặc nhiều hình/bảng sang PNG. "
                "Toàn bộ câu hỏi đã bị bỏ qua. "
                f"Chi tiết: {error_details}"
            )

            # Không đưa câu này vào questions.
            continue

        # -------------------------------------------------
        # KIỂM TRA NỘI DUNG
        # -------------------------------------------------

        if not question_html.strip():

            errors.append(
                f"Câu {number}: Nội dung câu hỏi đang trống."
            )

            continue

        # -------------------------------------------------
        # LƯU CÂU HỢP LỆ
        # -------------------------------------------------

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
            "render_errors": [],
        })

    return questions, errors
