
FROM python:3.11-slim

ENV DEBIAN_FRONTEND=noninteractive
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Cai dat cong cu bien dich LaTeX va chuyen PDF sang PNG
RUN apt-get update && apt-get install -y --no-install-recommends \
    texlive-latex-base \
    texlive-latex-recommended \
    texlive-latex-extra \
    texlive-pictures \
    texlive-science \
    texlive-fonts-recommended \
    poppler-utils \
    ghostscript \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Cai dat thu vien Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Kiem tra cong cu LaTeX va cac goi can thiet
RUN echo "========== KIEM TRA LATEX ==========" && \
    pdflatex --version | head -n 2 && \
    echo "========== KIEM TRA PDF TO PNG ==========" && \
    pdftoppm -v 2>&1 | head -n 2 && \
    echo "========== KIEM TRA CAC GOI LATEX ==========" && \
    for p in tikz.sty tkz-tab.sty tabvar.sty pgfplots.sty \
             amsmath.sty amssymb.sty tikz-3dplot.sty \
             tcolorbox.sty fontawesome.sty venndiagram.sty; do \
        echo "----- $p -----"; \
        kpsewhich "$p" || echo "KHONG TIM THAY: $p"; \
    done && \
    echo "========== KET THUC KIEM TRA =========="

# Sao chep ma nguon website
COPY . .
RUN python test_tex_renderer.py

RUN bash latex_smoke_test.sh

CMD ["sh", "-c", "gunicorn wsgi:app --bind 0.0.0.0:${PORT:-10000} --workers 1 --threads 4 --timeout 120"]
