# Server Setup Guide (VPS / Headless / Docker)

Use this guide when setting up `theseus-dockyard` from scratch on a fresh server to run data-processing workloads.

---

## Option A: Bare-Metal Ubuntu / Debian Server (Recommended)

1. **Install system packages** (`perl` and `build-essential` are needed to compile vendored `OpenSSL` and `libgit2`):
   ```bash
   sudo apt update && sudo apt install -y git curl build-essential perl ca-certificates
   ```

2. **Install Rust, `uv`, and `just`:**
   ```bash
   curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
   source "$HOME/.cargo/env"
   curl -LsSf https://astral.sh/uv/install.sh | sh
   export PATH="$HOME/.local/bin:$PATH"
   cargo install just
   ```

3. **Clone and configure secrets:**
   ```bash
   git clone https://github.com/Asifdotexe/theseus-dockyard.git
   cd theseus-dockyard
   cp .env.example .env
   ```
   Edit `.env` and set:
   - `GITHUB_TOKEN` — required for corpus discovery & avoiding GitHub rate limits.
   - `HF_TOKEN` / `ZENODO_TOKEN` — only needed if this server will publish datasets.

4. **Build and verify:**
   ```bash
   just setup
   just doctor
   ```
   Confirm `just doctor` prints `[OK]` for `git`, `cargo`, `uv`, `rust engine`, `duckdb`, and `github api`.

---

## Option B: Docker Container

If you prefer an isolated container with all toolchains pre-installed:

```bash
git clone https://github.com/Asifdotexe/theseus-dockyard.git
cd theseus-dockyard
cp .env.example .env   # Add GITHUB_TOKEN
docker build -t theseus-dockyard .
docker run --rm --env-file .env theseus-dockyard
```
