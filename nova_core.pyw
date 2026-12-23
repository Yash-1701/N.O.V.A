from __future__ import annotations

import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

LOG_PATH = os.path.join(BASE_DIR, "nova_startup.log")
if sys.stdout is None:
    sys.stdout = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
if sys.stderr is None:
    sys.stderr = open(LOG_PATH, "a", encoding="utf-8", buffering=1)

import argparse
import ctypes
import datetime
import threading
import time
import traceback

def _log_startup(message: str) -> None:
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {message}\n"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception:
        pass
    try:
        if sys.stderr is not None and getattr(sys.stderr, "name", "") != LOG_PATH:
            sys.stderr.write(line)
            sys.stderr.flush()
    except Exception:
        pass

def _show_error_popup(title: str, message: str) -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, str(message)[:1000], str(title), 0x10)
    except Exception:
        pass

try:
    from agent_router import AgentRouter, is_exit_command
    from audio_engine import AudioEngine
    from media_router import parse_media_request, should_auto_dispatch_media
    from nova_events import event_bus
    from nova_server import get_time_of_day_greeting, launch_hud, run_smoke_tests
    from timer_reminder_engine import reminder_engine
    from wake_listener import WakeListener
except Exception as _imp_exc:
    _tb = traceback.format_exc()
    _log_startup(f"FATAL IMPORT ERROR:\n{_tb}")
    _show_error_popup(
        "N.O.V.A. Startup Error",
        f"Failed to import required modules:\n{type(_imp_exc).__name__}: {_imp_exc}\n\nDetails written to:\n{LOG_PATH}",
    )
    sys.exit(1)

def run_cli_mode(enable_wake: bool = True) -> None:
    audio = AudioEngine()
    agent = AgentRouter(speak_fn=audio.speak, audio_engine=audio)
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

    greeting = get_time_of_day_greeting()
    print(f"Nova v2 CLI Online. {greeting}")
    audio.speak(greeting, save=False)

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
    _log_startup(f"Launching N.O.V.A. (exe={sys.executable}, cwd={os.getcwd()})")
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
    try:
        main()
    except SystemExit as _se:
        if _se.code not in (0, None):
            _log_startup(f"Exited with code: {_se.code}")
        raise
    except Exception as _exc:
        _tb = traceback.format_exc()
        _log_startup(f"FATAL STARTUP ERROR:\n{_tb}")
        _show_error_popup(
            "N.O.V.A. Startup Error",
            f"N.O.V.A. failed to start:\n{type(_exc).__name__}: {_exc}\n\nDetails written to:\n{LOG_PATH}",
        )
        sys.exit(1)
