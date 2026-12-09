### What this is

This is an unofficial build of LarpCity for Linux with Proton. It is LarpCity {release} with the changes listed on the release page (the same list is in `Larp/BUILD.txt`). It is not made or supported by the LarpCity team, so please do not report problems with this build to them.

### Before you start

- You need LarpCity {release} installed and working first. Get it here: {release_url}
- Make a backup of your Larp folder, so you can go back if you need to. In the folder that holds it, run: `cp -a Larp Larp-backup`
- Your saves, settings and caches are not in the Larp folder. By default they are in `~/.local/share/larp` and `~/.cache/larp` (or where your `~/.config/larp/linux.env` points). This update does not touch them.

### Steps

1. Download `{zip}` from the release page.
2. Extract it into the folder that holds your Larp folder, not into the Larp folder itself. The zip has a Larp folder inside, so the files land in the right place.
3. When asked, say yes to replacing files.
4. Check that you did not end up with a Larp folder inside your Larp folder (`Larp/Larp`). If you did, delete the inner one and extract again, one folder higher.
5. Start larp the same way as before (see `Larp/README-LINUX.txt`).

{cache_impact}

### How to check it worked

First, check that the new larp.exe is in place. Open a terminal in the folder that holds your Larp folder (not in the Larp folder itself) and run:

`echo "{exe_sha}  Larp/bin/larp.exe" | sha256sum -c`

- `Larp/bin/larp.exe: OK` means the update is in place.
- `Larp/bin/larp.exe: FAILED` means the larp.exe there is not the one from this update, so the files were not replaced. Extract the zip again and say yes to replacing files.
- `No such file or directory` means there is no `Larp/bin/larp.exe` in the folder you ran it from. Go to the folder that holds your Larp folder and run it again.

Second, when larp starts, it writes a log to the terminal and to `play.log` (by default `~/.local/share/larp/play.log`). Near the top, look for this line:

`LarpCity (github.com/larpcity/larp): larp build dev`

If it names a version there instead of `dev`, you are still running the official build: the files were not replaced.

### Going back

Extract the official {release} UPDATE zip (`{official_zip}`, from {release_url}) the same way, and say yes to replacing files. Or put your backup folder back in place.

### Checking the download

The release page lists the SHA-256 of the zip. To check yours, run this in the folder you downloaded it to:

`sha256sum {zip}`

The code it prints must match the one on the release page (upper or lower case does not matter).
