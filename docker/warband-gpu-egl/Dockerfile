# Pure Native Linux 32-bit Mount & Blade: Warband GPU Studio & 3D Stress Node
# Xvfb + 32-bit VirtualGL (EGL backend) + MIT-SHM capture + OCR + OpenCV
# Zero WSE2, Zero Wine/Proton/DXVK
FROM debian:bookworm-slim

ARG VIRTUALGL_VERSION=3.1.1

ENV DEBIAN_FRONTEND=noninteractive \
    VGL_DISPLAY=egl \
    SDL_AUDIODRIVER=dummy \
    SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS=0 \
    WARBAND_DIR=/opt/warband \
    WARBAND_HOME=/var/lib/warband-home \
    WARBAND_MODULE=Native \
    WARBAND_LANG=en \
    WARBAND_PROFILE=studio_visual \
    DISPLAY_NUM=99 \
    AUTOQA_RECORD_VIDEO=0

# Enable i386 multi-arch and install 32-bit EGL/OpenGL + headless capture/OCR stack
RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        libegl1 \
        libgl1 \
        libglx-mesa0 \
        libgl1-mesa-dri \
        libglu1-mesa \
        libglew2.2 \
        libcurl3-gnutls \
        libsdl2-2.0-0 \
        libasound2 \
        libopenal1 \
        mesa-utils \
        libc6:i386 \
        libstdc++6:i386 \
        libegl1:i386 \
        libgl1:i386 \
        libglx-mesa0:i386 \
        libgl1-mesa-dri:i386 \
        libglu1-mesa:i386 \
        libglew2.2:i386 \
        libcurl3-gnutls:i386 \
        libsdl2-2.0-0:i386 \
        libasound2:i386 \
        libopenal1:i386 \
        xvfb \
        x11-utils \
        xdotool \
        ffmpeg \
        libva2 \
        mesa-va-drivers \
        intel-media-va-driver \
        vainfo \
        tesseract-ocr \
        gdb \
        inotify-tools \
        procps \
        python3 \
        python3-pip \
    && rm -rf /var/lib/apt/lists/*

# Install VirtualGL 64-bit launcher + 32-bit libvglfaker.so for 32-bit mb_warband_linux EGL interception
RUN curl -fsSL "https://github.com/VirtualGL/virtualgl/releases/download/${VIRTUALGL_VERSION}/virtualgl_${VIRTUALGL_VERSION}_amd64.deb" -o /tmp/vgl64.deb \
    && curl -fsSL "https://github.com/VirtualGL/virtualgl/releases/download/${VIRTUALGL_VERSION}/virtualgl32_${VIRTUALGL_VERSION}_amd64.deb" -o /tmp/vgl32.deb \
    && apt-get update \
    && apt-get install -y --no-install-recommends /tmp/vgl64.deb /tmp/vgl32.deb \
    && rm -f /tmp/vgl64.deb /tmp/vgl32.deb \
    && rm -rf /var/lib/apt/lists/*

COPY docker/warband-32bit/asound.conf /etc/asound.conf

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages \
        -r /app/requirements.txt \
        mss \
        opencv-python-headless \
        pytesseract

COPY autoqa /app/autoqa
COPY gateway /app/gateway
COPY module_system /app/module_system
COPY docker/warband-gpu-egl/entrypoint.sh /usr/local/bin/warband-gpu-entrypoint.sh
RUN chmod +x /usr/local/bin/warband-gpu-entrypoint.sh \
    && mkdir -p /opt/warband /var/lib/warband-home /var/lib/autoqa-artifacts

ENTRYPOINT ["/usr/local/bin/warband-gpu-entrypoint.sh"]
