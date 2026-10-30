import re


def extract_braced_content(text, start):
    """
    Đọc nội dung trong cặp ngoặc nhọn cân bằng, hỗ trợ ngoặc lồng nhau.
    start là vị trí của dấu { mở đầu.
    Trả về (nội_dung, vị_trí_sau_dấu_đóng).
    """
    if start >= len(text) or text[start] != '{':
        return None, start

    depth = 0
    i = start
    content_start = start + 1

    while i < len(text):
        char = text[i]

        if char == '\\':
            # Bỏ qua ký tự được escape, ví dụ \{ hoặc \}
            i += 2
            continue

        if char == '{':
            depth += 1

        elif char == '}':
            depth -= 1

            if depth == 0:
                return text[content_start:i], i + 1

        i += 1

    return None, start


def find_command_groups(text, command):
    """
    Tìm các nhóm ngoặc nhọn ngay sau một lệnh LaTeX.
    Trả về danh sách:
        (nội_dung, vị_trí_bắt_đầu, vị_trí_kết_thúc)
    """
    results = []

    pattern = re.compile(
        r'\\' + re.escape(command) + r'\b'
    )

    for match in pattern.finditer(text):
        pos = match.end()

        while pos < len(text) and text[pos].isspace():
            pos += 1

        if pos >= len(text) or text[pos] != '{':
            continue

        content, end = extract_braced_content(
            text,
            pos
        )

        if content is not None:
            results.append(
                (
                    content,
                    match.start(),
                    end
                )
            )

    return results


def strip_tex_comments(text):
    """
    Loại bỏ comment LaTeX nhưng giữ nguyên dấu % đã escape là \\%.
    """
    cleaned = []

    for line in text.splitlines():
        output = []
        i = 0

        while i < len(line):

            if (
                line[i] == '%'
                and (
                    i == 0
                    or line[i - 1] != '\\'
                )
            ):
                break

            output.append(line[i])
            i += 1

        cleaned.append(
            ''.join(output)
        )

    return '\n'.join(cleaned)


def normalize_tikz(text):
    """
    Chuẩn hóa nhẹ môi trường TikZ.

    Mục tiêu:
    - Giữ nguyên toàn bộ nội dung tikzpicture.
    - Không để môi trường center bao quanh TikZ.
    - Không thay đổi các lệnh TikZ bên trong.
    - Không chuyển TikZ thành HTML tại bước import.

    Ví dụ:

        \\begin{center}
        \\begin{tikzpicture}
        ...
        \\end{tikzpicture}
        \\end{center}

    sẽ thành:

        \\begin{tikzpicture}
        ...
        \\end{tikzpicture}

    Các phần nội dung khác được giữ nguyên.
    """

    if not text:
        return text

    # Chỉ xử lý khi thực sự có tikzpicture.
    if (
        '\\begin{tikzpicture}' not in text
        or '\\end{tikzpicture}' not in text
    ):
        return text

    # Xóa center mở/đóng.
    # Không đụng vào nội dung bên trong tikzpicture.
    text = re.sub(
        r'\\begin\s*\{\s*center\s*\}',
        '',
        text
    )

    text = re.sub(
        r'\\end\s*\{\s*center\s*\}',
        '',
        text
    )

    return text.strip()


def normalize_math(text):
    """
    Chuẩn hóa nhẹ nội dung toán học.

    Không thay đổi cấu trúc câu hỏi.
    TikZ được giữ nguyên.
    """

    if not text:
        return ''

    text = text.replace(
        '\r\n',
        '\n'
    ).replace(
        '\r',
        '\n'
    )

    text = re.sub(
        r'\\displaystyle\s*',
        r'\\displaystyle ',
        text
    )

    text = re.sub(
        r'\\overrightarrow\s*\{([^{}]+)\}',
        r'\\vec{\1}',
        text
    )

    return text.strip()


def normalize_answer_marker(text):
    """
    Xóa dấu đánh đáp án đúng \\True,
    giữ nguyên nội dung phương án.
    """

    return re.sub(
        r'\\True\b\s*',
        '',
        text
    ).strip()


def parse_choice_options(content):
    """
    Phân tích nội dung trong:

        \\choice{...}{...}{...}{...}

    Trả về:
        bốn phương án
        ký hiệu đáp án đúng
        lỗi nếu có
    """

    options = []
    i = 0

    while i < len(content):

        while (
            i < len(content)
            and content[i].isspace()
        ):
            i += 1

        if i >= len(content):
            break

        if content[i] != '{':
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
            f'\\choice cần đúng 4 phương án, '
            f'hiện tìm thấy {len(options)}.'
        )

    correct = []
    cleaned_options = []

    for index, option in enumerate(options):

        if re.search(
            r'\\True\b',
            option
        ):
            correct.append(
                'ABCD'[index]
            )

        cleaned_options.append(
            normalize_answer_marker(option)
        )

    if len(correct) != 1:
        return (
            None,
            None,
            'Mỗi câu trắc nghiệm phải có đúng '
            'một phương án chứa \\True.'
        )

    return (
        cleaned_options,
        correct[0],
        None
    )


