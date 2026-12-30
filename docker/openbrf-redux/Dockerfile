# 64-bit Native Linux OpenBRF Redux Static Audit Builder & Runner
# Blueprint Section 3.3: headless CLI (`openbrf --dump`) without Wine/Windows
FROM debian:bookworm-slim AS builder

ENV DEBIAN_FRONTEND=noninteractive
ARG OPENBRF_REPO="https://github.com/Swyter/openbrf.git"
ARG OPENBRF_REF="master"

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        git \
        g++ \
        make \
        qtbase5-dev \
        qt5-qmake \
        libqt5opengl5-dev \
        libglew-dev \
        libgl1-mesa-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git clone --depth 1 --branch "${OPENBRF_REF}" "${OPENBRF_REPO}" openbrf \
    && cd openbrf \
    && qmake openBrf.pro CONFIG+=release \
    && make -j"$(nproc)"

FROM debian:bookworm-slim AS runtime

ENV DEBIAN_FRONTEND=noninteractive
ENV QT_QPA_PLATFORM=offscreen

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        libqt5core5a \
        libqt5gui5 \
        libqt5widgets5 \
        libqt5opengl5 \
        libglew2.2 \
        libgl1 \
        xvfb \
        python3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /src/openbrf/openBrf /usr/local/bin/openbrf
RUN chmod +x /usr/local/bin/openbrf

ENTRYPOINT ["xvfb-run", "-a", "/usr/local/bin/openbrf"]
CMD ["--help"]
