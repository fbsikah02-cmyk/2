#!/bin/bash
# -----------------------------------------------------------------------------
# Script to automate the setup process for the project environment.
# -----------------------------------------------------------------------------

# Exit immediately if a command exits with a non-zero status.
set -e

echo "--- Starting Project Setup ---"
echo "This script will install all necessary dependencies."
echo ""

# Step 1: Update package lists from the repositories
echo "[STEP 1/3] Updating package manager lists (apt-get update)..."
sudo apt-get update
echo "Package lists updated successfully."
echo ""

# Step 2: Install system dependencies required by Playwright browsers to run
echo "[STEP 2/3] Installing system dependencies for browsers..."
sudo apt-get install -y libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libatspi2.0-0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libxkbcommon0 libasound2t64
echo "System dependencies installed successfully."
echo ""

# Step 3: Install the browsers (Chromium, Firefox, etc.) via Playwright
echo "[STEP 3/3] Installing Playwright browsers..."
python -m playwright install
echo "Playwright browsers installed successfully."
echo ""

echo "--- ✅ SETUP COMPLETE! ---"
echo "The environment is ready. You can now run the main script:"
echo "python auto_restart_parallel.py"
