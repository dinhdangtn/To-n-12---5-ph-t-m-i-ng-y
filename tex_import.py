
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
    Trả về danh sách (nội_dung, vị_trí_bắt_đầu, vị_trí_kết_thúc).
    """
    results = []
    pattern = re.compile(r'\\' + re.escape(command) + r'\b')
    for match in pattern.finditer(text):
        pos = match.end()

        while pos < len(text) and text[pos].isspace():
            pos += 1

        if pos >= len(text) or text[pos] != '{':
            continue

        content, end = extract_braced_content(text, pos)
        if content is not None:
            results.append((content, match.start(), end))

    return results


def strip_tex_comments(text):
    """
    Loại bỏ comment LaTeX nhưng giữ nguyên dấu % đã escape là \\%.
    Dòng chứa Map ID dạng [2D3Y-2] không bị ảnh hưởng nếu viết ở comment.
    """
    cleaned = []

    for line in text.splitlines():
        output = []
        i = 0

        while i < len(line):
            if line[i] == '%' and (i == 0 or line[i - 1] != '\\'):
                break

            output.append(line[i])
            i += 1

        cleaned.append(''.join(output))

    return '\n'.join(cleaned)


def normalize_math(text):
    """Chuẩn hóa nhẹ nội dung toán học, không thay đổi cấu trúc câu hỏi."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'\\displaystyle\s*', r'\\displaystyle ', text)
    text = re.sub(r'\\overrightarrow\s*\{([^{}]+)\}', r'\\vec{\1}', text)
    return text.strip()


def normalize_answer_marker(text):
    """Xóa dấu đánh đáp án đúng \\True, giữ nguyên nội dung phương án."""
    return re.sub(r'\\True\b\s*', '', text).strip()


def parse_choice_options(content):
    """
    Phân tích nội dung trong \\choice{...}{...}{...}{...}.
    Trả về bốn phương án và ký hiệu đáp án đúng.
    """
    options = []
    i = 0

    while i < len(content):
        while i < len(content) and content[i].isspace():
            i += 1

        if i >= len(content):
            break

        if content[i] != '{':
            # Cho phép nội dung phụ giữa các nhóm, nhưng không đọc nhầm.
            i += 1
            continue

        option, end = extract_braced_content(content, i)
        if option is None:
            break

        options.append(option.strip())
        i = end

    if len(options) != 4:
        return None, None, (
            f'\\choice cần đúng 4 phương án, hiện tìm thấy {len(options)}.'
        )

    correct = []
    cleaned_options = []

    for index, option in enumerate(options):
        if re.search(r'\\True\b', option):
            correct.append('ABCD'[index])

        cleaned_options.append(normalize_answer_marker(option))

    if len(correct) != 1:
        return None, None, (
            'Mỗi câu trắc nghiệm phải có đúng một phương án chứa \\True.'
        )

    return cleaned_options, correct[0], None


def parse_ex_test(raw):
    """
    Đọc các câu hỏi dạng:
        \\begin{ex}
        Nội dung câu hỏi
        \\choice{...}{...}{...}{...}
        \\loigiai{...}
        \\end{ex}

    Trả về:
        questions: danh sách dictionary tương thích app.py
        errors: danh sách lỗi đọc được.
    """
    questions = []
    errors = []

    # Xóa comment để không đọc nhầm nội dung comment thành câu hỏi.
    source = strip_tex_comments(raw)

    # Tách từng môi trường ex.
    pattern = re.compile(
        r'\\begin\s*\{\s*ex\s*\}(.*?)\\end\s*\{\s*ex\s*\}',
        re.DOTALL
    )

    blocks = list(pattern.finditer(source))

    if not blocks:
        return [], [
            'Không tìm thấy câu hỏi trong môi trường '
            '\\begin{ex} ... \\end{ex}.'
        ]

    for number, match in enumerate(blocks, start=1):
        block = match.group(1).strip()

        # Lấy lời giải nếu có.
        explanations = find_command_groups(block, 'loigiai')
        explanation = explanations[0][0].strip() if explanations else ''

        # Nội dung câu hỏi là phần trước \choice.
        choice_match = re.search(r'\\choice\b', block)

        if not choice_match:
            errors.append(
                f'Câu {number}: không tìm thấy lệnh \\choice; '
                'phiên bản này chỉ nhập câu trắc nghiệm 4 lựa chọn.'
            )
            continue

        question_text = block[:choice_match.start()].strip()

        # Bỏ các lệnh chấm điểm hoặc khoảng cách thường gặp ở đầu câu.
        question_text = re.sub(
            r'^(?:\[[^\]]*\]\s*)+',
            '',
            question_text
        )

        # Tách bốn phương án từ phần sau \choice.
        options_content = block[choice_match.end():]

        # Chỉ xét phương án trước lời giải.
        if explanations:
            first_solution_pos = explanations[0][1]
            options_content = block[
                choice_match.end():first_solution_pos
            ]

        options, answer, error = parse_choice_options(options_content)

        if error:
            errors.append(f'Câu {number}: {error}')
            continue

        question_text = normalize_math(question_text)
        explanation = normalize_math(explanation)

        if not question_text:
            errors.append(f'Câu {number}: nội dung câu hỏi đang trống.')
            continue

        questions.append({
            'question': question_text,
            'option_a': normalize_math(options[0]),
            'option_b': normalize_math(options[1]),
            'option_c': normalize_math(options[2]),
            'option_d': normalize_math(options[3]),
            'answer': answer,
            'explanation': explanation
        })

    return questions, errors
