"""Analyze a reference reel into a reusable editing profile.

The analyzer deliberately uses only FFmpeg/ffprobe. It does not pretend to
understand speech or read caption text. Caption timing is inferred from visual
changes in the lower caption band; the profile records that limitation.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import statistics
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.errors import DependencyError, VideoError
from app.security.paths import PathGuard
from app.video.ffmpeg import ToolPaths, discover_tools, escape_filter_path
from app.video.probe import MediaInfo, probe

_SCENE_SCORE_HARD = 0.22
_SCENE_SCORE_SOFT = 0.12
_CAPTION_THRESHOLD = 0.08
_MAX_URL_BYTES = 250 * 1024 * 1024


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _rounded(value: float, digits: int = 3) -> float:
    return round(float(value), digits)


def _label(value: float, low: float, high: float, names: tuple[str, str, str]) -> str:
    if value < low:
        return names[0]
    if value < high:
        return names[1]
    return names[2]


def _metadata_events(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    events: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if line.startswith("frame:"):
            if current:
                events.append(current)
            current = {}
            match = re.search(r"pts_time:([0-9.]+)", line)
            if match:
                current["pts_time"] = float(match.group(1))
            continue
        if "=" in line and current:
            key, value = line.split("=", 1)
            try:
                current[key] = float(value)
            except ValueError:
                current[key] = value
    if current:
        events.append(current)
    return [event for event in events if "pts_time" in event]


def _parse_blackdetect(stderr: str) -> list[dict[str, float]]:
    starts: dict[int, float] = {}
    rows: list[dict[str, float]] = []
    for line in stderr.splitlines():
        start = re.search(r"black_start:([0-9.]+)", line)
        end = re.search(r"black_end:([0-9.]+)", line)
        duration = re.search(r"black_duration:([0-9.]+)", line)
        if start:
            starts[len(rows)] = float(start.group(1))
        if end and rows:
            rows[-1]["end_s"] = float(end.group(1))
        elif end:
            rows.append({"start_s": starts.get(len(rows), 0.0), "end_s": float(end.group(1))})
        if duration and rows:
            rows[-1]["duration_s"] = float(duration.group(1))
    return rows


class ReferenceAnalyzer:
    """Turn an MP4 (or a downloadable reel URL) into ``reference_profile.json``."""

    def __init__(
        self,
        *,
        guard: PathGuard | None = None,
        tools: ToolPaths | None = None,
        download_dir: Path | None = None,
        timeout_s: int = 600,
        scene_threshold: float = _SCENE_SCORE_HARD,
        caption_threshold: float = _CAPTION_THRESHOLD,
    ) -> None:
        self.guard = guard
        self.tools = tools or discover_tools()
        self.download_dir = download_dir or Path("data/reference")
        self.timeout_s = timeout_s
        self.scene_threshold = max(0.05, float(scene_threshold))
        self.caption_threshold = max(0.01, float(caption_threshold))

    # ------------------------------------------------------------------ public
    def analyze(self, source: str | Path, output: Path | None = None) -> dict[str, Any]:
        resolved, input_label, downloaded = self._resolve_source(source)
        info = probe(self.tools.ffprobe, resolved)
        if not info.has_video:
            raise VideoError(f"Reference has no video stream: {resolved}")
        fps = self._fps(resolved)
        soft_threshold = max(0.05, self.scene_threshold * 0.55)
        scene_events = self._scene_events(resolved, threshold=soft_threshold)
        hard_cuts = [
            event["pts_time"]
            for event in scene_events
            if float(event.get("lavfi.scene_score") or 0) >= self.scene_threshold
        ]
        soft_changes = [
            event["pts_time"]
            for event in scene_events
            if soft_threshold <= float(event.get("lavfi.scene_score") or 0) < self.scene_threshold
        ]
        hard_cuts = self._valid_times(hard_cuts, info.duration_s)
        soft_changes = self._valid_times(soft_changes, info.duration_s)
        shots = self._shots(info.duration_s, hard_cuts)
        caption_events = self._scene_events(
            resolved, threshold=self.caption_threshold, crop_bottom=True
        )
        caption_times = self._valid_times(
            [event["pts_time"] for event in caption_events], info.duration_s
        )
        edge_density = self._edge_density(resolved)
        color_stats = self._color_stats(resolved)
        motion = self._camera_motion(resolved, info, fps)
        black_fades = self._black_fades(resolved)
        caption_timing = self._caption_timing(info.duration_s, caption_times)
        pacing = self._pacing(info.duration_s, shots, hard_cuts, caption_times)
        transitions = self._transitions(hard_cuts, soft_changes, black_fades, info.duration_s)
        visual_density = {
            "edge_density": _rounded(edge_density),
            "label": _label(edge_density, 0.08, 0.18, ("low", "medium", "high")),
            "scene_change_rate_per_s": _rounded(len(hard_cuts) / max(1.0, info.duration_s)),
            "method": "ffmpeg edgedetect + signalstats",
        }
        hook = self._hook(
            info.duration_s,
            shots,
            caption_times,
            motion,
            visual_density,
            pacing,
        )
        recommendations = self._recommendations(
            info.duration_s, pacing, caption_timing, transitions, motion, hook
        )
        profile: dict[str, Any] = {
            "schema_version": 1,
            "engine": "mahi-reference-analyzer",
            "analyzed_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "source": {
                "input": input_label,
                "resolved_path": str(resolved),
                "downloaded": downloaded,
                "duration_s": _rounded(info.duration_s),
                "width": info.width,
                "height": info.height,
                "fps": _rounded(fps),
                "has_audio": info.has_audio,
                "audio_codec": info.audio_codec,
            },
            "shots": shots,
            "pacing": pacing,
            "caption_timing": caption_timing,
            "hook": hook,
            "transitions": transitions,
            "visual_density": visual_density,
            "camera_motion": motion,
            "look": {
                "brightness": _rounded(color_stats["brightness"]),
                "colorfulness": _rounded(color_stats["colorfulness"]),
                "label": _label(
                    color_stats["brightness"], 0.18, 0.55, ("dark", "balanced", "bright")
                ),
                "method": "ffmpeg signalstats",
            },
            "style_profile": {
                "rhythm": pacing["rhythm"],
                "target_shot_s": recommendations["target_shot_s"],
                "hook_style": hook["style"],
                "caption_mode": recommendations["caption_mode"],
                "caption_changes_per_minute": caption_timing["changes_per_minute"],
                "transition": recommendations["transition"],
                "transition_duration_s": recommendations["transition_duration_s"],
                "camera_motion": motion["label"],
                "visual_density": visual_density["label"],
                "brightness": _rounded(color_stats["brightness"]),
                "colorfulness": _rounded(color_stats["colorfulness"]),
                "progress_bar": recommendations["progress_bar"],
            },
            "recommendations": recommendations,
            "limitations": [
                "Caption timing is inferred from lower-band visual changes; caption text is not OCR'd.",
                "Camera motion is estimated from FFmpeg vidstabdetect local motion vectors, not a semantic camera tracker.",
                "Hook style is heuristic and records confidence; it does not claim to understand the spoken hook.",
            ],
        }
        if output is not None:
            self.write(profile, output)
        return profile

    def write(self, profile: dict[str, Any], output: Path) -> Path:
        target = Path(output).expanduser()
        if self.guard is not None:
            target = self.guard.resolve(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return target

    # ----------------------------------------------------------------- source
    def _resolve_source(self, source: str | Path) -> tuple[Path, str, bool]:
        text = str(source).strip()
        parsed = urllib.parse.urlparse(text)
        if parsed.scheme in {"http", "https"}:
            return self._download(text), text, True
        path = Path(text).expanduser()
        if self.guard is not None:
            path = self.guard.resolve_input(path)
        else:
            path = path.resolve()
        if not path.is_file():
            raise VideoError(f"Reference file not found: {path}")
        return path, str(source), False

    def _download(self, url: str) -> Path:
        self.download_dir.mkdir(parents=True, exist_ok=True)
        target = self.download_dir / f"reference-{uuid.uuid4().hex[:10]}.mp4"
        yt_dlp = shutil.which("yt-dlp")
        if yt_dlp:
            argv = [
                yt_dlp,
                "-f",
                "mp4/bestvideo*+bestaudio/best",
                "--merge-output-format",
                "mp4",
                "-o",
                str(target),
                url,
            ]
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                shell=False,
                check=False,
            )
            if completed.returncode == 0 and target.is_file():
                return target
            raise VideoError(
                f"yt-dlp could not download the reference: {completed.stderr.strip()[:400]}",
                hint="Install yt-dlp and retry, or download the MP4 and pass the local path.",
            )
        # A direct MP4 URL can be fetched without yt-dlp. Platform pages need yt-dlp.
        request = urllib.request.Request(url, headers={"User-Agent": "MAHI-AI/3.0"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                content_type = (response.headers.get("Content-Type") or "").lower()
                if "video/" not in content_type and "octet-stream" not in content_type:
                    raise VideoError(
                        f"URL returned {content_type or 'unknown content type'}, not a video.",
                        hint="Install yt-dlp for platform URLs, or pass a direct MP4 URL.",
                    )
                size = 0
                with target.open("wb") as handle:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > _MAX_URL_BYTES:
                            target.unlink(missing_ok=True)
                            raise VideoError("Reference download exceeded 250 MB.")
                        handle.write(chunk)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            target.unlink(missing_ok=True)
            raise VideoError(f"Could not download reference: {exc}") from exc
        if not target.is_file() or target.stat().st_size < 1024:
            target.unlink(missing_ok=True)
            raise VideoError("Downloaded reference is empty.")
        return target

    # --------------------------------------------------------------- ffmpeg
    def _run(self, argv: list[str], *, label: str) -> subprocess.CompletedProcess[str]:
        try:
            completed = subprocess.run(
                [self.tools.ffmpeg, "-hide_banner", "-nostdin", *argv],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
                shell=False,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise VideoError(f"Reference analysis timed out during {label}.") from exc
        except OSError as exc:
            raise DependencyError(f"Could not run FFmpeg for {label}: {exc}") from exc
        if completed.returncode != 0:
            raise VideoError(
                f"Reference analysis failed during {label}: "
                f"{completed.stderr.strip().splitlines()[-1][:300] if completed.stderr.strip() else 'no details'}"
            )
        return completed

    def _fps(self, path: Path) -> float:
        completed = subprocess.run(
            [
                self.tools.ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=r_frame_rate,avg_frame_rate",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            check=False,
        )
        for line in completed.stdout.splitlines():
            text = line.strip()
            if "/" in text:
                numerator, denominator = text.split("/", 1)
                try:
                    value = float(numerator) / max(1.0, float(denominator))
                except ValueError:
                    continue
                if value > 0:
                    return value
            try:
                value = float(text)
            except ValueError:
                continue
            if value > 0:
                return value
        return 30.0

    def _scene_events(
        self, path: Path, *, threshold: float, crop_bottom: bool = False
    ) -> list[dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="mahi-ref-") as temp:
            metadata = Path(temp) / "events.txt"
            filters = []
            if crop_bottom:
                filters.append("crop=iw:ih*0.28:0:ih*0.72")
            filters.append(f"select='gt(scene,{threshold})'")
            filters.append(f"metadata=print:file={escape_filter_path(metadata)}")
            self._run(
                [
                    "-i",
                    str(path),
                    "-vf",
                    ",".join(filters),
                    "-an",
                    "-f",
                    "null",
                    "-",
                ],
                label="scene detection",
            )
            return _metadata_events(metadata)

    def _edge_density(self, path: Path) -> float:
        with tempfile.TemporaryDirectory(prefix="mahi-ref-") as temp:
            metadata = Path(temp) / "edges.txt"
            self._run(
                [
                    "-i",
                    str(path),
                    "-vf",
                    (
                        "fps=2,scale=320:-1,edgedetect=low=0.08:high=0.30,"
                        f"signalstats,metadata=print:file={escape_filter_path(metadata)}"
                    ),
                    "-an",
                    "-f",
                    "null",
                    "-",
                ],
                label="visual density",
            )
            values = [
                float(event["lavfi.signalstats.YAVG"])
                for event in _metadata_events(metadata)
                if "lavfi.signalstats.YAVG" in event
            ]
        return _clamp(statistics.fmean(values) / 255.0, 0.0, 1.0) if values else 0.0

    def _color_stats(self, path: Path) -> dict[str, float]:
        with tempfile.TemporaryDirectory(prefix="mahi-ref-") as temp:
            metadata = Path(temp) / "color.txt"
            self._run(
                [
                    "-i",
                    str(path),
                    "-vf",
                    (
                        "fps=1,scale=160:-1,signalstats,"
                        f"metadata=print:file={escape_filter_path(metadata)}"
                    ),
                    "-an",
                    "-f",
                    "null",
                    "-",
                ],
                label="color stats",
            )
            events = _metadata_events(metadata)
        brightness = [
            float(event["lavfi.signalstats.YAVG"])
            for event in events
            if "lavfi.signalstats.YAVG" in event
        ]
        colorfulness = []
        for event in events:
            if "lavfi.signalstats.UAVG" in event and "lavfi.signalstats.VAVG" in event:
                u = float(event["lavfi.signalstats.UAVG"]) - 128.0
                v = float(event["lavfi.signalstats.VAVG"]) - 128.0
                colorfulness.append(math.hypot(u, v) / 128.0)
        return {
            "brightness": _clamp(statistics.fmean(brightness) / 255.0, 0.0, 1.0)
            if brightness
            else 0.0,
            "colorfulness": _clamp(statistics.fmean(colorfulness), 0.0, 1.0)
            if colorfulness
            else 0.0,
        }

    def _camera_motion(self, path: Path, info: MediaInfo, fps: float) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="mahi-ref-") as temp:
            transforms = Path(temp) / "transforms.trf"
            completed = subprocess.run(
                [
                    self.tools.ffmpeg,
                    "-hide_banner",
                    "-nostdin",
                    "-i",
                    str(path),
                    "-vf",
                    f"vidstabdetect=shakiness=5:accuracy=15:result={escape_filter_path(transforms)}",
                    "-an",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
                shell=False,
                check=False,
            )
            if completed.returncode != 0 or not transforms.is_file():
                return {
                    "method": "unavailable",
                    "mean": 0.0,
                    "median": 0.0,
                    "p95": 0.0,
                    "first_3s_mean": 0.0,
                    "label": "unknown",
                    "confidence": 0.0,
                }
            frame_motions: list[tuple[int, float]] = []
            current_frame = 0
            frame_re = re.compile(r"Frame\s+(\d+)")
            lm_re = re.compile(r"\(LM\s+(-?\d+)\s+(-?\d+)\s+")
            for line in transforms.read_text(encoding="utf-8", errors="replace").splitlines():
                frame_match = frame_re.search(line)
                if frame_match:
                    current_frame = int(frame_match.group(1))
                for match in lm_re.finditer(line):
                    dx = float(match.group(1))
                    dy = float(match.group(2))
                    frame_motions.append((current_frame, math.hypot(dx, dy)))
        magnitudes = [value for _frame, value in frame_motions]
        if not magnitudes:
            return {
                "method": "vidstabdetect",
                "mean": 0.0,
                "median": 0.0,
                "p95": 0.0,
                "first_3s_mean": 0.0,
                "label": "static",
                "confidence": 0.2,
            }
        scale = max(1.0, min(info.width or 720, info.height or 1280) / 8.0)
        normalized = [value / scale for value in magnitudes]
        first_limit = max(1, int(round(3.0 * fps)))
        first = [value for frame, value in frame_motions if frame <= first_limit]
        first_normalized = [value / scale for value in first] if first else normalized
        mean = statistics.fmean(normalized)
        median = statistics.median(normalized)
        ordered = sorted(normalized)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        label = _label(mean, 0.08, 0.25, ("static", "subtle", "moving"))
        if mean >= 0.45:
            label = "fast"
        return {
            "method": "vidstabdetect local motion vectors",
            "mean": _rounded(mean),
            "median": _rounded(median),
            "p95": _rounded(p95),
            "first_3s_mean": _rounded(statistics.fmean(first_normalized)),
            "label": label,
            "confidence": 0.55,
        }

    def _black_fades(self, path: Path) -> list[dict[str, float]]:
        completed = self._run(
            [
                "-i",
                str(path),
                "-vf",
                "blackdetect=d=0.08:pix_th=0.10",
                "-an",
                "-f",
                "null",
                "-",
            ],
            label="black/fade detection",
        )
        return _parse_blackdetect(completed.stderr)

    # --------------------------------------------------------------- shaping
    @staticmethod
    def _valid_times(times: list[float], duration: float) -> list[float]:
        cleaned = sorted({round(value, 3) for value in times if 0.08 < value < duration - 0.08})
        return cleaned

    @staticmethod
    def _shots(duration: float, cuts: list[float]) -> list[dict[str, Any]]:
        boundaries = [0.0, *cuts, duration]
        shots: list[dict[str, Any]] = []
        for index, (start, end) in enumerate(
            zip(boundaries[:-1], boundaries[1:], strict=True), start=1
        ):
            if end - start < 0.05:
                continue
            shots.append(
                {
                    "index": len(shots) + 1,
                    "start_s": _rounded(start),
                    "end_s": _rounded(end),
                    "duration_s": _rounded(end - start),
                    "transition_in": "start" if index == 1 else "cut",
                }
            )
        return shots

    @staticmethod
    def _pacing(
        duration: float,
        shots: list[dict[str, Any]],
        cuts: list[float],
        caption_changes: list[float] | None = None,
    ) -> dict[str, Any]:
        lengths = [float(shot["duration_s"]) for shot in shots] or [duration]
        mean = statistics.fmean(lengths)
        median = statistics.median(lengths)
        first_three = len([cut for cut in cuts if cut <= 3.0])
        cuts_per_minute = len(cuts) / max(duration / 60.0, 0.01)
        caption_changes = caption_changes or []
        effective_changes = len(cuts) + len(caption_changes)
        effective_rate = effective_changes / max(duration / 60.0, 0.01)
        shot_rhythm = _label(median, 1.5, 4.0, ("fast", "medium", "slow"))
        effective_rhythm = _label(effective_rate, 12.0, 30.0, ("slow", "medium", "fast"))
        return {
            "shot_count": len(shots),
            "mean_shot_s": _rounded(mean),
            "median_shot_s": _rounded(median),
            "min_shot_s": _rounded(min(lengths)),
            "max_shot_s": _rounded(max(lengths)),
            "cuts_per_minute": _rounded(cuts_per_minute),
            "first_3s_cut_count": first_three,
            "shot_rhythm": shot_rhythm,
            "effective_changes_per_minute": _rounded(effective_rate),
            "rhythm": effective_rhythm,
        }

    @staticmethod
    def _caption_timing(duration: float, changes: list[float]) -> dict[str, Any]:
        intervals = [
            changes[index] - changes[index - 1] for index in range(1, len(changes))
        ]
        return {
            "region": "bottom_28_percent",
            "change_count": len(changes),
            "changes_per_minute": _rounded(len(changes) / max(duration / 60.0, 0.01)),
            "mean_interval_s": _rounded(statistics.fmean(intervals)) if intervals else 0.0,
            "events": changes,
            "text_detected": False,
            "confidence": 0.35 if changes else 0.1,
            "method": "visual change detection in caption band; OCR not run",
        }

    @staticmethod
    def _transitions(
        hard_cuts: list[float],
        soft_changes: list[float],
        black_fades: list[dict[str, float]],
        duration: float,
    ) -> dict[str, Any]:
        hard = len(hard_cuts)
        soft = len(soft_changes)
        fades = len(black_fades)
        if fades and hard:
            style = "mixed"
        elif hard >= 2 and soft >= 2:
            style = "mixed"
        elif fades and not hard:
            style = "fade"
        elif soft > max(2, hard * 2):
            style = "dissolve_like"
        elif hard:
            style = "hard_cut"
        else:
            style = "continuous"
        denominator = max(1, hard + soft + fades)
        return {
            "style": style,
            "hard_cut_count": hard,
            "soft_change_count": soft,
            "fade_count": fades,
            "hard_cut_ratio": _rounded(hard / denominator),
            "events": [
                {"time_s": _rounded(value), "kind": "hard_cut"} for value in hard_cuts
            ]
            + [{"time_s": _rounded(value), "kind": "soft_change"} for value in soft_changes[:20]]
            + [
                {
                    "start_s": _rounded(row.get("start_s", 0.0)),
                    "end_s": _rounded(row.get("end_s", 0.0)),
                    "kind": "fade",
                }
                for row in black_fades
            ],
            "duration_s": _rounded(duration),
        }

    @staticmethod
    def _hook(
        duration: float,
        shots: list[dict[str, Any]],
        caption_changes: list[float],
        motion: dict[str, Any],
        visual_density: dict[str, Any],
        pacing: dict[str, Any],
    ) -> dict[str, Any]:
        first_caption_changes = len([value for value in caption_changes if value <= 3.0])
        first_cut_count = int(pacing.get("first_3s_cut_count") or 0)
        first_motion = float(motion.get("first_3s_mean") or 0.0)
        if first_cut_count >= 2:
            style = "fast_cut"
            confidence = 0.7
        elif first_caption_changes >= 3:
            style = "caption_led"
            confidence = 0.55
        elif first_motion >= 0.2:
            style = "motion_led"
            confidence = 0.5
        else:
            style = "static"
            confidence = 0.45
        return {
            "window_s": min(3.0, duration),
            "style": style,
            "first_3s_cut_count": first_cut_count,
            "first_3s_caption_changes": first_caption_changes,
            "first_3s_motion": _rounded(first_motion),
            "visual_density": visual_density.get("label", "unknown"),
            "confidence": confidence,
            "summary": (
                f"First 3s: {first_cut_count} cut(s), {first_caption_changes} caption-band "
                f"change(s), {motion.get('label', 'unknown')} motion. Style: {style}."
            ),
        }

    @staticmethod
    def _recommendations(
        duration: float,
        pacing: dict[str, Any],
        captions: dict[str, Any],
        transitions: dict[str, Any],
        motion: dict[str, Any],
        hook: dict[str, Any],
    ) -> dict[str, Any]:
        median = float(pacing.get("median_shot_s") or 2.0)
        target = _clamp(median, 1.2, 6.0)
        if hook.get("style") == "fast_cut":
            target = min(target, 2.2)
        elif hook.get("style") == "caption_led":
            target = min(target, 2.8)
        caption_rate = float(captions.get("changes_per_minute") or 0)
        caption_mode = "kinetic" if caption_rate >= 8 or hook.get("style") == "caption_led" else "static"
        transition_style = transitions.get("style")
        if transition_style in {"hard_cut", "continuous"}:
            xfade = "fade"
        elif transition_style == "dissolve_like":
            xfade = "dissolve"
        elif transition_style == "fade":
            xfade = "fade"
        else:
            xfade = "fade"
        motion_label = motion.get("label", "unknown")
        zoom = {"static": 0.08, "subtle": 0.10, "moving": 0.14, "fast": 0.18}.get(
            motion_label, 0.10
        )
        return {
            "target_shot_s": _rounded(target),
            "transition": xfade,
            "transition_duration_s": 0.28 if hook.get("style") == "fast_cut" else 0.36,
            "caption_mode": caption_mode,
            "zoom_strength": _rounded(zoom),
            "progress_bar": duration >= 8.0,
            "motion_graphics": True,
            "hook": (
                "Put the strongest visual or promise in the first 1.5 seconds; "
                "keep a persistent top hook and change the caption at least every 2 seconds."
            ),
            "notes": [
                "Recommendations are derived from measured shot length, caption-band changes, and motion.",
                "They do not copy the reference content or claim to reproduce its exact edit.",
            ],
        }
