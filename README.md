<div align="center">

<p align="center">
  <img src="img/live-translation.png" width="300" alt="Live Translation Logo">
</p>

<p>
Real-time speech translation service with multi-language audio output.
</p>

<p>
Live audio is transcribed, translated, converted back to speech, and delivered through speakers,
Mumble channels, or WebRTC in a browser — enabling multilingual audiences to listen in their
preferred language.
</p>

<p>
  <a href="https://github.com/RaHummel/live-translation/issues">
    <img src="https://img.shields.io/github/issues/RaHummel/live-translation.svg?style=flat-square" alt="Issues">
  </a>
  <a href="https://github.com/RaHummel/live-translation/stargazers">
    <img src="https://img.shields.io/github/stars/RaHummel/live-translation.svg?style=flat-square" alt="Stars">
  </a>
  <a href="https://github.com/RaHummel/live-translation/network/members">
    <img src="https://img.shields.io/github/forks/RaHummel/live-translation.svg?style=flat-square" alt="Forks">
  </a>
  <a href="https://github.com/RaHummel/live-translation/blob/main/LICENSE">
    <img src="https://img.shields.io/github/license/RaHummel/live-translation.svg?style=flat-square" alt="License">
  </a>
  <a href="https://github.com/RaHummel/live-translation/actions/workflows/tests.yml">
    <img src="https://github.com/RaHummel/live-translation/actions/workflows/tests.yml/badge.svg" alt="Tests">
  </a>
</p>

</div>

---

## 🎬 Demo

<p align="center">
  <img src="img/LiveTranslation.gif" width="800" alt="Live Translation Demo">
</p>

---

## ✨ Features

- 🎙 **Real-time Speech Translation**
- 🌍 **Multiple Target Languages in Parallel**
- 🔊 **Audio Output via Speaker, Mumble, or WebRTC**
- 🌐 **Browser-based Listening via WebRTC** — language selection and live transcripts
- 🎚 **Dedicated Physical Speaker Channel per Target Language**
- 🤖 **Automated Mumble and WebRTC Server Setup** — install and manage local output servers from the GUI
- 🔄 **Modular Translator Architecture (AWS, Google supported)**
- 🖥 **GUI + CLI Mode**

---

## 🚀 Use Cases

- ⛪ Church services with international audience  
- 🌍 Multilingual conferences  
- 🎓 University lectures  
- 🏢 Corporate town halls   

---

## 🏗 Architecture Overview

The following diagram illustrates the recommended setup:

<p align="center">
  <img src="img/architecture-diagram.jpg" width="800" alt="Architecture Diagram">
</p>

### Processing Pipeline

1. **Audio Input**  
   Audio is captured from a microphone or audio mixer and streamed into the translation service.

