
import re


VISUAL_ENVIRONMENTS = {
    "tikzpicture",
    "tabular",
    "tabular*",
    "tabularx",
}


def extract_braced_content(text, start):
    """
    Lấy nội dung trong một cặp ngoặc nhọn cân bằng.
    start là vị trí dấu { đầu tiên.
    """

    if start >= len(text) or text[start] != "{":
        return None, start

    depth = 0
    i = start

    while i < len(text):
        char = text[i]

        if char == "\\":
            # Bỏ qua ký tự được escape
            i += 2
            continue

        if char == "{":
            depth += 1

        elif char == "}":
            depth -= 1

            if depth == 0:
                return text[start + 1:i], i + 1

        i += 1

    return None, start


def extract_environment(text, start, env_name):
    """
    Tìm toàn bộ môi trường LaTeX từ vị trí start.
    Hỗ trợ môi trường lồng cùng tên.
    """

    begin_pattern = re.compile(
        r"\\begin\s*\{\s*" + re.escape(env_name) + r"\s*\}"
    )

    end_pattern = re.compile(
        r"\\end\s*\{\s*" + re.escape(env_name) + r"\s*\}"
    )

    first = begin_pattern.search(text, start)

    if not first:
        return None, start

    depth = 1
    position = first.end()

    while depth > 0:
        next_begin = begin_pattern.search(text, position)
        next_end = end_pattern.search(text, position)

        if not next_end:
            return None, start

        if next_begin and next_begin.start() < next_end.start():
            depth += 1
            position = next_begin.end()
        else:
            depth -= 1
            position = next_end.end()

    return text[first.start():position], position


def find_command_group(text, command, start=0):
    """
    Tìm lệnh có hai nhóm đối số dạng:
    \\immini{nội dung trái}{nội dung phải}
    """

    pattern = re.compile(
        r"\\" + re.escape(command) + r"(?![A-Za-z])"
    )

    match = pattern.search(text, start)

    if not match:
        return None

    position = match.end()

    while position < len(text) and text[position].isspace():
        position += 1

    first_group, position = extract_braced_content(
        text, position
    )

    if first_group is None:
        return None

    while position < len(text) and text[position].isspace():
        position += 1

    second_group, end_position = extract_braced_content(
        text, position
    )

    if second_group is None:
        return None

    return {
        "start": match.start(),
        "end": end_position,
        "left": first_group,
        "right": second_group,
    }


def extract_visuals(source):
    """
    Tách các hình và bảng khỏi nội dung LaTeX.

    Trả về:
        {
            "content": nội dung đã thay bằng placeholder,
            "assets": danh sách hình/bảng cần biên dịch
        }

    Chưa biên dịch và chưa tải ảnh lên Supabase.
    """

    if not isinstance(source, str):
        return {
            "content": source,
            "assets": []
        }

    content = source
    assets = []

    def add_asset(latex, kind):
        asset_id = f"VISUAL_{len(assets) + 1:03d}"

        assets.append({
            "id": asset_id,
            "kind": kind,
            "source": latex.strip()
        })

        return f"[[{asset_id}]]"

    # -----------------------------------------------------
    # 1. XỬ LÝ IMMINI TRƯỚC
    # -----------------------------------------------------

    position = 0

    while True:
        item = find_command_group(
            content, "immini", position
        )

        if not item:
            break

        right_result = extract_visuals(item["right"])

        # Chỉ chuyển thành bố cục hai cột nếu bên phải
        # thực sự có hình/bảng cần chuyển PNG.
        if not right_result["assets"]:
            position = item["end"]
            continue

        # Đưa tài sản hình ảnh vào danh sách chung.
        right_content = right_result["content"]

        for asset in right_result["assets"]:
            token = add_asset(
                asset["source"],
                asset["kind"]
            )

            right_content = right_content.replace(
                f"[[{asset['id']}]]",
                token
            )

        replacement = (
            r"\begin{minipage}{0.52\linewidth}"
            + item["left"]
            + r"\end{minipage}"
            + r"\hfill"
            + r"\begin{minipage}{0.43\linewidth}"
            + right_content
            + r"\end{minipage}"
        )

        content = (
            content[:item["start"]]
            + replacement
            + content[item["end"]:]
        )

        position = item["start"] + len(replacement)

    # -----------------------------------------------------
    # 2. TÁCH TIKZPICTURE VÀ TABULAR
    # -----------------------------------------------------

    for env_name in VISUAL_ENVIRONMENTS:
        position = 0

        while True:
            environment, end_position = extract_environment(
                content, position, env_name
            )

            if not environment:
                break

            token = add_asset(
                environment,
                env_name
            )

            start_position = content.find(
                environment, position
            )

            if start_position < 0:
                break

            content = (
                content[:start_position]
                + token
                + content[end_position:]
            )

            position = start_position + len(token)

    return {
        "content": content,
        "assets": assets
    }
