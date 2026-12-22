FROM mcr.microsoft.com/playwright/python:v1.66.1-noble@sha256:1d5f6a9023d01cfbde83df74ac04bd7993bdde2ca3533ae78d1d06db8a2bc9f2

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes --break-system-packages -r requirements.txt \
    && pip uninstall --yes --break-system-packages virtualenv pip
COPY naver_render.py .
USER pwuser
EXPOSE 8765
CMD ["python3", "-B", "naver_render.py"]
