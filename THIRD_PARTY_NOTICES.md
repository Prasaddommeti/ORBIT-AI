# Third-Party Software Notices

**ORBIT AI** source code is licensed under the [MIT License](LICENSE).

The standalone Windows distribution (`ORBIT-AI-Setup-0.4.0-win64.exe` / `dist\ORBIT-AI\`) bundles the following unmodified third-party runtime components under their respective open-source licenses:

| Package | Version | License | Notes / Source |
|---|---|---|---|
| **PySide6** (`PySide6_Essentials`, `PySide6_Addons`) & **shiboken6** | `6.12.1` | LGPL-3.0-only (or GPL-2.0/GPL-3.0) | Dynamically linked inside `_internal\PySide6\` and `_internal\shiboken6\` (WebEngine is not bundled). Upstream source: <https://code.qt.io/cgit/pyside/pyside-setup.git/> & <https://www.qt.io/download-open-source>. |
| **edge-tts** | `7.4.2` | LGPL-3.0-only AND MIT | Neural TTS client (`_internal\edge_tts-7.4.2.dist-info\licenses\LICENSE` & `gpl-3.0.txt` bundled). Upstream source: <https://github.com/rany2/edge-tts>. |
| **vosk** | `0.3.45` | Apache-2.0 (PyPI metadata `UNKNOWN`) | Offline Kaldi speech recognition engine (<https://alphacephei.com/vosk/>). |
| **google-genai** & **google-auth** | `3.11.1` / `2.63.7` | Apache-2.0 | Google Gemini SDK & auth libraries. |
| **uiautomation** | `2.0.29` | Apache-2.0 | Windows UI Automation Python wrapper (`_internal\uiautomation-2.0.29.dist-info\LICENSE`). |
| **requests** | `2.34.2` | Apache-2.0 | HTTP client. |
| **aiohttp**, **aiosignal**, **frozenlist**, **multidict**, **propcache**, **yarl**, **distro**, **tenacity** | — | Apache-2.0 (aiohttp dual Apache-2.0 AND MIT) | Async HTTP and runtime utilities. |
| **SpeechRecognition** | `3.18.0` | BSD-3-Clause | Speech recognition wrapper (`_internal\speechrecognition-3.18.0.dist-info\licenses\LICENSE.txt`). |
| **websockets**, **httpx2**, **httpcore2**, **idna**, **pycparser**, **pywin32-ctypes**, **pyasn1**, **pyasn1-modules**, **colorama**, **Pygments** | — | BSD-3-Clause / BSD-2-Clause | Network and parsing utilities. |
| **cryptography** & **packaging** | `51.0.1` / `26.4` | Apache-2.0 OR BSD | Cryptographic and version utilities (`_internal\cryptography-51.0.1.dist-info\licenses\`). |
| **sounddevice**, **miniaudio**, **comtypes**, **anyio**, **attrs**, **pydantic**, **pydantic-core**, **h11**, **srt**, **truststore**, **urllib3**, **cffi** | — | MIT / MIT-0 | Audio I/O, MP3/PCM decode, Windows COM, validation, TLS. |
| **certifi** & **tqdm** | `2026.11.20` / `4.70.2` | MPL-2.0 (tqdm dual MPL-2.0 AND MIT) | Mozilla CA bundle and progress reporting. |
| **standard-aifc**, **standard-chunk**, **audioop-lts**, **aiohappyeyeballs**, **typing_extensions** | — | PSF-2.0 | Python 3.13 standard library compatibility & typing helpers. |

### LGPL-3.0 Redistribution Summary
- ORBIT AI's own code is MIT-licensed; it uses unmodified **PySide6**, **shiboken6**, and **edge-tts** under **GNU LGPL v3**.
- In the standalone `--onedir` distribution, Qt/PySide6/shiboken6 shared libraries remain dynamically linked under `_internal\PySide6\` and `_internal\shiboken6\`, allowing users to inspect or replace those libraries per LGPL-3.0 §4.
- Full `LGPLv3` and `GPLv3` texts (`gpl-3.0.txt` and `LICENSE`) are included in `_internal\edge_tts-7.4.2.dist-info\licenses\` as well as upstream Qt/edge-tts repositories linked above.

*Note on Build Tooling:* `PyInstaller` (`6.13.0`, GPLv2 with bootloader exception permitting distribution of user executables under any license) and **Inno Setup** (`7.1.1`) are used only at build time and are not redistributed inside ORBIT AI application code.
