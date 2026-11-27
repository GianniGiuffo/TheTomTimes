FROM debian:trixie-slim AS build
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential ca-certificates cmake curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp/build
RUN case "$TARGETARCH" in \
        arm64) hugo_sum=aa1c95375016b0cfd040f25689da980246ca77a2205f5df9de7e362c93b3d4d4 ;; \
        amd64) hugo_sum=1234302ece1167cef2c252aaa69c89b4f0afc5851f1a30536d693e8e7fc4d1bf ;; \
        *) echo "Architettura non supportata: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && curl -fsSL --retry 3 -o hugo.tar.gz \
        "https://github.com/gohugoio/hugo/releases/download/v0.163.3/hugo_extended_0.163.3_linux-$TARGETARCH.tar.gz" \
    && echo "$hugo_sum  hugo.tar.gz" | sha256sum -c \
    && tar -xzf hugo.tar.gz hugo

RUN curl -fsSL --retry 3 -o whisper.tar.gz \
        https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v1.9.5 \
    && echo "ff1a9053feb509ff9d7729703355541ae9690073a6b1c40eb692c962e0dc1720  whisper.tar.gz" | sha256sum -c \
    && tar -xzf whisper.tar.gz \
    && set -- \
    && if [ "$TARGETARCH" = arm64 ]; then set -- -DGGML_CPU_ARM_ARCH=armv8-a; fi \
    && cmake -S whisper.cpp-1.9.5 -B whisper -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=OFF -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=OFF "$@" \
    && cmake --build whisper --target whisper-cli --parallel 2

RUN curl -fsSL --retry 3 -o ggml-base-q5_1.bin \
        https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base-q5_1.bin \
    && echo "422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898  ggml-base-q5_1.bin" | sha256sum -c

FROM node:24-bookworm-slim AS javascript

FROM python:3.13-slim-trixie
ENV PYTHONUNBUFFERED=1 HUGO_RESOURCEDIR=/tmp/hugo-resources TZ=Europe/Rome
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates ffmpeg libgomp1 nginx time tzdata util-linux \
    && rm -rf /var/lib/apt/lists/*
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
COPY --from=build /tmp/build/hugo /tmp/build/whisper/bin/whisper-cli /usr/local/bin/
COPY --from=build /tmp/build/whisper.cpp-1.9.5/LICENSE /usr/share/doc/whisper.cpp/copyright

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt 'yt-dlp[default]==2026.10.26'
COPY --from=build /tmp/build/ggml-base-q5_1.bin /app/models/ggml-base-q5_1.bin
COPY backend/ backend/
COPY config/ config/
COPY site/ site/
COPY site/nginx.conf /etc/nginx/sites-available/default
COPY --chmod=755 site/briefing /usr/local/bin/briefing
RUN sed -i 's/\r$//' /usr/local/bin/briefing \
    && mkdir -p data output \
    && hugo version && whisper-cli --version && yt-dlp --version && node --version

EXPOSE 80
CMD ["sh", "-c", "flock /app/data/briefing.lock python3 -m backend.render && exec python3 -m backend.site_server"]
