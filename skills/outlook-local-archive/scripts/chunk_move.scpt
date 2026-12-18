on run argv
	-- 参数: 源文件夹名, 目标文件夹名, 分界日期(YYYY-MM-DD), 每批数量, [账号邮箱(可选)]
	set srcName to item 1 of argv
	set dstName to item 2 of argv
	set dateStr to item 3 of argv
	set chunkSize to (item 4 of argv) as integer
	set acctEmail to "sunpengyu@chinantd.com"
	if (count of argv) >= 5 then set acctEmail to item 5 of argv
	
	-- 解析 YYYY-MM-DD（避免区域化日期字符串解析失败）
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
		set dstF to folder dstName of on my computer
		
		set cutoff to current date
		set year of cutoff to y
		set month of cutoff to (item mo of monthNames)
		set day of cutoff to d
		set hours of cutoff to 0
		set minutes of cutoff to 0
		set seconds of cutoff to 0
		
		set oldMsgs to (messages of srcF whose time received < cutoff)
		set remaining to count of oldMsgs
		set toMove to chunkSize
		if remaining < chunkSize then set toMove to remaining
		
		set moved to 0
		set errCount to 0
		repeat with m in oldMsgs
			if moved is toMove then exit repeat
			try
				move m to dstF
				set moved to moved + 1
			on error
				set errCount to errCount + 1
			end try
		end repeat
		
		set afterRemaining to count of (messages of srcF whose time received < cutoff)
		set srcTotal to count of messages of srcF
		set dstTotal to count of messages of dstF
		return (srcName & "|moved=" & moved & "|err=" & errCount & "|remaining=" & afterRemaining & "|src=" & srcTotal & "|dst=" & dstTotal)
	end tell
end run
