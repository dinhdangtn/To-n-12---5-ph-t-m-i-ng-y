
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "map_id_config.txt"

# Số dấu gạch ngang đầu dòng tương ứng với từng cấp phân loại.
LEVEL_BY_DASHES = {
    1: "grade",
    4: "subject",
    7: "chapter",
    10: "lesson",
    13: "form",
}

LEVEL_NAMES = {
    "grade": "Lớp",
    "subject": "Phân môn",
    "chapter": "Chương",
    "lesson": "Bài",
    "form": "Dạng bài",
}


def load_map_config():
    """
    Đọc map_id_config.txt và chuyển thành danh sách các nút phân cấp.

    Mỗi dòng dữ liệu cần có dạng:
    -[0] Lớp 10
    ----[D] Đại số/Thống kê 10
    -------[1] Mệnh đề. Tập hợp
    ----------[1] Mệnh đề
    -------------[1] Xác định mệnh đề

    Số dấu gạch ngang xác định cấp phân loại.
    Các dòng bắt đầu bằng % hoặc dòng trống được bỏ qua.
    """

    if not CONFIG_FILE.exists():
        raise FileNotFoundError(
            f"Không tìm thấy file cấu hình: {CONFIG_FILE}"
        )

    nodes = []
    stack = []

    with CONFIG_FILE.open("r", encoding="utf-8-sig") as file:
        lines = file.readlines()

    for line_number, raw_line in enumerate(lines, start=1):
        line = raw_line.rstrip("\r\n")

        if not line.strip():
            continue

        stripped = line.strip()

        if stripped.startswith("%"):
            continue

        dash_count = len(line) - len(line.lstrip("-"))

        if dash_count not in LEVEL_BY_DASHES:
            raise ValueError(
                f"Dòng {line_number}: số dấu gạch ngang không hợp lệ. "
                f"Tìm thấy {dash_count}; các cấp hợp lệ là "
                f"{', '.join(map(str, LEVEL_BY_DASHES))}."
            )

        level = LEVEL_BY_DASHES[dash_count]
        content = line[dash_count:].strip()

        if not content.startswith("[") or "]" not in content:
            raise ValueError(
                f"Dòng {line_number}: thiếu mã trong dấu ngoặc vuông. "
                "Ví dụ: ----[D] Đại số."
            )

        close_index = content.find("]")
        code = content[1:close_index].strip()
        name = content[close_index + 1:].strip()

        if not code or not name:
            raise ValueError(
                f"Dòng {line_number}: mã hoặc tên phân loại đang trống."
            )

        expected_parent = {
            "grade": None,
            "subject": "grade",
            "chapter": "subject",
            "lesson": "chapter",
            "form": "lesson",
        }[level]

        while stack and stack[-1]["dash_count"] >= dash_count:
            stack.pop()

        parent = stack[-1] if stack else None

        if expected_parent is None:
            if parent is not None:
                raise ValueError(
                    f"Dòng {line_number}: cấp Lớp không hợp lệ."
                )
        else:
            if parent is None or parent["level"] != expected_parent:
                raise ValueError(
                    f"Dòng {line_number}: cấp {LEVEL_NAMES[level]} "
                    f"phải nằm dưới cấp {LEVEL_NAMES[expected_parent]}."
                )

        node = {
            "level": level,
            "code": code,
            "name": name,
            "line": line_number,
            "dash_count": dash_count,
            "parent": parent,
            "parent_line": parent["line"] if parent else None,
        }

        nodes.append(node)
        stack.append(node)

    if not nodes:
        raise ValueError(
            "File map_id_config.txt chưa có dữ liệu phân loại."
        )

    return nodes


def validate_map_selection(
    grade_code,
    subject_code,
    chapter_code,
    lesson_code,
    form_code=None,
):
    """Kiểm tra các mã được chọn có nằm đúng nhánh phân cấp không."""

    nodes = load_map_config()

    grade_code = str(grade_code or "").strip()
    subject_code = str(subject_code or "").strip()
    chapter_code = str(chapter_code or "").strip()
    lesson_code = str(lesson_code or "").strip()
    form_code = str(form_code or "").strip()

    selected = {
        "grade": grade_code,
        "subject": subject_code,
        "chapter": chapter_code,
        "lesson": lesson_code,
    }

    if form_code:
        selected["form"] = form_code

    by_line = {node["line"]: node for node in nodes}
    selected_nodes = {}

    for level, code in selected.items():
        matches = [
            node for node in nodes
            if node["level"] == level and node["code"] == code
        ]

        if not matches:
            raise ValueError(
                f"Mã {LEVEL_NAMES[level]} '{code}' không tồn tại."
            )

        valid_matches = []

        for node in matches:
            parent = node["parent"]
            expected_parent_level = {
                "grade": None,
                "subject": "grade",
                "chapter": "subject",
                "lesson": "chapter",
                "form": "lesson",
            }[level]

            if expected_parent_level is None:
                valid_matches.append(node)
                continue

            selected_parent = selected_nodes.get(expected_parent_level)

            if (
                parent is not None
                and selected_parent is not None
                and parent["line"] == selected_parent["line"]
            ):
                valid_matches.append(node)

        if len(valid_matches) != 1:
            raise ValueError(
                f"Mã {LEVEL_NAMES[level]} '{code}' không thuộc đúng "
                "nhánh phân loại đã chọn hoặc bị trùng mã trong cùng nhánh."
            )

        selected_nodes[level] = valid_matches[0]

    if form_code:
        form_matches = [
            node for node in nodes
            if node["level"] == "form"
            and node["code"] == form_code
            and node["parent_line"] == selected_nodes["lesson"]["line"]
        ]

        if len(form_matches) != 1:
            raise ValueError(
                f"Dạng bài '{form_code}' không thuộc bài đã chọn."
            )

    return True


def build_map_id(
    grade_code,
    subject_code,
    chapter_code,
    difficulty,
    lesson_code,
    form_code=None,
):
    """
    Tạo Map ID theo quy ước:
    Map ID5 = mã lớp + phân môn + chương + mức độ + bài
    Map ID6 = Map ID5 + '-' + mã dạng bài

    Ví dụ minh họa: 2D1V4 hoặc 2D1V4-1.
    """

    grade_code = str(grade_code or "").strip()
    subject_code = str(subject_code or "").strip()
    chapter_code = str(chapter_code or "").strip()
    difficulty = str(difficulty or "").strip().upper()
    lesson_code = str(lesson_code or "").strip()
    form_code = str(form_code or "").strip()

    if not all([
        grade_code,
        subject_code,
        chapter_code,
        lesson_code,
    ]):
        raise ValueError(
            "Vui lòng chọn đầy đủ Lớp, Phân môn, Chương và Bài."
        )

    if difficulty not in {"N", "H", "V", "C"}:
        raise ValueError(
            "Mức độ phải là N, H, V hoặc C."
        )

    map_id = (
        grade_code
        + subject_code
        + chapter_code
        + difficulty
        + lesson_code
    )

    if form_code:
        map_id += "-" + form_code

    return map_id
