FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libasound2 libegl1 libfontconfig1 libgl1 libgl1-mesa-dri libglib2.0-0 \
        libnss3 libx11-xcb1 libxcb-cursor0 libxcb-icccm4 libxcb-image0 \
        libxcb-keysyms1 libxcb-render-util0 libxcb-xinerama0 libxcb-xinput0 \
        libxcb-xkb1 libxcomposite1 libxcursor1 libxdamage1 libxkbcommon-x11-0 \
        libxrandr2 libxss1 libxtst6 \
    && rm -rf /var/lib/apt/lists/*
