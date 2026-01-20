import os
import ctypes
import re
import threading
import queue
import time
import math

from ctypes import POINTER, c_short, c_int, c_char_p, c_double

import nvwave
from logHandler import log
from synthDriverHandler import SynthDriver as BaseSynthDriver, VoiceInfo, synthDoneSpeaking, synthIndexReached


# --- NVDA command imports (IndexCommand moves around between NVDA versions) ---
IndexCommand = None
try:
    from speech.commands import IndexCommand  # NVDA 2021+
except Exception:
    try:
        from speech import IndexCommand  # older NVDA
    except Exception:
        try:
            import speech.commands as _speechCommands  # type: ignore
            IndexCommand = getattr(_speechCommands, "IndexCommand", None)
        except Exception:
            try:
                import speech  # type: ignore
                IndexCommand = getattr(speech, "IndexCommand", None)
            except Exception:
                IndexCommand = None


# --- DLL loading ---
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

    _gnuspeech.gnuspeech_set_voice.argtypes = [c_char_p]
    _gnuspeech.gnuspeech_set_voice.restype = c_int

    _gnuspeech.gnuspeech_set_rate.argtypes = [c_double]
    _gnuspeech.gnuspeech_set_rate.restype = c_int

    _gnuspeech.gnuspeech_set_pitch.argtypes = [c_double]
    _gnuspeech.gnuspeech_set_pitch.restype = c_int

    _gnuspeech.gnuspeech_set_volume.argtypes = [c_double]
    _gnuspeech.gnuspeech_set_volume.restype = c_int
except Exception as e:
    log.error(f"gnuspeech: could not load gnuspeechsa.dll: {e}")
    _gnuspeech = None


