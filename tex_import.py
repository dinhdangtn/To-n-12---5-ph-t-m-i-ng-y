
import re


# ============================================================
# ĐỌC CẤU TRÚC LATEX
# ============================================================

def _read_group(text, start):
    """Đọc nội dung trong cặp ngoặc nhọn, hỗ trợ ngoặc lồng nhau."""
    if start >= len(text) or text[start] != "{":
        return None, start

    depth = 0
    i = start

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
                return text[start + 1:i], i + 1

        i += 1

    return None, len(text)


def _find_command(text, command, start=0):
    """Tìm đúng lệnh LaTeX, không nhầm với lệnh có tên dài hơn."""
    pattern = re.compile(
        r"(?<!\\)\\"
        + re.escape(command)
        + r"(?![A-Za-z@])"
    )

    match = pattern.search(text, start)
    return match.start() if match else -1


def _skip_spaces_and_comments(text, pos):
    """Bỏ qua khoảng trắng và chú thích LaTeX."""
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue

        if text[pos] == "%":
            newline = text.find("\n", pos)

            if newline < 0:
                return len(text)

            pos = newline + 1
            continue

        break

    return pos


def _read_optional_argument(text, pos):
    """Đọc đối số tùy chọn dạng [ ... ], có hỗ trợ ngoặc lồng."""
    pos = _skip_spaces_and_comments(text, pos)

    if pos >= len(text) or text[pos] != "[":
        return None, pos

    depth = 0
    i = pos

    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue

        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1

            if depth == 0:
                return text[pos + 1:i], i + 1

        i += 1

    return None, len(text)


# ============================================================
# CHUẨN HÓA LATEX
# ============================================================

def _normalize_math_content(text):
    """Chuẩn hóa các cú pháp toán học theo quy ước của phần mềm."""

    # Chuyển véc-tơ dạng mũi tên thành \vec.
    text = re.sub(
        r"\\overrightarrow\s*\{",
        r"\\vec{",
        text
    )

    # Thêm \displaystyle trước \int nếu chưa có.
    text = re.sub(
        r"(?<![A-Za-z])\\int\b",
        r"\\displaystyle\\int",
        text
    )

    # Tránh lặp \displaystyle nếu đã có sẵn.
    text = re.sub(
        r"(?:\\displaystyle\s*){2,}\\int",
        r"\\displaystyle\\int",
        text
    )

    # Chuẩn hóa vi phân dx, dy, dt, ... thành \mathrm{\,d}x.
    # Không sửa các lệnh LaTeX có tên bắt đầu bằng d.
    text = re.sub(
        r"\\mathrm\s*\{\s*d\s*\}\s*([A-Za-z])",
        r"\\mathrm{\\,d}\1",
        text
    )

    text = re.sub(
        r"(?<![A-Za-z\\])d([a-zA-Z])\b",
        r"\\mathrm{\\,d}\1",
        text
    )

    # Chuyển e thành \mathrm{e} trong vùng công thức.
    # Không thay chữ e nằm trong tên lệnh LaTeX.
    text = re.sub(
        r"(?<![A-Za-z\\])e(?![A-Za-z])",
        r"\\mathrm{e}",
        text
    )

    # Chuẩn hóa hệ phương trình aligned đơn giản thành \heva.
    # Chỉ chuyển đổi khi nội dung là hệ dạng nhiều dòng.
    def convert_aligned(match):
        content = match.group(1).strip()

        if r"\begin{aligned}" in content:
            return match.group(0)

        rows = re.split(r"\\\\", content)
        rows = [row.strip() for row in rows if row.strip()]

        if len(rows) < 2:
            return match.group(0)

        # Không tự chuyển nếu hệ có cấu trúc căn chỉnh phức tạp.
        if any(r"\begin{" in row or r"\end{" in row for row in rows):
            return match.group(0)

        return r"\heva{" + r" \\ ".join(rows) + "}"

    text = re.sub(
        r"\\left\s*\\\s*\{\s*"
        r"\\begin\s*\{\s*aligned\s*\}"
        r"(.*?)"
        r"\\end\s*\{\s*aligned\s*\}"
        r"\s*\\right\s*\.",
        convert_aligned,
        text,
        flags=re.DOTALL
    )

    return text


