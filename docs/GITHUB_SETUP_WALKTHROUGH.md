# Setting up GitHub so LogScan can build its own Windows installer (US-20)

This is a step-by-step walkthrough for Gal, written assuming no prior
GitHub experience (per Gal's own note: "I don't have enough experience
to do so"). It only needs to be done **once** — after this, every future
version's installer builds itself automatically.

If any step doesn't match what you see on screen (GitHub's own web UI
changes over time), tell Claude what you're seeing and the exact wording
can be corrected together — this doc is meant to be kept accurate, not
followed blindly if it's gone stale.

## What you're setting up, in plain terms

Right now, LogScan's code lives only inside this Cowork session's
temporary workspace. To get a real, installable Windows `.exe`, the code
needs to live somewhere GitHub can see it, so GitHub's own free
Windows-based build robots (called "GitHub Actions") can turn it into a
real installer automatically, every time the code changes. You don't
need to know anything about how that build process works internally —
you just need a place (a "repository", or "repo") for the code to live.

## Step 1 — Create a free GitHub account (skip if you already have one)

1. Go to github.com and click "Sign up".
2. Follow the prompts (email, username, password). The free plan is all
   this needs — private repos are free too.

**Test step:** you can log in at github.com and see your own dashboard.

## Step 2 — Create a new, empty repository for LogScan

1. Once logged in, click the "+" icon in the top-right corner, then
   "New repository".
2. Repository name: `logscan` (or anything you like — it doesn't have to
   match exactly).
3. Visibility: **Private** is recommended (this is your own internal
   tool, no reason to make it public) — Private repos get GitHub Actions
   for free too, same as public ones.
4. **Important: do NOT check "Add a README file" or add a `.gitignore` or
   license from GitHub's own template pickers.** This project already
   has all of those — adding GitHub's own would create a conflict you'd
   have to resolve by hand. Leave the repo completely empty.
5. Click "Create repository".

You'll land on a page with setup instructions GitHub shows automatically
— you can ignore those and follow the steps below instead, which match
this project's code exactly.

**Test step:** you're looking at a new, empty repository page with a
URL like `github.com/<your-username>/logscan`.

## Step 3 — Get the code from this session onto your own computer

The code currently lives in Claude's cloud workspace for this session,
not on your computer yet. The easiest path:

1. Ask Claude to send you the project as a zip file (the same way every
   version has been delivered so far).
2. Save it somewhere on your computer and unzip it — you should see a
   folder containing `run_app.py`, `logscan_desktop_app/`, `.github/`,
   `packaging/`, `.gitignore`, and so on.

## Step 4 — Install Git on your computer (skip if you already have it)

1. Go to git-scm.com/downloads and download Git for Windows.
2. Run the installer, accepting the defaults is fine.

**Test step:** open a Command Prompt or PowerShell window and type
`git --version` — it should print a version number, not an error.

## Step 5 — Push the code to your new GitHub repository

Open a terminal (Command Prompt or PowerShell) **inside the unzipped
folder** (the one containing `run_app.py`) and run these commands one at
a time. Replace `<your-username>` with your actual GitHub username, and
`logscan` with whatever you actually named the repo in Step 2.

```
git init
git add -A
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/<your-username>/logscan.git
git push -u origin main
```

The first `git push` will likely open a browser window asking you to
sign in to GitHub to confirm — that's normal, sign in and it'll continue.

**Note:** if the unzipped folder already has its own `.git` folder
inside it (Claude may deliver it pre-initialized as a real git repo,
saving you the `git init`/`git add`/`git commit` steps above), you can
skip straight to adding the remote and pushing:

```
git remote add origin https://github.com/<your-username>/logscan.git
git branch -M main
git push -u origin main
```

**Test step:** refresh the GitHub repository page in your browser — you
should now see all the project's files listed there (README.md,
`logscan_desktop_app/`, `.github/`, etc.), not an empty repo anymore.

## Step 6 — Watch the first automatic build happen

Pushing code to the `main` branch is exactly what triggers a build —
nothing else to click.

1. On the GitHub repository page, click the "Actions" tab near the top.
2. You should see a workflow run called "Build Windows installer"
   already running (a yellow/orange dot) or just finished (a green
   checkmark or a red X).
3. Click into that run to watch its progress in real time — each step
   (checking out code, installing Python, running PyInstaller, running
   Inno Setup) is listed and expandable.

This first run typically takes several minutes (installing Python
packages and Inno Setup from scratch takes longer than later runs will,
since nothing is cached yet).

**Test step:** the run finishes with a green checkmark, not a red X. If
it's red, click into the failed step to see the error text, and send
that text back — it's a real, fixable bug in the build setup, the same
as any other bug in this project.

## Step 7 — Download and test the installer

1. On that same finished workflow run's page, scroll down to
   "Artifacts".
2. Click the artifact named `LogScan-Setup-<version>` to download it as
   a zip.
3. Unzip it — inside is one file, `LogScan-Setup-<version>.exe`.
4. Copy that `.exe` to your real Windows machine (if you're not already
   on it) and double-click it to run the installer.

**Expected, not a bug:** Windows SmartScreen will very likely show an
"Unrecognized publisher, Windows protected your PC" warning the first
time you run it — this is because the installer isn't code-signed yet
(a deliberate, already-agreed decision to defer signing past v1). Click
"More info", then "Run anyway" to proceed.

**Test step:** LogScan installs, a Start Menu shortcut (and optionally a
desktop shortcut, if you checked that box during install) appears, and
launching it opens the exact same app you've already been testing —
your existing `~/.logscan` data (everything you've already ingested) is
still there, untouched.

## Going forward — you shouldn't need to repeat most of this

Once the repository exists and is connected, every future version is
just:

1. Claude delivers the updated code (as it always has).
2. You (or Claude, if working directly in a connected folder) copy the
   changed files into your local copy of the repo, then run:
   ```
   git add -A
   git commit -m "describe what changed"
   git push
   ```
3. GitHub automatically builds a fresh installer within a few minutes —
   check the Actions tab, download the new artifact, done.

For a version you actually want to hand out as a real numbered release
(not just a test build), also run:
```
git tag v4.9.33
git push --tags
```
This makes GitHub automatically create a proper "Release" page with the
installer attached — a stable link you (or anyone else) can come back to
later, instead of having to dig through the Actions history.
