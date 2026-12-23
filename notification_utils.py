import os
import sys
import subprocess
import threading
import ctypes
import base64

def _send_powershell_toast(title: str, message: str):
    safe_title = title.replace('"', '`"').replace("'", "''")
    safe_message = message.replace('"', '`"').replace("'", "''")

    ps_script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$textNodes = $template.GetElementsByTagName('text')
$textNodes.Item(0).AppendChild($template.CreateTextNode('{safe_title}')) | Out-Null
$textNodes.Item(1).AppendChild($template.CreateTextNode('{safe_message}')) | Out-Null
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('NOVA.Assistant')
$notifier.Show($toast)
"""
    encoded_cmd = base64.b64encode(ps_script.encode('utf-16le')).decode('utf-8')
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded_cmd],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    )

def _send_win10toast(title: str, message: str):
    from win10toast import ToastNotifier
    toaster = ToastNotifier()
    toaster.show_toast(title, message, duration=5, threaded=True)

def show_toast(title: str, message: str):
    def _worker():
        try:
            _send_powershell_toast(title, message)
        except Exception:
            try:
                _send_win10toast(title, message)
            except Exception:
                try:
                    ctypes.windll.user32.MessageBeep(0x00000040)
                except Exception:
                    pass
                print(f"[TOAST NOTIFICATION] {title}: {message}")

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
