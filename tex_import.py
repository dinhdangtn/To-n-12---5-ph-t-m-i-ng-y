
import re


def _read_group(text, start):
    """Đọc nội dung trong cặp ngoặc nhọn, hỗ trợ ngoặc lồng nhau."""
    if start >= len(text) or text[start] != "{":
        return None, start

    depth = 0
    i = start
    while i < len(text):
        char = text[i]

        # Bỏ qua ký tự được escape, ví dụ \{ hoặc \}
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
    """Tìm lệnh LaTeX, tránh nhầm với lệnh có tên dài hơn."""
    pattern = re.compile(
        r"(?<!\\)\\"
        + re.escape(command)
        + r"(?![A-Za-z@])"
    )
    match = pattern.search(text, start)
    return match.start() if match else -1


def _clean_latex(text):
    """Chuẩn hóa khoảng trắng nhưng giữ lại công thức LaTeX."""
    text = re.sub(r"(?<!\\)%[^\n]*", "", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text.strip()


def _extract_choices(text):
    """Đọc bốn phương án trong lệnh \\choice."""
    pos = _find_command(text, "choice")
    if pos < 0:
        return [], None

    pos += len(r"\choice")
    choices = []
    correct_index = None

    while pos < len(text):
        while pos < len(text) and text[pos].isspace():
            pos += 1

        # Bỏ qua chú thích LaTeX giữa các phương án
        if pos < len(text) and text[pos] == "%":
            newline = text.find("\n", pos)
            if newline < 0:
                break
            pos = newline + 1
            continue

        if pos >= len(text) or text[pos] != "{":
            break

        content, next_pos = _read_group(text, pos)
        if content is None:
            break

        is_correct = _find_command(content, "True") >= 0
        content = re.sub(
            r"(?<!\\)\\True(?![A-Za-z@])", "", content
        )
        content = _clean_latex(content)

        choices.append(content)

        if is_correct:
            if correct_index is not None:
                return choices, "multiple_correct"
            correct_index = len(choices) - 1

        pos = next_pos

        if len(choices) >= 4:
            break

    return choices, correct_index


def parse_ex_test(raw):
    """
    Đọc câu hỏi trắc nghiệm dạng:

    \\begin{ex}
    Nội dung câu hỏi
    \\choice
    {Phương án A}
    {\\True Phương án B}
    {Phương án C}
    {Phương án D}
    \\loigiai{Lời giải}
    \\end{ex}

    Trả về (questions, errors).
    """
    questions = []
    errors = []

    if not isinstance(raw, str) or not raw.strip():
        return questions, ["File LaTeX trống."]

    # Tách các môi trường ex; không bắt buộc có phần khai báo đầu file
    pattern = re.compile(
        r"\\begin\s*\{\s*ex\s*\}(.*?)"
        r"\\end\s*\{\s*ex\s*\}",
        re.DOTALL
    )
    blocks = list(pattern.finditer(raw))

    if not blocks:
        return questions, [
            "Không tìm thấy câu hỏi dạng \\begin{ex}...\\end{ex}."
        ]

    for number, match in enumerate(blocks, start=1):
        block = match.group(1).strip()

        try:
            choice_pos = _find_command(block, "choice")
            if choice_pos < 0:
                errors.append(f"Câu {number}: không tìm thấy lệnh \\choice.")
                continue

            question_text = _clean_latex(block[:choice_pos])
            choice_section = block[choice_pos:]
            choices, correct_index = _extract_choices(choice_section)

            if not question_text:
                errors.append(f"Câu {number}: nội dung câu hỏi trống.")
                continue

            if len(choices) != 4:
                errors.append(
                    f"Câu {number}: cần đúng 4 phương án, "
                    f"nhưng đọc được {len(choices)}."
                )
                continue

            if correct_index == "multiple_correct":
                errors.append(
                    f"Câu {number}: có nhiều hơn một phương án chứa \\True."
                )
                continue

            if correct_index is None:
                errors.append(
                    f"Câu {number}: chưa đánh dấu đáp án đúng bằng \\True."
                )
                continue

            explanation = ""
            solution_pos = _find_command(block, "loigiai")
            if solution_pos >= 0:
                brace_pos = solution_pos + len(r"\loigiai")
                while (
                    brace_pos < len(block)
                    and block[brace_pos].isspace()
                ):
                    brace_pos += 1

                if brace_pos < len(block) and block[brace_pos] == "{":
                    solution, _ = _read_group(block, brace_pos)
                    if solution is not None:
                        explanation = _clean_latex(solution)

            questions.append({
                "question": question_text,
                "option_a": choices[0],
                "option_b": choices[1],
                "option_c": choices[2],
                "option_d": choices[3],
                "answer": "ABCD"[correct_index],
                "explanation": explanation,
            })

        except Exception as exc:
            errors.append(f"Câu {number}: không xử lý được ({exc}).")

    return questions, errors
