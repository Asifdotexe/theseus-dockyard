# Local setup guide (macOS, Windows, Linux)

Install these four tools once, then follow [Start as a developer](../README.md#start-as-a-developer). `uv` manages Python 3.12+ automatically, and Docker is not required for local development.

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

1. Install Git via `winget install Git.Git` (or from [git-scm.com](https://git-scm.com/download/win)).
2. Install Visual Studio C++ Build Tools (required by Rust on Windows for the linker): download [Visual Studio Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/), run the installer, and check "Desktop development with C++".
3. Install Rust, `uv`, and `just` in PowerShell:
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

After restarting your shell, install `just` via Cargo:

```bash
cargo install just
```

---

## Next step

Return to [Start as a developer](../README.md#start-as-a-developer) to clone the repo, run `just setup`, and verify with `just doctor`.
