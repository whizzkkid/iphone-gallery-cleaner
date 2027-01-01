-- Gallery Cleaner: the Mac app. It starts the program and shows its page in a
-- window of its own. If the window cannot be made, it opens the page in the
-- browser instead, so the app stays usable either way.
--
-- Keep this file ASCII only. Every message shown to the user comes from the
-- shell launcher (Contents/Resources/launch), which prints it in Korean.
-- No properties or globals on purpose: an applet tries to save changed ones
-- back into itself when it quits. The window is kept in the main thread's
-- dictionary instead.

use AppleScript version "2.4"
use scripting additions
use framework "Foundation"
use framework "AppKit"
use framework "WebKit"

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

-- Where the window is remembered while the app runs.
on windowStore()
	return current application's NSThread's mainThread()'s threadDictionary()
end windowStore

on appTitle()
	set titleText to "Gallery Cleaner"
	try
		set bundleName to current application's NSBundle's mainBundle()'s objectForInfoDictionaryKey:"CFBundleName"
		if bundleName is not missing value then set titleText to bundleName as text
	end try
	return titleText
end appTitle

on loadPage(webView, pageURL)
	set pageAddress to current application's NSURL's URLWithString:pageURL
	set pageRequest to current application's NSURLRequest's requestWithURL:pageAddress
	webView's loadRequest:pageRequest
end loadPage

on makeWindow(pageURL)
	set windowRect to current application's NSMakeRect(0, 0, 1200, 800)
	-- style 15 = titled + closable + miniaturizable + resizable, backing 2 = buffered
	set newWindow to current application's NSWindow's alloc()'s initWithContentRect:windowRect styleMask:15 backing:2 defer:false
	newWindow's setReleasedWhenClosed:false
	newWindow's setTitle:(my appTitle())
	newWindow's setContentMinSize:(current application's NSMakeSize(880, 560))
	newWindow's setCollectionBehavior:128
	set webConfig to current application's WKWebViewConfiguration's alloc()'s init()
	set webView to current application's WKWebView's alloc()'s initWithFrame:windowRect configuration:webConfig
	newWindow's setContentView:webView
	newWindow's |center|()
	newWindow's setFrameAutosaveName:"GalleryCleanerMainWindow"
	my loadPage(webView, pageURL)
	(my windowStore())'s setObject:newWindow forKey:"GalleryCleanerWindow"
	newWindow's makeKeyAndOrderFront:(missing value)
	newWindow's makeFirstResponder:webView
end makeWindow

-- Show the page: in the app's own window, or in the browser if that fails.
on showPage(pageURL, isFresh)
	try
		set oldWindow to (my windowStore())'s objectForKey:"GalleryCleanerWindow"
		if oldWindow is missing value then
			my makeWindow(pageURL)
		else
			if isFresh then my loadPage(oldWindow's contentView(), pageURL)
			oldWindow's makeKeyAndOrderFront:(missing value)
		end if
		activate
	on error errText
		try
			do shell script (my launcherCommand()) & " note " & quoted form of ("window: " & errText)
		end try
		try
			do shell script (my launcherCommand()) & " open"
		on error browserError
			my showError(browserError)
		end try
	end try
end showPage

-- Start the program if it is not running. Returns {address, whether it was just started}.
on startProgram()
	set serveOutput to do shell script (my launcherCommand()) & " serve"
	set isFresh to false
	if (count of paragraphs of serveOutput) > 1 then
		if (paragraph 2 of serveOutput) is "started" then set isFresh to true
	end if
	return {paragraph 1 of serveOutput, isFresh}
end startProgram

-- Double-click: start the program and show its page.
on run
	set startFailed to false
	set pageInfo to {"", false}
	try
		set pageInfo to my startProgram()
	on error errText
		set startFailed to true
		my showError(errText)
	end try
	if startFailed then
		quit
	else
		my showPage(item 1 of pageInfo, item 2 of pageInfo)
	end if
end run

-- Clicking the Dock icon while it is running: bring the window back.
on reopen
	set startFailed to false
	set pageInfo to {"", false}
	try
		set pageInfo to my startProgram()
	on error errText
		set startFailed to true
		my showError(errText)
	end try
	if not startFailed then my showPage(item 1 of pageInfo, item 2 of pageInfo)
end reopen

-- Every few seconds: if the program has stopped by itself, quit this app too.
-- If it stopped unexpectedly, "why" returns a message to show first.
on idle
	set programGone to false
	try
		do shell script (my launcherCommand()) & " alive"
	on error
		set programGone to true
	end try
	if programGone then
		set whyText to ""
		try
			set whyText to do shell script (my launcherCommand()) & " why"
		end try
		if whyText is not "" then my showError(whyText)
		quit
	end if
	return 5
end idle

-- Quit (menu, Cmd-Q, Dock, logout): stop the program first.
on quit
	try
		do shell script (my launcherCommand()) & " stop"
	end try
	continue quit
end quit
