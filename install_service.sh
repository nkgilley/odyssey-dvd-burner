#!/usr/bin/env bash
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${HOME}/Library/LaunchAgents"
SERVICE_NAME="com.$(whoami).odyssey-dvd-burner"
TARGET="${TARGET_DIR}/${SERVICE_NAME}.plist"

mkdir -p "${TARGET_DIR}"

echo "Generating LaunchAgent service at ${TARGET}..."
cat << PLIST > "${TARGET}"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${SERVICE_NAME}</string>
    <key>ProgramArguments</key>
    <array>
        <string>${DIR}/venv/bin/python</string>
        <string>${DIR}/app.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>${DIR}</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>${DIR}/server.log</string>
    <key>StandardErrorPath</key>
    <string>${DIR}/server.log</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
</dict>
</plist>
PLIST

# Unload previous instance if running
launchctl unload "${TARGET}" 2>/dev/null || true
launchctl load "${TARGET}"

echo "✅ Odyssey DVD Master installed and running in background!"
echo "📍 Access web app: http://localhost:5055"
echo "🪵 Logs located at: ${DIR}/server.log"
