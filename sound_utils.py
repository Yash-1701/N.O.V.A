import io
import math
import struct
import wave
import threading
import pygame

try:
    if not pygame.mixer.get_init():
        pygame.mixer.init()
except Exception:
    pass

def synthesize_wav_tone(frequencies, duration_per_freq=0.15, sample_rate=44100, volume=0.4):
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)

        for freq in frequencies:
            num_samples = int(sample_rate * duration_per_freq)
            samples = []
            for i in range(num_samples):
                fade_in = min(1.0, i / (sample_rate * 0.015))
                fade_out = min(1.0, (num_samples - i) / (sample_rate * 0.015))
                envelope = fade_in * fade_out

                value = int(volume * 32767.0 * envelope * math.sin(2.0 * math.pi * freq * i / sample_rate))
                samples.append(struct.pack('<h', value))
            wav_file.writeframes(b''.join(samples))

    buffer.seek(0)
    return buffer

def play_chime(chime_type="alert", block=False):
    presets = {
        "alert": ([660, 880, 1100], 0.12),
        "broadcast": ([660, 880, 1100], 0.14),
        "timer": ([950, 1400, 950, 1400], 0.12),
        "success": ([523, 659, 784], 0.10),
        "error": ([350, 260], 0.15),
        "ping": ([1200], 0.18)
    }

    freqs, dur = presets.get(chime_type, ([880, 1320], 0.15))

    def _play():
        try:
            if not pygame.mixer.get_init():
                pygame.mixer.init()
            buf = synthesize_wav_tone(freqs, duration_per_freq=dur)
            sound = pygame.mixer.Sound(buf)
            channel = sound.play()
            if block and channel:
                while channel.get_busy():
                    pygame.time.Clock().tick(20)
        except Exception as e:
            pass

    if block:
        _play()
    else:
        threading.Thread(target=_play, daemon=True).start()
