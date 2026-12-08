
#!/bin/bash
set -eu

TEST_DIR="$(mktemp -d)"
trap 'rm -rf "$TEST_DIR"' EXIT

echo "===== TEST 1: TIKZ PICTURE ====="

cat > "$TEST_DIR/tikz.tex" <<'LATEX'
\documentclass[border=5pt]{standalone}
\usepackage{tikz}
\begin{document}
\begin{tikzpicture}[scale=0.6, >=stealth, font=\footnotesize]
    \def\xmin{-2.2}
    \def\xmax{2.2}
    \def\ymin{-2.5}
    \def\ymax{2.5}
    \draw[->] (-2.1,0) -- (2.1,0) node[right] {$x$};
    \draw[->] (0,-2.3) -- (0,2.3) node[above] {$y$};
    \node[below left] at (0,0) {$O$};
    \draw[dashed] (-1,0) node[above] {$-1$} -- (-1,-2) -- (0,-2) node[right] {$-2$};
    \draw[dashed] (1,0) node[below] {$1$} -- (1,2) -- (0,2) node[left] {$2$};
    \begin{scope}
        \clip (\xmin,\ymin) rectangle (\xmax,\ymax);
        \draw[thick, blue, domain=-2.0:2.0, samples=100]
            plot (\x, {-\x*\x*\x + 3*\x});
    \end{scope}
    \fill (-1,-2) circle (2pt);
    \fill (1,2) circle (2pt);
\end{tikzpicture}
\end{document}
LATEX

pdflatex -interaction=nonstopmode -halt-on-error \
    -output-directory="$TEST_DIR" "$TEST_DIR/tikz.tex" \
    > "$TEST_DIR/tikz.log" 2>&1 || {
        cat "$TEST_DIR/tikz.log"
        exit 1
    }

pdftoppm -png -r 180 "$TEST_DIR/tikz.pdf" "$TEST_DIR/tikz"
test -s "$TEST_DIR/tikz-1.png"

echo "TIKZ: BIEN DICH PDF VA PNG THANH CONG"

echo "===== TEST 2: TKZ-TAB ====="

cat > "$TEST_DIR/tkztab.tex" <<'LATEX'
\documentclass[border=5pt]{standalone}
\usepackage{tkz-tab}
\begin{document}
\begin{tikzpicture}
    \tkzTabInit[lgt=1.2,espcl=2.5]
    {$x$/0.6, $y'$/0.6, $y$/1.5}
    {$-\infty$, $-1$, $2$, $+\infty$}
    \tkzTabLine{, +, 0, -, 0, +, }
    \tkzTabVar{-/$-\infty$, +/$4$, -/$-1$, +/$+\infty$}
\end{tikzpicture}
\end{document}
LATEX

pdflatex -interaction=nonstopmode -halt-on-error \
    -output-directory="$TEST_DIR" "$TEST_DIR/tkztab.tex" \
    > "$TEST_DIR/tkztab.log" 2>&1 || {
        cat "$TEST_DIR/tkztab.log"
        exit 1
    }

pdftoppm -png -r 180 "$TEST_DIR/tkztab.pdf" "$TEST_DIR/tkztab"
test -s "$TEST_DIR/tkztab-1.png"

echo "TKZ-TAB: BIEN DICH PDF VA PNG THANH CONG"
echo "===== TAT CA KIEM TRA THANH CONG ====="