def _normalize_latex(text):
    """
    Chuẩn hóa LaTeX trong nội dung câu hỏi.

    Chỉ xử lý công thức nằm giữa $...$, $$...$$,
    \\(...\\) hoặc \\[...\\].
    """
    if not text:
        return ""

    # Chuẩn hóa khoảng trắng và bỏ chú thích LaTeX.
    text = re.sub(r"(?<!\\)%[^\n]*", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Chuẩn hóa công thức trong dấu $...$.
    def normalize_dollar_math(match):
        delimiter = match.group(1)
        content = match.group(2)
        return delimiter + _normalize_math_content(content) + delimiter

    text = re.sub(
        r"(\$\$?)(.*?)(\1)",
        lambda m: (
            m.group(1)
            + _normalize_math_content(m.group(2))
            + m.group(3)
        ),
        text,
        flags=re.DOTALL
    )

    # Chuẩn hóa công thức dạng \( ... \) và \[ ... \].
    text = re.sub(
        r"(\\\()(.*?)(\\\))",
        lambda m: (
            m.group(1)
            + _normalize_math_content(m.group(2))
            + m.group(3)
        ),
        text,
        flags=re.DOTALL
    )

    text = re.sub(
        r"(\\\[)(.*?)(\\\])",
        lambda m: (
            m.group(1)
            + _normalize_math_content(m.group(2))
            + m.group(3)
        ),
        text,
        flags=re.DOTALL
    )

    # Chuẩn hóa dấu : trong phương trình mặt phẳng, đường thẳng
    # chưa tự động thay đổi tại đây vì cần xác định ngữ cảnh cụ thể.

    return text.strip()


def _clean_latex(text):
    """Làm sạch nội dung nhưng giữ lại cấu trúc LaTeX."""
    return _normalize_latex(text)


# ============================================================
# ĐỌC LỜI GIẢI
# ============================================================

def _extract_solution(block):
    """Lấy nội dung trong \\loigiai{...} nếu có."""
    pos = _find_command(block, "loigiai")

    if pos < 0:
        return ""

    brace_pos = pos + len(r"\loigiai")
    brace_pos = _skip_spaces_and_comments(block, brace_pos)

    if brace_pos >= len(block) or block[brace_pos] != "{":
        return ""

    solution, _ = _read_group(block, brace_pos)

    if solution is None:
        return ""

    return _clean_latex(solution)


# ============================================================
# ĐỌC CÂU TRẮC NGHIỆM 4 PHƯƠNG ÁN
# ============================================================

def _extract_choices(text):
    """Đọc bốn phương án trong lệnh \\choice."""
    pos = _find_command(text, "choice")

    if pos < 0:
        return [], None

    pos += len(r"\choice")
    choices = []
    correct_index = None

    while pos < len(text):
        pos = _skip_spaces_and_comments(text, pos)

        if pos >= len(text) or text[pos] != "{":
            break

        content, next_pos = _read_group(text, pos)

        if content is None:
            break

        is_correct = _find_command(content, "True") >= 0

        content = re.sub(
            r"(?<!\\)\\True(?![A-Za-z@])",
            "",
            content
        )

        content = _clean_latex(content).strip()

        # Bỏ dấu chấm câu ở cuối phương án, không sửa dấu chấm
        # nằm trong công thức hoặc nội dung bên trong.
        content = re.sub(r"\s*\.\s*$", "", content)

        choices.append(content)

        if is_correct:
            if correct_index is not None:
                return choices, "multiple_correct"

            correct_index = len(choices) - 1

        pos = next_pos

        if len(choices) >= 4:
            break

    return choices, correct_index


# ============================================================
# ĐỌC CÂU TRẮC NGHIỆM ĐÚNG - SAI
# ============================================================

def _extract_true_false(text):
    """
    Đọc bốn ý trong \\choiceTF.

    Quy ước:
    - Có \\True: ý đúng.
    - Không có \\True: ý sai.
    """
    pos = _find_command(text, "choiceTF")

    if pos < 0:
        return [], []

    pos += len(r"\choiceTF")

    statements = []
    answers = []

    while pos < len(text):
        pos = _skip_spaces_and_comments(text, pos)

        if pos >= len(text) or text[pos] != "{":
            break

        content, next_pos = _read_group(text, pos)

        if content is None:
            break

        is_true = _find_command(content, "True") >= 0

        content = re.sub(
            r"(?<!\\)\\True(?![A-Za-z@])",
            "",
            content
        )

        content = _clean_latex(content).strip()
        content = re.sub(r"\s*\.\s*$", "", content)

        statements.append(content)
        answers.append("Đúng" if is_true else "Sai")

        pos = next_pos

        if len(statements) >= 4:
            break

    return statements, answers


# ============================================================
# NHẬN DIỆN HÌNH VẼ
# ============================================================

def _replace_figures_with_placeholder(text):
    """
    Thay môi trường hình vẽ TikZ và lệnh includegraphics bằng
    dòng đánh dấu để người dùng bổ sung hình sau.

    Nội dung bảng biến thiên hoặc dữ liệu khác trong câu vẫn
    được giữ nguyên nếu không nằm trong các cấu trúc này.
    """
    placeholder = r"\textbf{HÌNH Ở ĐÂY}"

    text = re.sub(
        r"\\begin\s*\{\s*tikzpicture\s*\}.*?"
        r"\\end\s*\{\s*tikzpicture\s*\}",
        placeholder,
        text,
        flags=re.DOTALL
    )

    text = re.sub(
        r"\\includegraphics(?:\s*\[[^\]]*\])?"
        r"\s*\{[^{}]*\}",
        placeholder,
        text
    )

    return text


# ============================================================
# PHÂN TÍCH MỘT CÂU EX
# ============================================================

def _parse_ex_block(block, number):
    """Phân tích một môi trường ex thành dữ liệu câu hỏi."""

    solution = _extract_solution(block)

    # --------------------------------------------------------
    # Câu trả lời ngắn
    # Hỗ trợ cả \\shortans và lỗi gõ \\shorans.
    # --------------------------------------------------------
    short_pos = _find_command(block, "shortans")

    if short_pos < 0:
        short_pos = _find_command(block, "shorans")

    if short_pos >= 0:
        question_text = block[:short_pos].strip()

        arg_pos = short_pos + (
            len(r"\shortans")
            if _find_command(block, "shortans") >= 0
            else len(r"\shorans")
        )

        _, arg_pos = _read_optional_argument(block, arg_pos)
        arg_pos = _skip_spaces_and_comments(block, arg_pos)

        answer_text = ""

        if arg_pos < len(block) and block[arg_pos] == "{":
            answer_text, _ = _read_group(block, arg_pos)

        question_text = _replace_figures_with_placeholder(question_text)

        if not question_text:
            raise ValueError("nội dung câu hỏi trống")

        return {
            "question_type": "short_answer",
            "question": _clean_latex(question_text),
            "option_a": "",
            "option_b": "",
            "option_c": "",
            "option_d": "",
            "answer": _clean_latex(answer_text or ""),
            "short_answer": _clean_latex(answer_text or ""),
            "true_false_answers": [],
            "explanation": solution,
        }

    # --------------------------------------------------------
    # Câu đúng - sai
    # --------------------------------------------------------
    tf_pos = _find_command(block, "choiceTF")

    if tf_pos >= 0:
        question_text = block[:tf_pos].strip()
        statements, answers = _extract_true_false(block[tf_pos:])

        if not question_text:
            raise ValueError("nội dung câu hỏi trống")

        if len(statements) != 4:
            raise ValueError(
                f"cần đúng 4 ý đúng-sai, nhưng đọc được {len(statements)}"
            )

        question_text = _replace_figures_with_placeholder(question_text)

        return {
            "question_type": "true_false",
            "question": _clean_latex(question_text),
            "option_a": statements[0],
            "option_b": statements[1],
            "option_c": statements[2],
            "option_d": statements[3],
            "answer": "|".join(answers),
            "short_answer": "",
            "true_false_answers": answers,
            "explanation": solution,
        }

    # --------------------------------------------------------
    # Câu trắc nghiệm bốn phương án
    # --------------------------------------------------------
    choice_pos = _find_command(block, "choice")

    if choice_pos >= 0:
        question_text = block[:choice_pos].strip()
        choices, correct_index = _extract_choices(block[choice_pos:])

        if not question_text:
            raise ValueError("nội dung câu hỏi trống")

        if len(choices) != 4:
            raise ValueError(
                f"cần đúng 4 phương án, nhưng đọc được {len(choices)}"
            )

        if correct_index == "multiple_correct":
            raise ValueError("có nhiều hơn một phương án chứa \\True")

        if correct_index is None:
            raise ValueError("chưa đánh dấu đáp án đúng bằng \\True")

        question_text = _replace_figures_with_placeholder(question_text)

        return {
            "question_type": "multiple_choice",
            "question": _clean_latex(question_text),
            "option_a": choices[0],
            "option_b": choices[1],
            "option_c": choices[2],
            "option_d": choices[3],
            "answer": "ABCD"[correct_index],
            "short_answer": "",
            "true_false_answers": [],
            "explanation": solution,
        }

    raise ValueError(
        "không tìm thấy \\choice, \\choiceTF hoặc \\shortans"
    )


# ============================================================
# PHÂN TÍCH CÂU TỰ LUẬN
# ============================================================

def _parse_bt_block(block, number):
    """Phân tích môi trường bt thành câu tự luận."""

    solution = _extract_solution(block)

    # Loại phần lời giải khỏi đề bài.
    solution_pos = _find_command(block, "loigiai")

    if solution_pos >= 0:
        question_text = block[:solution_pos].strip()
    else:
        question_text = block.strip()

    if not question_text:
        raise ValueError("nội dung đề bài tự luận trống")

    question_text = _replace_figures_with_placeholder(question_text)

    return {
        "question_type": "essay",
        "question": _clean_latex(question_text),
        "option_a": "",
        "option_b": "",
        "option_c": "",
        "option_d": "",
        "answer": "",
        "short_answer": "",
        "true_false_answers": [],
        "explanation": solution,
    }


# ============================================================
# HÀM PHÂN TÍCH CHÍNH
# ============================================================

def parse_ex_test(raw):
    """
    Phân tích file LaTeX, hỗ trợ:

    1. Trắc nghiệm 4 phương án:
       \\begin{ex} ... \\choice ... \\end{ex}

    2. Trắc nghiệm đúng - sai:
       \\begin{ex} ... \\choiceTF ... \\end{ex}

    3. Trả lời ngắn:
       \\begin{ex} ... \\shortans[0]{...} ... \\end{ex}

    4. Tự luận:
       \\begin{bt} ... \\loigiai{...} ... \\end{bt}

    Trả về (questions, errors).

    Mỗi câu vẫn có các trường cũ:
    question, option_a, option_b, option_c, option_d,
    answer, explanation.

    Các trường bổ sung:
    question_type, short_answer, true_false_answers.
    """

    questions = []
    errors = []

    if not isinstance(raw, str) or not raw.strip():
        return questions, ["File LaTeX trống."]

    # Nhận diện cả môi trường ex và bt.
    pattern = re.compile(
        r"\\begin\s*\{\s*(ex|bt)\s*\}(.*?)"
        r"\\end\s*\{\s*\1\s*\}",
        re.DOTALL
    )

    blocks = list(pattern.finditer(raw))

    if not blocks:
        return questions, [
            "Không tìm thấy môi trường "
            "\\begin{ex}...\\end{ex} hoặc \\begin{bt}...\\end{bt}."
        ]

    for number, match in enumerate(blocks, start=1):
        env_name = match.group(1)
        block = match.group(2).strip()

        try:
            if env_name == "ex":
                question = _parse_ex_block(block, number)
            else:
                question = _parse_bt_block(block, number)

            question["source_number"] = number
            questions.append(question)

        except Exception as exc:
            errors.append(f"Câu {number}: {exc}.")

    if not questions and not errors:
        errors.append("Không đọc được câu hỏi nào trong file.")

    return questions, errors
