"""OpenRouter speech adapter and isolated proxy-launched HTTP client."""

import base64
import json
import math
import os
import ssl
import subprocess
import sys
import time
import wave
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from .asr import validate
from .blobs import file_digest
from .config import LEGACY_OPENROUTER_PROFILE, OPENROUTER_PRICE_PER_SECOND, OPENROUTER_PROFILE
from .config import OPENROUTER_CHUNK_SECONDS as CHUNK_SECONDS
from .execution import assert_owned
from .repository import now

MODEL = "microsoft/mai-transcribe-2"
TEXT_MODEL = "openai/gpt-6.1-sol"
LEGACY_MODEL = "nvidia/nemotron-3.5-transcribe"
PLACEHOLDER = "tubescribe_openrouter_proxy_placeholder"
PRICE_PER_SECOND = OPENROUTER_PRICE_PER_SECOND
MAX_REQUEST_BYTES = 23 * 1024 * 1024
REJECTIONS = {400, 401, 402, 403, 404, 413, 415, 422, 429}


class TranscriptionRateLimited(ValueError):
    """A confirmed rejection can safely retry without duplicating a paid call."""


def launcher():
    path = Path(os.environ.get("TUBESCRIBE_OPENROUTER_LAUNCHER", ""))
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError("Configure an executable TubeScribe OpenRouter proxy launcher")
    return path


def proxy_request(payload):
    if os.environ.get("OPENROUTER_API_KEY") != PLACEHOLDER:
        raise ValueError("The TubeScribe proxy placeholder is required")
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    endpoint = urlsplit(proxy or "")
    ca = os.environ.get("SSL_CERT_FILE")
    if (
        endpoint.scheme not in {"http", "https"}
        or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not ca
    ):
        raise ValueError("The reviewed loopback proxy and process-local CA are required")
    request = json.loads(payload)
    probe = request == {"operation": "probe"}
    chat = request.get("operation") == "chat"
    if chat:
        request = request["request"]
        if request.get("model") != TEXT_MODEL or request.get("stream") is not False:
            raise ValueError("Invalid TubeScribe text/vision request")
    elif not probe:
        audio = base64.b64decode(request["input_audio"]["data"], validate=True)
        audio_format = request["input_audio"]["format"]
        if audio_format not in {"wav", "flac"}:
            raise ValueError("Use WAV or lossless FLAC for transcription uploads")
    with httpx.Client(
        proxy=proxy,
        verify=ssl.create_default_context(cafile=ca),
        trust_env=False,
        timeout=httpx.Timeout(
            20 if probe else float(os.environ.get("TUBESCRIBE_OPENROUTER_TIMEOUT", 600 if chat else 120)),
            connect=10,
        ),
    ) as client:
        if probe:
            with client.stream(
                "GET",
                "https://openrouter.ai/api/v1/key",
                headers={"Authorization": "Bearer " + PLACEHOLDER},
            ) as response:
                if response.status_code != 200:
                    return {"status": response.status_code}
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 65_536:
                        raise ValueError("Unexpected key metadata size")
                    raw.extend(chunk)
            identity = json.loads(raw)["data"]
            if identity.get("is_management_key") is not False or identity.get("is_provisioning_key") is not False:
                raise ValueError("Unexpected OpenRouter key scope")
            return {"status": 200, "provider_ready": True}
        if chat:
            response = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                json=request, headers={"Authorization": "Bearer " + PLACEHOLDER},
            )
        elif request["model"] == MODEL:
            # Azure diarization is a provider option, not a normalized top-level flag.
            response = client.post(
                "https://openrouter.ai/api/v1/audio/transcriptions",
                json=request,
                headers={"Authorization": "Bearer " + PLACEHOLDER},
            )
        else:
            response = client.post(
                "https://openrouter.ai/api/v1/audio/transcriptions",
                files={"file": ("speech." + audio_format, audio, "audio/" + audio_format)},
                data={
                    "model": request["model"],
                    "response_format": request["response_format"],
                    "timestamp_granularities[]": request["timestamp_granularities"],
                },
                headers={"Authorization": "Bearer " + PLACEHOLDER},
            )
        if response.status_code != 200:
            return {"status": response.status_code}
        return {
            "status": 200,
            "generation_id": response.headers.get("X-Generation-Id"),
            "response": response.json(),
        }


