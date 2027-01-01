-- Gallery Cleaner: the small Mac app that starts the program and opens its page.
-- Keep this file ASCII only. Every message shown to the user comes from the
-- shell launcher (Contents/Resources/launch), which prints it in Korean.

on launcherCommand()
	set bundlePath to POSIX path of (path to me)
	if bundlePath does not end with "/" then set bundlePath to bundlePath & "/"
	return quoted form of (bundlePath & "Contents/Resources/launch")
end launcherCommand

on showError(errText)
	activate
	try
		set lineCount to count of paragraphs of errText
		if lineCount > 1 then
			display alert (paragraph 1 of errText) message (text from paragraph 2 to paragraph lineCount of errText)
		else
			display alert errText
		end if
	on error
		display alert errText
	end try
end showError

-- Double-click: start the program (if it is not running yet) and open its page.
on run
	set startFailed to false
	try
		do shell script launcherCommand() & " start"
	on error errText
		set startFailed to true
		showError(errText)
	end try
	if startFailed then quit
end run

-- Clicking the Dock icon while it is running: open the page again.
on reopen
	try
		do shell script launcherCommand() & " open"
	on error errText
		showError(errText)
	end try
end reopen

-- Every few seconds: if the program has stopped by itself, quit this app too.
-- If it stopped unexpectedly, "why" returns a message to show first.
on idle
	set programGone to false
	try
		do shell script launcherCommand() & " alive"
	on error
		set programGone to true
	end try
	if programGone then
		set whyText to ""
		try
			set whyText to do shell script launcherCommand() & " why"
		end try
		if whyText is not "" then showError(whyText)
		quit
	end if
	return 5
end idle

-- Quit (Dock menu, Cmd-Q, logout): stop the program first.
on quit
	try
		do shell script launcherCommand() & " stop"
	end try
	continue quit
end quit
