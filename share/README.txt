Naukri Agent - run it from the container image (no source code needed)

You need:   1) Docker Desktop (or Podman)     2) Google Chrome
Everything is in this folder: docker-compose.yml, start-chrome.command (Mac), start-chrome.bat (Windows), .env.example (optional).

STEP 1 - Start the agent's Chrome window   (leave it open the whole time; your normal Chrome is not touched)
   Mac:      double-click start-chrome.command        (first time: right-click > Open)
   Windows:  double-click start-chrome.bat
   Linux:    google-chrome --remote-debugging-port=9222 --enable-automation --user-data-dir="$HOME/.naukri-agent-chrome"
   The agent's browser windows (applying, CAPTCHAs, LinkedIn checks) show up in this Chrome, on your own screen.

STEP 2 - Start the agent   (open a terminal in this folder)
   docker compose up -d            (Podman:  podman compose up -d)

STEP 3 - Open it
   docker compose logs agent       -> open the "Signed-in link"  (http://localhost:8742/#token=...)
   Add your CV and Naukri / LinkedIn logins on the page, then press Start.

Optional AI key: copy .env.example to .env and fill GEMINI_API_KEY or GROQ_API_KEY (or install Ollama and set OLLAMA_HOST=0.0.0.0).
Update:  docker compose pull && docker compose up -d        Stop:  docker compose down        Your data survives updates.

Problems?  "cannot reach Chrome" in the logs -> quit that Chrome completely (Mac: Cmd+Q) and run step 1 again, then:  docker compose restart
