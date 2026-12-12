# Lightweight Debian Bookworm base image with Python 3.12 pre-installed
FROM python:3.12-slim-bookworm

# Suppress interactive apt prompts, pin Rust/Cargo to system paths, and expose Rust + uv on PATH
ENV DEBIAN_FRONTEND=noninteractive \
    CARGO_HOME=/usr/local/cargo \
    RUSTUP_HOME=/usr/local/rustup \
    PATH="/usr/local/cargo/bin:/root/.local/bin:${PATH}"

# Install minimal build/network tools (C compiler + perl for vendored OpenSSL) and clear apt cache to shrink image
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    ca-certificates \
    build-essential \
    pkg-config \
    perl \
    && rm -rf /var/lib/apt/lists/*

# Install Rust (stable), uv, and just
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable \
    && curl -LsSf https://astral.sh/uv/install.sh | sh \
    && curl --proto '=https' --tlsv1.2 -sSf https://just.systems/install.sh | bash -s -- --to /usr/local/bin

WORKDIR /app

# Copy dependency manifests and source before building so Docker caches layers efficiently
COPY pyproject.toml justfile .env.example ./
COPY engine/Cargo.toml engine/Cargo.toml
COPY engine/src/ engine/src/
COPY scripts/ scripts/

RUN uv sync && cargo build --release --manifest-path engine/Cargo.toml

CMD ["just", "doctor"]
