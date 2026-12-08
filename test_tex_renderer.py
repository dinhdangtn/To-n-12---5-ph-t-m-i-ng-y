
from tex_renderer import render_latex_to_png

from pathlib import Path


# Thư mục lưu ảnh kiểm thử
OUTPUT_DIR = Path("test_images")
OUTPUT_DIR.mkdir(exist_ok=True)


tests = {
    "tikz": r"""
        \begin{tikzpicture}[scale=0.8, >=stealth]
            \draw[->] (-2,0) -- (2,0) node[right] {$x$};
            \draw[->] (0,-2) -- (0,2) node[above] {$y$};
            \draw[thick, blue, domain=-1.5:1.5, samples=100]
                plot (\x, {\x*\x});
            \node at (0,0) [below left] {$O$};
        \end{tikzpicture}
    """,

    "tkz_tab": r"""
        \begin{tikzpicture}
            \tkzTabInit[lgt=1.2,espcl=2.5]
                {$x$/0.6, $y'$/0.6, $y$/1.5}
                {$-\infty$, $-1$, $2$, $+\infty$}
            \tkzTabLine{, +, 0, -, 0, +, }
            \tkzTabVar{-/$-\infty$, +/$4$, -/$-1$, +/$+\infty$}
        \end{tikzpicture}
    """,

    "tabular": r"""
        \begin{tabular}{|c|c|c|}
            \hline
            $x$ & $1$ & $2$ \\
            \hline
            $y$ & $3$ & $4$ \\
            \hline
        \end{tabular}
    """
}


for name, latex in tests.items():
    try:
        png_data = render_latex_to_png(latex)

        output_file = OUTPUT_DIR / f"{name}.png"
        output_file.write_bytes(png_data)

        print(f"[THÀNH CÔNG] {name}: {output_file}")

    except Exception as error:
        print(f"[THẤT BẠI] {name}: {error}")
