# Local Setup Guide (macOS, Windows, Linux)

Install these four tools once, then follow [Start as a Developer](../README.md#start-as-a-developer). (`uv` manages Python 3.12+ automatically, and Docker is **not** required for local development.)

---

## macOS

```bash
xcode-select --install                                               # Git + C toolchain
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh       # Rust (cargo)
curl -LsSf https://astral.sh/uv/install.sh | sh                      # uv (Python manager)
brew install just                                                    # Task runner
```

Restart your terminal so `cargo` and `uv` are on `PATH`.

---

## Windows

1. **Git:** Install via `winget install Git.Git` (or [git-scm.com](https://git-scm.com/download/win)).
2. **C++ Build Tools (required by Rust on Windows):** Download [Visual Studio Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/), run the installer, and check **Desktop development with C++**.
3. **Rust, `uv`, and `just` (PowerShell):**
   ```powershell
   winget install Rustlang.Rustup
   powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
   winget install Casey.Just
   ```

Restart PowerShell so `cargo`, `uv`, and `just` are on `PATH`.

---

## Linux (Ubuntu / Debian)

```bash
sudo apt update && sudo apt install -y git curl build-essential perl
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install `just` via Cargo (after restarting your shell):

```bash
cargo install just
```

---

## Next Step

Return to [Start as a Developer](../README.md#start-as-a-developer) to clone the repo, run `just setup`, and verify with `just doctor`.