class SynthDriver(BaseSynthDriver):
    name = "gnuspeech"
    description = "Gnuspeech"

    supportedSettings = (
        BaseSynthDriver.VoiceSetting(),
        BaseSynthDriver.RateSetting(),
        BaseSynthDriver.PitchSetting(),
        BaseSynthDriver.VolumeSetting(),
    )
    supportedCommands = {c for c in (IndexCommand,) if c}
    supportedNotifications = {synthIndexReached, synthDoneSpeaking}

    @classmethod
    def check(cls):
        return _gnuspeech is not None

    def __init__(self):
        super().__init__()

        # nvwave (and the underlying Windows audio backends it wraps) are not
        # guaranteed to be thread-safe if you call methods like feed/stop/idle
        # concurrently from multiple threads.
        #
        # NVDA can call cancel()/pause() from its main thread while our worker
        # thread is feeding audio. Without a lock, this can cause intermittent
        # access violations inside the audio backend.
        self._audioLock = threading.RLock()

        self.data_dir = os.path.join(os.path.dirname(__file__), "data", "en")
        if not os.path.exists(self.data_dir):
            msg = f"gnuspeech: data dir not found: {self.data_dir}"
            log.error(msg)
            raise RuntimeError(msg)

        res = _gnuspeech.gnuspeech_initialize(self.data_dir.encode("utf-8"))
        if res != 0:
            raise RuntimeError("gnuspeech: initialize failed")

        self._dllLock = threading.RLock()

        self._baseTempo = self._readConfigValue("trm_control_model.txt", "tempo", 1.0)
        self._basePitchOffset = self._readConfigValue("trm_control_model.txt", "pitch_offset", 0.0)
        self._baseVolume = self._readConfigValue("trm.txt", "volume", 60.0)

        self._voice = self._readConfigValue("trm_control_model.txt", "voice_name", None)
        self._rate = 50
        self._pitch = 50
        self._volume = 100

        self._initVoice()
        self._applyRate()
        self._applyPitch()
        self._applyVolume()

        # Output buffers (owned by the DLL).
        self._outputBuffer = POINTER(c_short)()
        self._outputSampleCount = c_int(0)
        self._outputSampleRate = c_int(0)
        self._outputIndexBuffer = POINTER(c_int)()
        self._outputIndexCount = c_int(0)

        self._playerSampleRate = None
        self._ensurePlayer(44100)

        self._queue = queue.Queue()
        self._generation = 0
        self._running = True
        self._workerThread = threading.Thread(target=self._worker, daemon=True)
        self._workerThread.start()

    def _readConfigValue(self, filename, key, default):
        path = os.path.join(self.data_dir, filename)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                for raw in handle:
                    line = raw.split("#", 1)[0].strip()
                    if not line or "=" not in line:
                        continue
                    lhs, rhs = [part.strip() for part in line.split("=", 1)]
                    if lhs != key:
                        continue
                    if default is None:
                        return rhs or None
                    try:
                        return float(rhs)
                    except Exception:
                        return default
        except Exception:
            return default
        return default

    def _initVoice(self) -> None:
        voices = self._getAvailableVoices()
        if not voices:
            self._voice = None
            return

        if not self._voice or self._voice not in voices:
            self._voice = next(iter(voices.keys()))

        self._applyVoice()

    def _applyVoice(self) -> None:
        if not _gnuspeech or not self._voice:
            return
        try:
            with self._dllLock:
                res = _gnuspeech.gnuspeech_set_voice(self._voice.encode("utf-8"))
            if res != 0:
                log.error("gnuspeech: failed to set voice")
        except Exception:
            log.error("gnuspeech: failed to set voice")

    def _rateToTempo(self, rate: int) -> float:
        tempo = self._baseTempo * (rate / 50.0)
        return max(0.1, tempo)

    def _pitchToOffset(self, pitch: int) -> float:
        return self._basePitchOffset + ((pitch - 50.0) / 50.0) * 12.0

    def _volumeToDb(self, volume: int) -> float:
        # TRM volume is a "0-60 dB" style parameter, but internally the engine
        # maps it to an amplitude in the range 0..1 (60 => 1.0, 0 => ~0).
        #
        # If we map NVDA's 0..100 linearly into 0..60, the midpoint (50)
        # becomes -30 dB, which sounds *way* quieter than users expect.
        #
        # Instead: map NVDA volume roughly linearly in *amplitude*, then
        # convert that to TRM's dB-style value.
        v = max(0, min(100, int(volume)))
        if v <= 0:
            return 0.0

        amp = v / 100.0
        # In Tube::amplitude(): amplitude = 10 ** ((volume - 60) / 20)
        # so volume = 60 + 20*log10(amplitude). We treat _baseVolume as the
        # "100%" reference (usually 60.0).
        volume_db = float(self._baseVolume) + 20.0 * math.log10(amp)
        return max(0.0, min(60.0, volume_db))

    def _applyRate(self) -> None:
        if not _gnuspeech:
            return
        try:
            with self._dllLock:
                res = _gnuspeech.gnuspeech_set_rate(self._rateToTempo(self._rate))
            if res != 0:
                log.error("gnuspeech: failed to set rate")
        except Exception:
            log.error("gnuspeech: failed to set rate")

    def _applyPitch(self) -> None:
        if not _gnuspeech:
            return
        try:
            with self._dllLock:
                res = _gnuspeech.gnuspeech_set_pitch(self._pitchToOffset(self._pitch))
            if res != 0:
                log.error("gnuspeech: failed to set pitch")
        except Exception:
            log.error("gnuspeech: failed to set pitch")

    def _applyVolume(self) -> None:
        if not _gnuspeech:
            return
        try:
            with self._dllLock:
                res = _gnuspeech.gnuspeech_set_volume(self._volumeToDb(self._volume))
            if res != 0:
                log.error("gnuspeech: failed to set volume")
        except Exception:
            log.error("gnuspeech: failed to set volume")

    def _getAvailableVoices(self):
        voices = {}
        try:
            for name in os.listdir(self.data_dir):
                if not name.startswith("voice_") or not name.endswith(".txt"):
                    continue
                voice_id = name[len("voice_") : -len(".txt")]
                label = voice_id.replace("_", " ")
                voices[voice_id] = VoiceInfo(voice_id, label, "en")
        except Exception:
            return voices
        return voices

    def _get_voice(self):
        return self._voice or ""

    def _set_voice(self, voice):
        if voice == self._voice:
            return
        self._voice = voice
        self._applyVoice()

    def _get_rate(self):
        return self._rate

    def _set_rate(self, rate):
        self._rate = max(0, min(100, int(rate)))
        self._applyRate()

    def _get_pitch(self):
        return self._pitch

    def _set_pitch(self, pitch):
        self._pitch = max(0, min(100, int(pitch)))
        self._applyPitch()

    def _get_volume(self):
        return self._volume

    def _set_volume(self, volume):
        self._volume = max(0, min(100, int(volume)))
        self._applyVolume()

    # -------------------------
    # Audio helpers
    # -------------------------

    def _ensurePlayer(self, sampleRate: int) -> None:
        if not sampleRate:
            sampleRate = 44100

        if self._playerSampleRate == sampleRate and getattr(self, "player", None):
            return

        with self._audioLock:
            try:
                if getattr(self, "player", None):
                    # Stop first to reduce the chance of backend crashes.
                    try:
                        self.player.stop()
                    except Exception:
                        pass
                    try:
                        self.player.close()
                    except Exception:
                        pass
            except Exception:
                pass

            self.player = nvwave.WavePlayer(channels=1, samplesPerSec=sampleRate, bitsPerSample=16)
            self._playerSampleRate = sampleRate

    def _feed(self, audioBytes: bytes) -> None:
        """Feed PCM bytes to nvwave, using the most compatible signature."""
        if audioBytes is None:
            audioBytes = b""

        n = len(audioBytes)

        with self._audioLock:
            # Prefer feed(data, len)
            try:
                self.player.feed(audioBytes, n)
                return
            except TypeError:
                pass
            except Exception:
                pass

            # Fallbacks
            try:
                self.player.feed(audioBytes)
            except Exception:
                pass

    def _pump_idle(self) -> None:
        """Some NVDA audio backends need idle() calls to process audio events."""
        with self._audioLock:
            try:
                self.player.idle()
            except Exception:
                pass

    # -------------------------
    # NVDA driver lifecycle
    # -------------------------

    def terminate(self):
        # Make sure any in-flight playback loop breaks quickly before we
        # tear down nvwave or the DLL.
        try:
            self.cancel()
        except Exception:
            pass

        self._running = False
        self._queue.put(None)
        try:
            self._workerThread.join(timeout=1.0)
        except Exception:
            pass

        try:
            if _gnuspeech:
                with self._dllLock:
                    _gnuspeech.gnuspeech_shutdown()
        except Exception:
            pass

        with self._audioLock:
            try:
                if getattr(self, "player", None):
                    try:
                        self.player.stop()
                    except Exception:
                        pass
                    try:
                        self.player.close()
                    except Exception:
                        pass
            except Exception:
                pass

    def speak(self, speechSequence):
        # Queue on a background thread.
        self._queue.put((self._generation, list(speechSequence)))

    def cancel(self):
        self._generation += 1

        # Clear queued utterances.
        try:
            with self._queue.mutex:
                self._queue.queue.clear()
        except Exception:
            pass

        # Stop audio. Must be locked to avoid racing nvwave calls.
        with self._audioLock:
            try:
                self.player.stop()
            except Exception:
                pass

    def pause(self, switch):
        with self._audioLock:
            try:
                self.player.pause(switch)
            except Exception:
                pass

    # -------------------------
    # Speech building / indexing
    # -------------------------

    def _isIndexCommandItem(self, item) -> bool:
        if IndexCommand is not None:
            try:
                if isinstance(item, IndexCommand):
                    return True
            except Exception:
                pass
        try:
            return (
                getattr(getattr(item, "__class__", None), "__name__", "") == "IndexCommand"
                and hasattr(item, "index")
            )
        except Exception:
            return False

    def _buildTextWithMarkers(self, speechSequence):
        """Return (text, expectedIndexIdsInOrder, seenIndexCommandCount)."""
        parts = []
        expected = []
        seen = 0

        for item in speechSequence:
            if isinstance(item, str):
                parts.append(item)
                continue

            if self._isIndexCommandItem(item):
                seen += 1
                try:
                    idx = int(getattr(item, "index"))
                except Exception:
                    continue
                expected.append(idx)
                # Keep as standalone "word".
                parts.append(f" /I{idx}/ ")
                continue

            # Ignore other commands.

        text = "".join(parts)
        text = re.sub(r"\s+", " ", text).strip()
        return text, expected, seen

    def _synthesize(self, text: str):
        """Call the DLL. Returns (audioBytes, sampleRate, sampleCount, indexPairs)."""
        if not text:
            return b"", 44100, 0, []

        with self._dllLock:
            res = _gnuspeech.gnuspeech_synthesize(
                text.encode("utf-8"),
                ctypes.byref(self._outputBuffer),
                ctypes.byref(self._outputSampleCount),
                ctypes.byref(self._outputSampleRate),
                ctypes.byref(self._outputIndexBuffer),
                ctypes.byref(self._outputIndexCount),
            )
        if res != 0:
            return b"", 44100, 0, []

        sampleCount = int(self._outputSampleCount.value or 0)
        sampleRate = int(self._outputSampleRate.value or 0) or 44100

        if sampleCount <= 0 or not bool(self._outputBuffer):
            return b"", sampleRate, 0, []

        audioBytes = ctypes.string_at(self._outputBuffer, sampleCount * 2)

        # Read index pairs.
        indexPairs = []
        nPairs = int(self._outputIndexCount.value or 0)
        if nPairs > 0 and bool(self._outputIndexBuffer):
            try:
                raw = self._outputIndexBuffer[: nPairs * 2]
                for i in range(0, nPairs * 2, 2):
                    off = int(raw[i])
                    idx = int(raw[i + 1])
                    indexPairs.append((off, idx))
            except Exception:
                indexPairs = []

        return audioBytes, sampleRate, sampleCount, indexPairs

    # -------------------------
    # Worker
    # -------------------------

    def _worker(self):
        while self._running:
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            if item is None:
                break

            generation, speechSequence = item
            try:
                if generation == self._generation:
                    self._synthesize_and_play(speechSequence, generation)
            finally:
                self._queue.task_done()

    def _synthesize_and_play(self, speechSequence, generation: int) -> None:
        # Build marked text and expected index IDs.
        text, expectedIds, idxSeen = self._buildTextWithMarkers(speechSequence)

        if generation != self._generation:
            return

        if not text:
            # No text; still finish cleanly.
            synthDoneSpeaking.notify(synth=self)
            return

        audioBytes, sampleRate, sampleCount, indexPairs = self._synthesize(text)

        if generation != self._generation:
            return

        if not audioBytes or sampleCount <= 0:
            synthDoneSpeaking.notify(synth=self)
            return

        # Filter index pairs:
        # - Only trust engine-provided indexes if NVDA actually sent IndexCommand objects.
        # - Drop out-of-range offsets (do NOT clamp; clamping can make everything look like "end only").
        expectedSet = set(expectedIds)
        filtered = []
        if expectedSet:
            for off, idx in indexPairs:
                if idx not in expectedSet:
                    continue
                if off < 0 or off > sampleCount:
                    continue
                filtered.append((off, idx))

        filtered.sort(key=lambda p: p[0])

        # Convert to schedule: list of (timeSecondsFromStart, idx)
        schedule = [(off / float(sampleRate), idx) for (off, idx) in filtered]

        durSec = sampleCount / float(sampleRate)

        # Fallback: if NVDA asked for indexes but the engine returned none,
        # spread the expected ids across the utterance duration.
        # This won't be sample-accurate, but it keeps Say All / tracking alive.
        if expectedSet and not schedule and durSec > 0:
            uniqExpected = []
            seenIds = set()
            for idx in expectedIds:
                if idx in seenIds:
                    continue
                seenIds.add(idx)
                uniqExpected.append(idx)

            n = len(uniqExpected)
            if n:
                schedule = [((i / float(n)) * durSec, idx) for i, idx in enumerate(uniqExpected)]

        try:
            log.debug(
                "gnuspeech: speak: idxCmds=%d expected=%d enginePairs=%d used=%d rate=%d samples=%d dur=%.3f"
                % (idxSeen, len(expectedIds), len(indexPairs), len(schedule), sampleRate, sampleCount, durSec)
            )
        except Exception:
            pass

        # Start playback.
        self._ensurePlayer(sampleRate)

        # Feed in chunks (keeps nvwave happy on long utterances).
        bytesPerChunk = 8192 * 2  # 8192 samples, 16-bit
        t0 = time.monotonic()

        for i in range(0, len(audioBytes), bytesPerChunk):
            if generation != self._generation:
                return
            self._feed(audioBytes[i : i + bytesPerChunk])

        # Now run the scheduler. This is what makes indexing work even if onDone callbacks don't.
        nextEvent = 0

        # Tiny extra delay can make events line up a bit better on some systems.
        baseDelay = 0.02

        while generation == self._generation:
            now = time.monotonic()
            elapsed = now - t0

            # Fire due index events.
            while nextEvent < len(schedule) and (elapsed + 1e-6) >= (baseDelay + schedule[nextEvent][0]):
                idx = schedule[nextEvent][1]
                try:
                    synthIndexReached.notify(synth=self, index=idx)
                except Exception:
                    pass
                nextEvent += 1

            # End?
            if (elapsed + 1e-6) >= (baseDelay + durSec):
                break

            # Pump audio + sleep a bit.
            self._pump_idle()

            # Sleep until next thing (index or end), capped for responsiveness.
            nextTime = baseDelay + durSec
            if nextEvent < len(schedule):
                nextTime = min(nextTime, baseDelay + schedule[nextEvent][0])

            remaining = nextTime - elapsed
            time.sleep(max(0.001, min(0.02, remaining)))

        if generation != self._generation:
            return

        # One last pump, then done.
        self._pump_idle()
        synthDoneSpeaking.notify(synth=self)
 