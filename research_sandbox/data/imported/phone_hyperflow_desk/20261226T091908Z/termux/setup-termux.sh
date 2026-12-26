#!/data/data/com.termux/files/usr/bin/bash
# ============================================================
# HyperFlow Desk — Termux setup (clone + install + first run)
# One-shot: installs Python/git, clones the repo (branch with the
# full system), verifies it with the selftest, and prepares the
# auto-start scripts (Termux:Boot + wake-lock).
# ============================================================
set -e

REPO_URL="https://github.com/Hadi111-php/futures-scalp-lab-v2-2-.git"
BRANCH="arena/c6bdb87e-futures-scalp-lab-v2-2"
INSTALL_DIR="${HYPERFLOW_INSTALL_DIR:-$HOME/futures-scalp-lab}"

echo "== HyperFlow Desk / Termux setup =="

# ---- 1. packages ------------------------------------------------
echo "[1/5] Installing packages (python, git)..."
pkg update -y
pkg install -y python git

# ---- 2. clone (or update) --------------------------------------
echo "[2/5] Cloning repository..."
if [ -d "$INSTALL_DIR/.git" ]; then
    echo "   Already cloned at $INSTALL_DIR — updating..."
    git -C "$INSTALL_DIR" fetch origin
    git -C "$INSTALL_DIR" checkout "$BRANCH"
    git -C "$INSTALL_DIR" pull --ff-only origin "$BRANCH" || echo "   (no fast-forward; keeping local state)"
else
    if git ls-remote "$REPO_URL" >/dev/null 2>&1; then
        git clone --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
    else
        # Private repo: ask for a read-only GitHub Personal Access Token.
        # The token is used ONCE for the clone and is NOT stored anywhere.
        echo "   Repository needs authentication."
        echo "   Paste a GitHub Personal Access Token (repo scope, read-only is enough):"
        read -rs TOKEN
        echo
        git clone --branch "$BRANCH" "https://x-access-token:${TOKEN}@github.com/Hadi111-php/futures-scalp-lab-v2-2-.git" "$INSTALL_DIR"
        git -C "$INSTALL_DIR" remote set-url origin "$REPO_URL"   # strip token from config
        unset TOKEN
    fi
fi

# ---- 3. make scripts executable --------------------------------
echo "[3/5] Preparing scripts..."
chmod +x "$INSTALL_DIR/hyperflow-desk/termux/"*.sh

# ---- 4. offline selftest (proves the system is healthy) --------
echo "[4/5] Running selftest (offline, ~30 seconds)..."
cd "$INSTALL_DIR/hyperflow-desk"
SELFTEST_LOG="$HOME/hyperflow-selftest.log"
if python3 -m core.selftest > "$SELFTEST_LOG" 2>&1; then
    tail -2 "$SELFTEST_LOG"
    echo "   Selftest PASSED."
else
    tail -15 "$SELFTEST_LOG"
    echo "   Selftest FAILED — see $SELFTEST_LOG"
    exit 1
fi

# ---- 5. auto-start at boot (Termux:Boot) -----------------------
echo "[5/5] Installing boot auto-start..."
mkdir -p "$HOME/.termux/boot"
cat > "$HOME/.termux/boot/start-hyperflow.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
# Start HyperFlow Desk automatically when the phone boots.
termux-wake-lock 2>/dev/null || true
bash "$INSTALL_DIR/hyperflow-desk/termux/start-termux.sh"
EOF
chmod +x "$HOME/.termux/boot/start-hyperflow.sh"

echo
echo "== Setup complete =="
echo "Start now:        bash $INSTALL_DIR/hyperflow-desk/termux/start-termux.sh"
echo "Dashboard:        http://localhost:8080"
echo "Auto-start boot:  install the Termux:Boot app (F-Droid) once — the script"
echo "                  in ~/.termux/boot/ then starts the system at phone boot."
echo "Important:        disable Android battery optimization for Termux,"
echo "                  otherwise Android kills it in the background."
