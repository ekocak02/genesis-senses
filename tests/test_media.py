import importlib.util
from fractions import Fraction
import io
import math
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from genesis_senses import media, run
from genesis_senses.errors import SensesError


def read(payload, suffix, *, mode="extract", selector=None, options=None, settings=None):
    return media.read(payload, suffix, mode=mode, selector=selector or {}, options=options or {}, settings=settings or {})


def silence():
    result = io.BytesIO()
    with wave.open(result, "wb") as writer:
        writer.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x00\x00" * 16_000)
    return result.getvalue()


def audio_tone(frequencies, *, alternate=False):
    tone = io.BytesIO()
    with wave.open(tone, "wb") as writer:
        writer.setparams((1, 2, 16_000, 0, "NONE", "not compressed"))
        samples = []
        for index in range(32_000):
            values = (frequencies[index // 16_000],) if alternate else frequencies
            samples.append(round(9000 * sum(math.sin(2 * math.pi * value * index / 16_000) for value in values)))
        writer.writeframes(struct.pack("<32000h", *samples))
    return tone.getvalue()


class SubtitleTests(unittest.TestCase):
    def test_srt_cues_keep_hour_and_filter_half_open_intervals(self):
        data = (b"1\r\n01:53:04,200 --> 01:53:06,100\r\nCapacity 480 mL\r\n"
                b"\r\n2\r\n01:53:07,000 --> 01:53:08,900\r\nSlide closed\r\n")
        rows = read(data, ".srt", selector={"kind": "subtitle", "start_ms": 6784100, "end_ms": 6787000})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["location"], {"start_ms": 6784200, "end_ms": 6786100})
        self.assertEqual(rows[0]["value"], "Capacity 480 mL")

    def test_webvtt_discovers_without_a_temporal_hint(self):
        data = b"WEBVTT\n\nNOTE Test note\nText is not a cue.\n\nlong\n01:53:04.200 --> 01:53:06.100 align:start\nAnchor title\n"
        rows = read(data, ".vtt", mode="discover")
        self.assertEqual(rows[0]["value"], "Anchor title")
        self.assertEqual(rows[0]["location"]["start_ms"], 6784200)

    def test_webvtt_ignores_whitespace_blocks_and_keeps_the_next_cue(self):
        data = b"WEBVTT\n\n   \n\n00:01.000 --> 00:02.000\nHi\n"
        for mode in ("discover", "extract"):
            with self.subTest(mode=mode):
                cue, = read(data, ".vtt", mode=mode)
                self.assertEqual(cue["value"], "Hi")
                self.assertEqual(cue["location"], {"start_ms": 1000, "end_ms": 2000})

    def test_malformed_timestamp_and_unrequested_paths_are_rejected(self):
        with self.assertRaises(SensesError):
            read(b"1\n00:02,000 --> 00:01,000\nWrong interval\n", ".srt")
        with self.assertRaises(SensesError):
            read(b"test", ".mp4", options={"asr_model": "unexpected"})
        with self.assertRaises(SensesError):
            read(b"test", ".mp4", selector={"start_ms": True})

    def test_muxed_single_cue_can_use_its_indexed_track_extent(self):
        timebase = Fraction(1, 1000)
        stream = SimpleNamespace(frames=1, start_time=6500, time_base=timebase, duration=2000)
        packet = SimpleNamespace(pts=6500, time_base=timebase, duration=0,
                                 decode=lambda: [SimpleNamespace(text=b"A cue")])
        container = SimpleNamespace(demux=lambda _: [packet], start_time=0)
        self.assertEqual(list(media._embedded(container, stream)), [(6500, 8500, "A cue")])
        stream.frames = 2
        self.assertEqual(list(media._embedded(container, stream)), [])


@unittest.skipUnless(importlib.util.find_spec("av"), "PyAV is optional")
class LocalMediaTests(unittest.TestCase):
    def test_wave_discover_has_metadata_without_a_model(self):
        rows = read(silence(), ".wav", mode="discover")
        self.assertEqual(rows[0]["value"]["duration_ms"], 1000)
        self.assertEqual(rows[0]["value"]["tracks"][0]["type"], "audio")
        self.assertEqual(rows[0]["kind"], "measurement")

    def test_transcript_fails_without_model_and_runtime_never_downloads(self):
        with self.assertRaises(SensesError) as caught:
            read(silence(), ".wav", selector={"kind": "transcript"})
        self.assertEqual(caught.exception.code, "unavailable")
        with self.assertRaises(SensesError):
            read(silence(), ".wav", selector={"kind": "transcript"}, settings={"asr_model": "base"})

    def test_short_silent_audio_has_no_activity(self):
        self.assertEqual(read(silence(), ".wav", selector={"kind": "audio_activity"}), [])

    def test_frequency_requires_one_sustained_dominant_tone(self):
        selector = {"kind": "audio_activity"}
        row, = read(audio_tone((413.5,)), ".wav", selector=selector)
        self.assertEqual(row["location"], {"stream": 0, "start_ms": 0, "end_ms": 2000})
        self.assertAlmostEqual(row["value"]["frequency_hz"], 413.5, delta=0.5)
        self.assertGreater(row["uncertainty"]["minimum_peak_power_fraction"], 0.90)
        for frequencies, alternate in (((413.5, 789), False), ((413.5, 789), True)):
            with self.subTest(alternate=alternate):
                row, = read(audio_tone(frequencies, alternate=alternate), ".wav", selector=selector)
                self.assertEqual(row["value"], {"active": True})
                self.assertFalse(row["uncertainty"]["frequency_reported"])

    def test_video_scene_and_requested_frame_have_local_timestamps(self):
        import av
        import numpy as np

        payload = io.BytesIO()
        with av.open(payload, "w", format="mp4") as video:
            stream = video.add_stream("mpeg4", rate=4)
            stream.width, stream.height, stream.pix_fmt = 96, 64, "yuv420p"
            for index in range(12):
                image = np.full((64, 96, 3), 20 if index < 4 else 180, dtype=np.uint8)
                frame = av.VideoFrame.from_ndarray(image, format="rgb24")
                video.mux(stream.encode(frame))
            video.mux(stream.encode())
        source = payload.getvalue()
        result = read(source, ".mp4", selector={"kind": "scene"}, options={"strategy": "B"})
        self.assertEqual([row["location"]["frame_ms"] for row in result], [0, 1000])
        result = read(source, ".mp4", selector={"kind": "scene", "frame_ms": 1250})
        self.assertEqual(result[0]["location"]["frame_ms"], 1250)

    def test_avi_local_track_and_scene_use_explicit_bounded_demuxer(self):
        import av
        import numpy as np

        with TemporaryDirectory() as folder:
            path = Path(folder) / "sequence.avi"
            with av.open(str(path), "w", format="avi") as video:
                stream = video.add_stream("mpeg4", rate=4)
                stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
                for index in range(8):
                    rgb = (31, 204, 27) if index < 4 else (17, 31, 218)
                    image = np.full((48, 64, 3), rgb, dtype=np.uint8)
                    frame = av.VideoFrame.from_ndarray(image, format="rgb24")
                    video.mux(stream.encode(frame))
                video.mux(stream.encode())
            source = {"id": "sequence", "path": path.name}
            with patch("av.open", wraps=av.open) as opener:
                discovered = run("discover", {"source": source}, root=folder)
                extracted = run("extract", {"source": source, "selector": {"kind": "scene"},
                                            "options": {"strategy": "B"}}, root=folder)
            self.assertTrue(discovered["ok"], discovered)
            self.assertTrue(extracted["ok"], extracted)
            self.assertEqual(discovered["observations"][0]["value"]["duration_ms"], 2000)
            self.assertEqual([(row["location"]["frame_ms"], row["value"]["color"]) for row in extracted["observations"]],
                             [(0, "green"), (1000, "blue")])
            self.assertEqual(len(opener.call_args_list), 2)
            for opened in opener.call_args_list:
                self.assertEqual(opened.kwargs["format"], "avi")
                self.assertEqual(opened.kwargs["options"]["protocol_whitelist"], "pipe")
                self.assertIs(opened.kwargs["io_open"], media._deny_open)

    def test_full_low_rate_scan_preserves_single_frame_and_next_timestamp(self):
        import av
        import numpy as np

        payload = io.BytesIO()
        with av.open(payload, "w", format="mp4") as video:
            stream = video.add_stream("mpeg4", rate=Fraction(1, 10))
            stream.width, stream.height, stream.pix_fmt = 96, 64, "yuv420p"
            for index in range(720):
                rgb = (12, 231, 37) if index == 679 else (38, 24, 221)
                image = np.empty((64, 96, 3), dtype=np.uint8)
                image[:, :] = rgb
                frame = av.VideoFrame.from_ndarray(image, format="rgb24")
                video.mux(stream.encode(frame))
            video.mux(stream.encode())
        source = payload.getvalue()
        result = read(source, ".mp4", mode="discover")
        self.assertEqual(result[0]["value"]["duration_ms"], 7_200_000)
        scene = {"kind": "scene"}
        rows = read(source, ".mp4", selector=scene, options={"strategy": "C"})
        self.assertEqual([(row["location"]["frame_ms"], row["value"]["color"]) for row in rows],
                         [(0, "blue"), (6_790_000, "green"), (6_800_000, "blue")])
        self.assertEqual(rows[1]["value"]["scan"], "all_frames")
        self.assertTrue(all(abs(actual - expected) < 12
                            for actual, expected in zip(rows[1]["value"]["rgb"], (12, 231, 37))))
        sparse = read(source, ".mp4", selector=scene, options={"strategy": "B"})
        self.assertFalse(any(row["value"]["color"] == "green" for row in sparse))
        sampled_c = read(source, ".mp4", selector=scene, options={"strategy": "C", "sample_ms": 500})
        self.assertTrue(all(row["value"]["scan"] == "sampled" for row in sampled_c))
        self.assertFalse(any(row["value"]["color"] == "green" for row in sampled_c))

    def test_color_measurement_withholds_split_label_and_keeps_rgb(self):
        import numpy as np

        image = np.full((32, 32, 3), (207, 17, 22), dtype=np.uint8)
        image[:15] = (28, 35, 192)
        value, uncertainty = media._dominant_color(image)
        self.assertIsNone(value["color"])
        self.assertEqual(value["rgb"], [207, 17, 22])
        self.assertAlmostEqual(uncertainty["dominant_pixel_fraction"], 17 / 32, places=3)
        self.assertGreater(uncertainty["required_pixel_fraction"], uncertainty["dominant_pixel_fraction"])
        image[:10] = (237, 220, 36)
        image[10:] = (232, 215, 32)
        value, _ = media._dominant_color(image)
        self.assertEqual(value["color"], "yellow")

    def test_one_fps_small_video_scans_more_than_4096_frames(self):
        import av
        import numpy as np

        payload = io.BytesIO()
        with av.open(payload, "w", format="mp4") as video:
            stream = video.add_stream("mpeg4", rate=1)
            stream.width, stream.height, stream.pix_fmt = 80, 48, "yuv420p"
            steady = np.full((48, 80, 3), (16, 181, 165), dtype=np.uint8)
            marker = np.full((48, 80, 3), (229, 28, 183), dtype=np.uint8)
            for index in range(6000):
                frame = av.VideoFrame.from_ndarray(marker if index == 5107 else steady, format="rgb24")
                video.mux(stream.encode(frame))
            video.mux(stream.encode())
        rows = read(payload.getvalue(), ".mp4", selector={"kind": "scene"}, options={"strategy": "C"})
        self.assertEqual([row["location"]["frame_ms"] for row in rows], [0, 5_107_000, 5_108_000])
        self.assertEqual(rows[1]["value"]["color"], "magenta")
        self.assertEqual(rows[1]["value"]["scan"], "all_frames")

    def test_numpy_word_probability_has_a_numeric_score(self):
        import numpy as np

        self.assertAlmostEqual(media._finite(np.float32(0.8)), 0.8)
        self.assertIsNone(media._finite(np.bool_(True)))


class ResourceBoundaryTests(unittest.TestCase):
    def test_forbids_nested_demuxer_io(self):
        with self.assertRaises(OSError):
            media._deny_open("file:///forbidden", 0, {})

    def test_long_grid_stays_bounded_and_keeps_endpoints(self):
        points = media._grid(0, 7_200_000, 500, 128)
        self.assertLessEqual(len(points), 128)
        self.assertEqual(points[0], 0)
        self.assertGreater(points[-1], 7_100_000)

    def test_full_scan_admission_bounds_frame_count_rate_and_pixels(self):
        track = SimpleNamespace(duration=7200, time_base=Fraction(1), frames=0, average_rate=Fraction(1, 10),
                                codec_context=SimpleNamespace(width=640, height=360))
        self.assertTrue(media._can_scan_all(None, track))
        track.codec_context.width, track.codec_context.height = 80, 48
        track.duration, track.frames = 17_000, 16_385
        self.assertFalse(media._can_scan_all(None, track))
        track.frames = 720
        track.duration = 719
        self.assertFalse(media._can_scan_all(None, track))
        track.duration = 7200
        track.codec_context.width, track.codec_context.height = 1280, 720
        self.assertFalse(media._can_scan_all(None, track))

    def test_model_needs_a_local_tokenizer_and_requests_local_files_only(self):
        with TemporaryDirectory() as folder:
            model = Path(folder)
            (model / "model.bin").write_bytes(b"example model metadata")
            (model / "config.json").write_text("{}")
            with self.assertRaises(SensesError):
                media._resource(folder)
            (model / "tokenizer.json").write_text("{}")
            client = Mock()
            with patch.dict(sys.modules, {"faster_whisper": SimpleNamespace(WhisperModel=client)}), patch.object(
                media, "version", return_value="synthetic"
            ):
                media._model(folder, "cpu", 4, media._resource(folder))
                client.assert_called_once_with(folder, device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)
                media._model.cache_clear()

    def test_asr_confidence_gate_reports_device_limits_and_rejects_opaque_scores(self):
        segment = SimpleNamespace(avg_logprob=-0.32, no_speech_prob=0.05, compression_ratio=1.4,
                                  words=[SimpleNamespace(probability=0.8), SimpleNamespace(probability=0.9)])
        reliable, scores = media._asr_quality(segment, "cuda")
        self.assertTrue(reliable)
        self.assertEqual(scores["device"], "cuda")
        self.assertEqual(scores["scores"]["mean_word_probability"], 0.85)
        self.assertEqual(scores["required_maximum"]["no_speech_probability"], 0.25)
        segment.words[0].probability = 0.10
        self.assertFalse(media._asr_quality(segment, "cpu")[0])
        segment.words = []
        self.assertIsNone(media._asr_quality(segment, "cpu")[1]["scores"]["minimum_word_probability"])
        self.assertFalse(media._asr_quality(segment, "cpu")[0])


if __name__ == "__main__":
    unittest.main()