2. **Speech Processing**
   - **Speech-to-Text (STT):** Converts the captured audio into text
   - **Machine Translation (MT):** Translates the text into the configured target languages
   - **Text-to-Speech (TTS):** Generates spoken audio for each target language

   The processing stages are provider-independent. The configured provider supplies the
   corresponding STT, MT, and TTS services (see [🌍 Translators](#-translators)).

3. **Audio Distribution**  
   Choose between physical speaker channels, dedicated Mumble channels, or WebRTC browser streams.
   The app can automatically start and manage a local Mumble or MediaMTX WebRTC server
   (see [🎧 Mumble Setup](#-mumble-setup) and [🌐 WebRTC Setup](#-webrtc-setup) below).

4. **Audience Access**  
   With WebRTC, listeners open the server's web page in a browser on a device in the same network
   and select their language. With Mumble, listeners join their preferred language channel using:
   - iOS: [Mumble](https://apps.apple.com/de/app/mumble/id443472808)  
   - Android: [Mumla](https://play.google.com/store/apps/details?id=se.lublin.mumla&hl=de)

### Multi-channel Speaker Output

Speaker output can route every target language to a distinct physical channel of one audio
interface. Select a multi-channel output device, then assign each active target language in the
**Language Routing** table. Channel numbers shown in the UI start at 1.

A normal stereo output supports at most two independently routed languages. More languages require
a multi-channel audio interface or a virtual multi-channel audio device. The application rejects
missing, duplicate, or unsupported channel assignments when translation starts. Existing
single-language configurations without a mapping continue to use channel 1.

---

## ⚡ Quick Start (Development)

```bash
git clone https://github.com/RaHummel/live-translation.git
cd live-translation
make install
python src/main.py
```

The application will automatically create its configuration file on first start.  
Settings can be adjusted and saved via the GUI.

---

## 📦 Installation

Prebuilt installers are available on the  
👉 [Releases Page](https://github.com/RaHummel/live-translation/releases)

### Prerequisites

- **Python 3.14**
- **PortAudio**
- **Opus**
- **uv package manager**

### macOS

```bash
brew install portaudio
brew install opus
brew install uv
```

If required:

```bash
sudo mkdir -p /usr/local/lib
sudo cp $(brew --prefix opus)/lib/libopus.* /usr/local/lib/
```

### Windows

- PortAudio is included by the `sounddevice` wheel
- Install Opus via `vcpkg`
- Install `uv`
- Optional: Install NSIS to build `.exe` installer

See troubleshooting:  
[docs/BuildTroubleshooting.md](docs/BuildTroubleshooting.md)

For installation errors, see
[docs/InstallationTroubleshooting.md](docs/InstallationTroubleshooting.md).

---

## 🛠 Building Standalone Installers

### macOS (.dmg)

```bash
./build-installer.sh
```

Output:
```
dist/installers/LiveTranslation-<version>-macOS.dmg
```

By default the app is ad-hoc signed. On first launch macOS blocks it; open
**System Settings → Privacy & Security** and click **Open Anyway**
(macOS 14 and older: right-click the app → **Open**).

### Windows (.exe)

```powershell
.\build-installer.ps1
```

Output:
```
dist/installers/LiveTranslation-<version>-setup.exe
```

Without NSIS, a portable bundle will be created in:

```
dist/live-translation/
```

---

## 🖥 Usage

### GUI Mode (Default)

Launch the installed application normally.

### CLI Mode

**Arguments:**

- `--no-gui` → Run without graphical interface  
- `-sl, --source_lang` → Source language (e.g. `de-DE`)  
- `-tl, --target_lang` → Target languages (e.g. `en-US ru-RU`)  
- `-v, --verbose` → Enable verbose logging  

**macOS Example:**

```bash
/Applications/live-translation.app/Contents/MacOS/live-translation --no-gui -sl de-DE -tl en-US
```

**Windows Example:**

```powershell
"C:\Program Files\Live Translation\live-translation.exe" --no-gui -sl de-DE -tl en-US
```

---

## 🌍 Translators

Currently supported:

- **AWS (Transcribe, Translate, Polly)**
- **Google (Speech-to-Text, Translate, Text-to-Speech)**

Setup instructions:  
- AWS: 👉 [docs/AwsSetup.md](docs/AwsSetup.md)
- Google: 👉 [docs/GoogleSetup.md](docs/GoogleSetup.md)

Supported voices and languages:  
- AWS Polly: https://docs.aws.amazon.com/polly/latest/dg/available-voices.html
- Google TTS: https://cloud.google.com/text-to-speech/docs/list-voices-and-types

---

## 🎧 Mumble Setup

Mumble setup is now **fully automated** — no Docker, manual server install, or manual
channel/ACL configuration is needed.

From the GUI, the app can:
- **Download & install** a Mumble server binary locally (one click, no manual download).
- **Start/stop** the embedded server for you.
- **Uninstall** an installed Mumble or WebRTC server using the button in the Audio tab.
- **Automatically create and remove language channels** to match your configured target
  languages, and apply the correct permissions (listen-only for the audience, speak access
  for the AI translator) — no manual ACL/group setup required.

This is the recommended, default setup and requires no manual steps beyond configuring your
target languages in the GUI.

Only if you want to connect to your **own existing/external Mumble server** instead of the
embedded one, see the manual setup guide:  
👉 [docs/MumbleSetup.md](docs/MumbleSetup.md)

---

## 🌐 WebRTC Setup

WebRTC output lets listeners hear the translation and read live transcripts in their browser,
without installing an additional client. The app manages a local **MediaMTX** media server and a
listener web page.

1. In the **Audio** tab, select **WebRTC** as the output method.
2. Click **Install WebRTC Server** to download MediaMTX.
3. Start the translation. The WebRTC server starts automatically; **Start Server** also lets you
   start it manually.
4. Share the displayed **Web UI** address using **Copy URL** or **Show QR Code**. Listeners on
   the same network open it, choose their language, and start listening.

The **Network Settings** let you configure the web page's port and optionally override the
announced host IP or the hostname shown in the URL. A custom hostname requires a matching DNS
record in your network.

On Windows, use **Add Firewall Rules** if other devices cannot reach the server. This requests
administrator approval to allow access to the web page and WebRTC media ports.

Use **Stop Server** to stop the local server, or **Uninstall WebRTC Server** to remove it when
it is no longer needed.

---

## 💰 Cost Notice

This project uses external cloud services for speech-to-text, translation, and text-to-speech
(for example AWS or Google). Using these services may incur usage-based charges, quotas, or
other billing implications depending on the provider and your account. Review pricing, quotas,
and billing settings for each provider you enable before deploying to production.

---

## 🧪 Development

Activate environment:

```bash
uv sync
source .venv/bin/activate  # macOS/Linux
.\.venv\Scripts\activate   # Windows
python src/main.py # Run
```

Or:

```bash
uv run python src/main.py
```

---

## 🔄 Protobuf Regeneration

If `Mumble.proto` changes:

```bash
make proto
```

---

## 🛣 Roadmap

- [ ] Support additional translation providers (e.g. OpenAI, Google, Local models...)
- [ ] Support additional Outputs (Web, Discord, etc.)
- [x] Provdide automatic Mumble Server setup
- [ ] Latency and performance optimizations

---

## ⚠ Known Issues

- `opuslib` and `pymumble` are no longer actively maintained  
  → Forked versions are used with required modifications

---

## 🤝 Contributing

Contributions are welcome!

1. Fork the repository  
2. Create a feature branch  
3. Submit a pull request  

---

## 📜 License

See [LICENSE](LICENSE)

---
