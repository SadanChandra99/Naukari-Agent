# Run it, rebuild it, publish it and share it (the owner's guide)

This is the one place that answers: **how do I run it on my own computer, how do I run it in a container, what do I do after I change the code, how do I build and publish a new image, and what do I send to other people.** Every step is written out; copy the commands as they are.

> Replace `sadanchandra99` with your own Docker Hub name if it is different. Commands for macOS and Linux are in the grey blocks marked `bash`; Windows (PowerShell) versions are given where they differ.

**Contents**
1. [Pick your way to run it](#1-pick-your-way-to-run-it)
2. [Way A: run it natively on your computer (no container)](#2-way-a-run-it-natively-on-your-computer-no-container)
3. [Way B: run it in a container with Podman or Docker, built from your code](#3-way-b-run-it-in-a-container-built-from-your-code)
4. [Way C: run the published image (what other people do)](#4-way-c-run-the-published-image-what-other-people-do)
5. [After you change the code: redeploy](#5-after-you-change-the-code-redeploy)
6. [Build and publish a new image](#6-build-and-publish-a-new-image)
7. [How other people get your latest changes (the whole journey)](#7-how-other-people-get-your-latest-changes-the-whole-journey)
8. [Share it with other people](#8-share-it-with-other-people)
9. [Where your data lives, and how to reset it](#9-where-your-data-lives-and-how-to-reset-it)
10. [The optional Claude CLI (AI without an API key)](#10-the-optional-claude-cli-ai-without-an-api-key)
11. [Cheat sheet](#11-cheat-sheet)
12. [When something goes wrong](#12-when-something-goes-wrong)

---

## 1. Pick your way to run it

| | Way A: natively | Way B: container from your code | Way C: published image |
|---|---|---|---|
| Who it is for | you, while developing | you, to test exactly what others will get | other people (and you, to test the real thing) |
| Needs the source code | yes | yes (to build) | **no** |
| Needs Docker or Podman | no | yes | yes |
| Where the code runs | your computer | a container | a container |
| The agent's browser (Chromium) | your computer | your computer (the launcher starts it) | your computer (the launcher starts it) |
| Start with | `start.command` / `start.bat` / `./start.sh` | `podman build ...` then the launcher | double-click `Naukri-Agent.command` / `.bat` |

In every way the **dashboard opens in your normal browser** and the **agent's Chromium opens on your own screen** (a blue-icon Chromium, never Google Chrome). A container cannot open windows on your desktop, which is why the launcher starts Chromium on your computer and the container drives it.

---

## 2. Way A: run it natively on your computer (no container)

Nothing has to be installed first. The first start downloads a private Python, the packages and Chromium (about 250 MB, a few minutes). Later starts take seconds. Nothing is installed system-wide; deleting the project folder removes everything.

### 2.1 First start

1. **Get the code**
   ```bash
   git clone https://github.com/SadanChandra99/Naukari-Agent.git
   cd Naukari-Agent
   ```
   No Git? On GitHub choose **Code, Download ZIP**, unzip it and open that folder.
2. **Start it**
   | System | Do this |
   |---|---|
   | macOS | Double-click `start.command` (first time: right-click, **Open**, then **Open** again), or run `./start.sh` |
   | Windows | Double-click `start.bat` |
   | Linux | Run `./start.sh` |
3. **Wait.** A window shows progress. Keep it open while you use the app.
4. **Your browser opens on the dashboard, already signed in.** A Chromium window may also open; leave it open.

### 2.2 First use (in the browser)

1. **Settings** (optional): choose the AI model and your time zone. For the AI choices see [section 10](#10-the-optional-claude-cli-ai-without-an-api-key) and `docs/UI.md`.
2. **Add user**: upload the CV (PDF or DOCX). The agent builds the profile and the search settings from it.
3. Enter **your own** Naukri email and password, and optionally LinkedIn.
4. Set current CTC, expected CTC, notice period, cities, companies to avoid. You can change all of these later, even while it is running; the agent picks the new values up before the next job.
5. Press **Start**. It applies for real.
6. Watch the **Dashboard**: *Needs you* at the top, *Right now* and *Today* on each card, then the *Why summary*, *Jobs board* and *Live activity*.

### 2.3 Every day after

- **Start:** the same file as in 2.1.
- **Stop:** press **Ctrl+C** in the window, or close it.

### 2.4 Update to the latest code

```bash
# close the app first (Ctrl+C), then:
git pull
# start it again: it installs new packages and rebuilds the UI by itself when needed
```
Your users, logins and results are kept in `config/profiles/` and `data/`.

### 2.5 Developer mode (hot reload)

Needs your own Python 3.11 to 3.13 and Node.js 18+.
```bash
./start-backend.sh      # terminal 1: the API on http://127.0.0.1:8742
./start-frontend.sh     # terminal 2: the UI with hot reload on http://localhost:5742
```
Checks before you commit:
```bash
python -m ruff check app tests scripts      # lint
python -m pytest -q                         # all backend tests (about 10 minutes)
cd frontend && npx tsc --noEmit && npx vitest run     # UI types and tests
python scripts/build_ui.py                  # rebuild frontend/dist (the container serves this folder)
```

---

## 3. Way B: run it in a container built from your code

Use this to test **exactly what other people will get**, using your own computer. It needs Docker Desktop or Podman. This guide uses Podman because that is what is installed here; replace `podman` with `docker` if you use Docker Desktop.

### 3.1 One-time setup of Podman

**macOS**
```bash
brew install podman
podman machine init
podman machine start
```
**Windows (PowerShell)**
```powershell
winget install -e --id RedHat.Podman
podman machine init
podman machine start
```
After a restart of the computer you must run `podman machine start` again. Check that it works with `podman info` (it should print details, not an error).

### 3.2 Build the image from your code

Run this in the project folder. It takes about 3 to 5 minutes.
```bash
cd Naukari-Agent
podman build -t naukri-agent:local --build-arg IMAGE_NAME=naukri-agent:local .
```
- The tag `naukri-agent:local` is just your private name for it.
- The image contains the backend and the dashboard (`frontend/dist`), but **no browser**. Chromium runs on your computer.
- If you changed the web UI, run `python scripts/build_ui.py` first, so `frontend/dist` is up to date before the build.

### 3.3 Make sure an older copy is not running

```bash
./share/Stop-Naukri-Agent.command     # macOS / Linux   (Windows: share\Stop-Naukri-Agent.bat)
podman rm -f naukri-agent             # removes the old container; your data is kept in volumes
```
If it says there is no such container, that is fine.

### 3.4 Start it with the launcher

The image prints its own launcher. This one command checks Podman, makes sure Chromium is there (downloads it the first time, about 200 MB), starts Chromium on your screen, starts the container, waits until both answer and opens the dashboard signed in:
```bash
podman run --rm naukri-agent:local host-launcher | NAUKRI_IMAGE=naukri-agent:local sh
```
Windows (PowerShell):
```powershell
podman run --rm naukri-agent:local host-launcher-ps1 | Out-String | Invoke-Expression
```
(on Windows set the image first: `$env:NAUKRI_IMAGE = 'naukri-agent:local'`.)

Then set up a profile exactly as in [2.2](#22-first-use-in-the-browser).

### 3.5 Every day after (with your local image)

After the first run the launcher is saved on your computer. It makes a short `naukri-agent` command in `~/.local/bin` (or `/usr/local/bin`) when it can write there without a password; if that folder is not on your PATH, use `~/.naukri-agent/naukri-agent` instead. On a Mac it also puts a "Naukri Agent" icon on the Desktop.
```bash
NAUKRI_IMAGE=naukri-agent:local naukri-agent            # start
NAUKRI_IMAGE=naukri-agent:local naukri-agent status     # what is running
NAUKRI_IMAGE=naukri-agent:local naukri-agent stop       # stop (runs first, then Chromium, then the container)
```
Without `NAUKRI_IMAGE=...` the launcher uses the image it was printed from.

### 3.6 Useful container commands

```bash
podman ps                                # is it running?
podman logs -f naukri-agent              # live log (Ctrl+C leaves the log, not the app)
podman exec -it naukri-agent sh          # a shell inside the container
podman volume ls                         # your data volumes
```

### 3.7 Other ways to start the same container (optional)

- **Backend in the container, UI on your computer:** `./start-container.sh` (macOS/Linux), `start-container.command` (macOS double-click) or `start-container.bat` (Windows). The UI is then on http://localhost:5742.
- **`docker compose up -d` / `podman compose up -d`** from the project folder. The agent still needs a Chromium on your computer on port 9222, so you must also start one (the launcher is simpler). Use the launcher unless you have a reason not to.

---

## 4. Way C: run the published image (what other people do)

This is the same as Way B, but the image comes from Docker Hub instead of your own build, and **no source code is needed**.

```bash
podman run --rm docker.io/sadanchandra99/naukri-agent:latest host-launcher | sh
```
Windows (PowerShell):
```powershell
podman run --rm docker.io/sadanchandra99/naukri-agent:latest host-launcher-ps1 | Out-String | Invoke-Expression
```
- **Always write `docker.io/` in front of the name when you use Podman.** Without it Podman stops and asks which registry to use ("Please select an image").
- With Docker Desktop you can use `docker` instead of `podman`.
- `:latest` exists only after the code has been merged to the `main` branch ([section 6](#6-build-and-publish-a-new-image)). A branch has its own tag, for example `:feat-agent-apply`.

Test a branch image on your own computer, before you merge:
```bash
podman run --rm docker.io/sadanchandra99/naukri-agent:feat-agent-apply host-launcher \
  | NAUKRI_IMAGE=docker.io/sadanchandra99/naukri-agent:feat-agent-apply sh
```

For the non-technical, double-click version see `share/README.txt`.

---

## 5. After you change the code: redeploy

### 5.1 Redeploy in a container you built yourself (Way B)

```bash
# 1. rebuild the web UI if you touched frontend/
python scripts/build_ui.py

# 2. stop the running copy (your data is kept)
NAUKRI_IMAGE=naukri-agent:local naukri-agent stop
podman rm -f naukri-agent

# 3. rebuild the image
podman build -t naukri-agent:local --build-arg IMAGE_NAME=naukri-agent:local .

# 4. start again
NAUKRI_IMAGE=naukri-agent:local naukri-agent
```
- **Force a build that ignores the cache** (when a build keeps stale files): add `--no-cache` to the build command.
- **The launcher itself changed** (`launcher/naukri-agent.sh` or `.ps1`)? Re-run the one-command start from 3.4, which prints the new launcher from the new image.
- **Clean up old images:** `podman image prune` removes unused layers; `podman images` lists what you have.

### 5.2 Redeploy natively (Way A)

Close the app, `git pull`, start it again.

### 5.3 Update a published install (Way C)

On any computer that runs the published image:
```bash
naukri-agent update
```
It pulls the newest image, keeps all data, replaces the launcher and starts again. A plain double-click start does **not** pull a newer image by itself, so people need to run the update command to get a new version.

### 5.4 Check what you are running

```bash
podman ps --format "{{.Names}} {{.Image}} {{.Status}}"
podman image inspect naukri-agent:local --format "{{.Created}}"
```
The image creation time must be **after** your last code change. If it is older, the build did not pick your change up.

---

## 6. Build and publish a new image

### 6.1 The normal way: let GitHub build it (recommended)

The workflow `.github/workflows/docker-publish.yml` builds the image for **both** Intel/Windows (amd64) and Apple-silicon (arm64) computers and pushes it to Docker Hub. It runs by itself on every push.

**One-time setup (you already did it, this is the checklist)**
1. On Docker Hub create a repository named `naukri-agent` and set it to **public**.
2. On Docker Hub: Account settings, Personal access tokens, generate a token with **Read & Write** access.
3. On GitHub, in the repository: Settings, Secrets and variables, Actions, New repository secret:
   - `DOCKERHUB_USERNAME` = your Docker Hub name (`sadanchandra99`)
   - `DOCKERHUB_TOKEN` = the token from step 2

**Every time you want a new image**
1. Commit and push your branch: `git push`.
2. Open the repository's **Actions** tab and watch `docker-publish`. It takes about 2 to 3 minutes; the first run can take longer.
3. Which tag you get:
   | You pushed | Image tag |
   |---|---|
   | a branch, for example `feat/agent-apply` | `:feat-agent-apply` |
   | the `main` branch (after merging) | `:latest` |
   | a tag such as `v1.2.0` | `:1.2.0` |
   | any commit | also `:sha-<commit>` |
4. **To publish for everyone (`:latest`):** open a pull request, wait for the `ci` check to turn green, and merge into `main`. Open the pull request from the link `https://github.com/SadanChandra99/Naukari-Agent/compare/main...<your-branch>?expand=1`.
5. **To publish a numbered version** (people can pin it):
   ```bash
   git checkout main && git pull
   git tag v1.2.0
   git push origin v1.2.0
   ```
6. Check it arrived: open `https://hub.docker.com/r/sadanchandra99/naukri-agent/tags`. You should see the tag and both `amd64` and `arm64`.
7. Test the published image yourself (section 4) before you tell anyone.

If the workflow fails at the login step the secrets are missing. If it fails with "insufficient scopes" the token is read-only; make a Read & Write one and replace the secret. Then use **Re-run all jobs** on the run.

### 6.2 The manual way (only if GitHub is not available)

This builds both computer types on your machine and pushes them. It is slow (the non-native type is emulated) and I have not run it here, so prefer 6.1.
```bash
podman login docker.io                      # your Docker Hub name and an access token
IMG=docker.io/sadanchandra99/naukri-agent
podman build --platform linux/amd64,linux/arm64 \
  --manifest $IMG:1.2.0 \
  --build-arg IMAGE_NAME=$IMG:1.2.0 .
podman manifest push --all $IMG:1.2.0 docker://$IMG:1.2.0
```
To also move `:latest`, run the same `podman manifest push` with `docker://$IMG:latest`. Note that the launcher inside the image remembers the tag it was built with, so build `:latest` with `--build-arg IMAGE_NAME=$IMG:latest`.

### 6.3 Changing the Docker Hub name (only if you ever move)

1. Change the secret `DOCKERHUB_USERNAME`.
2. Regenerate the share files with the new name:
   ```bash
   python scripts/make_share.py docker.io/NEWNAME/naukri-agent:latest
   ```
3. Search for the old name in `share/README.txt` and the tests (`grep -rn sadanchandra99 .`) and update it, then commit.

---

## 7. How other people get your latest changes (the whole journey)

**The most important rule:** other people can only ever get what is **on Docker Hub**. A change that exists only on your computer, even one that is built into your local `naukri-agent:local` image, is invisible to them. A change reaches them in three steps: **you publish it, you tell them, they update.**

### 7.1 The journey at a glance

```
you change code on your computer
        |  (test it: section 5.1)
        v
git commit + git push            ->  your branch is on GitHub
        v
open a pull request, ci is green, merge to main
        v
GitHub builds the image (docker-publish, 2-3 minutes)
        v
Docker Hub has the new  :latest   (the "Last pushed" time on the tags page changes)
        v
YOU TELL THEM  (nothing tells them automatically)
        v
they run  naukri-agent update     ->  new image pulled, container replaced, their data kept
        v
they refresh the dashboard tab    ->  they see the new version
```

### 7.2 What you do after a code change, step by step

1. **Test it on your own computer first** (section 5.1): rebuild, restart, try the change in the dashboard.
2. **Run the checks** (section 2.5): ruff, pytest, `npx tsc --noEmit`, `npx vitest run`. The `ci` check on GitHub runs the same ones.
3. **Commit and push your branch**
   ```bash
   git add -A
   git commit -m "A short sentence that says what changed"
   git push
   ```
4. **Open the pull request** from `https://github.com/SadanChandra99/Naukari-Agent/compare/main...<your-branch>?expand=1`, wait for the `ci` check to turn green, and **merge** it into `main`.
5. **Watch the build.** On GitHub open the **Actions** tab and the `docker-publish` run for the merge. It takes about 2 to 3 minutes and must turn green.
6. **Check Docker Hub.** Open `https://hub.docker.com/r/sadanchandra99/naukri-agent/tags`. The `latest` tag must show a "last pushed" time of a few minutes ago, and both `amd64` and `arm64`.
7. **Try it as a user would** (this proves what others will get):
   ```bash
   podman pull docker.io/sadanchandra99/naukri-agent:latest
   podman run --rm docker.io/sadanchandra99/naukri-agent:latest host-launcher | sh
   ```
8. **Optional: give the release a number** so people can say "I am on 1.2.0":
   ```bash
   # first edit __version__ in app/__init__.py to "1.2.0", commit and merge it, then:
   git checkout main && git pull
   git tag v1.2.0
   git push origin v1.2.0
   ```
   The `__version__` in `app/__init__.py` is what the API reports at `/api/v1/version`. It is `1.0.0` today and **is not bumped automatically**, so change it when you tag a release or it will always say 1.0.0.
9. **Tell the people you share with** (7.3).

### 7.3 How do they know there is a new version?

**They don't find out by themselves.** There is no automatic notification: the app does not check for updates, and Docker Hub does not message anyone. The only way is that you tell them. Send a short message, for example:

> New version of the Naukri Agent is ready (1.2.0). To get it, open Terminal (Mac) or PowerShell (Windows) and run:  `naukri-agent update`
> Then refresh the dashboard page. Your users, CVs, logins and results are kept.
> What is new: (two or three lines, for example: "the Dashboard now shows why a job was skipped, and what needs you").

Ways to make this easier:
- **Keep a few lines of release notes** for every version (a message, or a GitHub Release on the tag). People update more willingly when they know what they get.
- **Use numbered tags** (7.2, step 8), so the message can name a version and people can check which one they have.
- **If you want an automatic "a new version is available" notice** inside the dashboard, that is not built yet; say so and it can be added.

### 7.4 How the update reaches their computer

What they run depends on how they started it:

| How they run it | The command that gets the latest image |
|---|---|
| They ran the launcher once, so `naukri-agent` exists (Mac, Linux, Windows) | `naukri-agent update` |
| They only have the share folder on a Mac | in Terminal, in that folder: `sh Naukri-Agent.command update` |
| They only have the share folder on Windows | in PowerShell, in that folder: `.\Naukri-Agent.bat update` |
| They started with the one-line command | the first run installed the `naukri-agent` command, so: `naukri-agent update`. (Running the one-line command again does **not** fetch a newer image: the engine reuses the copy it already has.) |
| They run it natively from the source code (Way A) | `git pull`, then start it again |

**A plain double-click start does not pull a newer image.** The launcher downloads the image only when there is none on the computer yet. Without the update command they keep running the old version, even after you published.

**What `update` does, in order**
1. Pulls `:latest` (or the tag they use) from Docker Hub.
2. Replaces the saved launcher with the newest one from that image.
3. Stops the old copy cleanly: the runs first, then the agent's Chromium, then the container.
4. Starts a **new container from the new image**, with the **same data volumes**, and opens the dashboard.

**What stays and what changes**
- **Kept:** users, CVs, logins, preferences, the job history, saved AI settings and the browser's Naukri and LinkedIn sign-ins. These live in volumes and in `~/.naukri-agent/chromium-profile`, not in the image.
- **Upgraded automatically:** the database. New versions add tables or columns at the first start (the same way the reason codes were added), so nobody needs to do anything.
- **Changed:** the code and the dashboard. The browser tab must be refreshed once; a normal refresh is enough because the dashboard page is sent with `no-cache`.
- **Do not go back to an older image** after a newer one has already upgraded the database. That has not been tested and may not work. To stay on a version on purpose, use its numbered tag from the start: `NAUKRI_IMAGE=docker.io/sadanchandra99/naukri-agent:1.2.0`.

### 7.5 How they check they really have the new version

- **Easiest:** the new thing they were told about is visible in the dashboard.
- **By the image date:** compare when their image was created with the "last pushed" time on the Docker Hub tags page.
  ```bash
  podman image inspect docker.io/sadanchandra99/naukri-agent:latest --format "{{.Created}}"
  ```
- **By the fingerprint:** it must match the one on Docker Hub.
  ```bash
  podman images --digests docker.io/sadanchandra99/naukri-agent
  ```
- **By the version number:** if you bumped `__version__` and tagged the release, the version is reported at `/api/v1/version`.
- **Which image is running right now:** `podman ps --format "{{.Names}} {{.Image}} {{.Status}}"`.

### 7.6 Quick answers

| Question | Answer |
|---|---|
| I changed code on my computer. Can others see it? | No, not until it is pushed, merged, built by GitHub and on Docker Hub. |
| I merged. How long until it is on Docker Hub? | About 2 to 3 minutes, when the `docker-publish` run is green. |
| Do they get it by themselves after I publish? | No. You tell them, and they run `naukri-agent update`. |
| Will they lose their users and logins? | No. The data lives in their volumes and is kept. |
| I only want some people to get it first | Publish a branch image and give them its tag: `NAUKRI_IMAGE=docker.io/sadanchandra99/naukri-agent:<branch-name>`. Everyone else stays on `:latest`. |
| I published something broken | Fix it and merge again, or (as a quick fix) tell people to use the last good numbered tag. Re-tagging an old image as `:latest` on Docker Hub is possible but I have not set that up here. |
| They get "unauthorized" or "manifest unknown" | The Docker Hub repository must be public and the tag must exist (section 12). |

---

## 8. Share it with other people

### 8.1 What to send

Send **only** the `share/` folder, as a zip file. They do **not** get the source code, your logins or your data.

| File in `share/` | What it is for |
|---|---|
| `README.txt` | The plain-language guide for people who have never used a terminal |
| `Naukri-Agent.command` | macOS and Linux: double-click to start |
| `Stop-Naukri-Agent.command` | macOS and Linux: double-click to stop |
| `Naukri-Agent.bat` and `Naukri-Agent.ps1` | Windows: double-click the `.bat` to start (it needs the `.ps1` next to it) |
| `Stop-Naukri-Agent.bat` | Windows: double-click to stop |
| `.env.example` | Optional: where they can put their own AI key and company-site account details |

The files `docker-compose.yml`, `start-chromium.command` and `start-chromium.bat` in `share/` belong to older ways of running it and are **not** needed. You can leave them out of the zip.

### 8.2 Before you send it: the checklist

1. The image is published and public (section 6, and "public" on Docker Hub).
2. `:latest` exists (the code was merged to `main` and the workflow was green). If you share before merging, tell them the branch tag instead.
3. The files in `share/` are up to date with the launchers:
   ```bash
   python scripts/make_share.py          # the image name defaults to docker.io/sadanchandra99/naukri-agent:latest
   python -m pytest -q tests/test_launcher.py     # fails if share/ is out of date
   ```
4. You have tested the published image yourself on your computer (section 4) and, ideally, once on a Windows computer.

### 8.3 Make the zip

On a Mac (keeps the "can be run" flag on the `.command` files, which a Windows zip tool would lose):
```bash
cd Naukari-Agent
rm -f Naukri-Agent-share.zip
zip -r Naukri-Agent-share.zip share -x "share/docker-compose.yml" "share/start-chromium.*"
```
Send `Naukri-Agent-share.zip` by a file-sharing link. Some email systems strip the executable flag; if a Mac user gets "permission denied", tell them to run `chmod +x Naukri-Agent.command Stop-Naukri-Agent.command` once in Terminal.

### 8.4 What the other person does

They only follow `share/README.txt`:
1. Install **Docker Desktop** or **Podman** once (the README gives the exact commands for each system, and what to do if they already have one or both).
2. Unzip the folder and **double-click** `Naukri-Agent.command` (Mac) or `Naukri-Agent.bat` (Windows). The first time takes 2 to 5 minutes.
3. In the dashboard: add the user, the CV, the logins and the preferences, then Start.

The only thing they type, if they ever need to, is the one-line command in `share/README.txt`.

### 8.5 Updating the people you shared with

- **You do nothing to their copy, but you do have to tell them** (section 7 explains how updates reach them). After you publish a new image they run `naukri-agent update` in a terminal. Their data is kept.
- **Tell them what changed** and which version. If you publish numbered versions (6.1, step 5, or 7.2, step 8) they can also pin one: `NAUKRI_IMAGE=docker.io/sadanchandra99/naukri-agent:1.2.0`.
- **You never touch their data.** Everything is stored on their own computer in their own Docker or Podman volumes.

### 8.6 Things to know before sharing

- **The code is readable.** The image contains the Python source of the backend. If that matters, say so before you share; compiling it is possible but is not done.
- **Their data stays on their computer.** CVs, logins and results are stored in their own volumes. Nothing is sent to you.
- **Their AI use is their own.** If they choose a hosted AI (Gemini, Groq, OpenAI, Claude) their CV and job text go to that provider with their own key or account. Ollama keeps it on their computer.
- **Windows and Linux are less tested than macOS.** Ask one Windows user to try first.
- **Support:** ask them for the output of `naukri-agent status` and `podman logs naukri-agent` (or the `docker` version).

---

## 9. Where your data lives, and how to reset it

| How you run it | Where the data is |
|---|---|
| Natively (Way A) | `config/profiles/<name>/` (profile, CV, a private `.env` for the logins) and `data/` (the job database and logs) inside the project folder |
| In a container (Way B and C) | two volumes: `naukri-agent-data` and `naukri-agent-config`, plus the browser's logins in `~/.naukri-agent/chromium-profile` |
| The older compose setup | the volumes `naukri-agent_agent-data` and `naukri-agent_agent-config` |

Look at the volumes: `podman volume ls`.

**Start completely fresh (this deletes all users, CVs, logins and history; it cannot be undone):**
```bash
NAUKRI_IMAGE=naukri-agent:local naukri-agent stop
podman rm -f naukri-agent
podman volume rm naukri-agent-data naukri-agent-config
rm -rf ~/.naukri-agent/chromium-profile ~/.naukri-agent/state
```
Keep `~/.naukri-agent/chromium` if you do not want to download Chromium again.

**Keep your data when you move to a new image:** do nothing. The volumes stay. Only `podman volume rm`, `naukri-agent uninstall` (which asks first) or deleting the folders removes data.

---

## 10. The optional Claude CLI (AI without an API key)

If you have the `claude` command (Claude Code) installed and signed in, the agent can use it for matching, screening answers and company-site forms. In **Settings** choose the provider **Claude (uses your own Claude CLI, no API key)**. The daily call limit defaults to **250** and can be changed in the same place.

- **Native (Way A):** nothing else to do. Click **Test the saved AI settings**.
- **In a container (Way B or C):** the container cannot see your computer's `claude` or its sign-in, so start the small bridge on your computer and keep its window open:
  ```bash
  python scripts/claude_bridge.py       # prints a bridge token
  ```
  In Settings set the bridge address `http://host.docker.internal:9324` and paste the bridge token.
- Other choices in the same dropdown: Gemini, Groq, OpenAI, Anthropic API, Ollama, any OpenAI-compatible server, or "None (rules only)". With none, the agent applies with its built-in rules and no AI calls.

For people you share with, the bridge needs Python on their computer, so tell them to use an API key or Ollama instead.

---

## 11. Cheat sheet

| I want to... | Command |
|---|---|
| run on my computer, no container | `./start.sh` (or double-click `start.command` / `start.bat`) |
| build my code into an image | `podman build -t naukri-agent:local --build-arg IMAGE_NAME=naukri-agent:local .` |
| run that image | `podman run --rm naukri-agent:local host-launcher \| NAUKRI_IMAGE=naukri-agent:local sh` |
| start / stop / status afterwards | `NAUKRI_IMAGE=naukri-agent:local naukri-agent` / `... stop` / `... status` |
| redeploy after a code change | stop, `podman rm -f naukri-agent`, build, start (section 5.1) |
| run the published image | `podman run --rm docker.io/sadanchandra99/naukri-agent:latest host-launcher \| sh` |
| update a published install | `naukri-agent update` |
| publish a new image | push a branch (tag = branch name) or merge to `main` (tag = `latest`) |
| publish a numbered version | `git tag v1.2.0 && git push origin v1.2.0` |
| refresh the `share/` files | `python scripts/make_share.py` |
| see the log | `podman logs -f naukri-agent` |
| wipe everything | section 9 |

---

## 12. When something goes wrong

| What you see | What to do |
|---|---|
| `Cannot connect to Podman` / `podman info` fails | `podman machine start` |
| "Please select an image" (Podman) | write `docker.io/` in front of the image name |
| `manifest unknown` or "not found" on pull | that tag is not published yet: merge to `main` for `:latest`, or use the branch tag |
| `unauthorized` on pull | the Docker Hub repository is private: make it public or add the person |
| The workflow fails at login | the repo secrets `DOCKERHUB_USERNAME` / `DOCKERHUB_TOKEN` are missing |
| The workflow fails with "insufficient scopes" | the token is read-only: create a Read & Write token and replace the secret |
| The ruff or tests step of the `ci` check fails | run `python -m ruff check app tests scripts` and `python -m pytest -q` locally and fix what they show |
| Port 8742 is busy | `naukri-agent stop`, then `podman rm -f naukri-agent` |
| The dashboard shows "cannot reach Chromium" | quit the blue Chromium window and start the launcher again |
| `Browser context management is not supported` | quit Chromium completely and start the launcher again; the agent also cleans and restarts the browser by itself |
| The dashboard does not show new features | hard-refresh with Cmd+Shift+R, and check that you rebuilt: the image time must be after your change (5.4) |
| Windows says "Windows protected your PC" | click **More info**, then **Run anyway** |
| A Mac says the file cannot be opened | right-click it, **Open**, then **Open** again |
| Windows stops with an engine warning such as `No blkio throttle` | update `Naukri-Agent.ps1` to the version from the latest merge |
| Chromium download fails | check the internet connection; the launcher checks the file's checksum and deletes a damaged download |
| The container keeps stopping | `podman logs naukri-agent` and send me the last 50 lines |

More detail: `docs/LAUNCHER.md` (how the launcher works), `docs/DOCKER.md` (container notes), `docs/UI.md` (the dashboard), `docs/AGENT_APPLY.md` (company sites), `docs/GMAIL.md` (verification emails), and `share/README.txt` (the guide for the people you share with).
