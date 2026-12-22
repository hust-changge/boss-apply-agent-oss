-- Opens a blank tab at the end of the front window, returns the new tab count (= its index).
on run argv
  tell application "Safari"
    tell front window to make new tab at end of tabs with properties {URL:"about:blank"}
    return count of tabs of front window
  end tell
end run
