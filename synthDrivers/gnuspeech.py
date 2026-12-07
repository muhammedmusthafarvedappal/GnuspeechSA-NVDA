import ctypes
import os
import queue
import threading
from ctypes import POINTER, c_char_p, c_double, c_int, c_short

import nvwave
from logHandler import log
from speech.commands import BreakCommand, IndexCommand, PitchCommand, RateCommand
from synthDriverHandler import (
    SynthDriver as _SynthDriver,
    VoiceInfo,
    synthDoneSpeaking,
    synthIndexReached,
)


dll_path = os.path.join(os.path.dirname(__file__), "gnuspeechsa.dll")
_gnuspeech = None

try:
    _gnuspeech = ctypes.cdll.LoadLibrary(dll_path)

    _gnuspeech.gnuspeech_initialize.argtypes = [c_char_p]
    _gnuspeech.gnuspeech_initialize.restype = c_int

    _gnuspeech.gnuspeech_synthesize.argtypes = [
        c_char_p,
        POINTER(POINTER(c_short)),
        POINTER(c_int),
        POINTER(c_int),
        POINTER(POINTER(c_int)),
        POINTER(c_int),
    ]
    _gnuspeech.gnuspeech_synthesize.restype = c_int

    _gnuspeech.gnuspeech_shutdown.argtypes = []
    _gnuspeech.gnuspeech_shutdown.restype = None

    _gnuspeech.gnuspeech_set_rate.argtypes = [c_double]
    _gnuspeech.gnuspeech_set_rate.restype = None

    _gnuspeech.gnuspeech_set_pitch.argtypes = [c_double]
    _gnuspeech.gnuspeech_set_pitch.restype = None

    _gnuspeech.gnuspeech_set_voice.argtypes = [c_char_p]
    _gnuspeech.gnuspeech_set_voice.restype = None
except Exception:
    log.error("Could not load gnuspeechsa.dll", exc_info=True)


