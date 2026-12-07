How to use the Shana Mod Engine:

There are six buttons to choose from:
	-Launch Script Editor
	-Launch Texture Studio
	-Launch Video Studio
	-Launch Text Patcher
	-Launch Battle Manager
	-Launch ISO Studio
_______

What each program does:
The Script Editor allows you to create/edit the script files located in SC.AFS.  It uses a form of list to display all of the engine codes the game uses to make the VN section run.  You should be able to do about everything the engine requires, and most of it is labelled.

The Graphics Studio allows you to edit the graphics in the obj files (BK.AFS, SP.AFS, BU.AFS, PT.afs), PR.bin and LT.bin.  PR.bin holds UI elements and some effects.  LT.bin holds the font characters the VN section uses.  The program should be able to edit most of what you need (some trial and error required for PR.bin, and use of a hex editor to find the palette offsets at the end of the file.

The Video Studio allows you to edit extracted SFD files and repack them in to SFD.  You will have to provide the extracted ADX/Extracted video files.  I used VGMToolkit's Video Multideplexer to do my edits.

The Text Patcher allows you to change the size of the in-game text.  For the most part, it's pretty self explanatory.

The Battle Manager allows you to edit how battles work.

The ISO Studio allows you to patch your ISO file and create a working directory for your ISO, and rebuild it.  Note: the files in the directory are what the game holds.  This tool requires the PS2 ISO Rebuilder v3.2, which you'll have to provide and rename to "ps2_iso_rebuilder.exe".  You will also need to provide your own ISO file.  Both of these should be placed in the bin folder.  If you'd like more control, you can skip using this program.  It's mainly just for ease of use, as all these programs are.
_______

Little guide to using the ISO Studio:
	-Firstly, make sure you have all required tools (a Shana ISO file and PS2 ISO Rebuilder v3.2 renamed to "ps2_iso_rebuilder.exe")
	-Next, choose the ISO (make sure there are no spaces in the ISO name) you're editing from the dropdown menu, then click the "Dump ISO and patch MD5" button.  Follow the prompts given.
	-Now, you should have a folder with the name @[ISO name].ISO.  This folder holds the files you'll need to edit.  You'll have to extract the AFS/SFD files and/or demultiplex in order to get the right files (For AFS, usually an obj file, unless it's video, then you'll have to extract the SF/SFD files and demultiplex.)  You'll also need to repack the extracted AFS.  SFD files should be accounted for in the Video Studio.
	-Once you've made your edits, check your Script files.  If they exceed 96kb, use the "Script file base value (KB)" box to change the amount of memory needed for the largest file (don't use decimals;  round up), then click "Patch SLPS Size".
	-Finally, click the "Rebuild ISO" button and follow the prompts given.

For the most part, once you've done the ISO dump, you shouldn't have to redump, and as long as you select the ISO file you originally dumped, you'll always be able just click rebuild.  Note: the PS2 ISO Rebuilder makes a new ISO file, which is why I mentioned selecting the original unmodified file.
_______

Guide to using the PR.bin section in the Graphics Studio:
	-Firstly, click the "Select PR.BIN" button and navigate to where PR.BIN is stored.
	-Next, click "Scan Archive Blocks".  This will load all graphic offsets in the "Detected Graphics:" dropdown.
	-Select a dropdown option, then determine if the image is a 4bpp image or an 8bpp image, select that option, click "Load Pixels to RAM", then mess with the width segment to get the graphic to align correctly (There are multiple that use weird sizes, so start with multiples of 32 and move it around until the image snaps in place correctly.)
	-Mess with the palette settings (the palette will default to increments of 0x40 or 0x400, so use the game as a base to check.  A Hex editor is very useful for getting the exact offsets for the palettes).  Once you find a palette that looks right, you can use the "Save Palette Mapping" button to save the palette to that dropdown option.
	-Once you have an editable image displayed, click the "Export as RGBA PNG" to export, make your edits (the program should use the closest matching colour to set the colours), then use the "Import PNG & Auto-Quantize/Inject" button.  Once that's done, your PR.bin should have the edit injected!  Check the game to make sure the edits imported correctly.  The PR.bin editor automatically refreshes, so it should be what the editor shows.

The PR.bin editor is a bit tricky to use.  The LT.bin editor is similer, but much easier, as all you have to do is select a character ID and export/import it.  As long as you set the character to 2bpp when editing, it'll work.
_______

Thank you for reading.  Hopefully, all of the other programs are self-explanatory.  I tried to make it so you didn't have to do too much to get it running (Only requires Python and the two things I mentioned in the ISO Studio section).  Just about everything installation-wise should be automated.

Anyways, buh bye!