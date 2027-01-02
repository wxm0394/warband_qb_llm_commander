# Pure Native Linux 32-bit Mount & Blade: Warband (1.171/1.174 GOG DRM-Free)
# Stage 1 Headless Baseline Container (Zero WSE2, Zero Wine/Proton/DXVK)
FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    SDL_AUDIODRIVER=dummy \
    SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS=0 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    WARBAND_DIR=/opt/warband \
    WARBAND_HOME=/var/lib/warband-home \
    WARBAND_MODULE=Native \
    WARBAND_LANG=en \
    WARBAND_PROFILE=logic_stress \
    DISPLAY_NUM=99

# Enable i386 multi-arch and install exact 32-bit runtime libraries for mb_warband_linux
# Intentionally excludes mbw_config_linux / Qt4 / Qt5 GUI launcher dependencies.
RUN dpkg --add-architecture i386 \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libgl1 \
        libgl1-mesa-dri \
        libglu1-mesa \
        libglew2.2 \
        libcurl3-gnutls \
        libsdl2-2.0-0 \
        libasound2 \
        libopenal1 \
        libc6:i386 \
        libstdc++6:i386 \
        libgl1:i386 \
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
        gdb \
        inotify-tools \
        procps \
        python3 \
        python3-pip \
    && rm -rf /var/lib/apt/lists/*

# Route ALSA to null PCM to prevent headless FMOD/ALSA hotplug SIGSEGV
COPY docker/warband-32bit/asound.conf /etc/asound.conf

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /app/requirements.txt

COPY autoqa /app/autoqa
COPY gateway /app/gateway
COPY module_system /app/module_system
COPY docker/warband-32bit/entrypoint.sh /usr/local/bin/warband-entrypoint.sh
RUN chmod +x /usr/local/bin/warband-entrypoint.sh \
    && mkdir -p /opt/warband /var/lib/warband-home

ENTRYPOINT ["/usr/local/bin/warband-entrypoint.sh"]
