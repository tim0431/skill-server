on run argv
	-- 参数: 源文件夹名, 分界日期(YYYY-MM-DD), [账号邮箱(可选)]
	set srcName to item 1 of argv
	set dateStr to item 2 of argv
	set acctEmail to "sunpengyu@chinantd.com"
	if (count of argv) >= 3 then set acctEmail to item 3 of argv
	
	-- 解析 YYYY-MM-DD
	set AppleScript's text item delimiters to "-"
	set dparts to text items of dateStr
	set AppleScript's text item delimiters to ""
	set y to (item 1 of dparts) as integer
	set mo to (item 2 of dparts) as integer
	set d to (item 3 of dparts) as integer
	set monthNames to {January, February, March, April, May, June, July, August, September, October, November, December}
	
	tell application "Microsoft Outlook"
		set acct to exchange account acctEmail
		set srcF to folder srcName of acct
		
		set cutoff to current date
		set year of cutoff to y
		set month of cutoff to (item mo of monthNames)
		set day of cutoff to d
		set hours of cutoff to 0
		set minutes of cutoff to 0
		set seconds of cutoff to 0
		
		set totalCount to count of messages of srcF
		set oldCount to count of (messages of srcF whose time received < cutoff)
		return (srcName & "|total=" & totalCount & "|old=" & oldCount)
	end tell
end run
