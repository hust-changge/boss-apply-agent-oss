on run argv
  set theTab to (item 1 of argv) as integer
  set theJS to item 2 of argv
  tell application "Safari" to do JavaScript theJS in tab theTab of front window
end run
