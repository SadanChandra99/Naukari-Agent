# Getting started (Windows and macOS)

You don't need to install anything first: no Python, no Node.js, no `py` launcher, no admin rights.
The start script downloads a private Python 3.12, the packages and Chromium into the project folder, then opens the app in your browser already signed in.

## Windows

1. **Get the code.** Either install Git and run
   ```
   git clone https://github.com/SadanChandra99/Naukari-Agent.git
   ```
   or open the repo on GitHub, press **Code, Download ZIP**, and unzip it. Open the folder.
2. **Double-click `start.bat`.**
3. If Windows shows "Windows protected your PC", press **More info, Run anyway**.
4. Wait. The first start downloads about 250 MB and takes a few minutes. A window shows the progress. Keep it open while you use the app.
5. Your browser opens on the app, already signed in.

## macOS

1. **Get the code.**
   ```
   git clone https://github.com/SadanChandra99/Naukari-Agent.git
   ```
   or use **Code, Download ZIP** on GitHub and unzip it.
2. **Double-click `start.command`.** The first time, right-click it and choose **Open**, then **Open** again, because macOS checks downloaded files.
   If you prefer the terminal: `cd Naukari-Agent && ./start.sh`.
3. Wait. The first start downloads about 250 MB and takes a few minutes. Keep the Terminal window open while you use the app.
4. Your browser opens on the app, already signed in.

(Linux: run `./start.sh`.)

## First use

The app starts empty. There is no config file and no user.

1. **Settings** (optional): pick the AI model and your time zone. If Ollama is installed, it is found automatically.
2. **Add user**: upload your CV (PDF or DOCX). The agent builds your profile and search settings from it.
   Enter your own Naukri email and password (and LinkedIn, if you want it), plus your expected CTC, notice period and preferred locations.
3. **Start** from the Dashboard or the Run page. It applies for real. Watch **Live activity** and **Applied jobs** on the Dashboard, and the Chromium window on your desktop.

Everything is stored per user in `config/profiles/<name>/`. Logins go in a private `.env` file in that folder. Nothing personal is global or committed to git.

## Next time

Run the same start file again. It starts in a few seconds.

To update to the newest code: close the app, run `git pull` inside the folder (or download the ZIP again and copy over your `config/` and `data/` folders), then start it again.
Your users, logins and data are kept.

## Stopping

Press **Ctrl+C** in the start window, or close it.

## If you use Docker or Podman

- **Backend in a container, UI and Chromium on your computer:** double-click `start-container.bat` (Windows) or `start-container.command` (macOS), or run `./start-container.sh`. Docker Desktop or Podman must be running.
- **Everything in Docker:** `docker compose up -d`, then open http://localhost:8742. The token is in `docker compose logs agent`.

Details: [docs/DOCKER.md](docs/DOCKER.md).

## Something went wrong?

- **Start fresh:** close the app, delete the `.venv` and `.runtime` folders inside the project, and start again. Your users and data stay.
- **The browser didn't open:** look at the start window. It prints the address, which looks like `http://localhost:8742/`. Open it by hand.
- **Port busy:** the script picks the next free port starting from 8742 and prints it.
- **Other problems:** see [docs/SETUP.md](docs/SETUP.md), and send me the last lines from the start window.
