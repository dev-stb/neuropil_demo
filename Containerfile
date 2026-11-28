# syntax=docker/dockerfile:1
#
# npchat — backend chat app on neuropil
#
# Build:  docker build -f Containerfile -t npchat .     (or: podman build ...)
# Run:    docker run --rm -p 8000:8000 -p 4242:4242 npchat
#
# Single-stage image: build tools + libsodium are present in the image
# (neuropil is built once at image build time; nothing is fetched at runtime).

FROM python:3.13-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# --- toolchain + libsodium (build + runtime) ---
RUN apt-get update -qq \
 && apt-get install -y -qq --no-install-recommends \
      build-essential \
      cmake \
      ninja-build \
      libsodium-dev \
      pkg-config \
      ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# --- python deps ---
COPY requirements.txt /app/requirements.txt
RUN python3 -m pip install --no-cache-dir --upgrade pip setuptools \
 && python3 -m pip install --no-cache-dir -r /app/requirements.txt

# --- app + vendored neuropil source ---
COPY . /app

# --- build libneuropil.so + _neuropil CFFI extension (vendored neuropil) ---
RUN ./scripts/build_neuropil.sh

# --- runtime environment (scripts/run.sh also sets these) ---
ENV PYTHONPATH=/app:/app/vendor/neuropil/bindings/python_cffi \
    LD_LIBRARY_PATH=/app/vendor/neuropil/build \
    HOST=0.0.0.0 \
    PORT=8000 \
    NP_HOST=127.0.0.1 \
    NP_PORT=4242 \
    NP_PROTO=tcp4

EXPOSE 8000 4242

# build-once + exec uvicorn; run.sh only rebuilds if libneuropil.so is absent
ENTRYPOINT ["bash", "/app/scripts/run.sh"]
