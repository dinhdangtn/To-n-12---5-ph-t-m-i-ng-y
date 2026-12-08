
import os
import re
import subprocess
import tempfile
from pathlib import Path


# =========================================================
# CẤU HÌNH
# =========================================================

LATEX_TIMEOUT = int(os.environ.get("LATEX_TIMEOUT", "30"))
LATEX_MAX_SIZE = 200_000

# Các gói LaTeX cần thiết cho hình vẽ và bảng
LATEX_PREAMBLE = r"""
\usepackage{amsmath,amssymb,amsfonts}
\usepackage{mathtools}
\usepackage{tikz}
\usepackage{tkz-tab}
\usepackage{pgfplots}
\pgfplotsset{compat=1.18}

\usetikzlibrary{
    arrows,
    arrows.meta,
    calc,
    intersections,
    angles,
    quotes,
    backgrounds,
    shapes.geometric,
    patterns,
    positioning,
    decorations.pathreplacing,
    decorations.markings
}

\usepackage{array}
\usepackage{booktabs}
\usepackage{multirow}
\usepackage{makecell}
\usepackage{longtable}
\usepackage{colortbl}
\usepackage{xcolor}
\usepackage{graphicx}

\pagestyle{empty}
"""


class LatexRenderError(Exception):
    """Lỗi khi biên dịch LaTeX hoặc chuyển đổi ảnh."""


# =========================================================
# KIỂM TRA ĐẦU VÀO
# =========================================================

def validate_latex(source):
    if not isinstance(source, str):
        raise LatexRenderError("Nội dung LaTeX không hợp lệ.")

    source = source.strip()

    if not source:
        raise LatexRenderError("Nội dung LaTeX đang trống.")

    if len(source.encode("utf-8")) > LATEX_MAX_SIZE:
        raise LatexRenderError("Nội dung LaTeX vượt quá giới hạn cho phép.")

    # Không cho phép các lệnh điều khiển hệ thống nguy hiểm.
    forbidden = [
        r"\write18",
        r"\immediate\write18",
        r"\input|",
        r"\openout",
        r"\read",
        r"\usepackage{shellesc}",
        r"\RequirePackage{shellesc}",
    ]

    for command in forbidden:
        if command in source:
            raise LatexRenderError(
                "Nội dung chứa lệnh LaTeX không được phép."
            )

    return source


# =========================================================
# TẠO TÀI LIỆU LATEX ĐỘC LẬP
# =========================================================

def build_latex_document(source):
    source = validate_latex(source)

    # Chỉ nhận nội dung hình/bảng, không nhận tài liệu hoàn chỉnh.
    if r"\documentclass" in source:
        raise LatexRenderError(
            "Chỉ truyền nội dung hình vẽ hoặc bảng, "
            "không truyền toàn bộ tài liệu LaTeX."
        )

    document = (
        r"\documentclass[border=4pt,varwidth]{standalone}"
        "\n"
        + LATEX_PREAMBLE
        + "\n\\begin{document}\n"
        + source
        + "\n\\end{document}\n"
    )

    return document


# =========================================================
# BIÊN DỊCH LATEX THÀNH PDF
# =========================================================

def compile_latex(source, workdir):
    tex_file = Path(workdir) / "figure.tex"

    tex_file.write_text(
        build_latex_document(source),
        encoding="utf-8"
    )

    command = [
        "pdflatex",
        "-no-shell-escape",
        "-interaction=nonstopmode",
        "-halt-on-error",
        "-file-line-error",
        "-output-directory",
        str(workdir),
        str(tex_file)
    ]

    try:
        result = subprocess.run(
            command,
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=LATEX_TIMEOUT,
            check=False
        )

    except subprocess.TimeoutExpired:
        raise LatexRenderError(
            "Biên dịch LaTeX quá thời gian cho phép."
        )

    pdf_file = Path(workdir) / "figure.pdf"

    if result.returncode != 0 or not pdf_file.exists():
        log_file = Path(workdir) / "figure.log"

        error_detail = ""

        if log_file.exists():
            log_text = log_file.read_text(
                encoding="utf-8",
                errors="replace"
            )

            errors = re.findall(
                r"^!.*$",
                log_text,
                flags=re.MULTILINE
            )

            error_detail = "\n".join(errors[:5])

        if not error_detail:
            error_detail = result.stderr[-2000:]

        raise LatexRenderError(
            "Không thể biên dịch LaTeX.\n" + error_detail
        )

    return pdf_file


# =========================================================
# CHUYỂN PDF THÀNH PNG
# =========================================================

def convert_pdf_to_png(pdf_file, workdir, dpi=180):
    output_prefix = Path(workdir) / "figure"

    command = [
        "pdftoppm",
        "-png",
        "-singlefile",
        "-r",
        str(dpi),
        str(pdf_file),
        str(output_prefix)
    ]

    try:
        result = subprocess.run(
            command,
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=LATEX_TIMEOUT,
            check=False
        )

    except subprocess.TimeoutExpired:
        raise LatexRenderError(
            "Chuyển PDF thành PNG quá thời gian cho phép."
        )

    png_file = Path(str(output_prefix) + ".png")

    if result.returncode != 0 or not png_file.exists():
        raise LatexRenderError(
            "Không thể chuyển PDF thành PNG: "
            + result.stderr[-1500:]
        )

    image_data = png_file.read_bytes()

    # Kiểm tra chữ ký PNG
    if not image_data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise LatexRenderError("File ảnh tạo ra không phải PNG hợp lệ.")

    return image_data


# =========================================================
# HÀM CHÍNH: LATEX -> PNG BYTES
# =========================================================

def render_latex_to_png(source, dpi=180):
    """
    Nhận nội dung LaTeX của một hình hoặc bảng.
    Trả về dữ liệu ảnh PNG dạng bytes.

    Không ghi đè hoặc thay đổi nội dung LaTeX gốc.
    """

    source = validate_latex(source)

    with tempfile.TemporaryDirectory(prefix="toan12_") as workdir:
        pdf_file = compile_latex(source, workdir)

        png_data = convert_pdf_to_png(
            pdf_file,
            workdir,
            dpi=dpi
        )

        return png_data


# =========================================================
# KIỂM TRA LOẠI NỘI DUNG
# =========================================================

def is_visual_latex(source):
    """
    Kiểm tra nội dung có chứa môi trường cần chuyển PNG hay không.
    """

    if not source:
        return False

    patterns = [
        r"\\begin\s*\{\s*tikzpicture\s*\}",
        r"\\begin\s*\{\s*tabular\s*\}",
        r"\\begin\s*\{\s*tabular\*\s*\}",
        r"\\begin\s*\{\s*tabularx\s*\}",
        r"\\begin\s*\{\s*tkzTab(?:Init|Line|Var)?\s*\}",
    ]

    return any(
        re.search(pattern, source)
        for pattern in patterns
    )
