#!/usr/bin/env bash
SERVICE_NAME="com.$(whoami).odyssey-dvd-burner"
TARGET="${HOME}/Library/LaunchAgents/${SERVICE_NAME}.plist"

if [ -f "${TARGET}" ]; then
  launchctl unload "${TARGET}" 2>/dev/null || true
  rm -f "${TARGET}"
  echo "✅ Service ${SERVICE_NAME} stopped and uninstalled."
else
  echo "Service was not installed."
fi