def parse_ex_test(raw):
    """
    Đọc các câu hỏi dạng:

        \\begin{ex}
        Nội dung câu hỏi
        \\choice{...}{...}{...}{...}
        \\loigiai{...}
        \\end{ex}

    Hỗ trợ giữ nguyên môi trường TikZ:

        \\begin{tikzpicture}
        ...
        \\end{tikzpicture}

    Trả về:

        questions:
            danh sách dictionary tương thích app.py

        errors:
            danh sách lỗi đọc được
    """

    questions = []
    errors = []

    # ---------------------------------------------------------
    # 1. Xóa comment LaTeX
    # ---------------------------------------------------------

    source = strip_tex_comments(raw)

    # ---------------------------------------------------------
    # 2. Tách từng môi trường ex
    # ---------------------------------------------------------

    pattern = re.compile(
        r'\\begin\s*\{\s*ex\s*\}'
        r'(.*?)'
        r'\\end\s*\{\s*ex\s*\}',
        re.DOTALL
    )

    blocks = list(
        pattern.finditer(source)
    )

    if not blocks:
        return [], [
            'Không tìm thấy câu hỏi trong môi trường '
            '\\begin{ex} ... \\end{ex}.'
        ]

    # ---------------------------------------------------------
    # 3. Xử lý từng câu
    # ---------------------------------------------------------

    for number, match in enumerate(
        blocks,
        start=1
    ):

        block = match.group(1).strip()

        # -----------------------------------------------------
        # Lấy lời giải nếu có
        # -----------------------------------------------------

        explanations = find_command_groups(
            block,
            'loigiai'
        )

        explanation = (
            explanations[0][0].strip()
            if explanations
            else ''
        )

        # -----------------------------------------------------
        # Tìm lệnh choice
        # -----------------------------------------------------

        choice_match = re.search(
            r'\\choice\b',
            block
        )

        if not choice_match:

            errors.append(
                f'Câu {number}: không tìm thấy lệnh '
                f'\\choice; phiên bản này chỉ nhập '
                f'câu trắc nghiệm 4 lựa chọn.'
            )

            continue

        # -----------------------------------------------------
        # Nội dung câu hỏi
        # -----------------------------------------------------

        question_text = block[
            :choice_match.start()
        ].strip()

        # Bỏ các lệnh chấm điểm hoặc khoảng cách
        # thường gặp ở đầu câu.

        question_text = re.sub(
            r'^(?:\[[^\]]*\]\s*)+',
            '',
            question_text
        )

        # -----------------------------------------------------
        # Bảo toàn TikZ
        # -----------------------------------------------------

        question_text = normalize_tikz(
            question_text
        )

        # -----------------------------------------------------
        # Nội dung các phương án
        # -----------------------------------------------------

        options_content = block[
            choice_match.end():
        ]

        # Chỉ xét phương án trước lời giải.

        if explanations:

            first_solution_pos = (
                explanations[0][1]
            )

            options_content = block[
                choice_match.end():
                first_solution_pos
            ]

        # -----------------------------------------------------
        # Phân tích 4 phương án
        # -----------------------------------------------------

        options, answer, error = parse_choice_options(
            options_content
        )

        if error:

            errors.append(
                f'Câu {number}: {error}'
            )

            continue

        # -----------------------------------------------------
        # Chuẩn hóa nội dung
        # -----------------------------------------------------

        question_text = normalize_math(
            question_text
        )

        explanation = normalize_math(
            explanation
        )

        # -----------------------------------------------------
        # Bảo toàn TikZ trong từng phương án
        # -----------------------------------------------------

        options = [
            normalize_tikz(option)
            for option in options
        ]

        options = [
            normalize_math(option)
            for option in options
        ]

        # -----------------------------------------------------
        # Kiểm tra câu hỏi rỗng
        # -----------------------------------------------------

        if not question_text:

            errors.append(
                f'Câu {number}: nội dung câu hỏi đang trống.'
            )

            continue

        # -----------------------------------------------------
        # Lưu câu hỏi
        # -----------------------------------------------------

        questions.append({
            'question': question_text,
            'option_a': options[0],
            'option_b': options[1],
            'option_c': options[2],
            'option_d': options[3],
            'answer': answer,
            'explanation': explanation
        })

    return questions, errors
