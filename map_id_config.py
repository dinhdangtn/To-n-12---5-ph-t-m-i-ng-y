
import re
from pathlib import Path


CONFIG_FILE = Path(__file__).with_name("map_id_config.txt")

LEVELS = {
    1: "grade",
    4: "subject",
    7: "chapter",
    10: "lesson",
    13: "form",
}

LEVEL_LABELS = {
    "grade": "Lớp",
    "subject": "Môn",
    "chapter": "Chương",
    "lesson": "Bài",
    "form": "Dạng",
}

DIFFICULTIES = {
    "N": "Nhận biết",
    "H": "Thông hiểu",
    "V": "Vận dụng",
    "C": "Vận dụng cao",
}


def load_map_config():
    """
    Đọc cấu hình phân cấp từ map_id_config.txt.

    Mỗi dòng có dạng:
    -[0] Lớp 10
    ----[D] Đại số/Thống kê 10
    -------[1] Mệnh đề. Tập hợp
    ----------[1] Mệnh đề
    -------------[1] Xác định mệnh đề
    """
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(
            f"Không tìm thấy file cấu hình: {CONFIG_FILE.name}"
        )

    nodes = []
    stack = {}

    pattern = re.compile(r"^(-+)\[([^\]]+)\]\s*(.*?)\s*$")

    for line_number, raw_line in enumerate(
        CONFIG_FILE.read_text(encoding="utf-8-sig").splitlines(),
        start=1,
    ):
        line = raw_line.strip()

        if not line or line.startswith("%"):
            continue

        match = pattern.match(line)
        if not match:
            continue

        dash_count = len(match.group(1))
        code = match.group(2).strip()
        name = match.group(3).strip()

        if dash_count not in LEVELS:
            continue

        level = LEVELS[dash_count]
        parent_level = {
            "grade": None,
            "subject": "grade",
            "chapter": "subject",
            "lesson": "chapter",
            "form": "lesson",
        }[level]

        parent = stack.get(parent_level) if parent_level else None

        node = {
            "level": level,
            "code": code,
            "name": name,
            "parent": parent,
            "line": line_number,
        }

        nodes.append(node)
        stack[level] = node

        # Xóa các cấp con cũ để tránh gắn nhầm cha
        descendants = {
            "grade": ["subject", "chapter", "lesson", "form"],
            "subject": ["chapter", "lesson", "form"],
            "chapter": ["lesson", "form"],
            "lesson": ["form"],
            "form": [],
        }

        for child_level in descendants[level]:
            stack.pop(child_level, None)

    if not nodes:
        raise ValueError(
            "Không đọc được danh mục Map ID. "
            "Hãy kiểm tra cấu trúc trong map_id_config.txt."
        )

    return nodes


def get_options(level, parent=None):
    """Lấy danh sách lựa chọn của một cấp, theo cấp cha."""
    nodes = load_map_config()

    return [
        node
        for node in nodes
        if node["level"] == level
        and node["parent"] == parent
    ]


def build_map_id(grade, subject, chapter, difficulty, lesson, form=None):
    """
    Tạo Map ID5 hoặc Map ID6.

    Ví dụ:
    build_map_id("2", "D", "1", "V", "4")
    -> 2D1V4

    build_map_id("2", "D", "1", "V", "4", "1")
    -> 2D1V4-1
    """
    grade = str(grade).strip()
    subject = str(subject).strip()
    chapter = str(chapter).strip()
    difficulty = str(difficulty).strip().upper()
    lesson = str(lesson).strip()

    if difficulty not in DIFFICULTIES:
        raise ValueError("Mức độ phải là N, H, V hoặc C.")

    for value, label in [
        (grade, "Lớp"),
        (subject, "Môn"),
        (chapter, "Chương"),
        (lesson, "Bài"),
    ]:
        if not value or not re.fullmatch(r"[A-Za-z0-9]+", value):
            raise ValueError(f"Mã {label.lower()} không hợp lệ.")

    map_id = f"{grade}{subject}{chapter}{difficulty}{lesson}"

    if form is not None and str(form).strip():
        form = str(form).strip()

        if not re.fullmatch(r"[A-Za-z0-9]+", form):
            raise ValueError("Mã dạng không hợp lệ.")

        map_id += f"-{form}"

    return map_id


def validate_map_selection(grade, subject, chapter, lesson, form=None):
    """Kiểm tra các mã được chọn có tồn tại đúng trong cây phân cấp."""
    nodes = load_map_config()

    grade_node = next(
        (
            n for n in nodes
            if n["level"] == "grade" and n["code"] == str(grade)
        ),
        None,
    )
    if not grade_node:
        raise ValueError("Mã lớp không tồn tại trong cấu hình.")

    subject_node = next(
        (
            n for n in nodes
            if n["level"] == "subject"
            and n["code"] == str(subject)
            and n["parent"] == grade_node
        ),
        None,
    )
    if not subject_node:
        raise ValueError("Môn không thuộc lớp đã chọn.")

    chapter_node = next(
        (
            n for n in nodes
            if n["level"] == "chapter"
            and n["code"] == str(chapter)
            and n["parent"] == subject_node
        ),
        None,
    )
    if not chapter_node:
        raise ValueError("Chương không thuộc môn đã chọn.")

    lesson_node = next(
        (
            n for n in nodes
            if n["level"] == "lesson"
            and n["code"] == str(lesson)
            and n["parent"] == chapter_node
        ),
        None,
    )
    if not lesson_node:
        raise ValueError("Bài không thuộc chương đã chọn.")

    if form is not None and str(form).strip():
        form_node = next(
            (
                n for n in nodes
                if n["level"] == "form"
                and n["code"] == str(form)
                and n["parent"] == lesson_node
            ),
            None,
        )
        if not form_node:
            raise ValueError("Dạng không thuộc bài đã chọn.")

    return True
