from __future__ import annotations

import datetime
import os
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

from nova_events import event_bus

try:
    import cv2
except Exception:
    cv2 = None

try:
    import mss
except Exception:
    mss = None

try:
    import pyaudiowpatch
except Exception:
    pyaudiowpatch = None

def _user_media_dir(folder: str) -> Path:
    base = Path(os.environ.get("USERPROFILE", str(Path.home())))
    target = base / folder / "NOVA"
    target.mkdir(parents=True, exist_ok=True)
    return target

PHOTOS_DIR = _user_media_dir("Pictures")
VIDEOS_DIR = _user_media_dir("Videos")
MUSIC_DIR = _user_media_dir("Music")

def _timestamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

class CaptureController:

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._audio_engine: Any = None
        self._wake_listener: Any = None

        self._video_stop = threading.Event()
        self._video_thread: Optional[threading.Thread] = None
        self._video_path: Optional[Path] = None

        self._voice_stop = threading.Event()
        self._voice_thread: Optional[threading.Thread] = None
        self._voice_path: Optional[Path] = None
        self._voice_paused_wake: bool = False

        self._screen_stop = threading.Event()
        self._screen_thread: Optional[threading.Thread] = None
        self._screen_path: Optional[Path] = None

    def bind_audio_context(self, audio_engine: Any = None, wake_listener: Any = None) -> None:
        self._audio_engine = audio_engine
        self._wake_listener = wake_listener

    def get_status(self) -> Dict[str, Any]:
        return {
            "cv2_installed": cv2 is not None,
            "mss_installed": mss is not None,
            "pyaudio_installed": pyaudiowpatch is not None,
            "video_recording": bool(self._video_thread and self._video_thread.is_alive()),
            "voice_recording": bool(self._voice_thread and self._voice_thread.is_alive()),
            "screen_recording": bool(self._screen_thread and self._screen_thread.is_alive()),
            "photos_dir": str(PHOTOS_DIR),
            "videos_dir": str(VIDEOS_DIR),
            "music_dir": str(MUSIC_DIR),
        }

    def _open_camera(self) -> Any:
        if cv2 is None:
            return None
        cap = None
        if sys.platform == "win32":
            cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
            if not cap or not cap.isOpened():
                if cap:
                    cap.release()
                cap = cv2.VideoCapture(0)
        else:
            cap = cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            return None
        return cap

    def _open_file_preview(self, path: Path) -> None:
        if sys.platform == "win32":
            try:
                os.startfile(str(path))
            except Exception as exc:
                event_bus.log("INFO", "capture_controller", f"Preview open skipped: {exc}")

    def capture_photo(self, open_preview: bool = True) -> Dict[str, Any]:
        if cv2 is None:
            return self._fallback_windows_camera("opencv-python is not installed")
        cap = None
        try:
            cap = self._open_camera()
            if cap is None:
                return self._fallback_windows_camera("webcam could not be opened")
            frame = None
            for _ in range(5):
                ret, frm = cap.read()
                if ret and frm is not None:
                    frame = frm
                time.sleep(0.05)
            if frame is None:
                return self._fallback_windows_camera("webcam returned no frame")
            out_path = PHOTOS_DIR / f"Nova_Photo_{_timestamp()}.jpg"
            ok = cv2.imwrite(str(out_path), frame)
            if not ok or not out_path.exists():
                return self._fallback_windows_camera("failed to save photo file")
            if open_preview:
                self._open_file_preview(out_path)
            event_bus.log("INFO", "capture_controller", f"Photo saved: {out_path}")
            return {"ok": True, "kind": "photo", "path": str(out_path), "message": f"Photo captured and saved to {out_path}."}
        except Exception as exc:
            event_bus.log("WARNING", "capture_controller", "Photo capture failed", exc)
            return self._fallback_windows_camera(str(exc))
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass

    def _fallback_windows_camera(self, reason: str) -> Dict[str, Any]:
        if sys.platform == "win32":
            try:
                subprocess.Popen(["cmd", "/c", "start", "microsoft.windows.camera:"], creationflags=subprocess.CREATE_NO_WINDOW)
                return {
                    "ok": False,
                    "fallback": "windows_camera",
                    "error": reason,
                    "message": f"Couldn't capture directly ({reason}), so I opened the Windows Camera app for you, Boss.",
                }
            except Exception:
                pass
        return {"ok": False, "error": reason, "message": f"Could not capture photo: {reason}"}

    def start_video_recording(self, duration_s: Optional[float] = None) -> Dict[str, Any]:
        if cv2 is None:
            return {"ok": False, "error": "opencv-python is not installed.", "message": "opencv-python is required for video recording."}
        with self._lock:
            if self._video_thread and self._video_thread.is_alive():
                return {"ok": False, "already_running": True, "path": str(self._video_path), "message": "Webcam video recording is already running, Boss."}
            out_path = VIDEOS_DIR / f"Nova_Video_{_timestamp()}.mp4"
            self._video_path = out_path
            self._video_stop.clear()
            self._video_thread = threading.Thread(
                target=self._video_worker,
                args=(out_path, duration_s),
                daemon=True,
                name="NOVA_VideoRecorder",
            )
            self._video_thread.start()
        dur_txt = f" for {int(duration_s)} seconds" if duration_s else ""
        return {"ok": True, "kind": "video", "path": str(out_path), "message": f"Webcam video recording started{dur_txt}, Boss. Say 'stop recording' when done."}

    def _video_worker(self, out_path: Path, duration_s: Optional[float]) -> None:
        cap = self._open_camera()
        if cap is None:
            event_bus.log("ERROR", "capture_controller", "Webcam failed to open for video recording.")
            return
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 480)
        fps = 20.0
        writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
        deadline = (time.monotonic() + float(duration_s)) if duration_s else None
        try:
            while not self._video_stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                ret, frame = cap.read()
                if ret and frame is not None:
                    writer.write(frame)
                else:
                    time.sleep(0.03)
                time.sleep(0.01)
        except Exception as exc:
            event_bus.log("ERROR", "capture_controller", "Video recording loop error", exc)
        finally:
            try:
                writer.release()
            except Exception:
                pass
            try:
                cap.release()
            except Exception:
                pass
            event_bus.log("INFO", "capture_controller", f"Video recording saved: {out_path}")

    def stop_video_recording(self, open_preview: bool = False) -> Dict[str, Any]:
        with self._lock:
            t = self._video_thread
            path = self._video_path
            if not t or not t.is_alive():
                return {"ok": False, "not_running": True, "message": "No webcam video recording is active."}
            self._video_stop.set()
        t.join(timeout=4.0)
        with self._lock:
            self._video_thread = None
        if path and path.exists():
            if open_preview:
                self._open_file_preview(path)
            return {"ok": True, "kind": "video", "path": str(path), "message": f"Video recording saved to {path}."}
        return {"ok": False, "message": "Video recording stopped, but no output file was created."}

    def start_screen_recording(self, duration_s: Optional[float] = None, fps: float = 12.0) -> Dict[str, Any]:
        if cv2 is None or mss is None:
            missing = []
            if cv2 is None:
                missing.append("opencv-python")
            if mss is None:
                missing.append("mss")
            msg = f"Missing packages for screen recording: {', '.join(missing)}."
            return {"ok": False, "error": msg, "message": msg}
        with self._lock:
            if self._screen_thread and self._screen_thread.is_alive():
                return {"ok": False, "already_running": True, "path": str(self._screen_path), "message": "Screen recording is already running, Boss."}
            out_path = VIDEOS_DIR / f"Nova_Screen_{_timestamp()}.mp4"
            self._screen_path = out_path
            self._screen_stop.clear()
            self._screen_thread = threading.Thread(
                target=self._screen_worker,
                args=(out_path, duration_s, fps),
                daemon=True,
                name="NOVA_ScreenRecorder",
            )
            self._screen_thread.start()
        dur_txt = f" for {int(duration_s)} seconds" if duration_s else ""
        return {"ok": True, "kind": "screen", "path": str(out_path), "message": f"Screen recording started{dur_txt}, Boss. Say 'stop screen recording' when done."}

    def _screen_worker(self, out_path: Path, duration_s: Optional[float], fps: float) -> None:
        writer = None
        deadline = (time.monotonic() + float(duration_s)) if duration_s else None
        frame_interval = 1.0 / max(1.0, float(fps))
        try:
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                width = int(monitor["width"])
                height = int(monitor["height"])
                writer = cv2.VideoWriter(str(out_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
                while not self._screen_stop.is_set():
                    t0 = time.monotonic()
                    if deadline is not None and t0 >= deadline:
                        break
                    shot = sct.grab(monitor)
                    frame = np.array(shot)[:, :, :3]
                    writer.write(frame)
                    elapsed = time.monotonic() - t0
                    if elapsed < frame_interval:
                        time.sleep(frame_interval - elapsed)
        except Exception as exc:
            event_bus.log("ERROR", "capture_controller", "Screen recording loop error", exc)
        finally:
            if writer is not None:
                try:
                    writer.release()
                except Exception:
                    pass
            event_bus.log("INFO", "capture_controller", f"Screen recording saved: {out_path}")

    def stop_screen_recording(self, open_preview: bool = False) -> Dict[str, Any]:
        with self._lock:
            t = self._screen_thread
            path = self._screen_path
            if not t or not t.is_alive():
                return {"ok": False, "not_running": True, "message": "No screen recording is active."}
            self._screen_stop.set()
        t.join(timeout=4.0)
        with self._lock:
            self._screen_thread = None
        if path and path.exists():
            if open_preview:
                self._open_file_preview(path)
            return {"ok": True, "kind": "screen", "path": str(path), "message": f"Screen recording saved to {path}."}
        return {"ok": False, "message": "Screen recording stopped, but no output file was created."}

    def start_voice_recording(self, duration_s: Optional[float] = None) -> Dict[str, Any]:
        if pyaudiowpatch is None:
            return {"ok": False, "error": "PyAudioWPatch is not installed.", "message": "PyAudioWPatch is required for voice recording."}
        with self._lock:
            if self._voice_thread and self._voice_thread.is_alive():
                return {"ok": False, "already_running": True, "path": str(self._voice_path), "message": "Voice recording is already running, Boss."}
            out_path = MUSIC_DIR / f"Nova_Voice_{_timestamp()}.wav"
            self._voice_path = out_path
            self._voice_stop.clear()
            self._voice_paused_wake = False
            if self._wake_listener is not None and getattr(self._wake_listener, "wake_enabled", False):
                self._voice_paused_wake = True
                try:
                    self._wake_listener.set_wake_enabled(False)
                except Exception:
                    pass
            self._voice_thread = threading.Thread(
                target=self._voice_worker,
                args=(out_path, duration_s),
                daemon=True,
                name="NOVA_VoiceRecorder",
            )
            self._voice_thread.start()
        dur_txt = f" for {int(duration_s)} seconds" if duration_s else ""
        return {"ok": True, "kind": "voice", "path": str(out_path), "message": f"Voice recording started{dur_txt}, Boss. Click Stop or type 'stop recording' when done."}

    def _voice_worker(self, out_path: Path, duration_s: Optional[float]) -> None:
        pa = None
        stream = None
        frames: List[bytes] = []
        sample_rate = 16000
        channels = 1
        chunk = 1024
        deadline = (time.monotonic() + float(duration_s)) if duration_s else None
        pa_lock = getattr(self._audio_engine, "_pa_lock", None)
        mic_lock = getattr(self._audio_engine, "mic_lock", None)
        acquired_mic = False
        try:
            if mic_lock is not None:
                acquired_mic = mic_lock.acquire(timeout=2.0)
            if pa_lock is not None:
                pa_lock.acquire()
            try:
                pa = pyaudiowpatch.PyAudio()
                def_info = pa.get_default_input_device_info()
                dev_idx = int(def_info["index"])
                sample_rate = int(def_info.get("defaultSampleRate", 16000))
                channels = max(1, min(2, int(def_info.get("maxInputChannels", 1))))
                stream = pa.open(
                    format=pyaudiowpatch.paInt16,
                    channels=channels,
                    rate=sample_rate,
                    input=True,
                    input_device_index=dev_idx,
                    frames_per_buffer=chunk,
                )
            finally:
                if pa_lock is not None:
                    pa_lock.release()

            while not self._voice_stop.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    break
                data = stream.read(chunk, exception_on_overflow=False)
                frames.append(data)
        except Exception as exc:
            event_bus.log("ERROR", "capture_controller", "Voice recording error", exc)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            if pa is not None:
                if pa_lock is not None:
                    with pa_lock:
                        try:
                            pa.terminate()
                        except Exception:
                            pass
                else:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
            if acquired_mic and mic_lock is not None:
                try:
                    mic_lock.release()
                except Exception:
                    pass
            if frames:
                try:
                    with wave.open(str(out_path), "wb") as wf:
                        wf.setnchannels(channels)
                        wf.setsampwidth(2)
                        wf.setframerate(sample_rate)
                        wf.writeframes(b"".join(frames))
                    event_bus.log("INFO", "capture_controller", f"Voice recording saved: {out_path}")
                except Exception as exc:
                    event_bus.log("ERROR", "capture_controller", "Failed writing WAV file", exc)
            if self._voice_paused_wake and self._wake_listener is not None:
                self._voice_paused_wake = False
                try:
                    self._wake_listener.set_wake_enabled(True)
                except Exception:
                    pass

    def stop_voice_recording(self, open_preview: bool = False) -> Dict[str, Any]:
        with self._lock:
            t = self._voice_thread
            path = self._voice_path
            if not t or not t.is_alive():
                return {"ok": False, "not_running": True, "message": "No voice recording is active."}
            self._voice_stop.set()
        t.join(timeout=4.0)
        with self._lock:
            self._voice_thread = None
        if path and path.exists():
            if open_preview:
                self._open_file_preview(path)
            return {"ok": True, "kind": "voice", "path": str(path), "message": f"Voice recording saved to {path}."}
        return {"ok": False, "message": "Voice recording stopped, but no audio file was created."}

    def stop_recording(self, kind: str = "all", open_preview: bool = False) -> Dict[str, Any]:
        k = kind.lower().strip()
        stopped: List[Dict[str, Any]] = []
        if k in ("all", "video") and self._video_thread and self._video_thread.is_alive():
            stopped.append(self.stop_video_recording(open_preview=open_preview))
        if k in ("all", "screen") and self._screen_thread and self._screen_thread.is_alive():
            stopped.append(self.stop_screen_recording(open_preview=open_preview))
        if k in ("all", "voice") and self._voice_thread and self._voice_thread.is_alive():
            stopped.append(self.stop_voice_recording(open_preview=open_preview))
        if not stopped:
            return {"ok": False, "not_running": True, "message": "No active recording to stop, Boss."}
        msgs = [s.get("message", "") for s in stopped if s.get("message")]
        paths = [s.get("path") for s in stopped if s.get("path")]
        return {"ok": any(s.get("ok") for s in stopped), "paths": paths, "results": stopped, "message": " ".join(msgs)}

    def shutdown(self) -> None:
        self._video_stop.set()
        self._screen_stop.set()
        self._voice_stop.set()
        for t in (self._video_thread, self._screen_thread, self._voice_thread):
            if t and t.is_alive():
                t.join(timeout=3.0)

capture_controller = CaptureController()
