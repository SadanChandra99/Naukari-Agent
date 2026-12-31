=====================================================================
  NAUKRI AGENT  -  step-by-step guide for first-time users
=====================================================================
It applies to jobs on Naukri and LinkedIn for you, using your CV and your preferences.
You double-click ONE file (or paste ONE command). Everything else is automatic.

The command below pulls the app from Docker Hub (docker.io/sadanchandra99/naukri-agent).


---------------------------------------------------------------------
PART 1  -  GET THE "BOX" THAT RUNS THE AGENT (Docker or Podman; only once)
---------------------------------------------------------------------
The agent runs inside a program called Docker or Podman. They do the same job here. You need ONE of them, and it must be RUNNING.
Find your situation below, do only that part, then go to Part 2.

  WHICH ONE SHOULD I INSTALL?
    - Easiest, with an installer you click through:  Docker Desktop (Windows, Mac).
    - Free for companies and no licence worries:      Podman (Windows, Mac, Linux). Docker Desktop can need a paid licence at companies.
    - Not sure?  If you already have one of them, keep it. If you have neither, install Docker Desktop (Windows/Mac) or Podman (Linux).

  HOW DO I KNOW WHAT I HAVE?   Open PowerShell (Windows) or Terminal (Mac/Linux) and type these, one at a time:
        docker --version         podman --version
    A version number means it is installed. "not recognized" / "command not found" means it is not.

  ---- SITUATION 1: I have NEITHER Docker nor Podman ---------------------------------------------------------
    WINDOWS 10/11, Docker Desktop:
      1. Go to https://www.docker.com/products/docker-desktop/ and click "Download for Windows". Run the installer, keep the ticked options,
         restart the computer when it asks.
      2. Open "Docker Desktop" from the Start menu. Wait until the bottom-left says "Engine running" (green). You may skip the sign-in.
    WINDOWS 10/11, Podman instead (free):
      1. In PowerShell:     winget install -e --id RedHat.Podman        then close PowerShell and open a NEW one.
      2. One-time set-up (the second command can ask for a restart; do it, then run it again):
                            podman machine init
                            podman machine start
    MAC, Docker Desktop:
      1. Go to https://www.docker.com/products/docker-desktop/ and click "Download for Mac". Pick "Apple chip" (M1/M2/M3/M4) or "Intel chip"
         (Apple menu > About This Mac shows which).
      2. Open the downloaded file, drag Docker into Applications, open it once and accept the terms. Wait until it says it is running.
    MAC, Podman instead (free; needs Homebrew from https://brew.sh):
                            brew install podman
                            podman machine init
                            podman machine start
    LINUX (Ubuntu / Debian), Podman:
                            sudo apt update && sudo apt install -y podman
    LINUX, Docker Engine instead:
                            sudo apt update && sudo apt install -y docker.io
                            sudo usermod -aG docker $USER        then LOG OUT and log in again (so you can use docker without sudo)

  ---- SITUATION 2: I already have DOCKER DESKTOP (Windows / Mac) -------------------------------------------
      Nothing to install. Just make sure it is running: open "Docker Desktop" and wait until it says "Engine running" / "running".
      If it was closed, the agent's start command opens it for you (Mac and Windows), but the very FIRST command in Part 2 needs it running.
      Windows: Docker Desktop must be in its normal "Linux containers" mode (the default). If you changed it, switch it back.

  ---- SITUATION 3: I already have PODMAN ----------------------------------------------------------------
      LINUX:   Nothing else to do. Check that  podman info  prints details without an error.
      WINDOWS / MAC:  Podman runs in a small hidden virtual machine that must exist and be started. Check:   podman machine list
          - The list is empty            ->  podman machine init     (one-time, downloads about 1 GB; on Windows it may ask to install WSL and restart)
          - It exists but is not running ->  podman machine start
          - It says "Currently running"  ->  you are ready.
      Then use the word  podman  wherever Part 2 says docker.
      After the first time, the agent's own start command starts the Podman machine for you; you never type the two commands again.

  ---- SITUATION 4: I have BOTH Docker and Podman ------------------------------------------------------------
      Fine. The agent uses Docker if it is running, otherwise Podman. To force one of them, set this before the command:
        Mac/Linux:   NAUKRI_ENGINE=podman        (example:  NAUKRI_ENGINE=podman naukri-agent)
        Windows:     $env:NAUKRI_ENGINE = 'podman'
      In Part 2 use the word that matches the one that is running.

  ---- SITUATION 5: Docker is installed but "not running" / "Cannot connect to the Docker daemon" ---------
      Windows / Mac:  open the Docker Desktop app and wait for "running".
      Linux:          sudo systemctl start docker       and make sure you did the  usermod -aG docker  step above.
      Company laptop with Docker blocked or no admin rights: ask IT for Podman or Docker Desktop, or use another computer.


---------------------------------------------------------------------
PART 2  -  START THE AGENT
---------------------------------------------------------------------
OPTION A - DOUBLE-CLICK (easiest, no typing). You need the files that came with this guide, kept together in one folder:
    Naukri-Agent.command   Stop-Naukri-Agent.command        (Mac and Linux)
    Naukri-Agent.bat       Stop-Naukri-Agent.bat   Naukri-Agent.ps1        (Windows - keep all three together)

  WINDOWS:  double-click  Naukri-Agent.bat .  If it says "Windows protected your PC", click "More info" then "Run anyway".
            If you got the files in a .zip, right-click the zip > Extract All first, then open the extracted folder.
  MAC:      the first time, RIGHT-CLICK  Naukri-Agent.command  > Open > Open (a normal double-click is blocked for downloaded files).
            After that a normal double-click works. If it says "permission denied", open Terminal and type:
              chmod +x   (then a space, drag the file into the Terminal window, press Enter) and try again.
  LINUX:    right-click  Naukri-Agent.command  > Run, or in a terminal:   sh Naukri-Agent.command

  A black window opens and does everything below by itself (installs what is missing, starts the agent, opens the page).
  To switch everything off later, double-click  Stop-Naukri-Agent.bat  (Windows)  or  Stop-Naukri-Agent.command  (Mac/Linux).
  You still need Docker or Podman installed once (Part 1). If you have none, the window tells you what to install.

OPTION B - PASTE ONE COMMAND (works the same; use it if double-click is blocked on your computer).
Use the word that matches what you have:  docker  or  podman.   (Write the command exactly, including "docker.io/".)

  WINDOWS
    1. Press the Windows key, type   PowerShell   and press Enter. A blue window opens.
    2. Copy this whole line, paste it into that window (right-click pastes), press Enter:

       With Docker:   docker run --rm docker.io/sadanchandra99/naukri-agent host-launcher-ps1 | Out-String | Invoke-Expression
       With Podman:   podman run --rm docker.io/sadanchandra99/naukri-agent host-launcher-ps1 | Out-String | Invoke-Expression

  MAC
    1. Press Command+Space, type   Terminal   and press Enter. A window opens.
    2. Copy this whole line, paste it, press Enter:

       With Docker:   docker run --rm docker.io/sadanchandra99/naukri-agent host-launcher | sh
       With Podman:   podman run --rm docker.io/sadanchandra99/naukri-agent host-launcher | sh

  LINUX
       With Podman:   podman run --rm docker.io/sadanchandra99/naukri-agent host-launcher | sh
       With Docker:   docker run --rm docker.io/sadanchandra99/naukri-agent host-launcher | sh

  What happens (the first time takes 2-5 minutes; wait, do not close the window):
    - It downloads the agent (about 320 MB) and a private browser called Chromium (about 200-400 MB). This is NOT Google Chrome.
    - A Chromium window opens. Leave it open. Do not close it and do not use it for your own browsing.
    - Your normal web browser opens the Naukri Agent page, already signed in.
    - The terminal finally says  "Ready.  Dashboard: http://localhost:8742/..."

  If Windows asks "Allow access?" for Docker, click Allow.
  If you are asked "Podman needs a one-time setup. Do it now?" type  y  and press Enter.
  If you have no Docker/Podman at all, the command tells you what to install; do Part 1 and run it again.


---------------------------------------------------------------------
PART 3  -  SET UP YOUR PROFILE (once, ~5 minutes, in the page that opened)
---------------------------------------------------------------------
  1. (Optional but recommended) Click "Settings". Under "AI model" choose "Google Gemini", paste a free key from
     https://aistudio.google.com/apikey , click Save. The key helps the agent answer screening questions well.
     (No key? It still works with simple rules, but answers more questions "by the book".)
  2. Click "Add user".
  3. Upload your CV (PDF or Word). Check the details it filled in.
  4. Enter your Naukri email and password.
  5. LinkedIn: enter its email and password, or switch LinkedIn off.
  6. "Company sites" (optional): see "FILL IN YOUR DETAILS" below. You can skip this step and do it later.
  7. Set your current salary (CTC), expected salary, notice period, the cities you want, and companies you want to skip.
  8. Click Review > Start applying.
  Your passwords stay on YOUR computer. You can change CTC, companies and everything else at any time, even while it is running:
  open the user and click Edit; the agent uses the new values from the next job.

  While it works:
    - Watch "Live activity" on the page. Each user card shows, in plain words, why the agent is applying or why it is idle
      (for example "daily limit of 15 reached" or "nothing new to apply to").
    - If a CAPTCHA or a security check appears, it shows up in the Chromium window. Solve it there and the agent carries on.
    - If a job asks a question the agent cannot answer truthfully, it goes to "Questions" for you to answer.
    - If the browser has a problem, the agent stops everything, cleans the browser and starts again by itself.


---------------------------------------------------------------------
FILL IN YOUR DETAILS  (optional: company career sites, Gmail codes, AI choice)
---------------------------------------------------------------------
  Many company websites make you create an account, and then email you a link or a code. The agent can do all of that for you.
  It needs a few details from you. Pick ONE of these two ways:

  A) In the page (easiest): Edit your user > step "Company sites".
       - "Email for company-site accounts": the email to use on those sites (empty = your profile email).
       - "Password for NEW accounts": leave EMPTY. The agent then makes a strong, different password for every site and saves it privately.
       - Gmail: click "Connect Gmail" and sign in to Gmail in the window that opens (you type your own password there; we never see or store it).
         Then click "Test Gmail". It shows only the subject and sender of your newest email, so you know it works.
         If it later says "Session expired", click "Connect Gmail again".
       - Click "Save these details".

  B) With a file: in this folder, copy ".env.example" and name the copy ".env" (a dot, then env). Open it in Notepad / TextEdit, fill in
     only what you want (every line has a note), save it, and start the agent again by double-clicking "Naukri-Agent" from THIS folder.
     Keep .env private: it can hold passwords. Never send it to anyone.
     Two example lines:
        SITE_ACCOUNT_EMAIL=you@example.com
        SITE_CAREERS_ACME_COM_PASSWORD=your-password-on-that-site     (an account you ALREADY have on careers.acme.com)
     If the same setting is in several places the first one wins: the agent's own user page, then this .env file, then the built-in default.

  What it does with your email: it only READS the confirmation email a company site just sent you (the link or the 6-digit code), and only mail
  that arrived after it asked for it. It never sends, deletes or moves an email, and it never needs your Gmail password.
  If your Gmail is not connected, or no email arrives, the job is marked "needs your attention" and you get the job link: nothing is guessed.

  The AI (Settings page): "Claude" uses your own Claude Code with no key, up to 250 calls a day (you can change the number in Settings).
  When the daily number is used up, or no AI is chosen, the agent keeps applying with its built-in rules.