class SynthDriver(_SynthDriver):
    """NVDA synth driver for the Gnuspeech articulatory synthesizer."""

    name = "gnuspeech"
    description = "Gnuspeech Articulatory Synthesizer"

    supportedSettings = (
        _SynthDriver.RateSetting(),
        _SynthDriver.PitchSetting(),
        _SynthDriver.VoiceSetting(),
    )

    # These commands are handled explicitly in speak().
    # VolumeCommand is intentionally not advertised because the native
    # Gnuspeech library does not expose a volume control.
    supportedCommands = frozenset({
        IndexCommand,
        PitchCommand,
        RateCommand,
        BreakCommand,
    })

    supportedNotifications = frozenset({
        synthIndexReached,
        synthDoneSpeaking,
    })

    @classmethod
    def check(cls):
        return _gnuspeech is not None

    def __init__(self):
        super().__init__()

        self.data_dir = os.path.join(os.path.dirname(__file__), "data", "en")
        if not os.path.isdir(self.data_dir):
            raise RuntimeError(f"Gnuspeech data directory not found: {self.data_dir}")

        if _gnuspeech is None:
            raise RuntimeError("Gnuspeech native library could not be loaded")

        result = _gnuspeech.gnuspeech_initialize(self.data_dir.encode("utf-8"))
        if result != 0:
            raise RuntimeError(f"Gnuspeech initialization failed (error {result})")

        self._outputBuffer = POINTER(c_short)()
        self._outputSampleCount = c_int(0)
        self._outputSampleRate = c_int(0)
        self._outputIndexBuffer = POINTER(c_int)()
        self._outputIndexCount = c_int(0)

        self.player = nvwave.WavePlayer(
            channels=1,
            samplesPerSec=44100,
            bitsPerSample=16,
        )

        self._queue = queue.Queue()
        self._generation = 0
        self._running = True
        self._workerThread = threading.Thread(
            target=self._worker,
            name="Gnuspeech",
            daemon=True,
        )
        self._workerThread.start()

        self._voices = {
            "male": VoiceInfo("male", "Male"),
            "female": VoiceInfo("female", "Female"),
            "baby": VoiceInfo("baby", "Baby"),
            "small_child": VoiceInfo("small_child", "Small child"),
            "large_child": VoiceInfo("large_child", "Large child"),
        }

        self._currentVoice = "male"
        self._rate = 50
        self._pitch = 50
        self._apply_rate(self._rate)
        self._apply_pitch(self._pitch)
        _gnuspeech.gnuspeech_set_voice(self._currentVoice.encode("utf-8"))

    def terminate(self):
        self._running = False
        self._generation += 1
        self._queue.put(None)

        if hasattr(self, "player"):
            self.player.stop()

        if hasattr(self, "_workerThread") and self._workerThread.is_alive():
            self._workerThread.join(timeout=2)

        if _gnuspeech is not None:
            try:
                _gnuspeech.gnuspeech_shutdown()
            except Exception:
                log.error("Error shutting down Gnuspeech", exc_info=True)

        if hasattr(self, "player"):
            try:
                self.player.close()
            except Exception:
                log.error("Error closing Gnuspeech audio player", exc_info=True)

    @staticmethod
    def _rate_to_gnuspeech(value):
        # Keep the NVDA 0..100 range while avoiding the extreme jump
        # in the original beta implementation.
        value = max(0, min(100, int(value)))
        if value <= 50:
            return 0.5 + (value / 50.0) * 0.5
        return 1.0 + ((value - 50) / 50.0) * 1.0

    @staticmethod
    def _pitch_to_gnuspeech(value):
        # Gnuspeech's control model uses a pitch offset in semitones.
        # 50 is the neutral NVDA position and maps to the original
        # Gnuspeech default of -4 semitones.
        value = max(0, min(100, int(value)))
        return -16.0 + (value / 100.0) * 24.0

    def _apply_rate(self, value):
        _gnuspeech.gnuspeech_set_rate(c_double(self._rate_to_gnuspeech(value)))

    def _apply_pitch(self, value):
        _gnuspeech.gnuspeech_set_pitch(c_double(self._pitch_to_gnuspeech(value)))

    @property
    def rate(self):
        return self._rate

    @rate.setter
    def rate(self, value):
        self._rate = max(0, min(100, int(value)))
        self._apply_rate(self._rate)

    @property
    def pitch(self):
        return self._pitch

    @pitch.setter
    def pitch(self, value):
        self._pitch = max(0, min(100, int(value)))
        self._apply_pitch(self._pitch)

    @property
    def voice(self):
        return self._currentVoice

    @voice.setter
    def voice(self, voiceID):
        if voiceID not in self._voices:
            raise ValueError(f"Unknown Gnuspeech voice: {voiceID}")
        self._currentVoice = voiceID
        _gnuspeech.gnuspeech_set_voice(voiceID.encode("utf-8"))

    @property
    def availableVoices(self):
        return self._voices

    def speak(self, speechSequence):
        self._queue.put((self._generation, list(speechSequence)))

    def cancel(self):
        self._generation += 1
        with self._queue.mutex:
            self._queue.queue.clear()
        try:
            self.player.stop()
        except Exception:
            log.error("Error stopping Gnuspeech audio", exc_info=True)

    def _worker(self):
        while self._running:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            try:
                if item is None:
                    return

                generation, speechSequence = item
                if generation == self._generation:
                    self._synthesize_and_play(speechSequence, generation)
            except Exception:
                log.error("Error speaking with Gnuspeech", exc_info=True)
            finally:
                self._queue.task_done()

    def _synthesize_text(self, text, generation):
        if generation != self._generation or not text:
            return

        result = _gnuspeech.gnuspeech_synthesize(
            text.encode("utf-8"),
            ctypes.byref(self._outputBuffer),
            ctypes.byref(self._outputSampleCount),
            ctypes.byref(self._outputSampleRate),
            ctypes.byref(self._outputIndexBuffer),
            ctypes.byref(self._outputIndexCount),
        )
        if result != 0:
            log.error("Gnuspeech synthesis failed with error %s", result)
            return

        count = max(0, self._outputSampleCount.value)
        if not count or generation != self._generation:
            return

        audio_bytes = ctypes.string_at(self._outputBuffer, count * 2)

        # Gnuspeech normally returns 44100 Hz according to its bundled
        # configuration. The WavePlayer is kept at that rate for compatibility.
        index_count = max(0, self._outputIndexCount.value)
        if index_count:
            index_values = self._outputIndexBuffer[: index_count * 2]
            last_sample = 0

            for pos in range(0, index_count * 2, 2):
                if generation != self._generation:
                    return

                sample_offset = max(0, min(count, int(index_values[pos])))
                index_id = int(index_values[pos + 1])

                if sample_offset > last_sample:
                    self.player.feed(
                        audio_bytes[last_sample * 2 : sample_offset * 2]
                    )
                    last_sample = sample_offset

                synthIndexReached.notify(synth=self, index=index_id)

            if last_sample < count and generation == self._generation:
                self.player.feed(audio_bytes[last_sample * 2 :])
        else:
            self.player.feed(audio_bytes)

    def _synthesize_and_play(self, speechSequence, generation):
        # Keep text exactly as NVDA supplied it. The beta driver appended
        # an extra space after every string, which could alter punctuation
        # and word boundaries.
        text_parts = []
        current_rate = self._rate
        current_pitch = self._pitch

        def flush_text():
            if not text_parts:
                return
            text = "".join(text_parts)
            text_parts.clear()
            self._apply_rate(current_rate)
            self._apply_pitch(current_pitch)
            self._synthesize_text(text, generation)

        for item in speechSequence:
            if generation != self._generation:
                return

            if isinstance(item, str):
                text_parts.append(item)

            elif isinstance(item, IndexCommand):
                flush_text()
                if generation == self._generation:
                    synthIndexReached.notify(synth=self, index=item.index)

            elif isinstance(item, PitchCommand):
                flush_text()
                current_pitch = max(
                    0, min(100, int(round(self._pitch * item.multiplier)))
                )

            elif isinstance(item, RateCommand):
                flush_text()
                current_rate = max(
                    0, min(100, int(round(self._rate * item.multiplier)))
                )

            elif isinstance(item, BreakCommand):
                flush_text()
                if generation != self._generation:
                    return
                # Insert silence without making assumptions about the
                # native synthesizer's text parser.
                milliseconds = max(0, int(item.time))
                sample_count = int(44100 * milliseconds / 1000)
                if sample_count:
                    self.player.feed(b"\x00\x00" * sample_count)

        flush_text()

        if generation == self._generation:
            try:
                self.player.idle()
            except AttributeError:
                pass
            synthDoneSpeaking.notify(synth=self)

    def pause(self, switch):
        self.player.pause(bool(switch))
