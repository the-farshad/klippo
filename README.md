# Klippo

Klippo corrects or rewrites the text in your clipboard with a language model running on your own computer, so the text never leaves the machine. It can also mask the credentials and personal data in the clipboard before you paste it somewhere else, such as an AI chat. Copy some text, press a shortcut, wait for the notification, and paste.

| Shortcut | What it does | System prompt |
|---|---|---|
| Ctrl+Alt+G | Correct: fix spelling, grammar, and phrasing while staying close to your wording | `prompts/fix.txt` |
| Ctrl+Alt+F | Rewrite in a formal, professional tone | `prompts/formal.txt` |
| Ctrl+Alt+M | Mask: replace credentials and personal data with placeholders | none (no model needed) |
| Ctrl+Alt+R | Restore: put the original values back in place of the placeholders | none (no model needed) |

The notification shows the start of the result. The result stays in the clipboard until you copy something else. Klippo runs on Linux with GNOME, on macOS, and on Windows; on a Mac the shortcuts use Control+Option.

## Inline instructions

End the copied text with `>> instruction`, and the model follows the instruction instead of correcting the text:

    cant come tomorow, kid sick >> write a short email to my manager
    <long article text> >> summarize in 3 bullet points
    >> write a polite reminder about the unpaid invoice

The instruction must be on the last line, with a space or line break before the marker, so a `>>` inside code is left alone. Set `KLIPPO_MARKER` to use a different marker.

## Masking sensitive data

**Mask** replaces each sensitive value in the clipboard with a typed placeholder, so the text is safe to paste into an AI chat, a bug report, or a message:

    DATABASE_URL=postgres://admin:Tr0ub4dor@db01.prod.internal:5432/orders
    ALERT_EMAIL=jane.doe@example.com

becomes

    DATABASE_URL=postgres://admin:[PASSWORD_1]@[HOST_1]:5432/orders
    ALERT_EMAIL=[EMAIL_1]

When you copy a reply that uses the placeholders, **Restore** puts the original values back. The same value always gets the same placeholder, and placeholder numbers are never reused for a different value. Notifications list what was masked, never the values.

| Category | Placeholder types |
|---|---|
| Credentials | `PRIVATE_KEY`, `AWS_KEY`, `GITHUB_TOKEN`, `GITLAB_TOKEN`, `ANTHROPIC_KEY`, `API_KEY`, `STRIPE_KEY`, `SLACK_TOKEN`, `WEBHOOK_URL`, `GOOGLE_KEY`, `NPM_TOKEN`, `HF_TOKEN`, `JWT`, and, in context, `PASSWORD` (in URLs), `TOKEN` (`Bearer …`), `SECRET` (`DB_PASSWORD=…`, `"api_key": "…"`) |
| Personal information | `EMAIL`, `CARD` (numbers that pass the Luhn check), `SSN` (US), `PHONE` (with a `+` country code or in US format) |
| Network details | `IP` (IPv4 and IPv6, except loopback), `MAC`, `HOST` (names under `.internal`, `.local`, `.corp`, `.lan`, `.intranet`, `.localdomain`, `.home.arpa`) |
| Custom terms | `TERM`: the words in `custom-terms.txt` next to `klippo.py`, one per line, matched as whole words ignoring case (git ignores this file) |

