# speech.py
#
# Speech-to-text through the Wispr Flow API. The page records the owner,
# converts the recording to 16 kHz mono 16-bit WAV (what Wispr expects) and
# posts it to /stt; this module sends it on to Wispr with the server's API
# key, which never reaches the browser.
#
# Wispr gets two hints that matter for a shop: the languages to expect
# (Hindi and English by default, so Hinglish works) and the shop's own
# product names and their other names as its dictionary, since part names
# like "crankcase" or "patta" are exactly what a recogniser mishears.
#
# There is no text-to-speech here: Wispr doesn't offer it, so replies are
# still read aloud by the browser's own Hindi voice.
#
# Docs: https://api-docs.wisprflow.ai (REST "POST /api").

import base64
import json
import urllib.error
import urllib.request

from . import config

# 25 MB / 6 minutes is Wispr's limit. A spoken shop command is a few
# seconds; 4 MB of 16 kHz 16-bit mono is about two minutes.
MAX_AUDIO_BYTES = 4 * 1024 * 1024

# Wispr is asked to use at most this many dictionary words.
MAX_DICTIONARY_WORDS = 300


class SpeechError(Exception):
    """Transcription failed. The message is safe to show the owner."""


def enabled():
    return bool(config.WISPR_API_KEY)


def provider():
    return "wispr" if enabled() else "browser"


def check_wav(data):
    """Raises SpeechError unless `data` looks like a WAV file of sane size."""
    if not data:
        raise SpeechError("No audio received.")

    if len(data) > MAX_AUDIO_BYTES:
        raise SpeechError("The recording is too long. Keep it to a short sentence.")

    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise SpeechError("The recording is not a WAV file.")


def transcribe(wav_bytes, dictionary=None, urlopen=None):
    """
    The text Wispr hears in a 16 kHz mono WAV recording, as
    {"text": str, "detected_language": str or None}. Raises SpeechError.
    """
    urlopen = urlopen or urllib.request.urlopen

    if not enabled():
        raise SpeechError("Wispr speech-to-text is not set up on this server.")

    check_wav(wav_bytes)

    words = [w for w in (dictionary or []) if isinstance(w, str) and w.strip()]

    body = {
        "audio": base64.b64encode(wav_bytes).decode("ascii"),
        "context": {
            "app": {"name": "Voice Inventory Manager", "type": "other"},
            "dictionary_context": words[:MAX_DICTIONARY_WORDS],
        },
    }

    if config.WISPR_LANGUAGES:
        body["language"] = config.WISPR_LANGUAGES

    request = urllib.request.Request(
        config.WISPR_API_URL,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {config.WISPR_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=config.WISPR_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # Never echo Wispr's body: it is not written for the owner, and an
        # auth error must not hint at the key.
        if exc.code in (401, 403):
            raise SpeechError("Wispr rejected this server's API key.") from None

        raise SpeechError(f"Wispr could not transcribe this (error {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SpeechError("Couldn't reach Wispr. Check the connection and try again.") from None
    except ValueError:
        raise SpeechError("Wispr sent back something unreadable.") from None

    text = payload.get("text") if isinstance(payload, dict) else None

    if not isinstance(text, str):
        raise SpeechError("Wispr sent back no text.")

    return {
        "text": text.strip(),
        "detected_language": payload.get("detected_language"),
    }