---------------------------------------------------------------------
PART 4  -  EVERY DAY AFTER THE FIRST TIME
---------------------------------------------------------------------
  The first run installed a "Naukri Agent" icon on your Desktop and a short command. Use either one:

    START:      double-click "Naukri Agent" on the Desktop           (or Naukri-Agent.bat / .command, or type:  naukri-agent )
    STOP:       double-click Stop-Naukri-Agent  (or type  naukri-agent stop )
                (it stops all runs, closes its Chromium, then switches the agent off. Your data is kept.)
    UPDATE:     type  naukri-agent update          (gets the newest version; your data is kept)
    CHECK:      type  naukri-agent status          (what is running, and what to do if something is not)
    REMOVE:     type  naukri-agent uninstall       (asks before deleting your data)

  Type these in PowerShell (Windows) or Terminal (Mac/Linux). If "naukri-agent" is "not recognized", close the window,
  open a new one and try again, or use the Desktop icon.
  Tip: do not shut the laptop lid while it should apply; the agent only works while the computer is awake.


---------------------------------------------------------------------
IF SOMETHING GOES WRONG
---------------------------------------------------------------------
  "docker is not recognized" / "command not found"   Docker is not installed (or you use Podman: write podman). Do Part 1, then try again.
  "...not running" or "Cannot connect to the Docker daemon"   Open Docker Desktop and wait until it says it is running, then try again.
  "unauthorized" / "pull access denied" / "manifest unknown"   The name in the command is wrong, or the image is private. Ask the sender.
  Podman asks "Please select an image"               You left out "docker.io/". Use the command exactly as written in Part 2.
  "the downloaded Chromium does not match its checksum"   A bad download was refused on purpose. Run the command again.
  The page does not open by itself                   Type the address shown after "Dashboard:" into your browser.
  Port already in use                                Nothing to do: it picks the next free port and shows it in the "Dashboard:" line.
  Chromium window got closed                         Run the START command again (it is safe to run it twice).
  Still stuck                                        Run  naukri-agent status  and send the output, plus the output of
                                                     docker logs naukri-agent  (Podman: podman logs naukri-agent)  to the person who sent you this.

  Security: the agent's browser can only be reached from your own computer (127.0.0.1), never from your network.
  It only talks to Naukri, LinkedIn and the AI you choose. Logins and CV never leave your computer except to those sites.


---------------------------------------------------------------------
OPTIONAL (advanced)
---------------------------------------------------------------------
  - Your own settings file: create a file named .env in the folder  ~/.naukri-agent  (Windows: %USERPROFILE%\.naukri-agent)
    containing lines like   GEMINI_API_KEY=your-key   or   GROQ_API_KEY=your-key   , then run  naukri-agent stop  and  naukri-agent.
  - Keep the data of an older install: before the first start set
       NAUKRI_DATA_VOLUME=naukri-agent_agent-data  NAUKRI_CONFIG_VOLUME=naukri-agent_agent-config
  - Manual way (no launcher): docker-compose.yml + start-chromium.command / start-chromium.bat in this folder still work.
