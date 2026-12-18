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

from services.audio_manager import AudioDeviceInfo, MicrophoneTestResult
from services.gemini_provider import RECOMMENDED_GEMINI_MODELS
from services.text_to_speech import VoiceInfo
from ui.theme import PALETTE, THEMES


class SettingsPageWidget(QWidget):
    """Interactive settings page persisting non-sensitive interface & voice preferences."""

    settings_changed = Signal(dict)
    clear_history_requested = Signal()
    open_data_folder_requested = Signal()
    test_voice_requested = Signal()
    test_microphone_requested = Signal()
    refresh_devices_requested = Signal()
    download_model_requested = Signal()
    save_api_key_requested = Signal(str, str)  # (provider, raw_key)
    clear_api_key_requested = Signal(str)  # (provider)
    test_ai_connection_requested = Signal()
    manage_memories_requested = Signal()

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

        # TTS Voice selection
        tts_row = QHBoxLayout()
        tts_label = QLabel("ORBIT Voice")
        tts_label.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600;")
        self.voice_combo = QComboBox()
        self.voice_combo.currentIndexChanged.connect(self._on_voice_changed)
        tts_row.addWidget(tts_label)
        tts_row.addStretch(1)
        tts_row.addWidget(self.voice_combo)
        voice_layout.addLayout(tts_row)

        # Speech Speed slider (0.5x to 2.0x -> 50..200)
        speed_row = QHBoxLayout()
        speed_lbl = QLabel("Speech Speed")
        speed_lbl.setStyleSheet(f"color: {PALETTE['text_secondary']}; font-weight: 600; min-width: 140px;")
        self.speed_slider = QSlider(Qt.Orientation.Horizontal)
        self.speed_slider.setRange(50, 200)
        self.speed_slider.setSingleStep(5)
        self.speed_value_label = QLabel("1.00x")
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

    def populate_voices(self, voices: list[VoiceInfo], selected_name: str) -> None:
        """Populate TTS voice selection combo box from installed Windows voices."""
        self._loading = True
        try:
            self.voice_combo.clear()
            self.voice_combo.addItem("System Default Voice", userData="")
            for voice in voices:
                self.voice_combo.addItem(f"{voice.name} ({voice.locale})", userData=voice.name)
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
            target_theme = str(public_settings.get("theme", "dark_orbital"))
            idx = self.theme_combo.findData(target_theme)
            if idx >= 0:
                self.theme_combo.setCurrentIndex(idx)

            self.startup_checkbox.setChecked(bool(public_settings.get("launch_on_startup", False)))
            self.sound_checkbox.setChecked(bool(public_settings.get("sound_effects_enabled", True)))
            self.animations_checkbox.setChecked(bool(public_settings.get("animations_enabled", True)))

            self.voice_input_checkbox.setChecked(bool(public_settings.get("voice_input_enabled", True)))
            self.voice_output_checkbox.setChecked(bool(public_settings.get("voice_output_enabled", True)))

            provider = str(public_settings.get("stt_provider", "offline_vosk"))
            p_idx = self.stt_provider_combo.findData(provider)
            if p_idx >= 0:
                self.stt_provider_combo.setCurrentIndex(p_idx)

            rate = float(public_settings.get("speech_rate", 1.0))
            self.speed_slider.setValue(int(round(rate * 100)))
            self.speed_value_label.setText(f"{rate:.2f}x")

            volume = float(public_settings.get("speech_volume", 0.85))
            self.volume_slider.setValue(int(round(volume * 100)))
            self.volume_value_label.setText(f"{int(round(volume * 100))}%")

            mic_id = str(public_settings.get("microphone_device_id", ""))
            m_idx = self.mic_combo.findData(mic_id)
            if m_idx >= 0:
                self.mic_combo.setCurrentIndex(m_idx)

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
                f"{public_settings.get('app_name', 'ORBIT AI')} v{public_settings.get('version', '0.4.0')}"
            )
            self.data_dir_label.setText(str(Path(str(public_settings.get("data_dir", "")))))
        finally:
            self._loading = False

    def _on_theme_changed(self, index: int) -> None:
        if not self._loading:
            theme_key = self.theme_combo.itemData(index)
            if theme_key:
                self._emit_update({"theme": str(theme_key)})

    def _on_stt_provider_changed(self, index: int) -> None:
        if not self._loading:
            provider = self.stt_provider_combo.itemData(index)
            if provider:
                self._emit_update({"stt_provider": str(provider)})

    def _on_mic_changed(self, index: int) -> None:
        if not self._loading:
            device_id = self.mic_combo.itemData(index)
            self._emit_update({"microphone_device_id": str(device_id or "")})

    def _on_voice_changed(self, index: int) -> None:
        if not self._loading:
            voice_name = self.voice_combo.itemData(index)
            self._emit_update({"voice_name": str(voice_name or "")})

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
