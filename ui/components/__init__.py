"""Reusable UI widgets for ORBIT AI."""

from ui.components.about_page import AboutPageWidget
from ui.components.ai_core import AICoreWidget
from ui.components.command_input import CommandInputWidget
from ui.components.conversation_panel import ConversationPanelWidget
from ui.components.execution_overlay import ExecutionOverlayBar, FloatingAgentHUD
from ui.components.memory_dialog import MemoryManagerDialog
from ui.components.onboarding_wizard import OnboardingWizardDialog
from ui.components.quick_actions import QuickActionsWidget
from ui.components.settings_page import SettingsPageWidget
from ui.components.sidebar import SidebarWidget
from ui.components.splash_screen import OrbitSplashScreen
from ui.components.status_panel import StatusPanelWidget
from ui.components.update_dialog import UpdateAvailableDialog
from ui.components.voice_visualizer import VoiceVisualizerWidget

__all__ = [
    "AboutPageWidget",
    "AICoreWidget",
    "CommandInputWidget",
    "ConversationPanelWidget",
    "ExecutionOverlayBar",
    "FloatingAgentHUD",
    "MemoryManagerDialog",
    "OnboardingWizardDialog",
    "OrbitSplashScreen",
    "QuickActionsWidget",
    "SettingsPageWidget",
    "SidebarWidget",
    "StatusPanelWidget",
    "UpdateAvailableDialog",
    "VoiceVisualizerWidget",
]
