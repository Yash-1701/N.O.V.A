"""N.O.V.A. v2 Entrypoint — launches ARKA Desktop HUD by default, or CLI mode with --cli."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)

from agent_router import AgentRouter, is_exit_command
from audio_engine import AudioEngine
from media_router import parse_media_request, should_auto_dispatch_media
from nova_events import event_bus
from nova_server import launch_hud, run_smoke_tests
from timer_reminder_engine import reminder_engine
from wake_listener import WakeListener


def run_cli_mode(enable_wake: bool = True) -> None:
    """Headless console voice/chat mode backed by the isolated v2 engines."""
    audio = AudioEngine()
    agent = AgentRouter(speak_fn=audio.speak)
    stop_event = threading.Event()

    def _shutdown() -> None:
        if stop_event.is_set():
            return
        stop_event.set()
        print("\n[*] Initiating graceful CLI shutdown...")
        try:
            audio.speak("Shutting down cleanly. Goodbye, Boss.", save=False, block=True, interrupt=True)
        except Exception:
            pass

    def _handle_voice(text: str, source: str) -> None:
        wake.touch_session(reason=source)
        print(f"\n[BOSS ({source})]: {text}")
        if is_exit_command(text):
            _shutdown()
            return
        parsed_media = parse_media_request(text)
        if should_auto_dispatch_media(parsed_media):
            fast = agent.try_fast_media_dispatch(text, source=source, speak_reply=True)
            if fast:
                print(f"[NOVA]: {fast.get('reply', '')}\n")
                return
        res = agent.process_message(text, source=source, speak_reply=True)
        if res.get("exit"):
            _shutdown()
            return
        print(f"[NOVA]: {res.get('reply', '')}\n")

    wake = WakeListener(audio_engine=audio, on_command=_handle_voice, on_shutdown=_shutdown)
    reminder_engine.set_speech_callback(lambda msg: audio.speak(msg, save=False))
    reminder_engine.start()
    wake.start(enable_wake=enable_wake)

    print("Nova v2 CLI Online. Say 'Nova' (or any greeting + 'Nova') or type below ('exit' to quit).")
    audio.speak("Systems online. Standing by, Boss.", save=False)

    try:
        while not stop_event.is_set():
            try:
                user_text = input("You> ").strip()
            except EOFError:
                time.sleep(0.3)
                continue
            if not user_text:
                continue
            if is_exit_command(user_text):
                _shutdown()
                break
            wake.touch_session(reason="cli")
            res = agent.process_message(user_text, source="cli", speak_reply=True)
            if res.get("exit"):
                _shutdown()
                break
            print(f"NOVA> {res.get('reply', '')}\n")
    except KeyboardInterrupt:
        _shutdown()
    finally:
        wake.stop()
        reminder_engine.stop()
        audio.shutdown()
        event_bus.log("INFO", "nova_core", "CLI exited cleanly.")


def main() -> None:
    parser = argparse.ArgumentParser(description="N.O.V.A. v2 Desktop AI")
    parser.add_argument("--cli", action="store_true", help="Run headless CLI voice/chat mode instead of HUD")
    parser.add_argument("--browser", action="store_true", help="Open HUD in default browser instead of pywebview")
    parser.add_argument("--no-wake", action="store_true", help="Start with continuous wake-word mode paused")
    parser.add_argument("--wake", action="store_true", help="Enable continuous wake-word mode on startup (default)")
    parser.add_argument("--port", type=int, default=0, help="HUD server port (0 = auto)")
    parser.add_argument("--test-tts", action="store_true", help="Run TTS smoke test")
    parser.add_argument("--test-mic", action="store_true", help="Run microphone smoke test")
    parser.add_argument("--test-brain", action="store_true", help="Run Gemini brain smoke test")
    args = parser.parse_args()

    if args.test_tts or args.test_mic or args.test_brain:
        sys.exit(run_smoke_tests(args.test_tts, args.test_mic, args.test_brain))

    if args.cli:
        run_cli_mode(enable_wake=(not args.no_wake))
    else:
        launch_hud(port=args.port, browser_only=args.browser, enable_wake=(not args.no_wake))


if __name__ == "__main__":
    main()