def call(path, audio, model=MODEL):
    # Receipt identity remains the original PCM WAV, independent of upload encoding.
    with TemporaryDirectory(prefix="tubescribe-flac-") as directory:
        output = Path(directory) / "speech.flac"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-map", "0:a:0",
             "-sample_fmt", "s16", "-c:a", "flac", str(output)],
            input=audio, capture_output=True, check=True, timeout=60,
        )
        compressed = output.read_bytes()
    request = {
        "model": model,
        "input_audio": {"data": base64.b64encode(compressed).decode("ascii"), "format": "flac"},
        "response_format": "verbose_json",
        "timestamp_granularities": ["word"],
    }
    if model == MODEL:
        request["timestamp_granularities"] = ["word", "segment"]
        request["provider"] = {"options": {"azure": {"diarization": {"enabled": True}}}}
    payload = json.dumps(request).encode()
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValueError("Audio request exceeds the configured upload bound")
    environment = {
        name: os.environ[name]
        for name in ("PATH", "HOME", "TMPDIR", "USER", "LOGNAME")
        if name in os.environ
    }
    result = subprocess.run(
        [str(path)], input=payload, capture_output=True, timeout=180, env=environment
    )
    if result.returncode:
        raise ValueError("OpenRouter proxy request did not return a verified outcome")
    return json.loads(result.stdout)


def cached_response(store, key, path, audio, model=MODEL, *, send=None):
    response_key = key + ".json"
    pending_key = key + ".pending"
    digest = sha256(audio).hexdigest()
    unknown = "OpenRouter request outcome unknown. Check billing before clearing its checkpoint"
    with store.db:
        assert_owned(store.db, store.root)
        if store.exists(response_key):
            result = json.loads(store.read_key(response_key))
            if result["audio_sha256"] != digest:
                raise ValueError("Decoded audio changed since the saved OpenRouter request")
            from .billing import charge, record
            record(charge(key, result["response"], generation_id=result.get("generation_id")))
            return result
        if store.exists(pending_key):
            raise ValueError(unknown)
        # Record intent before sending. A lost response must not cause a second charge.
        store.blobs.put(pending_key, b"request outcome pending\n")
    from .billing import charge, record
    record(charge(key))
    try:
        result = send(audio) if send else call(path, audio) if model == MODEL else call(path, audio, model=model)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise ValueError(unknown) from None
    if result.get("status") in REJECTIONS:
        record(charge(key, rejected=True))
        store.blobs.delete(pending_key)
        if result["status"] == 429:
            raise TranscriptionRateLimited("OpenRouter rejected the transcription request (429)")
        raise ValueError(f"OpenRouter rejected the transcription request ({result['status']})")
    if result.get("status") != 200:
        raise ValueError(unknown)
    result["audio_sha256"] = digest
    store.blobs.put(response_key, json.dumps(result).encode())
    store.blobs.delete(pending_key)
    record(charge(key, result["response"], generation_id=result.get("generation_id")))
    return result


def cues(response, offset, duration, first_speaker=1, speaker_labels=None):
    words = response.get("words")
    if words is None and isinstance(response.get("text"), str) and response["text"].strip():
        # Only known audio bounds are available. Never manufacture word timing or voices.
        return [{"start": offset, "end": offset + duration, "text": response["text"].strip(),
                 "speaker_id": None, "words": [], "timing_resolution": "audio_part"}]
    if words == [] and response.get("text") == "":
        return []
    if not isinstance(words, list) or not words:
        raise ValueError("OpenRouter returned no timestamped words")
    labels = {}
    segments = []
    previous = 0.0
    for word in words:
        start, end = word.get("start"), word.get("end")
        text = word.get("word")
        speaker = word.get("speaker_label")
        if speaker is None:
            speaker = word.get("speaker")
        if (
            not isinstance(text, str)
            or not text.strip()
            or not isinstance(start, (int, float))
            or not isinstance(end, (int, float))
            or not previous <= start <= end <= duration + 0.1
            or start >= duration
        ):
            raise ValueError("OpenRouter returned invalid words or timestamps")
        previous = start
        start, end = start + offset, min(duration, max(end, start + 0.001)) + offset
        label = None
        if isinstance(speaker, (int, str)) and str(speaker).strip():
            label = (speaker_labels.get(str(speaker)) if speaker_labels is not None
                     else labels.setdefault(str(speaker), f"Speaker {first_speaker + len(labels)}"))
        text = text.strip()
        timed_word = {"word": text, "start": start, "end": end}
        confidence = word.get("confidence")
        if isinstance(confidence, (float, int)) and 0 <= confidence <= 1:
            timed_word["probability"] = confidence
        last = segments[-1] if segments else None
        if (
            last
            and last["speaker_id"] == label
            and start - last["end"] <= 1.2
            and end - last["start"] <= 7
            and len(last["text"]) + len(text) < 90
        ):
            last["end"] = max(end, last["end"])
            last["text"] += " " + text
            last["words"].append(timed_word)
        else:
            segments.append(
                {
                    "start": start,
                    "end": end,
                    "text": text,
                    "speaker_id": label,
                    "words": [timed_word],
                }
            )
    return segments


