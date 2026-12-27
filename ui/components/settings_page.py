"""Functional Settings view for ORBIT AI including Voice Settings (Part 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from config.settings import (
    APP_VERSION,
    AVAILABLE_GEMINI_LIVE_MODELS,
    AVAILABLE_GEMINI_LIVE_VOICES,
)
from services.audio_manager import AudioDeviceInfo, MicrophoneTestResult
from services.gemini_provider import RECOMMENDED_GEMINI_MODELS
from services.text_to_speech import AudioOutputDeviceInfo, VoiceInfo
from ui.theme import PALETTE, THEMES


class SettingsPageWidget(QWidget):
    """Interactive settings page persisting non-sensitive interface & voice preferences."""

    settings_changed = Signal(dict)
    clear_history_requested = Signal()
    open_data_folder_requested = Signal()
    test_voice_requested = Signal()
    preview_voice_requested = Signal(str)
    test_microphone_requested = Signal()
    refresh_devices_requested = Signal()
    download_model_requested = Signal()
    save_api_key_requested = Signal(str, str)  # (provider, raw_key)
    clear_api_key_requested = Signal(str)  # (provider)
    test_ai_connection_requested = Signal()
    manage_memories_requested = Signal()
    revoke_permissions_requested = Signal()

    def __init__(self, public_settings: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._build_ui(public_settings)

    def _build_ui(self, public_settings: dict[str, Any]) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("APPLICATION SETTINGS & VOICE PREFERENCES")
        title.setObjectName("SectionHeader")
        layout.addWidget(title)

        # 1. Interface Preferences Card
        pref_card = QFrame()
        pref_card.setObjectName("PanelCard")
        pref_layout = QVBoxLayout(pref_card)
        pref_layout.setContentsMargins(16, 14, 16, 14)
        pref_layout.setSpacing(12)

        pref_heading = QLabel("GENERAL & INTERFACE")
        pref_heading.setObjectName("SectionHeader")
        pref_layout.addWidget(pref_heading)

        theme_row = QHBoxLayout()
        theme_label = QLabel("Interface Theme")
        theme_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.theme_combo = QComboBox()
        for key, theme_data in THEMES.items():
            self.theme_combo.addItem(theme_data["label"], userData=key)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        theme_row.addWidget(theme_label)
        theme_row.addStretch(1)
        theme_row.addWidget(self.theme_combo)
        pref_layout.addLayout(theme_row)

        self.startup_checkbox = QCheckBox("Launch ORBIT AI automatically when Windows starts")
        self.startup_checkbox.toggled.connect(
            lambda checked: self._emit_update({"launch_on_startup": checked})
        )
        pref_layout.addWidget(self.startup_checkbox)

        self.tray_checkbox = QCheckBox("Minimize to System Tray on close (keeps Wake Word listening)")
        self.tray_checkbox.toggled.connect(
            lambda checked: self._emit_update({"minimize_to_tray": checked})
        )
        pref_layout.addWidget(self.tray_checkbox)

        self.sound_checkbox = QCheckBox("Enable subtle UI sound effects")
        self.sound_checkbox.toggled.connect(
            lambda checked: self._emit_update({"sound_effects_enabled": checked})
        )
        pref_layout.addWidget(self.sound_checkbox)

        self.animations_checkbox = QCheckBox("Enable AI Core && interface animations")
        self.animations_checkbox.toggled.connect(
            lambda checked: self._emit_update({"animations_enabled": checked})
        )
        pref_layout.addWidget(self.animations_checkbox)

        layout.addWidget(pref_card)

        # 2. Voice Settings Card (Part 3)
        voice_card = QFrame()
        voice_card.setObjectName("PanelCard")
        voice_layout = QVBoxLayout(voice_card)
        voice_layout.setContentsMargins(16, 14, 16, 14)
        voice_layout.setSpacing(12)

        voice_heading = QLabel("VOICE SETTINGS")
        voice_heading.setObjectName("SectionHeader")
        voice_layout.addWidget(voice_heading)

        self.voice_input_checkbox = QCheckBox("Enable Voice Input (Microphone Speech-to-Text)")
        self.voice_input_checkbox.toggled.connect(
            lambda checked: self._emit_update({"voice_input_enabled": checked})
        )
        voice_layout.addWidget(self.voice_input_checkbox)

        self.voice_output_checkbox = QCheckBox("Enable Voice Responses (Text-to-Speech)")
        self.voice_output_checkbox.toggled.connect(
            lambda checked: self._emit_update({"voice_output_enabled": checked})
        )
        voice_layout.addWidget(self.voice_output_checkbox)

        self.wake_word_checkbox = QCheckBox('Enable Offline "Hey ORBIT" Wake Word Standby')
        self.wake_word_checkbox.toggled.connect(
            lambda checked: self._emit_update({"wake_word_enabled": checked})
        )
        voice_layout.addWidget(self.wake_word_checkbox)

        # Real-Time Voice Conversation Engine (Phase 5) + Classic Fallback Switch
        ve_row = QHBoxLayout()
        ve_label = QLabel("Voice Conversation Engine")
        ve_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.voice_engine_combo = QComboBox()
        self.voice_engine_combo.addItem("Gemini Live (Real-Time Native Audio)", userData="gemini_live")
        self.voice_engine_combo.addItem("Classic Pipeline (Offline Vosk + TTS)", userData="classic_pipeline")
        self.voice_engine_combo.currentIndexChanged.connect(self._on_voice_engine_changed)
        ve_row.addWidget(ve_label)
        ve_row.addStretch(1)
        ve_row.addWidget(self.voice_engine_combo)
        voice_layout.addLayout(ve_row)

        live_row = QHBoxLayout()
        live_mod_lbl = QLabel("Gemini Live Model / Voice")
        live_mod_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.live_model_combo = QComboBox()
        for mod in AVAILABLE_GEMINI_LIVE_MODELS:
            self.live_model_combo.addItem(mod, userData=mod)
        self.live_model_combo.currentIndexChanged.connect(self._on_live_model_changed)
        self.live_voice_combo = QComboBox()
        for lv in AVAILABLE_GEMINI_LIVE_VOICES:
            self.live_voice_combo.addItem(lv, userData=lv)
        self.live_voice_combo.currentIndexChanged.connect(self._on_live_voice_changed)
        live_row.addWidget(live_mod_lbl)
        live_row.addStretch(1)
        live_row.addWidget(self.live_model_combo)
        live_row.addWidget(self.live_voice_combo)
        voice_layout.addLayout(live_row)

        live_cost_note = QLabel(
            "Gemini Live API streams 16 kHz mic input and 24 kHz native speech directly via WebSocket. "
            "Free tier has strict rate/session limits; paid tier bills audio tokens (~$0.005/min input, ~$0.018/min output). "
            "Switch to Classic Pipeline anytime for offline speech."
        )
        live_cost_note.setObjectName("SecondaryText")
        live_cost_note.setWordWrap(True)
        voice_layout.addWidget(live_cost_note)

        # STT Provider & Offline Model Status
        stt_row = QHBoxLayout()
        stt_label = QLabel("Speech Recognition Engine")
        stt_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.stt_provider_combo = QComboBox()
        self.stt_provider_combo.addItem("Offline (Vosk)", userData="offline_vosk")
        self.stt_provider_combo.addItem("Online (Google Speech)", userData="online_google")
        self.stt_provider_combo.currentIndexChanged.connect(self._on_stt_provider_changed)
        stt_row.addWidget(stt_label)
        stt_row.addStretch(1)
        stt_row.addWidget(self.stt_provider_combo)
        voice_layout.addLayout(stt_row)

        model_row = QHBoxLayout()
        self.offline_model_status = QLabel("Offline Vosk Model: Checking...")
        self.offline_model_status.setObjectName("SecondaryText")
        self.download_model_btn = QPushButton("Download Offline Model (~40 MB)")
        self.download_model_btn.setObjectName("SecondaryIconButton")
        self.download_model_btn.clicked.connect(self.download_model_requested.emit)
        model_row.addWidget(self.offline_model_status, stretch=1)
        model_row.addWidget(self.download_model_btn)
        voice_layout.addLayout(model_row)

        # Microphone selection
        mic_row = QHBoxLayout()
        mic_label = QLabel("Microphone Device")
        mic_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.mic_combo = QComboBox()
        self.mic_combo.currentIndexChanged.connect(self._on_mic_changed)
        self.refresh_devices_btn = QPushButton("Refresh")
        self.refresh_devices_btn.setObjectName("SecondaryIconButton")
        self.refresh_devices_btn.clicked.connect(self.refresh_devices_requested.emit)
        mic_row.addWidget(mic_label)
        mic_row.addStretch(1)
        mic_row.addWidget(self.mic_combo)
        mic_row.addWidget(self.refresh_devices_btn)
        voice_layout.addLayout(mic_row)

        # Speaker / Audio Output selection
        out_row = QHBoxLayout()
        out_label = QLabel("Speaker / Output Device")
        out_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.audio_output_combo = QComboBox()
        self.audio_output_combo.currentIndexChanged.connect(self._on_audio_output_changed)
        out_row.addWidget(out_label)
        out_row.addStretch(1)
        out_row.addWidget(self.audio_output_combo)
        voice_layout.addLayout(out_row)

        # Microphone Sensitivity slider (0.5x to 1.5x -> 50..150)
        sens_row = QHBoxLayout()
        sens_lbl = QLabel("Mic Sensitivity")
        sens_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.mic_sensitivity_slider = QSlider(Qt.Orientation.Horizontal)
        self.mic_sensitivity_slider.setRange(50, 150)
        self.mic_sensitivity_slider.setSingleStep(5)
        self.mic_sens_value_label = QLabel("1.00x")
        self.mic_sens_value_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; min-width: 48px;")
        self.mic_sensitivity_slider.valueChanged.connect(self._on_mic_sens_preview)
        self.mic_sensitivity_slider.sliderReleased.connect(self._commit_mic_sens)
        sens_row.addWidget(sens_lbl)
        sens_row.addWidget(self.mic_sensitivity_slider, stretch=1)
        sens_row.addWidget(self.mic_sens_value_label)
        voice_layout.addLayout(sens_row)

        # Playback Tail Delay slider (150-1500 ms -> default 400 ms echo guard)
        tail_row = QHBoxLayout()
        tail_lbl = QLabel("Playback Tail Delay")
        tail_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.tail_delay_slider = QSlider(Qt.Orientation.Horizontal)
        self.tail_delay_slider.setRange(150, 1500)
        self.tail_delay_slider.setSingleStep(50)
        self.tail_delay_value_label = QLabel("400 ms")
        self.tail_delay_value_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; min-width: 56px;")
        self.tail_delay_slider.valueChanged.connect(self._on_tail_delay_preview)
        self.tail_delay_slider.sliderReleased.connect(self._commit_tail_delay)
        tail_row.addWidget(tail_lbl)
        tail_row.addWidget(self.tail_delay_slider, stretch=1)
        tail_row.addWidget(self.tail_delay_value_label)
        voice_layout.addLayout(tail_row)

        # Optional headphone-only voice interruption toggle + configurable Stop Speaking shortcut
        barge_row = QHBoxLayout()
        self.voice_barge_in_check = QCheckBox("Allow Voice Interruption (Headphones Only)")
        self.voice_barge_in_check.setToolTip(
            "Off by default to prevent laptop/desktop speakers from self-interrupting ORBIT."
        )
        self.voice_barge_in_check.toggled.connect(
            lambda checked: self._emit_if_ready("voice_barge_in_enabled", bool(checked))
        )
        shortcut_lbl = QLabel("Interrupt Shortcut")
        shortcut_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.stop_shortcut_combo = QComboBox()
        for seq in ("Ctrl+Shift+X", "Ctrl+Shift+S", "F9", "Alt+S"):
            self.stop_shortcut_combo.addItem(seq, userData=seq)
        self.stop_shortcut_combo.currentIndexChanged.connect(self._on_stop_shortcut_changed)
        barge_row.addWidget(self.voice_barge_in_check)
        barge_row.addStretch(1)
        barge_row.addWidget(shortcut_lbl)
        barge_row.addWidget(self.stop_shortcut_combo)
        voice_layout.addLayout(barge_row)

        # TTS Voice selection + instant Preview for every voice
        tts_row = QHBoxLayout()
        tts_label = QLabel("ORBIT Voice")
        tts_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.voice_combo = QComboBox()
        self.voice_combo.currentIndexChanged.connect(self._on_voice_changed)
        self.preview_voice_btn = QPushButton("Preview Voice")
        self.preview_voice_btn.setObjectName("SecondaryIconButton")
        self.preview_voice_btn.clicked.connect(self._on_preview_voice_clicked)
        tts_row.addWidget(tts_label)
        tts_row.addStretch(1)
        tts_row.addWidget(self.voice_combo)
        tts_row.addWidget(self.preview_voice_btn)
        voice_layout.addLayout(tts_row)

        tts_note = QLabel(
            "Online Neural voices use free Edge Read Aloud synthesis ($0, no API key required) "
            "and fall back automatically to local offline Windows voices when disconnected."
        )
        tts_note.setObjectName("SecondaryText")
        tts_note.setWordWrap(True)
        voice_layout.addWidget(tts_note)

        # Speech Speed slider (0.5x to 2.0x -> 50..200)
        speed_row = QHBoxLayout()
        speed_lbl = QLabel("Speech Speed")
        speed_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(50, 200)
        self.speed_slider.setSingleStep(5)
        self.speed_value_label = QLabel("0.93x")
        self.speed_value_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; min-width: 48px;")
        self.speed_slider.valueChanged.connect(self._on_speed_preview)
        self.speed_slider.sliderReleased.connect(self._commit_speed)
        speed_row.addWidget(speed_lbl)
        speed_row.addWidget(self.speed_slider, stretch=1)
        speed_row.addWidget(self.speed_value_label)
        voice_layout.addLayout(speed_row)

        # Speech Volume slider (0% to 100%)
        vol_row = QHBoxLayout()
        vol_lbl = QLabel("Speech Volume")
        vol_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_value_label = QLabel("85%")
        self.volume_value_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; min-width: 48px;")
        self.volume_slider.valueChanged.connect(self._on_volume_preview)
        self.volume_slider.sliderReleased.connect(self._commit_volume)
        vol_row.addWidget(vol_lbl)
        vol_row.addWidget(self.volume_slider, stretch=1)
        vol_row.addWidget(self.volume_value_label)
        voice_layout.addLayout(vol_row)

        # Test Voice & Test Microphone buttons
        test_row = QHBoxLayout()
        self.test_mic_btn = QPushButton("Test Microphone")
        self.test_mic_btn.setObjectName("SecondaryIconButton")
        self.test_mic_btn.clicked.connect(self._on_test_mic_clicked)

        self.test_voice_btn = QPushButton("Test Voice")
        self.test_voice_btn.setObjectName("PrimaryButton")
        self.test_voice_btn.clicked.connect(self.test_voice_requested.emit)

        self.voice_test_status = QLabel("Ready for hardware test.")
        self.voice_test_status.setObjectName("SecondaryText")
        self.voice_test_status.setWordWrap(True)

        test_row.addWidget(self.test_mic_btn)
        test_row.addWidget(self.test_voice_btn)
        test_row.addWidget(self.voice_test_status, stretch=1)
        voice_layout.addLayout(test_row)

        layout.addWidget(voice_card)

        # 3. AI Configuration & Memory Card (Part 4)
        ai_card = QFrame()
        ai_card.setObjectName("PanelCard")
        ai_layout = QVBoxLayout(ai_card)
        ai_layout.setContentsMargins(16, 14, 16, 14)
        ai_layout.setSpacing(11)

        ai_heading = QLabel("AI CONFIGURATION & MEMORY")
        ai_heading.setObjectName("SectionHeader")
        ai_layout.addWidget(ai_heading)

        provider_row = QHBoxLayout()
        provider_lbl = QLabel("AI Provider")
        provider_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.ai_provider_combo = QComboBox()
        self.ai_provider_combo.addItem("Auto (Gemini Primary / Fallback)", userData="unconfigured")
        self.ai_provider_combo.addItem("Google Gemini (Primary)", userData="gemini")
        self.ai_provider_combo.addItem("OpenAI / Compatible API", userData="openai")
        self.ai_provider_combo.addItem("Ollama (Local AI)", userData="ollama")
        self.ai_provider_combo.currentIndexChanged.connect(self._on_ai_provider_changed)
        provider_row.addWidget(provider_lbl)
        provider_row.addStretch(1)
        provider_row.addWidget(self.ai_provider_combo)
        ai_layout.addLayout(provider_row)

        gemini_model_row = QHBoxLayout()
        gemini_model_lbl = QLabel("Gemini Model")
        gemini_model_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.gemini_model_combo = QComboBox()
        self.gemini_model_combo.setEditable(True)
        for gm in RECOMMENDED_GEMINI_MODELS:
            self.gemini_model_combo.addItem(gm, userData=gm)
        self.gemini_model_combo.currentTextChanged.connect(self._on_gemini_model_changed)
        gemini_model_row.addWidget(gemini_model_lbl)
        gemini_model_row.addWidget(self.gemini_model_combo, stretch=1)
        ai_layout.addLayout(gemini_model_row)

        gemini_key_row = QHBoxLayout()
        gemini_key_lbl = QLabel("Gemini API Key (Vault)")
        gemini_key_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.gemini_key_edit = QLineEdit()
        self.gemini_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_edit.setPlaceholderText("Enter Google Gemini API key (Windows Credential Manager)")
        self.save_gemini_key_btn = QPushButton("Save Key")
        self.save_gemini_key_btn.setObjectName("PrimaryButton")
        self.save_gemini_key_btn.clicked.connect(self._on_save_gemini_key)
        self.clear_gemini_key_btn = QPushButton("Clear Key")
        self.clear_gemini_key_btn.setObjectName("DangerOutlineButton")
        self.clear_gemini_key_btn.clicked.connect(self._on_clear_gemini_key)
        gemini_key_row.addWidget(gemini_key_lbl)
        gemini_key_row.addWidget(self.gemini_key_edit, stretch=1)
        gemini_key_row.addWidget(self.save_gemini_key_btn)
        gemini_key_row.addWidget(self.clear_gemini_key_btn)
        ai_layout.addLayout(gemini_key_row)

        self.gemini_key_status_label = QLabel("Gemini Key Status: Not configured")
        self.gemini_key_status_label.setObjectName("SecondaryText")
        ai_layout.addWidget(self.gemini_key_status_label)

        self.gemini_key_help_label = QLabel(
            'Get your own free Gemini API key at '
            '<a href="https://aistudio.google.com/apikey" style="color: #00D9FF;">https://aistudio.google.com/apikey</a> '
            '— stored locally per Windows user in Windows Credential Manager (never shared or bundled).'
        )
        self.gemini_key_help_label.setObjectName("SecondaryText")
        self.gemini_key_help_label.setWordWrap(True)
        self.gemini_key_help_label.setOpenExternalLinks(True)
        ai_layout.addWidget(self.gemini_key_help_label)

        model_row = QHBoxLayout()
        model_lbl = QLabel("OpenAI Model")
        model_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.ai_model_edit = QLineEdit()
        self.ai_model_edit.setPlaceholderText("gpt-4o-mini")
        self.ai_model_edit.editingFinished.connect(
            lambda: self._emit_update({"ai_model": self.ai_model_edit.text().strip()})
        )
        model_row.addWidget(model_lbl)
        model_row.addWidget(self.ai_model_edit, stretch=1)
        ai_layout.addLayout(model_row)

        endpoint_row = QHBoxLayout()
        endpoint_lbl = QLabel("OpenAI Endpoint URL")
        endpoint_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.ai_endpoint_edit = QLineEdit()
        self.ai_endpoint_edit.setPlaceholderText("https://api.openai.com/v1")
        self.ai_endpoint_edit.editingFinished.connect(
            lambda: self._emit_update({"ai_endpoint_url": self.ai_endpoint_edit.text().strip()})
        )
        endpoint_row.addWidget(endpoint_lbl)
        endpoint_row.addWidget(self.ai_endpoint_edit, stretch=1)
        ai_layout.addLayout(endpoint_row)

        key_row = QHBoxLayout()
        key_lbl = QLabel("OpenAI API Key (Vault)")
        key_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("Enter OpenAI-compatible key (Windows Credential Manager)")
        self.save_key_btn = QPushButton("Save Key")
        self.save_key_btn.setObjectName("SecondaryIconButton")
        self.save_key_btn.clicked.connect(self._on_save_api_key)
        self.clear_key_btn = QPushButton("Clear Key")
        self.clear_key_btn.setObjectName("DangerOutlineButton")
        self.clear_key_btn.clicked.connect(self._on_clear_api_key)
        key_row.addWidget(key_lbl)
        key_row.addWidget(self.api_key_edit, stretch=1)
        key_row.addWidget(self.save_key_btn)
        key_row.addWidget(self.clear_key_btn)
        ai_layout.addLayout(key_row)

        self.api_key_status_label = QLabel("OpenAI Key Status: Not configured")
        self.api_key_status_label.setObjectName("SecondaryText")
        ai_layout.addWidget(self.api_key_status_label)

        ollama_row = QHBoxLayout()
        ollama_lbl = QLabel("Local Ollama Model / URL")
        ollama_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 150px;")
        self.ollama_model_edit = QLineEdit()
        self.ollama_model_edit.setPlaceholderText("llama3.2")
        self.ollama_model_edit.editingFinished.connect(
            lambda: self._emit_update({"ai_ollama_model": self.ollama_model_edit.text().strip()})
        )
        self.ollama_endpoint_edit = QLineEdit()
        self.ollama_endpoint_edit.setPlaceholderText("http://127.0.0.1:11434")
        self.ollama_endpoint_edit.editingFinished.connect(
            lambda: self._emit_update({"ai_ollama_endpoint_url": self.ollama_endpoint_edit.text().strip()})
        )
        ollama_row.addWidget(ollama_lbl)
        ollama_row.addWidget(self.ollama_model_edit, stretch=1)
        ollama_row.addWidget(self.ollama_endpoint_edit, stretch=1)
        ai_layout.addLayout(ollama_row)

        temp_row = QHBoxLayout()
        temp_lbl = QLabel("Temperature")
        temp_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.temp_slider = QSlider(Qt.Orientation.Horizontal)
        self.temp_slider.setRange(0, 150)
        self.temp_value_label = QLabel("0.70")
        self.temp_value_label.setStyleSheet(f"color: {PALETTE['cyan']}; font-weight: 600; min-width: 44px;")
        self.temp_slider.valueChanged.connect(self._on_temp_preview)
        self.temp_slider.sliderReleased.connect(self._commit_temp)

        tokens_lbl = QLabel("Max Tokens")
        tokens_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.max_tokens_spin = QSpinBox()
        self.max_tokens_spin.setRange(100, 4000)
        self.max_tokens_spin.setSingleStep(100)
        self.max_tokens_spin.valueChanged.connect(
            lambda val: self._emit_update({"ai_max_tokens": int(val)})
        )

        temp_row.addWidget(temp_lbl)
        temp_row.addWidget(self.temp_slider, stretch=1)
        temp_row.addWidget(self.temp_value_label)
        temp_row.addSpacing(12)
        temp_row.addWidget(tokens_lbl)
        temp_row.addWidget(self.max_tokens_spin)
        ai_layout.addLayout(temp_row)

        self.streaming_checkbox = QCheckBox("Enable streaming AI responses")
        self.streaming_checkbox.toggled.connect(
            lambda checked: self._emit_update({"ai_streaming_enabled": checked})
        )
        ai_layout.addWidget(self.streaming_checkbox)

        self.memory_checkbox = QCheckBox("Enable conversational context && long-term memory")
        self.memory_checkbox.toggled.connect(
            lambda checked: self._emit_update({"ai_memory_enabled": checked})
        )
        ai_layout.addWidget(self.memory_checkbox)

        self.ollama_fallback_checkbox = QCheckBox("Allow fallback to local Ollama when installed and reachable")
        self.ollama_fallback_checkbox.toggled.connect(
            lambda checked: self._emit_update({"ai_ollama_fallback_enabled": checked})
        )
        ai_layout.addWidget(self.ollama_fallback_checkbox)

        ai_actions_row = QHBoxLayout()
        self.test_ai_btn = QPushButton("Test AI Connection")
        self.test_ai_btn.setObjectName("PrimaryButton")
        self.test_ai_btn.clicked.connect(self._on_test_ai_clicked)

        self.manage_memories_btn = QPushButton("Manage Memories")
        self.manage_memories_btn.setObjectName("SecondaryIconButton")
        self.manage_memories_btn.clicked.connect(self.manage_memories_requested.emit)

        self.ai_connection_status = QLabel("AI connection not tested yet.")
        self.ai_connection_status.setObjectName("SecondaryText")
        self.ai_connection_status.setWordWrap(True)

        ai_actions_row.addWidget(self.test_ai_btn)
        ai_actions_row.addWidget(self.manage_memories_btn)
        ai_actions_row.addWidget(self.ai_connection_status, stretch=1)
        ai_layout.addLayout(ai_actions_row)

        layout.addWidget(ai_card)

        # 3b. Trusted Automation Mode Card (Part 8 simplified permissions)
        perm_card = QFrame()
        perm_card.setObjectName("PanelCard")
        perm_layout = QVBoxLayout(perm_card)
        perm_layout.setContentsMargins(16, 14, 16, 14)
        perm_layout.setSpacing(10)

        perm_heading = QLabel("TRUSTED AUTOMATION & PERMISSIONS")
        perm_heading.setObjectName("SectionHeader")
        perm_layout.addWidget(perm_heading)

        self.trusted_mode_checkbox = QCheckBox(
            "Enable Trusted Automation Mode (automatically allow ordinary app, Chrome, YouTube, UI, "
            "screenshot, folder, and dev-server tasks)"
        )
        self.trusted_mode_checkbox.toggled.connect(
            lambda checked: self._emit_update({"trusted_desktop_mode": checked})
        )
        perm_layout.addWidget(self.trusted_mode_checkbox)

        self.remember_permissions_checkbox = QCheckBox(
            "Remember approved desktop permission categories when Trusted Automation Mode is disabled"
        )
        self.remember_permissions_checkbox.toggled.connect(
            lambda checked: self._emit_update({"remember_approved_permissions": checked})
        )
        perm_layout.addWidget(self.remember_permissions_checkbox)

        email_row = QHBoxLayout()
        email_lbl = QLabel("Preferred Email Service")
        email_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 210px;")
        self.email_service_combo = QComboBox()
        self.email_service_combo.addItem("Gmail Web (mail.google.com)", userData="gmail")
        self.email_service_combo.addItem("Outlook Web (outlook.live.com)", userData="outlook")
        self.email_service_combo.currentIndexChanged.connect(self._on_email_service_changed)
        email_row.addWidget(email_lbl)
        email_row.addStretch(1)
        email_row.addWidget(self.email_service_combo)
        perm_layout.addLayout(email_row)

        self._tool_policy_combos: dict[str, QComboBox] = {}

        perm_note = QLabel(
            "Protected Actions Always Confirm: Sending emails or messages, payments/purchases, deleting files/folders, "
            "publishing/submitting forms, installing software, changing security settings, sharing private data, "
            "committing/pushing GitHub changes, and closing windows always require explicit confirmation."
        )
        perm_note.setObjectName("SecondaryText")
        perm_note.setWordWrap(True)
        perm_layout.addWidget(perm_note)

        revoke_row = QHBoxLayout()
        self.revoke_permissions_btn = QPushButton("Disable Trusted Mode & Require Confirmations")
        self.revoke_permissions_btn.setObjectName("DangerOutlineButton")
        self.revoke_permissions_btn.clicked.connect(self.revoke_permissions_requested.emit)
        revoke_row.addWidget(self.revoke_permissions_btn)
        revoke_row.addStretch(1)
        perm_layout.addLayout(revoke_row)

        layout.addWidget(perm_card)

        # 4. Storage & Diagnostics Card
        info_card = QFrame()
        info_card.setObjectName("PanelCard")
        info_layout = QVBoxLayout(info_card)
        info_layout.setContentsMargins(16, 14, 16, 14)
        info_layout.setSpacing(10)

        self.version_label = self._add_info_row(
            info_layout,
            "Application Version",
            f"{public_settings['app_name']} v{public_settings['version']}",
        )
        self.data_dir_label = self._add_info_row(
            info_layout,
            "Data Storage Location",
            str(public_settings["data_dir"]),
        )
        self._add_info_row(
            info_layout,
            "SQLite Database",
            str(public_settings["db_path"]),
        )
        self._add_info_row(
            info_layout,
            "Privacy & Credentials",
            "No background mic recording; audio stays local unless Online STT is explicitly selected.",
        )

        actions_row = QHBoxLayout()
        self.open_data_btn = QPushButton("Open Data Folder")
        self.open_data_btn.setObjectName("SecondaryIconButton")
        self.open_data_btn.clicked.connect(self.open_data_folder_requested.emit)

        self.clear_history_btn = QPushButton("Clear Conversation History")
        self.clear_history_btn.setObjectName("DangerOutlineButton")
        self.clear_history_btn.clicked.connect(self._confirm_clear_history)

        actions_row.addWidget(self.open_data_btn)
        actions_row.addStretch(1)
        actions_row.addWidget(self.clear_history_btn)
        info_layout.addLayout(actions_row)

        layout.addWidget(info_card)
        layout.addStretch(1)

        scroll.setWidget(container)
        self.sync_from_settings(public_settings)

    def _add_info_row(self, parent_layout: QVBoxLayout, label: str, value: str) -> QLabel:
        row = QHBoxLayout()
        k_lbl = QLabel(label)
        k_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 170px;")
        v_lbl = QLabel(value)
        v_lbl.setStyleSheet(f"color: {PALETTE['text_main']};")
        v_lbl.setWordWrap(True)
        row.addWidget(k_lbl)
        row.addWidget(v_lbl, stretch=1)
        parent_layout.addLayout(row)
        return v_lbl

    def populate_audio_devices(self, devices: list[AudioDeviceInfo], selected_id: str) -> None:
        """Populate microphone selection combo box from real system devices."""
        self._loading = True
        try:
            self.mic_combo.clear()
            self.mic_combo.addItem("System Default Microphone", userData="")
            for dev in devices:
                suffix = " (Default)" if dev.is_default else ""
                self.mic_combo.addItem(f"{dev.name}{suffix}", userData=dev.name)
            idx = self.mic_combo.findData(selected_id)
            self.mic_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._loading = False

    def populate_audio_outputs(self, devices: list[AudioOutputDeviceInfo], selected_id: str) -> None:
        """Populate speaker/headphone playback device combo box from real system devices."""
        self._loading = True
        try:
            self.audio_output_combo.clear()
            self.audio_output_combo.addItem("System Default Output", userData="")
            for dev in devices:
                suffix = " (Default)" if dev.is_default else ""
                self.audio_output_combo.addItem(f"{dev.name}{suffix}", userData=dev.name)
            idx = self.audio_output_combo.findData(selected_id)
            self.audio_output_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._loading = False

    def populate_voices(self, voices: list[VoiceInfo], selected_name: str) -> None:
        """Populate TTS voice selection combo box with neural online and local offline voices."""
        self._loading = True
        try:
            self.voice_combo.clear()
            self.voice_combo.addItem(
                "Recommended Natural Voice (Auto Neural + Offline Fallback)",
                userData="",
            )
            for voice in voices:
                mode_tag = "Online Neural" if getattr(voice, "is_neural", False) else "Offline"
                tag = voice.role or voice.locale
                self.voice_combo.addItem(f"[{mode_tag}] {tag} ({voice.name})", userData=voice.name)
            idx = self.voice_combo.findData(selected_name)
            self.voice_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._loading = False

    def set_offline_model_status(self, available: bool) -> None:
        if available:
            self.offline_model_status.setText("Offline Vosk Model: Installed & Ready")
            self.download_model_btn.setVisible(False)
        else:
            self.offline_model_status.setText(
                "Offline Vosk Model: Not installed (download ~40 MB or use Online STT)"
            )
            self.download_model_btn.setVisible(True)
            self.download_model_btn.setEnabled(True)

    def set_model_download_progress(self, pct: int) -> None:
        self.download_model_btn.setEnabled(False)
        self.offline_model_status.setText(f"Downloading offline Vosk model... {pct}%")

    def set_model_download_result(self, success: bool, message: str) -> None:
        self.offline_model_status.setText(message)
        self.download_model_btn.setVisible(not success)
        self.download_model_btn.setEnabled(not success)

    def set_mic_test_result(self, result: MicrophoneTestResult) -> None:
        self.test_mic_btn.setEnabled(True)
        color = PALETTE["cyan"] if result.success else PALETTE["warning"]
        self.voice_test_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.voice_test_status.setText(result.message)

    def set_api_key_status(self, status_text: str, provider: str = "openai") -> None:
        if provider == "gemini":
            self.gemini_key_status_label.setText(f"Gemini Key Status: {status_text}")
        else:
            self.api_key_status_label.setText(f"OpenAI Key Status: {status_text}")

    def populate_gemini_models(self, models: list[str], selected: str) -> None:
        """Refresh Gemini model dropdown from discovered models while preserving selection."""
        if not models:
            return
        self._loading = True
        try:
            self.gemini_model_combo.clear()
            for model in models:
                self.gemini_model_combo.addItem(model, userData=model)
            idx = self.gemini_model_combo.findText(selected)
            if idx >= 0:
                self.gemini_model_combo.setCurrentIndex(idx)
            elif selected:
                self.gemini_model_combo.setCurrentText(selected)
        finally:
            self._loading = False

    def set_ai_connection_result(self, ok: bool, message: str) -> None:
        self.test_ai_btn.setEnabled(True)
        color = PALETTE["cyan"] if ok else PALETTE["warning"]
        self.ai_connection_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.ai_connection_status.setText(message)

    def sync_from_settings(self, public_settings: dict[str, Any]) -> None:
        """Update control states from persisted settings without triggering feedback loops."""
        self._loading = True
        try:
            target_theme = str(public_settings.get("theme", "orbit_obsidian"))
            idx = self.theme_combo.findData(target_theme)
            if idx >= 0:
                self.theme_combo.setCurrentIndex(idx)

            self.startup_checkbox.setChecked(bool(public_settings.get("launch_on_startup", False)))
            self.tray_checkbox.setChecked(bool(public_settings.get("minimize_to_tray", False)))
            self.sound_checkbox.setChecked(bool(public_settings.get("sound_effects_enabled", True)))
            self.animations_checkbox.setChecked(bool(public_settings.get("animations_enabled", True)))

            self.voice_input_checkbox.setChecked(bool(public_settings.get("voice_input_enabled", True)))
            self.voice_output_checkbox.setChecked(bool(public_settings.get("voice_output_enabled", True)))
            self.wake_word_checkbox.setChecked(bool(public_settings.get("wake_word_enabled", False)))

            self.trusted_mode_checkbox.setChecked(bool(public_settings.get("trusted_desktop_mode", False)))
            self.remember_permissions_checkbox.setChecked(bool(public_settings.get("remember_approved_permissions", False)))
            for key, combo in self._tool_policy_combos.items():
                val = str(public_settings.get(key, "ask"))
                idx = combo.findData(val)
                if idx >= 0:
                    combo.setCurrentIndex(idx)

            provider = str(public_settings.get("stt_provider", "offline_vosk"))
            p_idx = self.stt_provider_combo.findData(provider)
            if p_idx >= 0:
                self.stt_provider_combo.setCurrentIndex(p_idx)

            v_engine = str(public_settings.get("voice_engine_mode", "gemini_live"))
            ve_idx = self.voice_engine_combo.findData(v_engine)
            if ve_idx >= 0:
                self.voice_engine_combo.setCurrentIndex(ve_idx)

            live_mod = str(public_settings.get("gemini_live_model", "gemini-3.8-live"))
            lm_idx = self.live_model_combo.findData(live_mod)
            if lm_idx >= 0:
                self.live_model_combo.setCurrentIndex(lm_idx)

            live_voice = str(public_settings.get("gemini_live_voice", "Aoede"))
            lv_idx = self.live_voice_combo.findData(live_voice)
            if lv_idx >= 0:
                self.live_voice_combo.setCurrentIndex(lv_idx)

            rate = float(public_settings.get("speech_rate", 0.93))
            self.speed_slider.setValue(int(round(rate * 100)))
            self.speed_value_label.setText(f"{rate:.2f}x")

            volume = float(public_settings.get("speech_volume", 0.85))
            self.volume_slider.setValue(int(round(volume * 100)))
            self.volume_value_label.setText(f"{int(round(volume * 100))}%")

            mic_id = str(public_settings.get("microphone_device_id", ""))
            m_idx = self.mic_combo.findData(mic_id)
            if m_idx >= 0:
                self.mic_combo.setCurrentIndex(m_idx)

            out_id = str(public_settings.get("audio_output_device_id", ""))
            o_idx = self.audio_output_combo.findData(out_id)
            if o_idx >= 0:
                self.audio_output_combo.setCurrentIndex(o_idx)

            mic_sens = float(public_settings.get("mic_sensitivity", 1.0))
            self.mic_sensitivity_slider.setValue(int(round(mic_sens * 100)))
            self.mic_sens_value_label.setText(f"{mic_sens:.2f}x")

            tail_ms = int(public_settings.get("playback_tail_delay_ms", 400))
            self.tail_delay_slider.setValue(tail_ms)
            self.tail_delay_value_label.setText(f"{tail_ms} ms")

            self.voice_barge_in_check.setChecked(bool(public_settings.get("voice_barge_in_enabled", False)))

            shortcut_seq = str(public_settings.get("stop_speaking_shortcut", "Ctrl+Shift+X"))
            sc_idx = self.stop_shortcut_combo.findData(shortcut_seq)
            if sc_idx >= 0:
                self.stop_shortcut_combo.setCurrentIndex(sc_idx)

            email_svc = str(public_settings.get("preferred_email_service", "gmail"))
            e_idx = self.email_service_combo.findData(email_svc)
            if e_idx >= 0:
                self.email_service_combo.setCurrentIndex(e_idx)

            voice_name = str(public_settings.get("voice_name", ""))
            v_idx = self.voice_combo.findData(voice_name)
            if v_idx >= 0:
                self.voice_combo.setCurrentIndex(v_idx)

            ai_provider = str(public_settings.get("ai_provider", "unconfigured"))
            ai_idx = self.ai_provider_combo.findData(ai_provider)
            if ai_idx >= 0:
                self.ai_provider_combo.setCurrentIndex(ai_idx)
            gemini_model = str(public_settings.get("ai_gemini_model", "gemini-3.5-flash-lite"))
            gm_idx = self.gemini_model_combo.findText(gemini_model)
            if gm_idx >= 0:
                self.gemini_model_combo.setCurrentIndex(gm_idx)
            else:
                self.gemini_model_combo.setCurrentText(gemini_model)
            self.ai_model_edit.setText(str(public_settings.get("ai_model", "gpt-4o-mini")))
            self.ai_endpoint_edit.setText(str(public_settings.get("ai_endpoint_url", "https://api.openai.com/v1")))
            self.ollama_model_edit.setText(str(public_settings.get("ai_ollama_model", "llama3.2")))
            self.ollama_endpoint_edit.setText(
                str(public_settings.get("ai_ollama_endpoint_url", "http://127.0.0.1:11434"))
            )
            temp = float(public_settings.get("ai_temperature", 0.7))
            self.temp_slider.setValue(int(round(temp * 100)))
            self.temp_value_label.setText(f"{temp:.2f}")
            self.max_tokens_spin.setValue(int(public_settings.get("ai_max_tokens", 800)))
            self.streaming_checkbox.setChecked(bool(public_settings.get("ai_streaming_enabled", True)))
            self.memory_checkbox.setChecked(bool(public_settings.get("ai_memory_enabled", True)))
            self.ollama_fallback_checkbox.setChecked(
                bool(public_settings.get("ai_ollama_fallback_enabled", True))
            )

            self.version_label.setText(
                f"{public_settings.get('app_name', 'ORBIT AI')} v{public_settings.get('version', APP_VERSION)}"
            )
            self.data_dir_label.setText(str(Path(str(public_settings.get("data_dir", "")))))
        finally:
            self._loading = False

    def _on_theme_changed(self, index: int) -> None:
        if not self._loading:
            theme_key = self.theme_combo.itemData(index)
            if theme_key:
                self._emit_update({"theme": str(theme_key)})

    def _on_tool_policy_changed(self, setting_key: str, combo: QComboBox) -> None:
        if not self._loading:
            val = combo.itemData(combo.currentIndex())
            if val:
                self._emit_update({setting_key: str(val)})

    def _on_stt_provider_changed(self, index: int) -> None:
        if not self._loading:
            provider = self.stt_provider_combo.itemData(index)
            if provider:
                self._emit_update({"stt_provider": str(provider)})

    def _on_voice_engine_changed(self, index: int) -> None:
        if not self._loading:
            mode = self.voice_engine_combo.itemData(index)
            if mode:
                self._emit_update({"voice_engine_mode": str(mode)})

    def _on_live_model_changed(self, index: int) -> None:
        if not self._loading:
            model = self.live_model_combo.itemData(index)
            if model:
                self._emit_update({"gemini_live_model": str(model)})

    def _on_live_voice_changed(self, index: int) -> None:
        if not self._loading:
            voice = self.live_voice_combo.itemData(index)
            if voice:
                self._emit_update({"gemini_live_voice": str(voice)})

    def _on_mic_changed(self, index: int) -> None:
        if not self._loading:
            device_id = self.mic_combo.itemData(index)
            self._emit_update({"microphone_device_id": str(device_id or "")})

    def _on_audio_output_changed(self, index: int) -> None:
        if not self._loading:
            device_id = self.audio_output_combo.itemData(index)
            self._emit_update({"audio_output_device_id": str(device_id or "")})

    def _on_mic_sens_preview(self, value: int) -> None:
        self.mic_sens_value_label.setText(f"{value / 100.0:.2f}x")
        if not self._loading and not self.mic_sensitivity_slider.isSliderDown():
            self._emit_update({"mic_sensitivity": round(value / 100.0, 2)})

    def _commit_mic_sens(self) -> None:
        self._emit_update({"mic_sensitivity": round(self.mic_sensitivity_slider.value() / 100.0, 2)})

    def _on_tail_delay_preview(self, value: int) -> None:
        self.tail_delay_value_label.setText(f"{int(value)} ms")
        if not self._loading and not self.tail_delay_slider.isSliderDown():
            self._emit_update({"playback_tail_delay_ms": int(value)})

    def _commit_tail_delay(self) -> None:
        self._emit_update({"playback_tail_delay_ms": int(self.tail_delay_slider.value())})

    def _on_stop_shortcut_changed(self, index: int) -> None:
        if not self._loading:
            seq = self.stop_shortcut_combo.itemData(index)
            if seq:
                self._emit_update({"stop_speaking_shortcut": str(seq)})

    def _on_email_service_changed(self, index: int) -> None:
        if not self._loading:
            svc = self.email_service_combo.itemData(index)
            if svc:
                self._emit_update({"preferred_email_service": str(svc)})

    def _on_voice_changed(self, index: int) -> None:
        if not self._loading:
            voice_name = self.voice_combo.itemData(index)
            self._emit_update({"voice_name": str(voice_name or "")})

    def _on_preview_voice_clicked(self) -> None:
        voice_name = str(self.voice_combo.currentData() or "")
        self.preview_voice_requested.emit(voice_name)

    def _on_speed_preview(self, value: int) -> None:
        self.speed_value_label.setText(f"{value / 100.0:.2f}x")
        if not self._loading and not self.speed_slider.isSliderDown():
            self._emit_update({"speech_rate": round(value / 100.0, 2)})

    def _commit_speed(self) -> None:
        self._emit_update({"speech_rate": round(self.speed_slider.value() / 100.0, 2)})

    def _on_volume_preview(self, value: int) -> None:
        self.volume_value_label.setText(f"{value}%")
        if not self._loading and not self.volume_slider.isSliderDown():
            self._emit_update({"speech_volume": round(value / 100.0, 2)})

    def _commit_volume(self) -> None:
        self._emit_update({"speech_volume": round(self.volume_slider.value() / 100.0, 2)})

    def _on_test_mic_clicked(self) -> None:
        self.test_mic_btn.setEnabled(False)
        self.voice_test_status.setStyleSheet(f"color: {PALETTE['cyan']}; font-size: 12px;")
        self.voice_test_status.setText("Listening for 1.5s to verify microphone input...")
        self.test_microphone_requested.emit()

    def _on_ai_provider_changed(self, index: int) -> None:
        if not self._loading:
            provider = self.ai_provider_combo.itemData(index)
            if provider:
                self._emit_update({"ai_provider": str(provider)})

    def _on_temp_preview(self, value: int) -> None:
        self.temp_value_label.setText(f"{value / 100.0:.2f}")
        if not self._loading and not self.temp_slider.isSliderDown():
            self._emit_update({"ai_temperature": round(value / 100.0, 2)})

    def _commit_temp(self) -> None:
        self._emit_update({"ai_temperature": round(self.temp_slider.value() / 100.0, 2)})

    def _on_gemini_model_changed(self, text: str) -> None:
        if not self._loading and text.strip():
            self._emit_update({"ai_gemini_model": text.strip()})

    def _on_save_gemini_key(self) -> None:
        key = self.gemini_key_edit.text().strip()
        if not key:
            QMessageBox.warning(self, "Gemini API Key", "Enter a non-empty Gemini API key before saving.")
            return
        self.gemini_key_edit.clear()
        self.save_api_key_requested.emit("gemini", key)

    def _on_clear_gemini_key(self) -> None:
        self.gemini_key_edit.clear()
        self.clear_api_key_requested.emit("gemini")

    def _on_save_api_key(self) -> None:
        key = self.api_key_edit.text().strip()
        if not key:
            QMessageBox.warning(self, "API Key", "Enter a non-empty API key before saving.")
            return
        self.api_key_edit.clear()
        self.save_api_key_requested.emit("openai", key)

    def _on_clear_api_key(self) -> None:
        self.api_key_edit.clear()
        self.clear_api_key_requested.emit("openai")

    def _on_test_ai_clicked(self) -> None:
        self.test_ai_btn.setEnabled(False)
        self.ai_connection_status.setStyleSheet(f"color: {PALETTE['cyan']}; font-size: 12px;")
        self.ai_connection_status.setText("Testing configured AI provider...")
        self.test_ai_connection_requested.emit()

    def _emit_update(self, payload: dict[str, Any]) -> None:
        if not self._loading:
            self.settings_changed.emit(payload)

    def _confirm_clear_history(self) -> None:
        reply = QMessageBox.question(
            self,
            "Clear Conversation History",
            "Delete all stored conversation messages from local SQLite storage?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.clear_history_requested.emit()
