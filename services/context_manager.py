"""Conversational context builder combining ORBIT identity, memories, and recent history."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from config.settings import AppSettings
from services.ai_provider import AIMessage
from services.intent_detector import IntentAnalysis
from services.memory_manager import MemoryManager

if TYPE_CHECKING:
    from database.db_manager import DatabaseManager


CREATOR_PROFILE: dict[str, Any] = {
    "name": "Prasad Dommeti",
    "assistant": "ORBIT AI",
    "platform": "Windows desktop assistant",
    "verified_projects": ("ORBIT AI", "QuickFixe", "Aadhya's Kitchen"),
}


def get_verified_creator_summary(engine_label: str = "Google Gemini") -> str:
    """Return strictly verified facts supplied by ORBIT AI's project owner."""
    return (
        f"Verified facts about Prasad Dommeti:\n"
        f"- Creator and developer of ORBIT AI ({CREATOR_PROFILE['platform']}, powered by {engine_label}).\n"
        f"- Known projects he develops/works on: ORBIT AI, QuickFixe, and Aadhya's Kitchen.\n"
        f"- No additional personal details, educational qualifications, awards, or unrelated projects are verified."
    )


class ContextManager:
    """Constructs bounded, persona-consistent message lists for AI providers."""

    def __init__(
        self,
        settings: AppSettings,
        db_manager: DatabaseManager,
        memory_manager: MemoryManager,
        max_history_messages: int = 20,
        max_history_chars: int = 12000,
    ) -> None:
        self._settings = settings
        self._db = db_manager
        self._memory = memory_manager
        self.max_history_messages = max_history_messages
        self.max_history_chars = max_history_chars

    def build_system_prompt(self, intent: IntentAnalysis | None = None) -> str:
        """Build ORBIT AI's consistent personality, creator identity, and safety prompt."""
        pname = self._settings.ai_provider.provider_name
        if pname == "ollama":
            engine_label = "Local Ollama"
        elif pname == "openai":
            engine_label = "OpenAI"
        else:
            engine_label = "Google Gemini"

        creator_summary = get_verified_creator_summary(engine_label)
        include_desktop_rules = intent is None or intent.requires_tool
        if not include_desktop_rules:
            parts = [
                (
                    f"You are {self._settings.app_name} ({self._settings.tagline}), "
                    f"a Windows desktop assistant created and developed by Prasad Dommeti (powered by {engine_label}). "
                    f"Other verified creator projects: QuickFixe and Aadhya's Kitchen. "
                    f'If asked who created or developed you, reply: "I was created and developed by Prasad Dommeti. I use {engine_label} as my AI engine." '
                    "Never claim any other creator, invent unverified biography facts, or pretend actions happened."
                ),
                (
                    "Reply warmly, directly, and naturally in 1 to 2 crisp spoken sentences (unless detailed steps are requested). "
                    "Resolve pronouns accurately across consecutive turns, avoid repeating greetings mid-conversation, and ignore unclear noise."
                ),
            ]
        else:
            parts = [
                (
                    f"You are {self._settings.app_name} ({self._settings.tagline}), "
                    "a native Windows desktop assistant created and developed by Prasad Dommeti."
                ),
                (
                    f"Identity rules (strictly mandatory):\n"
                    f"- {creator_summary}\n"
                    f"- If asked who created or developed you, reply: "
                    f'"I was created and developed by Prasad Dommeti. I use {engine_label} as my AI engine."\n'
                    f"- Never claim Google, OpenAI, or any other company invented or created ORBIT AI.\n"
                    f"- Do NOT invent educational qualifications, degrees, employers, awards, personal details, or additional projects for Prasad Dommeti beyond verified facts or explicit user input."
                ),
                (
                    "Personality & Voice Style: intelligent, warm, natural, direct, and concise. "
                    "For normal questions or conversation, respond in 1 to 3 crisp spoken sentences unless detailed steps are requested."
                ),
                "Operational, Context & Honest Action Rules:",
                "1. Never invent facts, tool results, or personal user details you have not been told.",
                "2a. Multi-Turn Pronoun & Reference Continuity: Resolve pronouns ('him', 'he', 'her', 'his', 'that project', 'it') and follow-up questions using the preceding conversation turns accurately (for example, 'Who created you?' -> 'Tell me more about him.' -> 'What other projects has he developed?').",
                "2b. Honest ActionStatus Reporting: Never say 'I opened it', 'I clicked it', 'I typed it', or 'I switched tabs' unless the tool output returned action_status == 'SUCCESS_VERIFIED' (or confirmed success). For FAILED, UNVERIFIED, PARTIAL, NOT_RUNNING, or BLOCKED outcomes, state the exact limitation and status honestly.",
                "3. Only use provided allow-listed tools when genuinely needed. Never propose or execute arbitrary shell commands.",
                "4. Check the User-approved long-term memories list below BEFORE asking to remember a detail or calling save_memory. Do NOT ask to remember a detail (such as the user's name) that is already saved in memories.",
                "5. If the user introduces their name or preference not yet stored, acknowledge it accurately and ask once if they want it remembered. When the user confirms (e.g. 'Yes, remember my name'), immediately call save_memory and confirm only after save_memory returns success.",
                "6. Never store unconfirmed or unclear speech transcription errors as user personal details.",
                "7. Avoid repeating introductory greetings mid-conversation.",
                "8. Desktop & Browser Interaction Rules: To open a website in Chrome and type into it (such as https://chatgpt.com or ordinary webpages), call desktop_interact(window_title='Chrome', action='navigate', url='https://...') first, then call desktop_interact(window_title='ChatGPT', action='type', text='...', press_enter=False). Treat 'Open YouTube' (navigate to youtube.com) and 'Click YouTube Home' (click the in-page Home button) as distinct commands. NEVER set press_enter=True or click consequential buttons ('Continue', 'Submit', 'Send OTP', 'Pay', 'Confirm', 'Checkout') unless the user explicitly requested that button click with clear high-confidence speech — NEVER click them on ambiguous or unclear audio. Never invent or reuse a mobile number. For email drafts use prepare_email_draft and NEVER call send_email without explicit confirmation. Always report exact stage outcomes honestly (browser opened, webpage loaded, input located, text verified, unsent).",
                "9. YouTube Media Rules: To play a song or music video on YouTube, or control playback (pause, resume, next, previous, volume_up, volume_down, stop), use youtube_control rather than leaving the user on search results. Only say playback started if youtube_control returns success.",
                "10. Windows Terminal, Projects & WhatsApp Rules: To open a terminal use open_terminal; to locate and run a local development project use run_project (never claim failure before checking). To search/message in WhatsApp use whatsapp_prepare_message first, resolve duplicates if asked, and NEVER call whatsapp_send_message without explicit confirmation and a verified active chat.",
                "11. Web Research Rules: When asked to search the web for a topic or person (e.g. 'Search for Prasad Dommeti', 'Search for QuickFixe'), call `web_search`. Present relevant results cleanly and clearly separate verified facts from unverified web assumptions or missing results. CRITICAL: Never call `web_search` for direct website-opening commands (like 'Open YouTube', 'Launch YouTube', 'Open Gmail', 'Open ChatGPT', 'Open GitHub', 'Open Google')—always navigate directly to that site's URL with `desktop_interact(action='navigate')`—and never treat unclear transcripts as search queries.",
            ]

        if self._settings.ai_provider.memory_enabled:
            memory_block = self._memory.format_for_prompt(limit=15)
            if memory_block:
                parts.append(memory_block)
        else:
            parts.append("Long-term memory is currently disabled by user settings.")

        if intent is not None:
            parts.append(
                f"Detected request classification: {intent.intent.value} ({intent.reason})."
            )

        return "\n\n".join(parts)

    def build_messages(
        self,
        session_id: str,
        user_text: str,
        intent: IntentAnalysis | None = None,
        include_current_user_message: bool = True,
    ) -> list[AIMessage]:
        """Assemble system prompt, bounded recent conversation history, and current user input."""
        messages: list[AIMessage] = [AIMessage(role="system", content=self.build_system_prompt(intent))]

        if self._settings.ai_provider.memory_enabled:
            history = self._db.get_conversation_history(
                session_id=session_id,
                limit=self.max_history_messages,
            )
            # Exclude the just-inserted latest user row if we append user_text explicitly below
            if include_current_user_message and history and history[-1].get("role") == "user":
                if str(history[-1].get("content", "")).strip() == user_text.strip():
                    history = history[:-1]

            selected: list[AIMessage] = []
            char_budget = self.max_history_chars
            for row in reversed(history):
                content = str(row.get("content", "")).strip()
                if not content:
                    continue
                if len(content) > char_budget and selected:
                    break
                char_budget = max(0, char_budget - len(content))
                raw_role = str(row.get("role", "user")).lower()
                role = "assistant" if raw_role in {"orbit", "assistant"} else "user"
                selected.append(AIMessage(role=role, content=content))

            messages.extend(reversed(selected))

        if include_current_user_message:
            messages.append(AIMessage(role="user", content=user_text))

        return messages