The detectors are the same as in the [Harpo](https://github.com/the-farshad/Harpo) browser extension. Detection is pattern-based: it can miss secrets without a recognizable format, such as a bare password without a `password=` label.

The mapping from placeholders to original values is kept in `klippo-masks.json`, which only you can read:

- on Linux, in the session's runtime folder (`$XDG_RUNTIME_DIR`), which is kept in memory and erased when you log out;
- on macOS and Windows, in your user temp folder, on disk, until the system cleans it or you delete the file.

## Requirements

- **Linux** with GNOME, which provides the keyboard shortcuts and the notifications, and the system `python3` with PyGObject and GTK 3 (`python3-gi` and `gir1.2-gtk-3.0` on Debian and Ubuntu).
- **macOS** with Python 3.9 or later: `/usr/bin/python3` from Apple's Command Line Tools (`xcode-select --install`), or Python from Homebrew or python.org.
- **Windows** 10 or 11 with Python 3.8 or later from [python.org](https://www.python.org/downloads/windows/), which includes the `pyw` launcher.

No other Python packages are needed. Correct and formal also need a server with an OpenAI-compatible chat API, such as llama.cpp or vLLM, described below; mask and restore do not.

Klippo has been used with Qwen3.5-9B and Qwen3.8-27B. It turns off the thinking mode of Qwen models, which only adds delay for editing.

## Model server

### llama.cpp on Linux (most GPUs, including older ones)

`setup-local.sh` installs `llama-server` as the systemd user service `klippo-llm`, which starts at login, and sets the four shortcuts with `setup-shortcuts.sh`. Your other custom shortcuts are kept.

    MODEL=~/models/Qwen3.5-9B-Q4_K_M.gguf GPUS=0 bash setup-local.sh

| Setting | Meaning |
|---|---|
| `MODEL` | Path to the GGUF model (required) |
| `GPUS` | CUDA device numbers, comma-separated (default `0`) |
| `LLAMA_DIR` | Folder that holds `llama-server` (default: found on `PATH`) |
| `CUDART_DIR` | Folder with the CUDA runtime libraries, if the llama.cpp build needs them |

The settings can also be kept in a `local.env` file next to the script, which git ignores. Qwen3.5-9B at Q4_K_M (5.7 GB) fits on a 12 GB GPU and is about three times faster than a 27B model.

    systemctl --user status klippo-llm        # server state
    journalctl --user -u klippo-llm -f        # server logs

### vLLM on Linux (GPUs with compute capability 7.0 or higher)

`compose.yaml` runs vLLM in a container with Qwen3.8-27B at 4-bit weights (about 18 GiB) on one 24 GB GPU. The weights must already be in `~/.cache/huggingface`, or remove `HF_HUB_OFFLINE=1` to download them on the first start.

    podman-compose up -d          # start the server (a few minutes to load)
    podman-compose down           # stop it and free the GPU
    podman logs -f klippo-vllm    # logs

### llama.cpp on macOS and Windows

vLLM runs only on Linux. On a Mac, install llama.cpp with `brew install llama.cpp`; on Windows, download a release of llama.cpp for your GPU from [its releases page](https://github.com/ggml-org/llama.cpp/releases). Then start the server with the same settings `setup-local.sh` uses:

    llama-server -m ~/models/Qwen3.5-9B-Q4_K_M.gguf --alias klippo --host 127.0.0.1 --port 8000 -c 8192 -ngl 999 --jinja

The server must be running while you use correct and formal.

## Shortcuts

### Linux with GNOME

`setup-local.sh` sets them. On a computer without the local server, for example one that only masks or uses a server on another computer, run only the shortcut script:

    bash setup-shortcuts.sh
    KLIPPO_URL=http://gpu-box:8000/v1/chat/completions bash setup-shortcuts.sh   # server elsewhere

To add a shortcut yourself, use GNOME Settings → Keyboard → Custom Shortcuts with a command such as:

    env GDK_BACKEND=x11 /usr/bin/python3 /path/to/klippo.py mask

`GDK_BACKEND=x11` is needed on Wayland, where a program started from a shortcut cannot read the clipboard otherwise.

### macOS

Create one shortcut in the Shortcuts app for each command (`fix`, `formal`, `mask`, `restore`):

1. Open **Shortcuts** and choose **File → New Shortcut**. Name it, for example, "Klippo: mask".
2. Add the **Run Shell Script** action with the script:

       /usr/bin/python3 /path/to/klippo/klippo.py mask

3. Open the shortcut's details (ⓘ), choose **Add Keyboard Shortcut**, and press Control+Option+M.

Shortcuts runs scripts only after you turn on **Allow Running Scripts** in Shortcuts → Settings → Advanced. Notifications appear from Script Editor.

### Windows

Create one desktop shortcut for each command (`fix`, `formal`, `mask`, `restore`):

1. Right-click the desktop and choose **New → Shortcut**.
2. Enter `pyw "C:\path\to\klippo\klippo.py" mask` as the location, and name the shortcut, for example, "Klippo mask".
3. Open the shortcut's **Properties**, click **Shortcut key**, and press M. Windows sets it to Ctrl+Alt+M.

Windows runs shortcut keys only for shortcuts on the desktop or in the Start menu. On keyboard layouts with an AltGr key, such as German or Polish, Ctrl+Alt+letter can type a character instead; choose letters that your layout does not use. `pyw` runs Klippo without a console window.

## Configuration

`klippo.py` reads these environment variables. GNOME shortcuts do not read your shell profile, so set them in the shortcut command, for example `env GDK_BACKEND=x11 KLIPPO_URL=... /usr/bin/python3 /path/to/klippo.py fix`. On macOS, put them before the command in the shell script; on Windows, set them for your account with `setx`, for example `setx KLIPPO_URL http://gpu-box:8000/v1/chat/completions`.

| Variable | Default | Meaning |
|---|---|---|
| `KLIPPO_URL` | `http://127.0.0.1:8000/v1/chat/completions` | Chat API endpoint |
| `KLIPPO_MODEL` | `klippo` | Model name sent to the server |
| `KLIPPO_MARKER` | `>>` | Marker for inline instructions |

Texts longer than 12,000 characters are refused, to stay within the server's context window of 8,192 tokens. The limit does not apply to mask and restore.

## Adding a style

Add a system prompt as `prompts/<name>.txt` and bind a shortcut to `klippo.py <name>`. The names `mask` and `restore` are taken.

## Tests

    python3 -m unittest

The tests cover masking and restoring, and run the macOS and Windows clipboard and notification code with fakes, so they pass on any system.

## License

GPL-3.0. See [LICENSE](LICENSE).
