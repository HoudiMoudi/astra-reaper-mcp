"""Run: python -m unittest discover -s prototypes/astra_listen -v"""
import base64
import io
import unittest
import wave

import numpy as np
import pyloudnorm

import listen_probe as lp


def share(x, low, high):
    power = (np.abs(np.fft.rfft(x, axis=0)) ** 2).sum(axis=1)
    f = np.fft.rfftfreq(len(x), 1 / lp.RATE)
    return power[(f >= low) & (f < high)].sum() / power.sum()


def width(x):
    return np.std(x[:, 0] - x[:, 1]) / np.std(x[:, 0] + x[:, 1])


def crest(x):
    return np.abs(x).max() / np.sqrt((x ** 2).mean())


def quiet_floor(x):
    blocks = x[:len(x) // 480 * 480].reshape(-1, 960)
    return np.percentile(np.sqrt((blocks ** 2).mean(axis=1)), 10) / np.sqrt((x ** 2).mean())


# What each label must do to a measurement, so the answer key is true.
MEASURE = {
    "brighter": (lambda x: share(x, 4000, 24000), 1),
    "more_bass": (lambda x: share(x, 20, 150), 1),
    "more_reverb": (quiet_floor, 1),
    "more_compressed": (crest, -1),
    "wider": (width, 1),
}


class ListenProbeTests(unittest.TestCase):
    def test_answer_key_matches_what_was_done_to_the_audio(self):
        for seed in range(4):
            dry = lp.level_match(lp.make_loop(np.random.default_rng(seed)))
            for change, (measure, direction) in MEASURE.items():
                effect = {}
                for strength in lp.STRENGTHS:
                    wet = lp.level_match(lp.process(dry, change, strength, np.random.default_rng(1)))
                    effect[strength] = direction * np.log(measure(wet) / measure(dry))
                with self.subTest(seed=seed, change=change, effect=effect):
                    self.assertGreater(effect["subtle"], 0.02)
                    self.assertGreater(effect["strong"], effect["subtle"])

    def test_swapped_clips_get_the_opposite_answer(self):
        seen = set()
        for seed in range(12):
            trial = lp.compare_trial(np.random.default_rng(seed), "wider", "strong")
            b_is_wider = width(trial.clips[1]) > width(trial.clips[0])
            self.assertEqual(trial.expected, "wider" if b_is_wider else "narrower")
            seen.add(trial.expected)
        self.assertEqual(seen, {"wider", "narrower"})

    def test_which_question_points_at_the_changed_clip(self):
        seen = set()
        for trial in lp.build_trials(np.random.default_rng(3), 4, which=True):
            if trial.kind.startswith("wider"):
                widths = [width(clip) for clip in trial.clips]
                self.assertEqual(trial.expected, "ab"[int(np.argmax(widths))])
                seen.add(trial.expected)
        self.assertEqual(seen, {"a", "b"})

    def test_clips_are_loudness_matched_and_identical_means_identical(self):
        trials = lp.build_trials(np.random.default_rng(5), 1)
        self.assertEqual(len(trials), 14)
        for trial in trials:
            self.assertIn(trial.expected, trial.answers)
            if len(trial.clips) == 2:
                for clip in trial.clips:
                    loudness = pyloudnorm.Meter(lp.RATE).integrated_loudness(clip)
                    self.assertAlmostEqual(loudness, lp.TARGET_LUFS, places=2)
                self.assertEqual(np.array_equal(*trial.clips), trial.expected == "identical")

    def test_request_holds_stereo_audio_and_never_the_answer_or_label(self):
        trial = lp.compare_trial(np.random.default_rng(0), "brighter", "subtle")
        body = lp.build_request(trial, "some/model", "openai")
        self.assertEqual(body["provider"], {"only": ["openai"]})
        parts = body["input"][0]["content"]
        audio = [p["audio_url"] for p in parts if p["type"] == "input_audio"]
        self.assertEqual(len(audio), 2)
        prefix, data = audio[0].split(",")
        self.assertEqual(prefix, "data:audio/wav;base64")
        with wave.open(io.BytesIO(base64.b64decode(data))) as wav:
            self.assertEqual(wav.getparams()[:4], (2, 2, lp.RATE, lp.RATE * lp.SECONDS))
        text = " ".join(p["text"] for p in parts if p["type"] == "input_text")
        self.assertNotIn("subtle", text)
        for answer in lp.COMPARE_ANSWERS:
            self.assertIn(answer, text)

    def test_reads_answers(self):
        def reply(text):
            return {"output": [{"type": "reasoning"}, {"type": "message", "content": [{"text": text}]}]}
        self.assertEqual(lp.read_answer(reply('```json\n{"answer": "Wider"}\n```'), ["wider"]), "wider")
        self.assertIsNone(lp.read_answer(reply('{"answer": "louder"}'), ["wider"]))
        self.assertIsNone(lp.read_answer(reply("I cannot hear audio."), ["wider"]))
        self.assertIsNone(lp.read_answer({"output": []}, ["wider"]))

    def test_run_scores_reports_errors_and_stops_at_the_cost_limit(self):
        trial = lp.Trial("side", [], "?", ["left", "right"], "left")

        def ask(_):
            return {"output": [{"type": "message", "content": [{"text": '{"answer": "left"}'}]}],
                    "usage": {"cost": 0.5}}

        results = lp.run([trial] * 40, ask, max_cost=1)
        answered = [r for r in results if "answer" in r]
        # Four run at once, so a few more than two can already be under way.
        self.assertTrue(2 <= len(answered) <= 5, len(answered))
        text = lp.report(results)
        self.assertIn(f"{len(answered)}/{len(answered)}", text)
        self.assertIn("cost limit", text)

        def broken(_):
            raise RuntimeError("HTTP 402: no credit")

        self.assertIn("HTTP 402", lp.report(lp.run([trial], broken, 1)))


if __name__ == "__main__":
    unittest.main()
