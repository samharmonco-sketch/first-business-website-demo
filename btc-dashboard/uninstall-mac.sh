#!/bin/bash
# Stops the background recorder and removes it from login items. Your recorder.db data is kept.
LABEL="com.btcdashboard.recorder"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "Recorder stopped." || echo "Recorder wasn't running."
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist" && echo "Removed from login. Data in recorder.db is kept."
