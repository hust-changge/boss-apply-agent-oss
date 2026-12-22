-- argv: URL, JS (pass "null" for no JS). Both args are REQUIRED.
on run argv
  set theURL to item 1 of argv
  set theJS to item 2 of argv
  tell application "Safari"
    if (count of windows) = 0 then make new document
    set URL of current tab of front window to theURL
  end tell
  delay 4
  tell application "Safari" to do JavaScript theJS in current tab of front window
end run
