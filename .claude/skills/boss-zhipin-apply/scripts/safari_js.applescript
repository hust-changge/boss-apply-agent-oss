on run argv
  tell application "Safari" to do JavaScript (item 1 of argv) in current tab of front window
end run