class OpenRouter:
    def __init__(self, profile=OPENROUTER_PROFILE):
        self.legacy = profile == LEGACY_OPENROUTER_PROFILE

    def health(self):
        health = {
            "model": LEGACY_MODEL if self.legacy else MODEL,
            "revision": "provider-managed",
            "backend": "openrouter",
            "backend_version": "audio-transcriptions-v1",
            "decoding": {"chunk_seconds": 480 if self.legacy else CHUNK_SECONDS,
                         "timestamp_granularities": ["word"]},
        }
        if not self.legacy:
            from .speaker_continuity import MAX_REFERENCES, REFERENCE_BUDGET, REFERENCE_SECONDS

            health["decoding"].update(
                diarization=True, speaker_continuity="audio-references-v1",
                reference_seconds=REFERENCE_SECONDS, reference_budget=REFERENCE_BUDGET,
                max_references=MAX_REFERENCES,
            )
        return health

    def transcribe(self, store, job, path):
        if not self.legacy:
            return self.transcribe_mai(store, job, path)
        command = launcher()
        started_at, start = now(), time.monotonic()
        prefix = f"transcripts/{job['channel_id']}/{job['video_id']}/{job['profile']}/openrouter"
        source_key = prefix + "/source.sha256"
        source = file_digest(path).encode()
        if store.exists(source_key):
            if store.read_key(source_key) != source:
                raise ValueError("Audio differs from the saved OpenRouter request source")
        else:
            store.blobs.put(source_key, source)
        segments, generations, languages, costs = [], [], [], []
        offset = 0.0
        first_speaker = 1
        with TemporaryDirectory(prefix="openrouter-", dir=store.root) as scratch:
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    "0:a:0",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    "-f",
                    "segment",
                    "-segment_time",
                    "480",
                    "-segment_format",
                    "wav",
                    str(Path(scratch) / "%06d.wav"),
                ],
                check=True,
                capture_output=True,
                timeout=600,
            )
            chunks = []
            for chunk in sorted(Path(scratch).glob("*.wav")):
                with wave.open(str(chunk)) as audio:
                    duration = audio.getnframes() / audio.getframerate()
                if not 0 < duration <= 481:
                    raise ValueError("Decoded audio part is outside the request limits")
                chunks.append((chunk, duration))
            total = sum(duration for _, duration in chunks)
            expected = job.get("duration")
            if not total or (expected and abs(total - expected) > max(5, expected * 0.01)):
                raise ValueError("Decoded audio duration differs from the selected video")
            for part, (chunk, duration) in enumerate(chunks):
                item = cached_response(store, f"{prefix}/{part:06d}", command, chunk.read_bytes(),
                                       model=LEGACY_MODEL)
                response = item["response"]
                usage = response.get("usage") or {}
                cost = usage.get("cost")
                costs.append(
                    cost
                    if isinstance(cost, (int, float)) and math.isfinite(cost) and cost >= 0
                    else None
                )
                part_cues = cues(response, offset, duration, first_speaker)
                first_speaker += len({cue["speaker_id"] for cue in part_cues if cue["speaker_id"]})
                segments.extend(part_cues)
                generations.append(item.get("generation_id"))
                if isinstance(response.get("language"), str) and response["language"]:
                    languages.append(response["language"])
                offset += duration
        return validate(
            {
                **self.health(),
                "segments": segments,
                "duration": offset,
                "language": languages[0] if languages else "und",
                "processing_seconds": time.monotonic() - start,
                "started_at": started_at,
                "finished_at": now(),
                "generation_ids": generations,
                "timing_resolution": "audio_part" if any(
                    segment.get("timing_resolution") == "audio_part" for segment in segments
                ) else "word",
                "cost": sum(costs) if costs and all(cost is not None for cost in costs) else None,
                "speaker_name_provenance": "Provider speaker labels are anonymous and scoped to each audio part",
            }
        )

    def transcribe_mai(self, store, job, path):
        from .speaker_continuity import RATE, SpeakerContinuity

        command = launcher()
        started_at, start = now(), time.monotonic()
        prefix = f"transcripts/{job['channel_id']}/{job['video_id']}/{job['profile']}/openrouter"
        source_key = prefix + "/source.sha256"
        source = file_digest(path).encode()
        if store.exists(source_key) and store.read_key(source_key) != source:
            raise ValueError("Audio differs from the saved OpenRouter request source")
        store.blobs.put(source_key, source)
        bank = SpeakerContinuity()
        segments, generations, languages, costs = [], [], [], []
        with TemporaryDirectory(prefix="openrouter-", dir=store.root) as scratch:
            decoded = Path(scratch) / "source.wav"
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
                 "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(decoded)],
                check=True, capture_output=True, timeout=600,
            )
            with wave.open(str(decoded)) as audio:
                total = audio.getnframes() / RATE
                expected = job.get("duration")
                if not total or (expected and abs(total - expected) > max(5, expected * .01)):
                    raise ValueError("Decoded audio duration differs from the selected video")
                part = 0
                while audio.tell() < audio.getnframes():
                    offset = audio.tell() / RATE
                    pcm = audio.readframes(CHUNK_SECONDS * RATE)
                    duration = len(pcm) / (RATE * 2)
                    request, reference_seconds, references = bank.request(pcm)
                    item = cached_response(store, f"{prefix}/{part:06d}", command, request)
                    response = item["response"]
                    # Validate provider timestamps before matching references or doing arithmetic.
                    cues(response, 0, duration + reference_seconds)
                    cleaned, labels = bank.apply(response, pcm, reference_seconds, references)
                    segments.extend(cues(cleaned, offset, duration, speaker_labels=labels))
                    usage = response.get("usage") or {}
                    cost = usage.get("cost")
                    costs.append(cost if type(cost) in (int, float)
                                 and math.isfinite(cost) and cost >= 0 else None)
                    generations.append(item.get("generation_id"))
                    if response.get("language"):
                        languages.append(response["language"])
                    part += 1
        return validate({
            **self.health(), "segments": segments, "duration": total,
            "language": languages[0] if languages else "und",
            "processing_seconds": time.monotonic() - start,
            "started_at": started_at, "finished_at": now(), "generation_ids": generations,
            "timing_resolution": "audio_part" if any(
                s.get("timing_resolution") == "audio_part" for s in segments
            ) else "word",
            "cost": sum(costs) if costs and all(c is not None for c in costs) else None,
            "speaker_continuity": {"method": "audio-references-v1",
                                   "reference_seconds": bank.reference_seconds,
                                   "matched_references": bank.matched,
                                   "unresolved_references": bank.unresolved},
            "speaker_name_provenance": "Anonymous voices matched using audio reference clips; "
                                       "ambiguous matches remain unidentified",
        })


def main():
    try:
        payload = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        if not payload or len(payload) > MAX_REQUEST_BYTES:
            raise ValueError("Invalid request size")
        # Only fixed TubeScribe speech and text/vision requests may pass.
        request = json.loads(payload)
        chat = request.get("operation") == "chat" and isinstance(request.get("request"), dict)
        if request != {"operation": "probe"} and not chat and (
            request.get("model") not in {MODEL, LEGACY_MODEL} or "input_audio" not in request
        ):
            raise ValueError("Invalid speech request")
        print(json.dumps(proxy_request(payload)))
    except Exception:
        print("OpenRouter proxy transport failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
