-- argv: tab index, URL. Navigates a specific tab of the front window (no waiting).
on run argv
  set theTab to (item 1 of argv) as integer
  set theURL to item 2 of argv
  tell application "Safari" to set URL of tab theTab of front window to theURL
end run
