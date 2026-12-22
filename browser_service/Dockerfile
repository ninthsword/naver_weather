FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get upgrade --yes \
    && apt-get install --yes --no-install-recommends ca-certificates libatomic1 python3 python3-pip \
    && pip install --no-cache-dir --require-hashes --break-system-packages -r requirements.txt \
    && playwright install --with-deps --only-shell chromium \
    && apt-get purge --yes --auto-remove python3-pip xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1001 --create-home pwuser
COPY naver_render.py .
USER pwuser
EXPOSE 8765
CMD ["python3", "-B", "naver_render.py"]
